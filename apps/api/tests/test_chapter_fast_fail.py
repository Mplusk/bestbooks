"""Deterministic integrity checks must stop before any chapter model call."""

from test_lqe_chapters import client, setup  # noqa: F401
import pytest
from bookfactory import chapter_audits as audits, literature, jobs, independent_audits


def fail_if_model_called(monkeypatch):
    calls = []
    def adapter(*args):
        calls.append(args)
        raise AssertionError("A corrupt chapter reached a model")
    monkeypatch.setattr(audits, "adapter", adapter)
    return calls


def test_corrupt_main_revision_rejected_before_queue(client, monkeypatch):
    _, path, first, *_ = setup(client, monkeypatch)
    calls = fail_if_model_called(monkeypatch)
    with client.factory.begin() as db:
        db.get(literature.Revision, first["revision_id"]).sha256 = "a" * 64
    result = client.post(path)
    assert result.status_code == 409 and "сумма" in result.json()["detail"]
    assert calls == []


def test_corruption_after_queue_stops_worker_before_call(client, monkeypatch):
    _, path, first, *_ = setup(client, monkeypatch)
    result = client.post(path)
    assert result.status_code == 202
    calls = fail_if_model_called(monkeypatch)
    with client.factory.begin() as db:
        db.get(literature.Revision, first["revision_id"]).sha256 = "a" * 64
    audits.audit_chapter.run(result.json()["id"])
    with client.factory() as db:
        record = db.get(audits.ChapterAudit, result.json()["id"])
        assert record.status == "paused_stale" and record.report is None
    assert calls == []


def test_valid_normalized_unicode_revision_can_queue(client, monkeypatch):
    base, path, first, *_ = setup(client, monkeypatch)
    scene_path = base + "/scenes/" + first["id"]
    saved = client.put(scene_path, json={"text": "е\u0308ж\r\nдом", "expected_revision_id": first["revision_id"]})
    assert saved.status_code == 200
    result = client.post(path)
    assert result.status_code == 202, result.text


def test_historical_branch_revision_integrity_rejected_before_queue(client, monkeypatch):
    base, path, first, *_ = setup(client, monkeypatch)
    branch = client.post(base + "/branches", json={"title": "Рабочая"}).json()
    edited = client.put(base + f"/branches/{branch['id']}/scenes/{first['id']}",
                        json={"text": "е\u0308ж\r\nдома", "expected_revision_id": first["revision_id"]})
    assert edited.status_code == 200
    calls = fail_if_model_called(monkeypatch)
    with client.factory.begin() as db:
        db.get(literature.Revision, edited.json()["revision_id"]).sha256 = "a" * 64
    result = client.post(path.removesuffix("/quality") + "/branch-audits", json={"branch_id": branch["id"]})
    assert result.status_code == 409 and "сумма" in result.json()["detail"]
    assert calls == []


def setup_unicode_branch(client, monkeypatch):
    base, path, first, *_ = setup(client, monkeypatch)
    branch = client.post(base + "/branches", json={"title": "Рабочая"}).json()
    text = "е\u0308ж\r\nдома"
    edited = client.put(base + f"/branches/{branch['id']}/scenes/{first['id']}",
                        json={"text": text, "expected_revision_id": first["revision_id"]})
    assert edited.status_code == 200
    # Only the routing is stubbed: these tests exercise real branch snapshot
    # and revision checks, without calling a model.
    monkeypatch.setattr(audits, "effective", lambda *_: {
        "preset": "custom", "version": 1,
        "bindings": {"series_auditor": {"connection_id": "c", "model": "m"}},
    })
    monkeypatch.setattr(independent_audits, "choose", lambda *_: {"role": "style_reviewer"})
    return base, path.removesuffix("/quality") + "/branch-audits", branch, edited.json(), text


def test_valid_unicode_crlf_branch_can_queue(client, monkeypatch):
    _, path, branch, revision, text = setup_unicode_branch(client, monkeypatch)
    calls = fail_if_model_called(monkeypatch)
    response = client.post(path, json={"branch_id": branch["id"]})
    assert response.status_code == 202, response.text
    with client.factory() as db:
        saved = db.get(literature.Revision, revision["revision_id"])
        audit = db.get(audits.ChapterAudit, response.json()["id"])
        assert saved.sha256 == literature.digest(text)
        assert any(scene["text"] == text and scene["revision_id"] == saved.id
                   for scene in audit.manifest["scenes"])
    assert calls == []


def test_branch_corrupted_after_queue_stops_worker_before_call(client, monkeypatch):
    _, path, branch, revision, _ = setup_unicode_branch(client, monkeypatch)
    response = client.post(path, json={"branch_id": branch["id"]})
    assert response.status_code == 202, response.text
    calls = fail_if_model_called(monkeypatch)
    with client.factory.begin() as db:
        db.get(literature.Revision, revision["revision_id"]).sha256 = "a" * 64
    audits.audit_chapter.run(response.json()["id"])
    with client.factory() as db:
        audit = db.get(audits.ChapterAudit, response.json()["id"])
        assert audit.status == "paused_stale" and audit.report is None
    assert calls == []


@pytest.mark.parametrize("branch_mode", [False, True], ids=["main", "branch"])
def test_mismatched_scene_context_rejected_before_model(client, monkeypatch, branch_mode):
    if branch_mode:
        _, path, branch, _, _ = setup_unicode_branch(client, monkeypatch)
        original = audits.scene_context
        def altered(*args, **kwargs):
            return {**original(*args, **kwargs), "text": "Несовпадающий снимок"}
        monkeypatch.setattr(audits, "scene_context", altered)
        body = {"branch_id": branch["id"]}
    else:
        _, path, *_ = setup(client, monkeypatch)
        original = jobs.scene_context
        def altered(*args, **kwargs):
            return {**original(*args, **kwargs), "text": "Несовпадающий снимок"}
        monkeypatch.setattr(jobs, "scene_context", altered)
        body = None
    calls = fail_if_model_called(monkeypatch)
    response = client.post(path, json=body)
    assert response.status_code == 409 and "Изменился текст" in response.json()["detail"]
    assert calls == []
