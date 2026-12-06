"""Exercise the actual worker with synthetic provider responses and two scenes."""

import copy
import json
import pytest
from contextlib import nullcontext
from types import SimpleNamespace

from test_assertion_anchors import client, make_assertion  # noqa: F401


@pytest.mark.parametrize("movement", [False, True, "prior"])
def test_worker_reuses_extraction_checks_new_context_and_hides_future(
    client,  # noqa: F811
    monkeypatch,
    movement,
    tmp_path,
):
    from sqlalchemy import select

    from bookfactory import capabilities, fact_span_coverage, jobs, literature, permits, providers, settings
    from bookfactory.branches import main_branch
    from bookfactory.context_facts import visible_facts
    from bookfactory.revalidation import Revalidation

    # This synthetic end-to-end scenario tests temporal facts beyond the
    # transport gate. Actual test-transport rejection is tested separately in
    # test_scene_independence; do not change the stored transport provenance.
    real_identity = literature.scene_step_identity
    monkeypatch.setattr(literature, "scene_step_identity", lambda run, role, step:
                        real_identity(run, role, {**step, "transport": "provider"}))

    p, s, _ = make_assertion(client)
    project, scene, revision = p["id"], s["id"], s["revision_id"]
    base = f"/api/v1/projects/{project}"
    positions = (
        [
            ("Полка: карандаш лежал на ней.", "полка", "6"),
            ("Тим убрал карандаш в ящик.", "ящик", "8"),
        ]
        if movement
        else []
    )
    if movement:
        pencil = client.post(
            base + "/entities", json={"name": "карандаш", "kind": "item"}
        ).json()
        if movement == "prior":
            from bookfactory import semantic

            with client.factory.begin() as db:
                prior = semantic.stage_event(
                    project,
                    semantic.WorldBody(
                        entity_id=pencil["id"],
                        predicate="location",
                        value="стол",
                        at=0,
                        layer="reality",
                        source="Предыдущая сцена",
                    ),
                    db,
                )
                prior_id = prior.id
        text = " ".join(q for q, _, _ in positions) + " " + s["text"]
        changed = client.put(
            base + f"/scenes/{scene}",
            json={"text": text, "expected_revision_id": revision},
        )
        assert changed.status_code == 200, changed.text
        revision = changed.json()["revision_id"]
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
    routing = {
        "preset": "custom",
        "version": 1,
        "bindings": {
            k: {"connection_id": "fixture", "model": "offline-" + k, "fallbacks": []}
            for k in ("extractor", "continuity_reviewer", "style_reviewer")
        },
        "sources": {},
    }
    monkeypatch.setattr(jobs, "SessionLocal", client.factory)
    monkeypatch.setattr(jobs, "effective", lambda *args: copy.deepcopy(routing))
    monkeypatch.setattr(
        jobs, "get_binding", lambda _db, binding: (connection, SimpleNamespace(model=binding["model"], input_limit=16000, output_limit=8000), "fixture")
    )
    monkeypatch.setattr(providers, "require_operation", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        settings, "snapshot", lambda *args: {
            "policies": {"values": {"mode": "manual"}},
            "fact_span_contract": {"method": fact_span_coverage.METHOD, "instruction": fact_span_coverage.INSTRUCTION},
        }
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
                if movement and positions[0][0] in source:
                    output["facts"].extend(
                        dict(
                            subject="карандаш",
                            predicate="location",
                            value=value,
                            quote=q,
                            modality="narrated_observation",
                            holder=None,
                            basis_event_id=None,
                        )
                        for q, value, _ in positions
                    )
            else:
                output = {"findings": [], "summary": "Тестовый транспорт"}
                if "extraction_span_assessments" in schema["properties"]:
                    output["extraction_span_assessments"] = []
                    for part in payload["проверяемые_фрагменты"]:
                        quotes = [f["quote"] for previous in payload["извлечения"]
                                  for f in previous.get("facts", []) if f["quote"] in part["text"]]
                        output["extraction_span_assessments"].append({
                            "span_id": part["id"], "status": "COVERED" if quotes else "NO_SIGNIFICANT_FACTS",
                            "reason": "Проверка синтетической фикстуры", "extracted_quotes": quotes, "omissions": [],
                        })
                output["anchor_assessments"] = [
                    {key: anchor[key] for key in ("anchor_id", "anchor_version", "fingerprint", "quote")}
                    | {"status": "PASS", "reason": "Факт и время подтверждены в фикстуре"}
                    for anchor in payload["источники"].get("accepted_scene_anchor_evidence", [])
                ]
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
                model,
                "fixture-response",
                {"fixture": True},
            )

    monkeypatch.setattr(jobs, "adapter", lambda c: FixtureAdapter())
    with client.factory.begin() as db:
        original = jobs.start(
            db,
            jobs.TaskInput(
                project_id=project,
                scene_id=scene,
                kind="review",
                instructions="Сверить хронологию",
            ),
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

    from bookfactory import world_observations

    client.app.include_router(world_observations.router, prefix="/api/v1")
    batch_url = base + f"/scenes/{scene}/reviews/{old_id}/world-observations"
    review = client.get(batch_url)
    assert review.status_code == 200, review.text
    batch = {
        "expected_revision_id": revision,
        "snapshot": review.json()["snapshot"],
        "rows": [
            {
                "fact_id": fact_id,
                "entity_id": entity["id"],
                "mode": "event",
                "quote": "Потом Тим взял письмо.",
                "at": "9",
                "reason": "После передачи",
            }
        ],
    }
    if movement:
        for row, (quote, _, tick) in zip(
            review.json()["rows"][1:], positions, strict=True
        ):
            batch["rows"].append(
                dict(
                    fact_id=row["fact_id"],
                    entity_id=pencil["id"],
                    mode="event",
                    quote=quote,
                    at=tick,
                    reason="Положение до и после перемещения",
                )
            )
        same = copy.deepcopy(batch)
        same["rows"][2]["at"] = same["rows"][1]["at"]
        assert client.post(batch_url, json=same).status_code == 409
        if movement == "prior":
            previous = review.json()["rows"][1]["previous"]
            assert previous == dict(
                reference=prior_id, predicate="location", value="стол", at="0"
            )
            assert client.post(batch_url, json=batch).status_code == 409
            for item, (_, value, tick) in zip(
                batch["rows"][1:], positions, strict=True
            ):
                item.update(
                    mode="transition", expected_prior=previous, confirm_transition=True
                )
                previous = dict(
                    reference="fact:" + item["fact_id"],
                    predicate="location",
                    value=value,
                    at=tick,
                )
            for change in (
                dict(confirm_transition=None),
                dict(expected_prior=previous),
                dict(at="0"),
            ):
                wrong = copy.deepcopy(batch)
                wrong["rows"][-1].update(change)
                assert client.post(batch_url, json=wrong).status_code == 409
    created = client.post(batch_url, json=batch)
    assert created.status_code == 201, created.text
    assert created.json() == dict.fromkeys(
        ("registered", "events", "anchors"), 1 + len(positions)
    )
    assert client.post(batch_url, json=batch).status_code == 409
    with client.factory() as db:
        assert db.get(literature.Fact, fact_id).status == "proposal"
        assert db.get(literature.Scene, scene).accepted_revision_id is None
    client.app.include_router(jobs.router, prefix="/api/v1")
    request = dict(
        project_id=project,
        scene_id=scene,
        kind="review",
        reuse_extraction_run_id=old_id,
        reuse_expected_revision_id=revision,
    )
    # Real gate rejects the fixture's test transport before queuing any review.
    monkeypatch.setattr(literature, "scene_step_identity", real_identity)
    assert client.post("/api/v1/jobs", json=request).status_code == 409
    monkeypatch.setattr(literature, "scene_step_identity", lambda run, role, step:
                        real_identity(run, role, {**step, "transport": "provider"}))
    assert (
        client.post(
            "/api/v1/jobs", json={**request, "reuse_expected_revision_id": "stale"}
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/v1/jobs", json={**request, "instructions": "Другая задача"}
        ).status_code
        == 422
    )
    assert (
        client.post("/api/v1/jobs", json={**request, "branch_id": "other"}).status_code
        == 422
    )
    headers = {"Idempotency-Key": "reuse"}
    queued = client.post("/api/v1/jobs", json=request, headers=headers)
    assert queued.status_code == 202, queued.text
    new_id = queued.json()["id"]
    assert (
        client.post("/api/v1/jobs", json=request, headers=headers).json()["id"]
        == new_id
    )
    with client.factory.begin() as db:
        assert jobs.scene_context(db, project, scene) != old_source
        run = db.get(jobs.Run, new_id)
        assert run.instructions == "Сверить хронологию"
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
    reused = client.get(base + f"/scenes/{scene}/reviews/{new_id}/world-observations")
    assert reused.status_code == 200, reused.text
    assert reused.json()["rows"][0]["blocked"] == "Время уже зарегистрировано"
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
        assert {x["id"] for x in visible_facts(db, project, second["id"])} == {
            x["fact_id"] for x in batch["rows"]
        }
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
                reuse_expected_revision_id=revision,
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

    # Accepting the second scene makes its own accepted anchor part of its
    # context too. A fresh report must explicitly assess that anchor before
    # the whole-book manifest may call this scene current.
    with client.factory.begin() as db:
        run = jobs.start(
            db, jobs.TaskInput(project_id=project, scene_id=second["id"], kind="review",
                               reuse_extraction_run_id=second_original),
            key="second-refresh", commit=False,
        )
        second_refresh = run.id
    for _ in range(2):
        jobs.execute.run(second_refresh)
    with client.factory() as db:
        run = db.get(jobs.Run, second_refresh)
        assert run.status == "succeeded", run.error
        assert run.steps[-1]["output"]["status"] == "PASS"

    # Full-book audit and planning see both point-in-time observations.
    from bookfactory.audit_worker import review_book
    from bookfactory.book_audits import (
        BookAudit,
        build_book_manifest,
        complete_book_audit,
    )
    from bookfactory import independent_audits, lqe_publication, lqe_chapters
    monkeypatch.setattr(independent_audits, "current", lambda *_: True)
    from bookfactory.planning import outline_context

    with client.factory.begin() as db:
        plan = outline_context(db, project)
        expected = sorted(["10", "9", *(tick for _, _, tick in positions)])
        assert sorted(x["story_time"]["at"] for x in plan["canon"]) == expected
        manifest = build_book_manifest(db, project, s["book_id"])
        assert sorted(x["at"] for x in manifest["assertion_time_anchors"]) == expected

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
                    model,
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
            binding={"provider": "fixture", "model": "offline", "routing_version": 1, "preset": "custom"},
            verification_binding={"independent_review_method": "blind-source-only-v1", "provider": "fixture", "model": "second"},
            manifest=manifest,
            manifest_sha256=literature.manifest_hash(manifest),
        )
        db.add(item)
        db.flush()
        assert complete_book_audit(db, item.id, 1, report=report)["status"] == "queued"
        item.status, item.fence = "running", 2
        second_report = review_book(FixtureAudit(), {"model": "second", "family": "fixture"},
                                    manifest, 16000, 8000, primary_report=item.primary_report)
        assert complete_book_audit(db, item.id, 2, report=second_report)["status"] == "PASS"
        audit_id = item.id

    with monkeypatch.context() as routing_context:
        routing_context.setattr(providers, "effective", lambda *_: {"version": 1, "preset": "custom", "bindings": {"series_auditor": {}}})
        routing_context.setattr(lqe_publication, "_route_current", lambda *_: True)
        routing_context.setattr(lqe_chapters, "publication_blockers", lambda *_: [])
        release = client.post(
            base + f"/books/{s['book_id']}/releases", json={"audit_id": audit_id}
        )
    assert release.status_code == 201, release.text
    assert len(release.json()["manifest"]["assertion_time_anchors"]) == len(expected)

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
    assert archive.status_code == 409  # New triage evidence requires v3.
    archive = client.get(base + "/archive-export?include_evidence=true")
    assert archive.status_code == 200, archive.text
    from test_restore_original_ids import client_for
    target, target_engine = client_for(tmp_path / "restored-anchor.db")
    restored = target.post(
        "/api/v1/archives/import?preserve_ids=true",
        files={"file": ("project.zip", archive.content, "application/zip")},
    )
    assert restored.status_code == 201, restored.text
    from sqlalchemy.orm import Session
    with Session(target_engine) as db:
        from bookfactory.assertion_anchors import AssertionTimeAnchor

        restored_id = restored.json()["id"]
        assert db.get(literature.Project, restored_id).restored_unverified
        assert len(
            db.scalars(
                select(AssertionTimeAnchor).where(
                    AssertionTimeAnchor.project_id == restored_id
                )
            ).all()
        ) == len(expected)
    target.close()
    target_engine.dispose()

    # Book selection pins the exact main draft and never promotes it.
    if not movement:
        with client.factory() as db:
            current = db.get(literature.Scene, scene)
            revision = current.revision_id
            accepted = current.accepted_revision_id
        for kind in ("review", "quality"):
            body = {
                "project_id": project,
                "scene_id": scene,
                "expected_book_id": s["book_id"],
                "expected_revision_id": revision,
                "kind": kind,
                "instructions": "Общий вопрос\n\nУточнение",
            }
            path = "/api/v1/jobs"
            headers = {"Idempotency-Key": "batch-" + kind}
            assert client.post(path, json=body).status_code == 422
            for change, status in (
                ({"expected_book_id": "other"}, 409),
                ({"expected_revision_id": "old"}, 409),
                ({"branch_id": "other"}, 422),
                ({"kind": "write"}, 422),
            ):
                assert (
                    client.post(path, json=body | change, headers=headers).status_code
                    == status
                )
            created = client.post(path, json=body, headers=headers)
            assert created.status_code == 202, created.text
            task = created.json()["id"]
            assert client.post(path, json=body, headers=headers).json()["id"] == task
            assert (
                client.post(
                    path, json=body, headers={"Idempotency-Key": "duplicate"}
                ).status_code
                == 409
            )
            with client.factory() as db:
                assert db.get(jobs.Run, task).instructions == body["instructions"]
                assert db.get(literature.Scene, scene).accepted_revision_id == accepted
