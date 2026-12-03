"""Synthetic book state, without provider calls."""

from datetime import datetime, timezone
from types import SimpleNamespace

from fastapi.testclient import TestClient
from test_literature import client, make_scene  # noqa: F401

from bookfactory import book_progress, jobs, literature
from bookfactory.main import app
from bookfactory.branches import Branch


def path(p, b):
    return f"/api/v1/projects/{p}/books/{b}/progress"


def test_private_route_requires_login():
    assert TestClient(app).get(path("p", "b")).status_code == 401


def test_empty_book_is_blocked_and_cross_project_isolation(client):
    client.app.include_router(book_progress.router, prefix="/api/v1")
    p = client.post("/api/v1/projects", json={"title": "Мир"}).json()
    b = client.post(f"/api/v1/projects/{p['id']}/books", json={"title": "Книга"}).json()
    response = client.get(path(p["id"], b["id"]))
    assert response.status_code == 200
    assert response.json()["readiness"] != "READY"
    assert not response.json()["scenes"]
    assert response.json()["blockers"]
    other = client.post("/api/v1/projects", json={"title": "Другой"}).json()
    assert client.get(path(other["id"], b["id"])).status_code == 404


def test_changed_revision_cannot_reuse_old_validation(client, monkeypatch):
    client.app.include_router(book_progress.router, prefix="/api/v1")
    p, b, s = make_scene(client)
    scene_blockers = []
    monkeypatch.setattr(jobs, "scene_context", lambda db, pid, sid: {"revision": db.get(literature.Scene, sid).revision_id})
    monkeypatch.setattr(book_progress.lqe_publication, "publication", lambda *a: SimpleNamespace(
        status="BLOCKED", blockers=["Нет аудита"], limitations=[], chapters={}, book_audit_id=None,
        scenes=[SimpleNamespace(scene_id=s["id"], blockers=scene_blockers)],
    ))
    with client.factory.begin() as db:
        scene = db.get(literature.Scene, s["id"])
        scene.accepted_revision_id = scene.revision_id
        db.add(literature.Validation(project_id=p["id"], scene_id=s["id"], revision_id=s["revision_id"],
            status="PASS", coverage={"kind": "final_validation", "not_run": [],
            "source_manifest_hash": literature.manifest_hash({"revision": s["revision_id"]})},
            issues=[], created_at=datetime.now(timezone.utc)))
    initial = client.get(path(p["id"], b["id"])).json()
    assert initial["scenes"][0]["column"] == "ready"
    assert initial["readiness"] == "BLOCKED"
    scene_blockers.append("Нет литературной проверки сцены")
    pending = client.get(path(p["id"], b["id"])).json()["scenes"][0]
    assert pending["column"] == "needs_check" and pending["check_kind"] == "quality"
    update = client.put(f"/api/v1/projects/{p['id']}/scenes/{s['id']}",
        json={"text": "Новая версия", "expected_revision_id": s["revision_id"]})
    assert update.status_code == 200
    changed = client.get(path(p["id"], b["id"])).json()
    assert changed["scenes"][0]["column"] == "needs_check"
    assert changed["scenes"][0]["check_kind"] == "review"
    assert changed["readiness"] != "READY"


def test_missing_provider_or_gate_failure_is_unknown(client, monkeypatch):
    client.app.include_router(book_progress.router, prefix="/api/v1")
    p, b, _ = make_scene(client)
    def broken(*args):
        raise ValueError("provider missing")
    monkeypatch.setattr(book_progress.lqe_publication, "publication", broken)
    result = client.get(path(p["id"], b["id"])).json()
    assert result["readiness"] == "UNKNOWN"
    assert result["scenes"][0]["column"] != "ready"
    monkeypatch.setattr(book_progress.lqe_publication, "publication", lambda *a: (_ for _ in ()).throw(RuntimeError("unexpected")))
    assert client.get(path(p["id"], b["id"])).json()["readiness"] == "UNKNOWN"


def test_invalid_pass_cannot_offer_acceptance(client, monkeypatch):
    client.app.include_router(book_progress.router, prefix="/api/v1")
    p, b, s = make_scene(client)
    monkeypatch.setattr(jobs, "scene_context", lambda db, pid, sid: {"revision": s["revision_id"]})
    monkeypatch.setattr(book_progress.lqe_publication, "publication", lambda *a: SimpleNamespace(
        status="BLOCKED", blockers=["Текущая версия не принята"], limitations=[], chapters={}, book_audit_id=None,
        scenes=[SimpleNamespace(scene_id=s["id"], blockers=["Не принята"])],
    ))
    with client.factory.begin() as db:
        main = db.query(Branch).filter_by(project_id=p["id"], is_main=True).one()
        head = main.canon_head_id
        validation = literature.Validation(project_id=p["id"], scene_id=s["id"], revision_id=s["revision_id"],
            status="PASS", coverage={"kind": "final_validation", "not_run": [],
            "source_manifest_hash": literature.manifest_hash({"revision": s["revision_id"]}),
            "base_canon_head_id": head}, issues=[])
        db.add(validation)
        db.flush()
        vid = validation.id
    assert client.get(path(p["id"], b["id"])).json()["scenes"][0]["column"] == "action"
    for coverage_change, issues in [({"branch_id": "other"}, []),
            ({"base_canon_head_id": "old"}, []), ({}, [{"severity": "major"}])]:
        with client.factory.begin() as db:
            v = db.get(literature.Validation, vid)
            v.coverage = {**v.coverage, "branch_id": None, "base_canon_head_id": head, **coverage_change}
            v.issues = issues
        assert client.get(path(p["id"], b["id"])).json()["scenes"][0]["column"] == "needs_check"


def test_unknown_provider_outcome_is_visible_without_retry(client):
    client.app.include_router(book_progress.router, prefix="/api/v1")
    p, b, s = make_scene(client)
    with client.factory.begin() as db:
        db.add(jobs.Run(project_id=p["id"], scene_id=s["id"], kind="review", status="unknown_remote_outcome", body_hash="test",
            source={"scene_revision_id": s["revision_id"]}, routing={}, steps=[]))
    response = client.get(path(p["id"], b["id"]))
    assert response.status_code == 200
    card = response.json()["scenes"][0]
    assert card["column"] == "action" and card["run_status"] == "unknown_remote_outcome"
    assert "неизвестен" in card["reason"]
