"""A corrupted frozen manifest must never reach an auditor or receive PASS."""

import copy

import pytest
from test_assertion_anchors import client, make_assertion  # noqa: F401


@pytest.mark.parametrize("part", ["scene", "anchor", "previous"])
def test_corrupt_manifest_rejected_before_claim_and_completion(
    client, monkeypatch, part  # noqa: F811
):
    from bookfactory import book_audits, literature

    project, scene, _ = make_assertion(client)
    snapshot = {
        "scenes": [{"text": "Исходный текст"}],
        "assertion_time_anchors": [{"at": "9", "layer": "reality"}],
        "previous_releases": [{"manifest": {"scenes": [{"text": "Прошлая книга"}]}}],
    }
    altered = copy.deepcopy(snapshot)
    if part == "scene":
        altered["scenes"][0]["text"] = "Подмена"
    elif part == "anchor":
        altered["assertion_time_anchors"][0]["at"] = "3"
    else:
        altered["previous_releases"][0]["manifest"]["scenes"][0]["text"] = "Подмена"
    digest = literature.manifest_hash(snapshot)
    calls = []
    monkeypatch.setattr(
        book_audits, "build_book_manifest", lambda *args: calls.append("build")
    )
    monkeypatch.setattr(
        book_audits, "get_binding", lambda *args: calls.append("provider")
    )
    with client.factory.begin() as db:
        queued = book_audits.BookAudit(
            id=literature.uid(),
            project_id=project["id"],
            book_id=scene["book_id"],
            status="queued",
            binding={},
            manifest=altered,
            manifest_sha256=digest,
        )
        running = book_audits.BookAudit(
            id=literature.uid(),
            project_id=project["id"],
            book_id=scene["book_id"],
            status="running",
            fence=2,
            binding={},
            manifest=altered,
            manifest_sha256=digest,
        )
        db.add_all([queued, running])
        db.flush()
        assert book_audits.claim_book_audit(db, queued.id) is None
        assert queued.status == "paused_stale"
        assert (
            book_audits.complete_book_audit(db, running.id, 2, report={"findings": []})[
                "status"
            ]
            == "paused_stale"
        )
        assert calls == []
