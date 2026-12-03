"""Exercise the actual worker with synthetic provider responses and two scenes."""

import copy
import json
from contextlib import nullcontext
from types import SimpleNamespace

from test_assertion_anchors import client, make_assertion  # noqa: F401


def test_worker_reuses_extraction_checks_new_context_and_hides_future(
    client, monkeypatch  # noqa: F811
):
    from sqlalchemy import select

    from bookfactory import capabilities, jobs, literature, permits, providers, settings
    from bookfactory.branches import main_branch
    from bookfactory.context_facts import visible_facts
    from bookfactory.revalidation import Revalidation

    p, s, _ = make_assertion(client)
    project, scene, revision = p["id"], s["id"], s["revision_id"]
    base = f"/api/v1/projects/{project}"
    second = client.post(
        base + f"/books/{s['book_id']}/scenes",
        json={"title": "Позже", "text": "Потом Тим бережно держал конверт."},
    ).json()
    chapter = client.post(
        base + f"/books/{s['book_id']}/chapters", json={"title": "Глава"}
    ).json()
    for order, item in enumerate((s, second)):
        assert (
            client.post(
                base + f"/chapters/{chapter['id']}/scenes",
                json={"scene_id": item["id"], "order": order},
            ).status_code
            == 201
        )
    entity = client.post(
        base + "/entities", json={"name": "конверт", "kind": "item"}
    ).json()
    docs = {}
    for kind in ("plan", "style"):
        doc = client.post(
            base + "/documents",
            json={"kind": kind, "title": kind, "content": "Для теста"},
        ).json()
        assert client.post(base + f"/documents/{doc['id']}/approve").status_code == 200
        docs[kind] = doc["id"]
    for item, at, order in [(s, 1, 1), (second, 5, 2)]:
        assert (
            client.put(
                base + f"/scenes/{item['id']}/scope",
                json={
                    "plan_id": docs["plan"],
                    "at": at,
                    "reading_order": order,
                    "calendar_id": "story",
                    "layer": "reality",
                },
            ).status_code
            == 200
        )

    connection = SimpleNamespace(id="fixture", provider="fixture", generation=1)
    model = SimpleNamespace(model="offline", input_limit=16000, output_limit=8000)
    binding = {"connection_id": "fixture", "model": "offline", "fallbacks": []}
    routing = {
        "preset": "custom",
        "version": 1,
        "bindings": {
            k: copy.deepcopy(binding)
            for k in ("extractor", "continuity_reviewer", "style_reviewer")
        },
        "sources": {},
    }
    monkeypatch.setattr(jobs, "SessionLocal", client.factory)
    monkeypatch.setattr(jobs, "effective", lambda *args: copy.deepcopy(routing))
    monkeypatch.setattr(
        jobs, "get_binding", lambda *args: (connection, model, "fixture")
    )
    monkeypatch.setattr(providers, "require_operation", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        settings, "snapshot", lambda *args: {"policies": {"values": {"mode": "manual"}}}
    )
    monkeypatch.setattr(capabilities, "manual", lambda *args: None)
    monkeypatch.setattr(capabilities, "observe", lambda *args: None)
    monkeypatch.setattr(permits, "permit", lambda *args: nullcontext())
    monkeypatch.setattr(jobs, "heartbeat", lambda *args, **kwargs: nullcontext())
    from bookfactory.adapters import Result

    roles = []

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
            payload = json.loads(payload)
            source = payload["источники"]["text"]
            quote = (
                "Потом Тим взял письмо."
                if "Потом Тим взял письмо." in source
                else "Потом Тим бережно держал конверт."
            )
            if "facts" in schema["properties"]:
                roles.append("extractor")
                output = {
                    "facts": [
                        {
                            "subject": "конверт",
                            "predicate": "holder",
                            "value": "Тим",
                            "quote": quote,
                            "modality": "narrated_observation",
                            "holder": None,
                            "basis_event_id": None,
                        }
                    ]
                }
            else:
                output = {"findings": [], "summary": "Тестовый транспорт"}
                if "plan_compliance" in schema["properties"]:
                    roles.append("continuity_reviewer")
                    assert payload["извлечения"][0]["facts"][0]["quote"] == quote
                    output.update(
                        plan_compliance={
                            "status": "PASS",
                            "reason": "Подтверждено",
                            "quote": quote,
                        },
                        extraction_coverage={
                            "status": "PASS",
                            "reason": "Подтверждено",
                        },
                        creative_details=[],
                    )
                else:
                    roles.append("style_reviewer")
            return Result(
                json.dumps(output, ensure_ascii=False),
                "offline",
                "fixture-response",
                {"fixture": True},
            )

    monkeypatch.setattr(jobs, "adapter", lambda c: FixtureAdapter())
    with client.factory.begin() as db:
        original = jobs.start(
            db,
            jobs.TaskInput(project_id=project, scene_id=scene, kind="review"),
            key="original",
            commit=False,
        )
        old_id = original.id
    for _ in range(3):
        jobs.execute.run(old_id)
    with client.factory() as db:
        original = db.get(jobs.Run, old_id)
        assert original.status == "paused_review"
        fact_id = original.steps[0]["extraction"]["ids"][0]
        old_source = original.source

    anchor = {
        "expected_revision_id": revision,
        "fact_id": fact_id,
        "at": 9,
        "calendar_id": "story",
        "layer": "reality",
        "justification": "После передачи",
    }
    assert (
        client.put(
            base + f"/scenes/{scene}/assertion-time-anchor", json=anchor
        ).status_code
        == 200
    )
    assert (
        client.post(
            base + "/timeline",
            json={
                "entity_id": entity["id"],
                "predicate": "holder",
                "value": "Тим",
                "at": 9,
                "layer": "reality",
                "source": "Подтверждено сценой",
            },
        ).status_code
        == 201
    )
    with client.factory.begin() as db:
        assert jobs.scene_context(db, project, scene) != old_source
        run = jobs.start(
            db,
            jobs.TaskInput(
                project_id=project,
                scene_id=scene,
                kind="review",
                reuse_extraction_run_id=old_id,
            ),
            key="reuse",
            commit=False,
        )
        new_id = run.id
        assert run.stage == 1 and run.steps[0]["status"] == "reused"
    roles.clear()
    for _ in range(2):
        jobs.execute.run(new_id)
    with client.factory() as db:
        run = db.get(jobs.Run, new_id)
        assert roles == ["continuity_reviewer", "style_reviewer"]
        assert run.status == "succeeded", run.error
        check = run.steps[-1]["output"]
        assert check["status"] == "PASS"
        head = main_branch(db, project).canon_head_id
    accepted = client.post(
        base + f"/scenes/{scene}/accept",
        json={
            "check_id": check["id"],
            "expected_revision_id": revision,
            "expected_canon_head_id": head,
        },
    )
    assert accepted.status_code == 200, accepted.text
    with client.factory() as db:
        assert not visible_facts(db, project, second["id"])
        assert db.scalars(
            select(Revalidation).where(Revalidation.project_id == project)
        ).all()
    assert (
        client.put(
            base + f"/scenes/{second['id']}/scope",
            json={
                "plan_id": docs["plan"],
                "at": 10,
                "reading_order": 2,
                "calendar_id": "story",
                "layer": "reality",
            },
        ).status_code
        == 200
    )
    with client.factory() as db:
        assert [x["id"] for x in visible_facts(db, project, second["id"])] == [fact_id]
        assert (
            literature.manifest_hash(jobs.scene_context(db, project, scene))
            != check["coverage"]["source_manifest_hash"]
        )

    # Review and accept a second scene at a later point; the first scene's
    # previous PASS becomes stale after adding the second scene's anchor.
    with client.factory.begin() as db:
        run = jobs.start(
            db,
            jobs.TaskInput(project_id=project, scene_id=second["id"], kind="review"),
            key="second-original",
            commit=False,
        )
        second_original = run.id
    for _ in range(3):
        jobs.execute.run(second_original)
    with client.factory() as db:
        run = db.get(jobs.Run, second_original)
        second_fact = run.steps[0]["extraction"]["ids"][0]
    assert (
        client.put(
            base + f"/scenes/{second['id']}/assertion-time-anchor",
            json={
                "expected_revision_id": second["revision_id"],
                "fact_id": second_fact,
                "at": 10,
                "calendar_id": "story",
                "layer": "reality",
                "justification": "Во второй сцене",
            },
        ).status_code
        == 200
    )
    with client.factory.begin() as db:
        run = jobs.start(
            db,
            jobs.TaskInput(
                project_id=project,
                scene_id=second["id"],
                kind="review",
                reuse_extraction_run_id=second_original,
            ),
            key="second-reuse",
            commit=False,
        )
        second_reused = run.id
    for _ in range(2):
        jobs.execute.run(second_reused)
    with client.factory() as db:
        run = db.get(jobs.Run, second_reused)
        assert run.status == "succeeded", run.error
        second_check = run.steps[-1]["output"]
        head = main_branch(db, project).canon_head_id
    response = client.post(
        base + f"/scenes/{second['id']}/accept",
        json={
            "check_id": second_check["id"],
            "expected_revision_id": second["revision_id"],
            "expected_canon_head_id": head,
        },
    )
    assert response.status_code == 200, response.text
    with client.factory.begin() as db:
        run = jobs.start(
            db,
            jobs.TaskInput(
                project_id=project,
                scene_id=scene,
                kind="review",
                reuse_extraction_run_id=old_id,
            ),
            key="first-refresh",
            commit=False,
        )
        first_refresh = run.id
    for _ in range(2):
        jobs.execute.run(first_refresh)
    with client.factory() as db:
        run = db.get(jobs.Run, first_refresh)
        assert run.status == "succeeded", run.error
        assert run.steps[-1]["output"]["status"] == "PASS"

    # Full-book audit and planning see both point-in-time observations.
    from bookfactory.audit_worker import review_book
    from bookfactory.book_audits import (
        BookAudit,
        build_book_manifest,
        complete_book_audit,
    )
    from bookfactory.planning import outline_context

    with client.factory.begin() as db:
        plan = outline_context(db, project)
        assert sorted(x["story_time"]["at"] for x in plan["canon"]) == ["10", "9"]
        manifest = build_book_manifest(db, project, s["book_id"])
        assert sorted(x["at"] for x in manifest["assertion_time_anchors"]) == [
            "10",
            "9",
        ]

        class FixtureAudit:
            def count_tokens(self, *args):
                return 100

            def generate(self, model, family, instructions, payload, limit, schema):
                given = json.loads(payload)["привязки"]
                result = {
                    "summary": "Тест",
                    "findings": [],
                    "chapter_coverage": {"status": "PASS", "reason": "Тест"},
                    "series_coverage": {"status": "PASS", "reason": "Тест"},
                    "anchor_coverage": [
                        {
                            "anchor_id": a["id"],
                            "revision_id": a["revision_id"],
                            "quote": a["assertion"]["quote"],
                            "status": "PASS",
                            "reason": "Тест",
                        }
                        for a in given
                    ],
                }
                return Result(
                    json.dumps(result, ensure_ascii=False),
                    "offline",
                    "test-audit",
                    {"fixture": True},
                )

        report = review_book(
            FixtureAudit(),
            {"model": "offline", "family": "fixture"},
            manifest,
            16000,
            8000,
        )
        item = BookAudit(
            id=literature.uid(),
            project_id=project,
            book_id=s["book_id"],
            status="running",
            fence=1,
            binding={"provider": "fixture", "model": "offline"},
            manifest=manifest,
            manifest_sha256=literature.manifest_hash(manifest),
        )
        db.add(item)
        db.flush()
        assert complete_book_audit(db, item.id, 1, report=report)["status"] == "PASS"
        audit_id = item.id

    release = client.post(base + f"/books/{s['book_id']}/releases", json={"audit_id": audit_id})
    assert release.status_code == 201, release.text
    assert len(release.json()["manifest"]["assertion_time_anchors"]) == 2

    # The same revision in an alternative branch cannot borrow main-branch
    # time anchors: its actual worker review must remain INCONCLUSIVE.
    branch = client.post(base + "/branches", json={"title": "Другая ветка"}).json()
    with client.factory.begin() as db:
        run = jobs.start(
            db,
            jobs.TaskInput(
                project_id=project,
                scene_id=scene,
                kind="review",
                branch_id=branch["id"],
            ),
            key="branch-review",
            commit=False,
        )
        branch_run = run.id
    for _ in range(3):
        jobs.execute.run(branch_run)
    with client.factory() as db:
        run = db.get(jobs.Run, branch_run)
        assert run.status == "paused_review"
        assert (
            "branch_time_anchor_scope" in run.steps[-1]["output"]["coverage"]["not_run"]
        )

    # Full archives retain both anchors while restoring the project as unverified.
    archive = client.get(base + "/archive-export")
    assert archive.status_code == 200
    restored = client.post(
        "/api/v1/archives/import",
        files={"file": ("project.zip", archive.content, "application/zip")},
    )
    assert restored.status_code == 201, restored.text
    with client.factory() as db:
        from bookfactory.assertion_anchors import AssertionTimeAnchor

        restored_id = restored.json()["id"]
        assert db.get(literature.Project, restored_id).restored_unverified
        assert (
            len(
                db.scalars(
                    select(AssertionTimeAnchor).where(
                        AssertionTimeAnchor.project_id == restored_id
                    )
                ).all()
            )
            == 2
        )
