import os

os.environ.setdefault("DATABASE_URL", "sqlite://")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from bookfactory import assertion_anchors, campaigns, changes, literature, semantic
from bookfactory.db import get_db
from bookfactory.jobs import scene_context
from bookfactory.literature import save_ai_extractions


@pytest.fixture
def client(isolated_engine):
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    app = FastAPI()
    app.include_router(literature.router, prefix="/api/v1")
    app.include_router(assertion_anchors.router, prefix="/api/v1")
    app.include_router(semantic.router, prefix="/api/v1")
    app.include_router(campaigns.router, prefix="/api/v1")
    app.include_router(changes.router, prefix="/api/v1")

    def override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override
    with TestClient(app) as c:
        c.factory = factory
        yield c


def make_assertion(c):
    p = c.post("/api/v1/projects", json={"title": "Мир"}).json()
    b = c.post(f"/api/v1/projects/{p['id']}/books", json={"title": "Книга"}).json()
    s = c.post(
        f"/api/v1/projects/{p['id']}/books/{b['id']}/scenes",
        json={
            "title": "Первая",
            "text": "Сначала конверт лежал. Потом Тим взял письмо.",
        },
    ).json()
    with c.factory() as db:
        output = save_ai_extractions(
            db,
            p["id"],
            s["id"],
            s["revision_id"],
            [
                {
                    "subject": "конверт",
                    "predicate": "holder",
                    "value": "Тим",
                    "quote": "Потом Тим взял письмо.",
                    "modality": "narrated_observation",
                    "holder": None,
                    "basis_event_id": None,
                }
            ],
        )
        db.commit()
        fact_id = output["ids"][0]
    return p, s, fact_id


def test_author_anchor_is_revision_bound_and_invalidates_scene_context(client):
    p, s, fact = make_assertion(client)
    path = f"/api/v1/projects/{p['id']}/scenes/{s['id']}/assertion-time-anchor"
    with client.factory() as db:
        before = scene_context(db, p["id"], s["id"])["world"]["source_hash"]
    data = {
        "expected_revision_id": s["revision_id"],
        "fact_id": fact,
        "at": 9,
        "calendar_id": "story",
        "layer": "reality",
        "justification": "После находки.",
    }
    response = client.put(path, json=data)
    assert response.status_code == 200
    anchor = response.json()
    assert anchor["at"] == "9" and anchor["version"] == 1
    with client.factory() as db:
        after = scene_context(db, p["id"], s["id"])["world"]["source_hash"]
    assert before != after
    assert client.put(path, json=data).status_code == 409
    changed = client.put(path, json={**data, "expected_version": 1, "at": 10})
    assert changed.status_code == 200 and changed.json()["version"] == 2
    updated = client.put(
        f"/api/v1/projects/{p['id']}/scenes/{s['id']}",
        json={
            "text": "Позднее Тим взял письмо.",
            "expected_revision_id": s["revision_id"],
        },
    ).json()
    assert updated["revision_id"] != s["revision_id"]
    assert client.put(path, json={**data, "expected_version": 2}).status_code == 409


def test_anchor_rejects_cross_project_and_tampered_evidence(client):
    p, s, fact = make_assertion(client)
    other, other_scene, _ = make_assertion(client)
    path = f"/api/v1/projects/{other['id']}/scenes/{other_scene['id']}/assertion-time-anchor"
    data = {
        "expected_revision_id": other_scene["revision_id"],
        "fact_id": fact,
        "at": 1,
        "calendar_id": "story",
        "layer": "reality",
        "justification": "Основание",
    }
    assert client.put(path, json=data).status_code == 404
    with client.factory() as db:
        f = db.get(literature.Fact, fact)
        f.quote_sha256 = "0" * 64
        db.commit()
    path = f"/api/v1/projects/{p['id']}/scenes/{s['id']}/assertion-time-anchor"
    assert (
        client.put(
            path, json={**data, "expected_revision_id": s["revision_id"]}
        ).status_code
        == 409
    )


def test_accepted_revision_cannot_rewrite_anchor_even_on_a_branch(client):
    from bookfactory.branches import BranchHead

    p, s, fact_id = make_assertion(client)
    base = f"/api/v1/projects/{p['id']}"
    path = base + f"/scenes/{s['id']}/assertion-time-anchor"
    data = {
        "expected_revision_id": s["revision_id"],
        "fact_id": fact_id,
        "at": 9,
        "calendar_id": "story",
        "layer": "reality",
        "justification": "Основание",
    }
    assert client.put(path, json=data).status_code == 200
    branch = client.post(base + "/branches", json={"title": "Ветка"}).json()
    with client.factory.begin() as db:
        db.get(BranchHead, (branch["id"], s["id"])).accepted_revision_id = s[
            "revision_id"
        ]
    changed = client.put(path, json={**data, "at": 10, "expected_version": 1})
    assert changed.status_code == 409
    with client.factory() as db:
        from sqlalchemy import select

        from bookfactory.assertion_anchors import AssertionTimeAnchor

        assert (
            db.scalar(
                select(AssertionTimeAnchor).where(
                    AssertionTimeAnchor.fact_id == fact_id
                )
            ).at
            == 9
        )


def test_anchor_archive_roundtrip(client):
    p, s, fact = make_assertion(client)
    base = f"/api/v1/projects/{p['id']}"
    response = client.put(
        f"{base}/scenes/{s['id']}/assertion-time-anchor",
        json={
            "expected_revision_id": s["revision_id"],
            "fact_id": fact,
            "at": 9,
            "calendar_id": "story",
            "layer": "reality",
            "justification": "После находки.",
        },
    )
    assert response.status_code == 200
    saved = client.get(base + "/archive-export")
    assert saved.status_code == 200
    imported = client.post(
        "/api/v1/archives/import",
        files={"file": ("backup.zip", saved.content, "application/zip")},
    )
    assert imported.status_code == 201, imported.text
    restored_id = imported.json()["id"]
    with client.factory() as db:
        from sqlalchemy import select

        from bookfactory.assertion_anchors import (
            AssertionTimeAnchor,
            assertion_fingerprint,
        )

        anchor = db.scalar(
            select(AssertionTimeAnchor).where(
                AssertionTimeAnchor.project_id == restored_id
            )
        )
        assert anchor is not None and anchor.at == 9 and anchor.fact_id != fact
        assert anchor.fingerprint == assertion_fingerprint(
            db.get(literature.Fact, anchor.fact_id),
            db.get(literature.Revision, anchor.revision_id),
        )


@pytest.mark.parametrize("quote_selection", [False, True])
def test_extraction_reuse_requires_identical_actual_model_input(client, quote_selection):
    import copy
    import hashlib
    import json
    from types import SimpleNamespace

    from bookfactory.jobs import (
        EDITORIAL_INSTRUCTION,
        PROMPTS,
        Extraction,
        extractor_payload,
        reusable_extraction,
        strict_schema,
    )

    p, s, fact_id = make_assertion(client)
    source = {
        "project_id": p["id"],
        "scene_id": s["id"],
        "scene_revision_id": s["revision_id"],
        "scene_title": "Первая",
        "text": "Сначала конверт лежал. Потом Тим взял письмо.",
        "world": {"source_hash": "old"},
        "extractor_entity_hints": ["Тим"],
    }
    binding = {
        "provider": "openai",
        "model": "model",
        "family": "openai",
        "fallbacks": [],
    }
    schema = strict_schema(Extraction)
    if not quote_selection:
        del schema["$defs"]["Assertion"]["properties"]["source_quote_id"]
        schema["$defs"]["Assertion"]["required"].remove("source_quote_id")
    routing = {"bindings": {"extractor": binding},
               "configuration": {"output_schemas": {"Extraction": schema}}}
    with client.factory() as db:
        fact = db.get(literature.Fact, fact_id)
        data = {
            k: getattr(fact, k)
            for k in (
                "subject",
                "predicate",
                "value",
                "quote",
                "modality",
                "holder",
                "basis_event_id",
            )
        }
        step = {
            "role": "extractor",
            "status": "succeeded",
            "extractor_input_version": 2 if quote_selection else 1,
            "provider": "openai",
            "model": "model",
            "fallback_index": None,
            "target_revision_id": s["revision_id"],
            "source_manifest_hash": literature.manifest_hash(source),
            "source_hash": hashlib.sha256(
                extractor_payload(source, "", quote_selection=quote_selection).encode()
            ).hexdigest(),
            "prompt_sha256": hashlib.sha256(
                (EDITORIAL_INSTRUCTION + PROMPTS["extractor"] + "\n").encode()
            ).hexdigest(),
            "schema_sha256": hashlib.sha256(
                json.dumps(schema, sort_keys=True).encode()
            ).hexdigest(),
            "output": {"facts": [data]},
            "extraction": {"ids": [fact_id], "rejected": []},
        }
        if quote_selection:
            step["quote_selection_method"] = "sentence-id-v1"
            step["provider_output"] = {"facts": [{**data, "source_quote_id": None}]}
        original = SimpleNamespace(
            id="old",
            project_id=p["id"],
            scene_id=s["id"],
            kind="review",
            source=source,
            instructions="",
            routing=routing,
            steps=[step],
        )
        current = copy.deepcopy(original)
        current.id = "new"
        current.source["world"] = {"source_hash": "new author event and anchors"}
        assert reusable_extraction(db, original, current) == step
        current.source["text"] += " Изменение."
        assert reusable_extraction(db, original, current) is None
        current.source["text"] = source["text"]
        current.source["extractor_entity_hints"] = ["Соня"]
        assert reusable_extraction(db, original, current) is None
        current.source["extractor_entity_hints"] = ["Тим"]
        current.source["world"]["states"] = [
            {"id": "clue-1", "predicate": "holds_clue", "value": "улика"}
        ]
        assert "clue-1" in extractor_payload(current.source, "")
        assert reusable_extraction(db, original, current) is None
        current.source["world"].pop("states")
        current.routing["bindings"]["extractor"]["provider"] = "other"
        assert reusable_extraction(db, original, current) is None


def test_main_anchor_cannot_validate_another_branch(client):
    p, s, fact = make_assertion(client)
    base = f"/api/v1/projects/{p['id']}"
    assert (
        client.put(
            f"{base}/scenes/{s['id']}/assertion-time-anchor",
            json={
                "expected_revision_id": s["revision_id"],
                "fact_id": fact,
                "at": 9,
                "calendar_id": "story",
                "layer": "reality",
                "justification": "После находки.",
            },
        ).status_code
        == 200
    )
    branch = client.post(base + "/branches", json={"title": "Другая ветка"}).json()
    with client.factory() as db:
        source = scene_context(db, p["id"], s["id"], branch["id"])
        result = literature.final_validate(
            db, p["id"], s["id"], s["revision_id"], source, []
        )
        assert result["status"] == "INCONCLUSIVE"
        assert "branch_time_anchor_scope" in result["coverage"]["not_run"]


def test_accepted_fact_is_not_visible_before_its_anchor(client):
    from bookfactory.branches import BranchHead, main_branch
    from bookfactory.context_facts import visible_facts

    p, s, fact_id = make_assertion(client)
    base = f"/api/v1/projects/{p['id']}"
    book_id = s["book_id"]
    target = client.post(
        base + f"/books/{book_id}/scenes", json={"title": "Позже", "text": "Сцена."}
    ).json()
    scope = {"at": 1, "reading_order": 1, "layer": "reality", "calendar_id": "story"}
    assert client.put(base + f"/scenes/{s['id']}/scope", json=scope).status_code == 200
    assert (
        client.put(
            base + f"/scenes/{target['id']}/scope",
            json={**scope, "at": 20, "reading_order": 2},
        ).status_code
        == 200
    )
    path = base + f"/scenes/{s['id']}/assertion-time-anchor"
    data = {
        "expected_revision_id": s["revision_id"],
        "fact_id": fact_id,
        "at": 30,
        "calendar_id": "story",
        "layer": "reality",
        "justification": "Позднее событие",
    }
    assert client.put(path, json=data).status_code == 200
    # This constructs a legacy/imported accepted state; production acceptance
    # remains blocked for anchored revisions until every downstream path is safe.
    with client.factory.begin() as db:
        fact = db.get(literature.Fact, fact_id)
        fact.status = "accepted"
        unanchored = save_ai_extractions(
            db,
            p["id"],
            s["id"],
            s["revision_id"],
            [
                {
                    "subject": "конверт",
                    "predicate": "location",
                    "value": "стол",
                    "quote": "Сначала конверт лежал.",
                    "modality": "narrated_observation",
                    "holder": None,
                    "basis_event_id": None,
                }
            ],
        )["ids"][0]
        db.get(literature.Fact, unanchored).status = "accepted"
        branch = main_branch(db, p["id"])
        db.get(BranchHead, (branch.id, s["id"])).accepted_revision_id = s["revision_id"]
    with client.factory() as db:
        assert not visible_facts(db, p["id"], target["id"])
    assert (
        client.put(
            base + f"/scenes/{target['id']}/scope",
            json={**scope, "at": 40, "reading_order": 2},
        ).status_code
        == 200
    )
    with client.factory() as db:
        assert [x["id"] for x in visible_facts(db, p["id"], target["id"])] == [fact_id]
    assert (
        client.put(
            base + f"/scenes/{target['id']}/scope",
            json={**scope, "at": 40, "reading_order": 2, "calendar_id": "other"},
        ).status_code
        == 200
    )
    with client.factory() as db:
        assert not visible_facts(db, p["id"], target["id"])


def test_validation_uses_author_time_for_the_specific_assertion(client, monkeypatch):
    from bookfactory import jobs
    from bookfactory.semantic import Entity, WorldEvent

    p, s, fact_id = make_assertion(client)
    base = f"/api/v1/projects/{p['id']}"
    data = {
        "expected_revision_id": s["revision_id"],
        "fact_id": fact_id,
        "at": 9,
        "calendar_id": "story",
        "layer": "reality",
        "justification": "После передачи",
    }
    assert (
        client.put(
            base + f"/scenes/{s['id']}/assertion-time-anchor", json=data
        ).status_code
        == 200
    )
    source = {
        "scene_revision_id": s["revision_id"],
        "plan": {"title": "План"},
        "style": {"title": "Стиль"},
        "world": {"frame": {"at": 2, "layer": "reality", "calendar_id": "story"}},
    }
    monkeypatch.setattr(jobs, "scene_context", lambda *args: source)
    with client.factory.begin() as db:
        entity = Entity(
            id=literature.uid(),
            project_id=p["id"],
            name="конверт",
            kind="item",
            description="",
        )
        db.add(entity)
        db.flush()
        for at, holder in [(2, "Соня"), (9, "Тим")]:
            db.add(
                WorldEvent(
                    id=literature.uid(),
                    project_id=p["id"],
                    entity_id=entity.id,
                    predicate="holder",
                    value=holder,
                    at=at,
                    layer="reality",
                    source="Подтверждено",
                )
            )
    with client.factory() as db:
        f = db.get(literature.Fact, fact_id)
        output = {
            k: getattr(f, k)
            for k in (
                "subject",
                "predicate",
                "value",
                "quote",
                "modality",
                "holder",
                "basis_event_id",
            )
        }
        common = {
            "status": "succeeded",
            "target_revision_id": s["revision_id"],
            "source_manifest_hash": literature.manifest_hash(source),
        }
        steps = [
            {
                **common,
                "role": "extractor",
                "output": {"facts": [output]},
                "extraction": {"ids": [fact_id], "rejected": []},
            },
            {
                **common,
                "role": "continuity_reviewer",
                "output": {
                    "findings": [],
                    "plan_compliance": {
                        "status": "PASS",
                        "reason": "Да",
                        "quote": f.quote,
                    },
                    "extraction_coverage": {"status": "PASS", "reason": "Да"},
                },
            },
            {**common, "role": "style_reviewer", "output": {"findings": []}},
        ]
        result = literature.final_validate(
            db, p["id"], s["id"], s["revision_id"], source, steps
        )
        assert result["status"] == "PASS", result
        assert fact_id in result["coverage"]["canon_fact_ids"]
        # A second time-varying proposal cannot silently inherit the first
        # scene's common tick when the author only anchored the first fact.
        extra = {**output, "value": "Другой"}
        extracted = save_ai_extractions(db, p["id"], s["id"], s["revision_id"], [extra])
        steps[0]["output"]["facts"].append(extra)
        steps[0]["extraction"]["ids"].extend(extracted["ids"])
        again = literature.final_validate(
            db, p["id"], s["id"], s["revision_id"], source, steps
        )
        assert again["status"] == "INCONCLUSIVE"
        assert "fact_time_anchor_missing" in again["coverage"]["not_run"]
        assert any(d["fact_id"] in extracted["ids"] and d["quote"] == extra["quote"]
                   and d["reason"] == "fact_time_anchor_missing"
                   for d in again["coverage"]["blocked_facts"])


def test_change_request_cannot_promote_anchored_proposal(client):
    p, s, fact_id = make_assertion(client)
    base = f"/api/v1/projects/{p['id']}"
    with client.factory() as db:
        fact = db.get(literature.Fact, fact_id)
        proposal = {
            "proposal_id": fact_id,
            "subject": fact.subject,
            "predicate": fact.predicate,
            "value": fact.value,
            "reason": "Проверить предложение",
        }
    anchor = {
        "expected_revision_id": s["revision_id"],
        "fact_id": fact_id,
        "at": 9,
        "calendar_id": "story",
        "layer": "reality",
        "justification": "После передачи",
    }
    assert (
        client.put(
            base + f"/scenes/{s['id']}/assertion-time-anchor", json=anchor
        ).status_code
        == 200
    )
    change = client.post(base + "/changes", json=proposal)
    assert change.status_code == 201
    decision = client.post(
        base + f"/changes/{change.json()['id']}/decision",
        json={"decision": "approve", "base_hash": change.json()["base_hash"]},
    )
    assert decision.status_code == 409
    with client.factory() as db:
        assert db.get(literature.Fact, fact_id).status == "proposal"


def test_series_planning_retains_anchored_time_for_reextracted_fact(client):
    from fastapi import HTTPException

    from bookfactory.planning import planning_facts

    p, s, fact_id = make_assertion(client)
    base = f"/api/v1/projects/{p['id']}"
    anchor = {
        "expected_revision_id": s["revision_id"],
        "fact_id": fact_id,
        "at": "9007199254740993",
        "calendar_id": "story",
        "layer": "reality",
        "justification": "После передачи",
    }
    assert (
        client.put(
            base + f"/scenes/{s['id']}/assertion-time-anchor", json=anchor
        ).status_code
        == 200
    )
    with client.factory.begin() as db:
        original = db.get(literature.Fact, fact_id)
        values = {
            k: getattr(original, k)
            for k in (
                "subject",
                "predicate",
                "value",
                "quote",
                "modality",
                "holder",
                "basis_event_id",
            )
        }
        repeated = save_ai_extractions(
            db, p["id"], s["id"], s["revision_id"], [values]
        )["ids"][0]
        assert repeated != fact_id
        fact = db.get(literature.Fact, repeated)
        fact.status = "accepted"
        rows = planning_facts(db, p["id"], [fact])
        assert rows[0]["story_time"]["at"] == "9007199254740993"
        assert rows[0]["quote"] == original.quote
        assert rows[0]["source_revision_id"] == s["revision_id"]
        assert rows[0]["story_time"]["calendar_id"] == "story"
        fact.quote_sha256 = "0" * 64
        with pytest.raises(HTTPException):
            planning_facts(db, p["id"], [fact])


def test_temporal_fact_identity_preserves_a_b_a_and_rejects_simultaneous_conflicts(
    client,
):
    from fastapi import HTTPException

    from bookfactory.temporal_facts import (
        assert_no_temporal_conflicts,
        fact_identity_factory,
        incompatible_values,
    )

    p = client.post("/api/v1/projects", json={"title": "Мир"}).json()
    base = f"/api/v1/projects/{p['id']}"
    book = client.post(base + "/books", json={"title": "Книга"}).json()
    s = client.post(
        base + f"/books/{book['id']}/scenes",
        json={
            "title": "Сцена",
            "text": "Письмо на столе. Письмо в сумке. Письмо снова на столе.",
        },
    ).json()
    rows = [
        ("стол", "Письмо на столе.", 10),
        ("сумка", "Письмо в сумке.", 20),
        ("стол", "Письмо снова на столе.", 30),
    ]
    ids = []
    with client.factory.begin() as db:
        for value, quote, _ in rows:
            ids.extend(
                save_ai_extractions(
                    db,
                    p["id"],
                    s["id"],
                    s["revision_id"],
                    [
                        {
                            "subject": "Письмо",
                            "predicate": "location",
                            "value": value,
                            "quote": quote,
                            "modality": "narrated_observation",
                            "holder": None,
                            "basis_event_id": None,
                        }
                    ],
                )["ids"]
            )
    for fact_id, (_, _, tick) in zip(ids, rows):
        assert (
            client.put(
                base + f"/scenes/{s['id']}/assertion-time-anchor",
                json={
                    "expected_revision_id": s["revision_id"],
                    "fact_id": fact_id,
                    "at": tick,
                    "calendar_id": "story",
                    "layer": "reality",
                    "justification": "Проверено по сцене",
                },
            ).status_code
            == 200
        )
    with client.factory() as db:
        facts = [db.get(literature.Fact, fact_id) for fact_id in ids]
        compare, dedup, _ = fact_identity_factory(db, p["id"])
        assert len({dedup(f) for f in facts}) == 3
        assert len({compare(f) for f in facts}) == 3
        assert_no_temporal_conflicts(db, p["id"], facts)
    assert (
        client.put(
            base + f"/scenes/{s['id']}/assertion-time-anchor",
            json={
                "expected_revision_id": s["revision_id"],
                "fact_id": ids[1],
                "at": 10,
                "calendar_id": "story",
                "layer": "reality",
                "justification": "Проверено повторно",
                "expected_version": 1,
            },
        ).status_code
        == 200
    )
    with client.factory() as db:
        facts = [db.get(literature.Fact, fact_id) for fact_id in ids]
        with pytest.raises(HTTPException):
            assert_no_temporal_conflicts(db, p["id"], facts)
    assert incompatible_values(
        ("story", "reality", 10), "стол", ("story", "reality", 10), "сумка"
    )
    assert not incompatible_values(
        ("story", "reality", 10), "стол", ("story", "reality", 10), "стол"
    )
    assert incompatible_values(
        ("other", "reality", 10), "стол", ("story", "reality", 10), "сумка"
    )
    assert not incompatible_values(
        ("story", "dream", 10), "стол", ("story", "reality", 10), "сумка"
    )


def test_knowledge_and_clues_can_have_multiple_values_and_holders(client):
    from types import SimpleNamespace

    from bookfactory.temporal_facts import assert_no_temporal_conflicts

    p = client.post("/api/v1/projects", json={"title": "Мир"}).json()

    def fact(value, holder, predicate="knows"):
        return SimpleNamespace(
            project_id=p["id"],
            source_revision_id=None,
            source_type="author_declaration",
            subject="Тайна",
            predicate=predicate,
            value=value,
            holder=holder,
        )

    facts = [
        fact("ключ в саду", "Тим"),
        fact("ключ у моста", "Соня"),
        fact("карта у Топы", "Тим"),
        fact("улика 1", "Тим", "holds_clue"),
        fact("улика 2", "Тим", "holds_clue"),
    ]
    with client.factory() as db:
        assert_no_temporal_conflicts(db, p["id"], facts)


def test_revision_comparison_does_not_silently_retain_changed_evidence_or_time(client):
    from bookfactory.temporal_facts import fact_identity_factory

    p, s, old_id = make_assertion(client)
    base = f"/api/v1/projects/{p['id']}"
    path = base + f"/scenes/{s['id']}/assertion-time-anchor"
    common = {
        "calendar_id": "story",
        "layer": "reality",
        "justification": "Подтверждено",
    }
    assert (
        client.put(
            path,
            json={
                **common,
                "expected_revision_id": s["revision_id"],
                "fact_id": old_id,
                "at": 9,
            },
        ).status_code
        == 200
    )
    edited = client.put(
        base + f"/scenes/{s['id']}",
        json={
            "text": "Письмо лежало. Потом Тим взял письмо.",
            "expected_revision_id": s["revision_id"],
        },
    ).json()
    with client.factory.begin() as db:
        old = db.get(literature.Fact, old_id)
        values = {
            k: getattr(old, k)
            for k in (
                "subject",
                "predicate",
                "value",
                "quote",
                "modality",
                "holder",
                "basis_event_id",
            )
        }
        new_id = save_ai_extractions(
            db, p["id"], s["id"], edited["revision_id"], [values]
        )["ids"][0]
    new = {
        **common,
        "expected_revision_id": edited["revision_id"],
        "fact_id": new_id,
        "at": 9,
    }
    assert client.put(path, json=new).status_code == 200
    with client.factory() as db:
        compare, _, _ = fact_identity_factory(db, p["id"])
        assert compare(db.get(literature.Fact, old_id)) == compare(
            db.get(literature.Fact, new_id)
        )
    assert (
        client.put(path, json={**new, "at": 10, "expected_version": 1}).status_code
        == 200
    )
    with client.factory() as db:
        compare, _, _ = fact_identity_factory(db, p["id"])
        assert compare(db.get(literature.Fact, old_id)) != compare(
            db.get(literature.Fact, new_id)
        )


def test_planner_receives_temporal_limits_and_exact_clock(monkeypatch):
    import json
    from types import SimpleNamespace

    from bookfactory import jobs
    from bookfactory.adapters import Result

    calls = []

    class FixtureAdapter:
        def __init__(self):
            self.attempt_log = []

        def close(self):
            pass

        def count_tokens(self, *args):
            return 50

        def generate(
            self, model, family, instructions, payload, limit, schema, stream=False
        ):
            calls.append((instructions, json.loads(payload)))
            return Result("Тестовый план", model, "fixture", {"fixture": True})

    monkeypatch.setattr(jobs, "adapter", lambda c: FixtureAdapter())
    source = {
        "text": "Сцена",
        "canon": [
            {
                "subject": "Письмо",
                "value": "на столе",
                "story_time": {
                    "at": "9007199254740993",
                    "calendar_id": "story",
                    "layer": "reality",
                },
            },
            {"subject": "Дом", "value": "запах хлеба", "time_unknown": True},
        ],
    }
    jobs.call(
        {"model": "offline", "family": "fixture"},
        SimpleNamespace(provider="fixture"),
        "planner",
        source,
        "",
        [],
        configuration={},
    )
    prompt, payload = calls[0]
    assert "не считай его постоянным" in prompt and "time_unknown" in prompt
    assert "календари или слои" in prompt and "не угадывай" in prompt
    assert payload["источники"]["canon"][0]["story_time"]["at"] == "9007199254740993"
    assert payload["источники"]["canon"][1]["time_unknown"] is True
