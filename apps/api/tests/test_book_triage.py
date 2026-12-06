"""Read-only aggregate tests with synthetic saved reports; no model calls."""

import copy

from fastapi.testclient import TestClient
from test_literature import client, make_scene  # noqa: F401
from bookfactory import book_triage, jobs, literature, review_triage
from bookfactory.main import app


def path(project, book):
    return f"/api/v1/projects/{project}/books/{book}/triage"


def saved_report(client, project, scene, *, quote="Ёж"):
    source = {"project_id": project, "scene_id": scene["id"],
              "scene_revision_id": scene["revision_id"], "branch_id": None, "text": scene["text"]}
    issues = [{"severity": "major", "category": "FORMAL_CANON", "quote": quote,
               "description": "Уточнить событие"}]
    triage = review_triage.build(issues, [], [], source["text"])
    coverage = {"kind": "final_validation", "branch_id": None, "revision_id": scene["revision_id"],
                "source_manifest": source, "source_manifest_hash": literature.manifest_hash(source),
                "not_run": [], "blocked_facts": [], "triage": triage}
    with client.factory.begin() as db:
        report = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene["id"],
            revision_id=scene["revision_id"], status="FAIL", issues=issues, coverage=coverage)
        db.add(report)
        run = jobs.Run(id=literature.uid(), project_id=project, scene_id=scene["id"], kind="review",
            body_hash="test", status="paused_review", source=source, routing={}, steps=[
                {"role": "final_validate", "status": "FAIL", "output": {"id": report.id,
                 "status": "FAIL", "issues": issues, "coverage": coverage}}])
        db.add(run)
        return report.id, run.id


def test_private_route_requires_login():
    assert TestClient(app).get(path("p", "b")).status_code == 401


def test_report_is_revision_bound_and_never_promoted_to_gate(client):
    client.app.include_router(book_triage.router, prefix="/api/v1")
    project, book, scene = make_scene(client)
    report_id, run_id = saved_report(client, project["id"], scene)
    response = client.get(path(project["id"], book["id"]))
    assert response.status_code == 200
    result = response.json()
    assert result["complete"] is False and result["context_freshness"] == "not_checked"
    item = result["scenes"][0]
    assert item["report_id"] == report_id and item["run_id"] == run_id
    assert item["report_state"] == "saved_snapshot_consistent"
    assert item["items"][0]["quote_state"] == "exact_unique"
    assert item["items"][0]["quote"] == "Ёж"
    update = client.put(f"/api/v1/projects/{project['id']}/scenes/{scene['id']}",
                        json={"text": "Новый текст", "expected_revision_id": scene["revision_id"]})
    assert update.status_code == 200
    new = client.get(path(project["id"], book["id"])).json()["scenes"][0]
    assert new["revision_id"] != scene["revision_id"] and not new["items"]
    assert new["report_state"] == "missing_or_unverified"


def test_tampered_snapshot_or_run_cannot_be_shown_as_consistent(client):
    client.app.include_router(book_triage.router, prefix="/api/v1")
    project, book, scene = make_scene(client)
    report_id, run_id = saved_report(client, project["id"], scene)
    with client.factory.begin() as db:
        row = db.get(literature.Validation, report_id)
        original = copy.deepcopy(row.coverage)
        changed = copy.deepcopy(original)
        changed["triage"]["hard_blockers"][0]["quote"] = "Подмена"
        row.coverage = changed
    item = client.get(path(project["id"], book["id"])).json()["scenes"][0]
    assert item["report_state"] == "missing_or_unverified" and not item["items"]
    with client.factory.begin() as db:
        db.get(literature.Validation, report_id).coverage = original
        run = db.get(jobs.Run, run_id)
        changed_steps = copy.deepcopy(run.steps)
        changed_steps[0]["output"]["issues"][0]["quote"] = "Подмена"
        run.steps = changed_steps
    assert client.get(path(project["id"], book["id"])).json()["scenes"][0]["report_state"] == "missing_or_unverified"


def test_bounded_page_and_cross_project_isolation(client):
    client.app.include_router(book_triage.router, prefix="/api/v1")
    project, book, _ = make_scene(client)
    client.post(f"/api/v1/projects/{project['id']}/books/{book['id']}/scenes", json={"title": "Другая", "text": "Текст"})
    endpoint = path(project["id"], book["id"])
    first = client.get(endpoint, params={"limit": 1}).json()
    second = client.get(endpoint, params={"limit": 1, "after": first["next_after"]}).json()
    assert len(first["scenes"]) == len(second["scenes"]) == 1
    assert first["scenes"][0]["scene_id"] != second["scenes"][0]["scene_id"]
    assert second["next_after"] is None
    assert client.get(endpoint, params={"limit": 21}).status_code == 422
    other, _, _ = make_scene(client)
    assert client.get(path(other["id"], book["id"])).status_code == 404


def test_oversized_saved_evidence_fails_closed(client):
    client.app.include_router(book_triage.router, prefix="/api/v1")
    project, book, scene = make_scene(client)
    report_id, _ = saved_report(client, project["id"], scene)
    with client.factory.begin() as db:
        report = db.get(literature.Validation, report_id)
        report.issues = report.issues * (book_triage.MAX_ENTRIES + 1)
    item = client.get(path(project["id"], book["id"])).json()["scenes"][0]
    assert item["report_state"] == "missing_or_unverified" and item["items"] == []


def test_nonfinal_or_child_branch_report_cannot_hide_main_review_from_write(client):
    from datetime import datetime, timedelta, timezone

    client.app.include_router(book_triage.router, prefix="/api/v1")
    project, book, scene = make_scene(client)
    report_id, run_id = saved_report(client, project["id"], scene)
    with client.factory.begin() as db:
        db.get(jobs.Run, run_id).kind = "write"
        for coverage in ({"kind": "other"}, {"kind": "final_validation", "branch_id": "other"}):
            db.add(literature.Validation(id=literature.uid(), project_id=project["id"], scene_id=scene["id"],
                revision_id=scene["revision_id"], status="FAIL", issues=[], coverage=coverage,
                created_at=datetime.now(timezone.utc) + timedelta(days=1)))
    item = client.get(path(project["id"], book["id"])).json()["scenes"][0]
    assert item["report_id"] == report_id and item["run_id"] == run_id


def test_long_quote_is_explicitly_truncated(client):
    client.app.include_router(book_triage.router, prefix="/api/v1")
    project, book, scene = make_scene(client)
    text = "Начало " + "я" * 600 + " конец"
    updated = client.put(f"/api/v1/projects/{project['id']}/scenes/{scene['id']}",
                         json={"text": text, "expected_revision_id": scene["revision_id"]}).json()
    saved_report(client, project["id"], updated, quote=text)
    item = client.get(path(project["id"], book["id"])).json()["scenes"][0]["items"][0]
    assert item["quote_state"] == "exact_unique" and item["quote_truncated"] is True
    assert item["quote"] == text[:500]


def test_head_change_between_report_and_final_read_clears_evidence(client, monkeypatch):
    client.app.include_router(book_triage.router, prefix="/api/v1")
    project, book, scene = make_scene(client)
    saved_report(client, project["id"], scene)
    original = book_triage._saved_report

    def concurrent_edit(db, project_id, selected, revision):
        result = original(db, project_id, selected, revision)
        assert result is not None
        with client.factory() as other:
            literature.update_scene(project_id, selected.id, literature.SceneUpdate(
                text="Другая ревизия", expected_revision_id=revision.id), other)
        return result

    monkeypatch.setattr(book_triage, "_saved_report", concurrent_edit)
    card = client.get(path(project["id"], book["id"])).json()["scenes"][0]
    assert card["report_state"] == "scene_changed_during_read"
    assert card["report_id"] is None and card["run_id"] is None and card["items"] == []


def test_deleted_or_moved_unversioned_scene_is_not_mistaken_for_unchanged(monkeypatch):
    from types import SimpleNamespace

    scene = SimpleNamespace(id="s", title="Сцена", revision_id=None)
    class FakeSession:
        calls = 0
        def scalars(self, _):
            self.calls += 1
            class Rows:
                def all(inner):
                    return [scene] if self.calls == 1 else []
            return Rows()
    monkeypatch.setattr(literature, "project", lambda *_: None)
    monkeypatch.setattr(literature, "book", lambda *_: None)
    result = book_triage.book_triage("p", "b", after=None, limit=10, db=FakeSession())
    assert result["scenes"][0]["report_state"] == "scene_changed_during_read"
