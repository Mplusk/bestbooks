"""Regression tests for reviewed changes and cross-book storyline deadlines."""

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
from sqlalchemy import select
from bookfactory.db import get_db
from bookfactory import literature, changes, revalidation, semantic, storylines


def client_for(engine):
    factory = sessionmaker(engine, expire_on_commit=False)
    app = FastAPI()
    for module in (literature, changes, revalidation, semantic, storylines):
        app.include_router(module.router, prefix="/api/v1")

    def override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override
    c = TestClient(app)
    c.factory = factory
    return c


def test_approved_change_creates_durable_task_and_missing_binding_pauses(isolated_engine):
    from bookfactory.literature import Validation, uid

    with client_for(isolated_engine) as c:
        p = c.post("/api/v1/projects", json={"title": "Мир"}).json()
        base = "/api/v1/projects/" + p["id"]
        b = c.post(base + "/books", json={"title": "Книга"}).json()
        s = c.post(
            base + "/books/" + b["id"] + "/scenes", json={"title": "Сцена", "text": "Лина пришла"}
        ).json()
        with c.factory.begin() as db:
            db.add(
                Validation(
                    id=uid(),
                    project_id=p["id"],
                    scene_id=s["id"],
                    revision_id=s["revision_id"],
                    status="PASS",
                    coverage={},
                    issues=[],
                )
            )
        change = c.post(
            base + "/changes",
            json={
                "subject": "Лина",
                "predicate": "цвет",
                "value": "зелёный",
                "reason": "Уточнение",
            },
        ).json()
        result = c.post(
            base + "/changes/" + change["id"] + "/decision",
            json={"decision": "approve", "base_hash": change["base_hash"]},
        )
        assert result.status_code == 200, result.text
        tasks = c.get(base + "/revalidations").json()
        assert len(tasks) == 1 and tasks[0]["status"] == "pending"
        task = c.post(base + "/revalidations/" + tasks[0]["id"] + "/run").json()
        assert task["status"] == "paused_provider" and task["reason"] and task["run_id"] is None
        assert c.get(base + "/revalidations").json()[0]["status"] == "paused_provider"
        archive = c.get(base + "/archive-export")
        restored = c.post(
            "/api/v1/archives/import",
            files={"file": ("project.zip", archive.content, "application/zip")},
        )
        assert restored.status_code == 201, restored.text
        copied = c.get("/api/v1/projects/" + restored.json()["id"] + "/revalidations").json()
        assert len(copied) == 1 and copied[0]["status"] == "pending" and copied[0]["run_id"] is None


def test_storyline_is_due_only_at_and_after_deadline(isolated_engine):
    with client_for(isolated_engine) as c:
        p = c.post("/api/v1/projects", json={"title": "Мир"}).json()
        base = "/api/v1/projects/" + p["id"]
        books = [
            c.post(base + "/books", json={"title": str(i), "order": i}).json() for i in range(3)
        ]
        scenes = [
            c.post(
                base + "/books/" + b["id"] + "/scenes", json={"title": "Сцена", "text": "История"}
            ).json()
            for b in books
        ]
        for i, s in enumerate(scenes):
            c.put(
                base + "/scenes/" + s["id"] + "/scope",
                json={"at": i + 1, "reading_order": i + 1, "layer": "reality"},
            )
        thread = c.post(base + "/entities", json={"name": "Тайна порта", "kind": "thread"}).json()
        due = c.post(
            base + "/storyline-deadlines",
            json={
                "entity_id": thread["id"],
                "due_book_id": books[2]["id"],
                "description": "Раскрыть",
            },
        )
        assert due.status_code == 201

        def check(b):
            return c.get(base + "/books/" + b["id"] + "/storyline-check").json()["status"]

        assert check(books[0]) == "PASS" and check(books[2]) == "FAIL"
        event = c.post(
            base + "/timeline",
            json={
                "entity_id": thread["id"],
                "predicate": "resolved",
                "value": "раскрыта",
                "at": 3,
                "reading_order": 3,
                "layer": "reality",
                "source": "Сцена 3",
            },
        )
        assert event.status_code == 201, event.text
        assert check(books[2]) == "PASS"
        archive = c.get(base + "/archive-export")
        restored = c.post(
            "/api/v1/archives/import",
            files={"file": ("project.zip", archive.content, "application/zip")},
        )
        assert restored.status_code == 201, restored.text
        new_base = "/api/v1/projects/" + restored.json()["id"]
        saved = c.get(new_base + "/storyline-deadlines").json()
        assert len(saved) == 1 and saved[0]["description"] == "Раскрыть"
        assert (
            c.get(new_base + "/books/" + saved[0]["due_book_id"] + "/storyline-check").json()[
                "status"
            ]
            == "PASS"
        )


def test_revalidation_success_tracks_fresh_real_job(isolated_engine, monkeypatch):
    from bookfactory import jobs
    from bookfactory.literature import Validation, uid

    with client_for(isolated_engine) as c:
        p = c.post("/api/v1/projects", json={"title": "Мир"}).json()
        base = "/api/v1/projects/" + p["id"]
        b = c.post(base + "/books", json={"title": "Книга"}).json()
        s = c.post(
            base + "/books/" + b["id"] + "/scenes", json={"title": "Сцена", "text": "Лина пришла"}
        ).json()
        with c.factory.begin() as db:
            db.add(
                Validation(
                    id=uid(),
                    project_id=p["id"],
                    scene_id=s["id"],
                    revision_id=s["revision_id"],
                    status="PASS",
                    coverage={},
                    issues=[],
                )
            )
        change = c.post(
            base + "/changes",
            json={
                "subject": "Лина",
                "predicate": "цвет",
                "value": "зелёный",
                "reason": "Уточнение",
            },
        ).json()
        assert (
            c.post(
                base + "/changes/" + change["id"] + "/decision",
                json={"decision": "approve", "base_hash": change["base_hash"]},
            ).status_code
            == 200
        )

        def fake_start(db, data, key=None, commit=False):
            row = jobs.Run(
                id=uid(),
                project_id=data.project_id,
                scene_id=data.scene_id,
                kind="review",
                request_key=key,
                body_hash="test",
                status="queued",
                stage=0,
                source=jobs.scene_context(db, data.project_id, data.scene_id),
                routing={},
                instructions="",
                steps=[],
            )
            db.add(row)
            db.flush()
            return row

        monkeypatch.setattr(jobs, "start", fake_start)
        task = c.get(base + "/revalidations").json()[0]
        queued = c.post(base + "/revalidations/" + task["id"] + "/run").json()
        assert queued["status"] == "queued" and queued["run_id"]
        with c.factory.begin() as db:
            run = db.get(jobs.Run, queued["run_id"])
            run.status = "succeeded"
            validation = Validation(
                id=uid(), project_id=p["id"], scene_id=s["id"], revision_id=s["revision_id"],
                status="PASS", coverage={"kind": "final_validation", "not_run": [],
                    "source_manifest_hash": literature.manifest_hash(run.source)}, issues=[],
            )
            db.add(validation)
            db.flush()
            run.steps = [{"role": "final_validate", "status": "PASS", "output": {"id": validation.id}}]
        assert c.get(base + "/revalidations").json()[0]["status"] == "succeeded"


def test_world_change_queue_atomic_idempotent_and_archived(isolated_engine):
    from sqlalchemy import select
    from bookfactory import branches

    with client_for(isolated_engine) as c:
        p = c.post('/api/v1/projects', json={'title': 'Мир'}).json()['id']
        base = '/api/v1/projects/' + p
        b = c.post(base + '/books', json={'title': 'Книга'}).json()['id']
        scenes = [c.post(base + f'/books/{b}/scenes', json={'title': str(i), 'text': 'История'}).json() for i in range(2)]
        entity = c.post(base + '/entities', json={'name': 'Ручей', 'kind': 'place'}).json()
        with c.factory.begin() as db:
            row = db.get(literature.Scene, scenes[0]['id'])
            row.accepted_revision_id = row.revision_id
            head = db.get(branches.BranchHead, (branches.main_branch(db, p).id, row.id))
            head.accepted_revision_id = row.revision_id
        event = c.post(base + '/timeline', json={'entity_id': entity['id'], 'predicate': 'status',
            'value': 'течёт', 'at': 10, 'layer': 'reality', 'source': 'Текст сцены'})
        assert event.status_code == 201
        tasks = c.get(base + '/revalidations').json()
        assert len(tasks) == 1 and tasks[0]['scene_id'] == scenes[0]['id']
        assert tasks[0]['trigger_kind'] == 'world_event' and tasks[0]['change_id'] is None
        with c.factory.begin() as db:
            revalidation.enqueue_snapshot_change(db, p, tasks[0]['trigger_id'], 'world_event')
        assert len(c.get(base + '/revalidations').json()) == 1
        try:
            with c.factory.begin() as db:
                revalidation.enqueue_snapshot_change(db, p, 'rollback:case', 'world_event')
                raise RuntimeError('rollback')
        except RuntimeError:
            pass
        with c.factory() as db:
            assert db.scalar(select(revalidation.Revalidation.id).where(
                revalidation.Revalidation.trigger_id == 'rollback:case')) is None
        archive = c.get(base + '/archive-export')
        restored = c.post('/api/v1/archives/import', files={'file': ('project.zip', archive.content, 'application/zip')})
        assert restored.status_code == 201, restored.text
        copied = c.get('/api/v1/projects/' + restored.json()['id'] + '/revalidations').json()
        assert len(copied) == 1 and copied[0]['trigger_kind'] == 'world_event'
        assert copied[0]['status'] == 'pending' and copied[0]['run_id'] is None


def test_stale_run_and_unverified_pass_do_not_mark_task_succeeded(isolated_engine):
    from bookfactory import jobs

    with client_for(isolated_engine) as c:
        p = c.post('/api/v1/projects', json={'title': 'Мир'}).json()['id']
        base = '/api/v1/projects/' + p
        b = c.post(base + '/books', json={'title': 'Книга'}).json()['id']
        scene = c.post(base + f'/books/{b}/scenes', json={'title': 'Сцена', 'text': 'Текст'}).json()
        with c.factory.begin() as db:
            row = db.get(literature.Scene, scene['id'])
            row.accepted_revision_id = row.revision_id
            revalidation.enqueue_snapshot_change(db, p, 'event:test', 'world_event')
            task = db.scalar(select(revalidation.Revalidation).where(revalidation.Revalidation.project_id == p))
            run = jobs.Run(id=literature.uid(), project_id=p, scene_id=scene['id'], kind='review',
                body_hash='test', status='paused_stale', stage=0, source={'scene_revision_id': row.revision_id},
                routing={}, instructions='', steps=[])
            db.add(run)
            db.flush()
            task.status, task.run_id = 'running', run.id
        task = c.get(base + '/revalidations').json()[0]
        assert task['status'] == 'paused_review'
        with c.factory.begin() as db:
            row = db.get(revalidation.Revalidation, task['id'])
            run = db.get(jobs.Run, row.run_id)
            run.status = 'succeeded'
            run.steps = [{'role': 'final_validate', 'status': 'PASS'}]
            row.status = 'running'
        assert c.get(base + '/revalidations').json()[0]['status'] == 'paused_review'


def test_anchored_revalidation_never_silently_starts_new_extraction(isolated_engine, monkeypatch):
    from bookfactory import assertion_anchors, jobs

    with client_for(isolated_engine) as c:
        p = c.post('/api/v1/projects', json={'title': 'Мир'}).json()['id']
        base = '/api/v1/projects/' + p
        b = c.post(base + '/books', json={'title': 'Книга'}).json()['id']
        scene = c.post(base + f'/books/{b}/scenes', json={
            'title': 'Сцена', 'text': 'Письмо лежало на столе.'}).json()
        with c.factory.begin() as db:
            fact_id = literature.save_ai_extractions(db, p, scene['id'], scene['revision_id'], [{
                'subject': 'письмо', 'predicate': 'location', 'value': 'стол',
                'quote': 'Письмо лежало на столе.', 'modality': 'narrated_observation',
                'holder': None, 'basis_event_id': None,
            }])['ids'][0]
            fact = db.get(literature.Fact, fact_id)
            revision = db.get(literature.Revision, scene['revision_id'])
            db.add(assertion_anchors.AssertionTimeAnchor(
                project_id=p, scene_id=scene['id'], revision_id=revision.id, fact_id=fact.id,
                fingerprint=assertion_anchors.assertion_fingerprint(fact, revision),
                at=10, calendar_id='story', layer='reality', justification='Текст', version=1))
            original = jobs.Run(id=literature.uid(), project_id=p, scene_id=scene['id'],
                kind='review', body_hash='test', status='paused_review', stage=1,
                source={'scene_revision_id': revision.id}, routing={}, instructions='', steps=[])
            db.add(original)
            db.get(literature.Scene, scene['id']).accepted_revision_id = revision.id
            revalidation.enqueue_snapshot_change(db, p, 'event:test', 'world_event')
            original_id = original.id
        attempts = []
        def incompatible(db, data, key=None, commit=False):
            attempts.append(data.reuse_extraction_run_id)
            raise jobs.IncompatibleExtraction()
        monkeypatch.setattr(jobs, 'start', incompatible)
        task = c.get(base + '/revalidations').json()[0]
        result = c.post(base + '/revalidations/' + task['id'] + '/run').json()
        assert result['status'] == 'paused_review' and 'совместимого' in result['reason']
        assert attempts == [original_id]

        def compatible(db, data, key=None, commit=False):
            attempts.append(data.reuse_extraction_run_id)
            job = jobs.Run(id=literature.uid(), project_id=p, scene_id=scene['id'], kind='review',
                body_hash='test', status='queued', stage=1, source={'scene_revision_id': scene['revision_id']},
                routing={}, instructions='', steps=[])
            db.add(job)
            db.flush()
            return job
        monkeypatch.setattr(jobs, 'start', compatible)
        result = c.post(base + '/revalidations/' + task['id'] + '/run').json()
        assert result['status'] == 'queued' and result['run_id']
        assert attempts == [original_id, original_id]


def test_anchored_revalidation_skips_incompatible_extraction_before_compatible(isolated_engine, monkeypatch):
    from datetime import datetime, timezone
    from bookfactory import assertion_anchors, jobs

    with client_for(isolated_engine) as c:
        p = c.post('/api/v1/projects', json={'title': 'Мир'}).json()['id']
        base = '/api/v1/projects/' + p
        b = c.post(base + '/books', json={'title': 'Книга'}).json()['id']
        scene = c.post(base + f'/books/{b}/scenes', json={
            'title': 'Сцена', 'text': 'Письмо лежало на столе.'}).json()
        with c.factory.begin() as db:
            fact_id = literature.save_ai_extractions(db, p, scene['id'], scene['revision_id'], [{
                'subject': 'письмо', 'predicate': 'location', 'value': 'стол',
                'quote': 'Письмо лежало на столе.', 'modality': 'narrated_observation',
                'holder': None, 'basis_event_id': None,
            }])['ids'][0]
            fact = db.get(literature.Fact, fact_id)
            revision = db.get(literature.Revision, scene['revision_id'])
            db.add(assertion_anchors.AssertionTimeAnchor(
                project_id=p, scene_id=scene['id'], revision_id=revision.id, fact_id=fact.id,
                fingerprint=assertion_anchors.assertion_fingerprint(fact, revision),
                at=10, calendar_id='story', layer='reality', justification='Текст', version=1))
            ids = [literature.uid(), literature.uid()]
            for run_id, year in zip(ids, [2025, 2026]):
                db.add(jobs.Run(id=run_id, project_id=p, scene_id=scene['id'], kind='review',
                    body_hash='test', status='paused_review', stage=1,
                    source={'scene_revision_id': revision.id}, routing={}, instructions='', steps=[],
                    created_at=datetime(year, 1, 1, tzinfo=timezone.utc)))
            db.get(literature.Scene, scene['id']).accepted_revision_id = revision.id
            revalidation.enqueue_snapshot_change(db, p, 'event:test', 'world_event')

        attempts = []
        def start_with_candidate(db, data, key=None, commit=False):
            attempts.append(data.reuse_extraction_run_id)
            if data.reuse_extraction_run_id == ids[1]:
                raise jobs.IncompatibleExtraction()
            assert data.reuse_extraction_run_id == ids[0]
            job = jobs.Run(id=literature.uid(), project_id=p, scene_id=scene['id'], kind='review',
                body_hash='test', status='queued', stage=1, source={'scene_revision_id': scene['revision_id']},
                routing={}, instructions='', steps=[])
            db.add(job)
            db.flush()
            return job
        monkeypatch.setattr(jobs, 'start', start_with_candidate)
        task = c.get(base + '/revalidations').json()[0]
        response = c.post(base + '/revalidations/' + task['id'] + '/run')
        assert response.status_code == 200
        assert response.json()['status'] == 'queued' and response.json()['run_id']
        assert attempts == [ids[1], ids[0]]


def test_parallel_revalidation_for_same_scene_is_blocked(isolated_engine, monkeypatch):
    from bookfactory import jobs

    with client_for(isolated_engine) as c:
        p = c.post('/api/v1/projects', json={'title': 'Мир'}).json()['id']
        base = '/api/v1/projects/' + p
        b = c.post(base + '/books', json={'title': 'Книга'}).json()['id']
        scene = c.post(base + f'/books/{b}/scenes', json={'title': 'Сцена', 'text': 'Текст'}).json()
        with c.factory.begin() as db:
            db.get(literature.Scene, scene['id']).accepted_revision_id = scene['revision_id']
            revalidation.enqueue_snapshot_change(db, p, 'event:one', 'world_event')
            revalidation.enqueue_snapshot_change(db, p, 'event:two', 'world_event')
        calls = []
        def fake_start(db, data, key=None, commit=False):
            calls.append(key)
            job = jobs.Run(id=literature.uid(), project_id=p, scene_id=scene['id'], kind='review',
                body_hash='test', status='queued', stage=0, source={'scene_revision_id': scene['revision_id']},
                routing={}, instructions='', steps=[])
            db.add(job)
            db.flush()
            return job
        monkeypatch.setattr(jobs, 'start', fake_start)
        tasks = c.get(base + '/revalidations').json()
        assert c.post(base + '/revalidations/' + tasks[0]['id'] + '/run').json()['status'] == 'queued'
        blocked = c.post(base + '/revalidations/' + tasks[1]['id'] + '/run').json()
        assert blocked['status'] == 'paused_review' and 'уже выполняется' in blocked['reason']
        assert len(calls) == 1


def test_world_event_and_revalidation_roll_back_together(isolated_engine, monkeypatch):
    import pytest

    with client_for(isolated_engine) as c:
        p = c.post('/api/v1/projects', json={'title': 'Мир'}).json()['id']
        base = '/api/v1/projects/' + p
        entity = c.post(base + '/entities', json={'name': 'Ручей', 'kind': 'place'}).json()
        def fail(*_args, **_kwargs):
            raise RuntimeError('queue failure')
        monkeypatch.setattr(revalidation, 'enqueue_snapshot_change', fail)
        with pytest.raises(RuntimeError, match='queue failure'):
            c.post(base + '/timeline', json={'entity_id': entity['id'], 'predicate': 'status',
                'value': 'течёт', 'at': 10, 'layer': 'reality', 'source': 'Текст'})
        assert c.get(base + '/timeline').json() == []
