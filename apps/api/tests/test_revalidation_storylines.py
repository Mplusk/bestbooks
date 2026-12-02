"""Regression tests for reviewed changes and cross-book storyline deadlines."""

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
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
            run.steps = [{"role": "final_validate", "status": "PASS"}]
        assert c.get(base + "/revalidations").json()[0]["status"] == "succeeded"
