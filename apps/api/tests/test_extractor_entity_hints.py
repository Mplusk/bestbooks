"""Entity hints stay scene-scoped and cannot substitute for validation."""

import json
import os
from types import SimpleNamespace

from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import jobs, literature, semantic
from bookfactory.adapters import Result


def test_hints_only_include_unique_nonsecret_names_literal_in_scene(isolated_engine):
    with Session(isolated_engine) as db:
        project = literature.create_project(literature.ProjectCreate(title="Мир"), db)[
            "id"
        ]
        other = literature.create_project(literature.ProjectCreate(title="Другой"), db)[
            "id"
        ]
        book = literature.create_book(
            project, literature.BookCreate(title="Книга"), db
        )["id"]
        scene = literature.create_scene(
            project,
            book,
            literature.SceneCreate(
                title="Сцена", text="Тим встретил Соню. Тайна рядом с Портом и Миром."
            ),
            db,
        )["id"]
        for name, kind, owner in [
            ("Тим", "character", project),
            ("Соня", "character", project),  # inflection is not guessed
            ("Тайна", "secret", project),
            ("Порт", "place", project),  # not a full word in «Портом»
            ("Мир", "place", project),
            ("Мир", "secret", project),  # name collision must stay ambiguous
            ("Тим", "character", other),
        ]:
            db.add(
                semantic.Entity(project_id=owner, name=name, kind=kind, description="")
            )
        db.commit()
        before = jobs.scene_context(db, project, scene)
        assert before["extractor_entity_hints"] == ["Тим"]
        db.add(
            semantic.Entity(
                project_id=project, name="ТИМ", kind="character", description=""
            )
        )
        db.commit()
        after = jobs.scene_context(db, project, scene)
        assert "extractor_entity_hints" not in after
        assert before["world"]["source_hash"] != after["world"]["source_hash"]


def test_hints_only_reach_extractor_and_are_not_evidence(monkeypatch):
    class Transport:
        def count_tokens(self, model, material):
            return 5

        def generate(
            self, model, family, instruction, payload, limit, schema, stream=False
        ):
            self.payload = json.loads(payload)
            outputs = {
                "editor": '{"edits":[]}',
                "extractor": '{"facts":[]}',
                "style_reviewer": '{"findings":[],"summary":"ok"}',
                "continuity_reviewer": '{"findings":[],"summary":"ok",'
                '"extraction_coverage":{"status":"PASS","reason":"ok"},'
                '"plan_compliance":{"status":"PASS","reason":"ok","quote":"Тим"}}',
            }
            return Result(outputs.get(model, "Результат"), model, "fixture")

        def close(self):
            pass

    source = {"text": "Тим пришёл.", "extractor_entity_hints": ["Тим"]}
    for role in ("extractor", "writer", "editor", "style_reviewer", "continuity_reviewer"):
        transport = Transport()
        monkeypatch.setattr(jobs, "adapter", lambda _: transport)
        jobs.call(
            {"family": "responses", "model": role, "input_limit": 10000},
            SimpleNamespace(provider="openai"),
            role,
            source,
            "",
            [],
            {},
        )
        assert "extractor_entity_hints" not in transport.payload["источники"]
        if role == "extractor":
            assert transport.payload["имена_для_извлечения"] == ["Тим"]
            assert (
                "не доказательство тождества"
                in transport.payload["примечание_к_именам"]
            )
        else:
            assert "имена_для_извлечения" not in transport.payload
            assert "примечание_к_именам" not in transport.payload
    assert source["extractor_entity_hints"] == ["Тим"]


def test_hint_does_not_resolve_ambiguous_identity(isolated_engine, monkeypatch):
    with Session(isolated_engine) as db:
        project = literature.create_project(literature.ProjectCreate(title="Мир"), db)[
            "id"
        ]
        book = literature.create_book(
            project, literature.BookCreate(title="Книга"), db
        )["id"]
        scene = literature.create_scene(
            project,
            book,
            literature.SceneCreate(title="Сцена", text="Тим спокоен."),
            db,
        )
        db.add_all(
            [
                semantic.Entity(
                    project_id=project, name="Тим", kind="character", description=""
                ),
                semantic.Entity(
                    project_id=project,
                    name="Тим",
                    kind="character",
                    description="Другой",
                ),
            ]
        )
        db.flush()
        source = {
            "scene_revision_id": scene["revision_id"],
            "text": scene["text"],
            "plan": {"id": "p"},
            "style": {"id": "s"},
            "world": {"frame": {"at": 1, "layer": "reality"}},
            "extractor_entity_hints": ["Тим"],
        }
        monkeypatch.setattr(jobs, "scene_context", lambda *_: source)
        fact = {
            "subject": "Тим",
            "predicate": "status",
            "value": "спокоен",
            "quote": "Тим спокоен.",
            "modality": "narrated_observation",
            "holder": None,
            "basis_event_id": None,
        }
        extracted = literature.save_ai_extractions(
            db, project, scene["id"], scene["revision_id"], [fact]
        )
        common = {
            "status": "succeeded",
            "target_revision_id": scene["revision_id"],
            "source_manifest_hash": literature.manifest_hash(source),
        }
        steps = [
            {
                **common,
                "role": "extractor",
                "output": {"facts": [fact]},
                "extraction": extracted,
            },
            {
                **common,
                "role": "continuity_reviewer",
                "output": {
                    "findings": [],
                    "plan_compliance": {
                        "status": "PASS",
                        "reason": "Да",
                        "quote": "Тим спокоен.",
                    },
                    "extraction_coverage": {"status": "PASS", "reason": "Да"},
                },
            },
            {**common, "role": "style_reviewer", "output": {"findings": []}},
        ]
        report = literature.final_validate(
            db, project, scene["id"], scene["revision_id"], source, steps
        )
        assert report["status"] == "INCONCLUSIVE"
        assert "ambiguous_or_unknown_entity" in report["coverage"]["not_run"]
        detail = report["coverage"]["blocked_facts"]
        assert any(d["fact_id"] in extracted["ids"] and d["quote"] == fact["quote"]
                   and d["reason"] == "ambiguous_or_unknown_entity" for d in detail)
