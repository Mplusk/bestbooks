"""Continuation tests use isolated synthetic records; no provider is contacted."""

import copy
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from test_anchor_disclosure_flow import prepared, create, synthetic_result  # noqa: F401
from test_private_workspace import site  # noqa: F401
from bookfactory import anchor_disclosure, anchor_disclosure_continuation as continuation


def failed_second(prepared, monkeypatch):
    _, factory, _, _, bindings = prepared

    def frozen(_db, targets):
        result = copy.deepcopy(bindings)
        for index, target in enumerate(targets):
            if target.get("output_limit") is not None:
                result[index]["output_limit"] = target["output_limit"]
        return result

    monkeypatch.setattr(anchor_disclosure, "freeze_bindings", frozen)
    monkeypatch.setattr(continuation, "freeze_bindings", frozen)
    task_id = create(prepared)
    with factory.begin() as db:
        first = anchor_disclosure.claim(db, task_id)
    with factory.begin() as db:
        anchor_disclosure.complete(db, task_id, first["fence"], synthetic_result(first, bindings[0]))
    with factory.begin() as db:
        second = anchor_disclosure.claim(db, task_id)
    with factory.begin() as db:
        anchor_disclosure.complete(db, task_id, second["fence"], error="incomplete")
    return task_id, first


def invoke(factory, body, task_id, key="resume-1", project=None, scene=None):
    with factory() as db:
        source = db.get(anchor_disclosure.DisclosureTask, task_id)
        return continuation.continue_second(project or source.project_id, scene or source.scene_id,
                                            task_id, body, key, db)


def test_one_explicit_continuation_reuses_first_result_and_freezes_new_limit(prepared, monkeypatch):
    _, factory, _, _, _ = prepared
    task_id, first = failed_second(prepared, monkeypatch)
    body = continuation.ContinueRequest(output_limit=16000, operator="delegated_codex")
    child = invoke(factory, body, task_id)
    assert child["phase"] == "second" and child["status"] == "queued"
    assert invoke(factory, body, task_id)["id"] == child["id"]
    with pytest.raises(HTTPException) as duplicate:
        invoke(factory, body, task_id, key="other")
    assert duplicate.value.status_code == 409
    with pytest.raises(HTTPException):
        invoke(factory, continuation.ContinueRequest(output_limit=8000, operator="delegated_codex"), task_id)
    with factory.begin() as db:
        source = db.get(anchor_disclosure.DisclosureTask, task_id)
        result = db.get(anchor_disclosure.DisclosureTask, child["id"])
        assert source.status == "paused_provider" and source.error.endswith("incomplete")
        assert result.first_result == source.first_result and result.snapshot["payload"] == first["payload"]
        assert continuation.lineage_valid(db, result)
        work = anchor_disclosure.claim(db, result.id)
        assert work["phase"] == "second" and work["payload_sha256"] == first["payload_sha256"]
        assert work["binding"]["output_limit"] == 16000


@pytest.mark.parametrize("status,error,phase", [
    ("unknown_remote_outcome", "unknown_remote_outcome", "second"),
    ("running", "Проверка модели не завершена: incomplete", "second"),
    ("paused_provider", "Проверка модели не завершена: incomplete", "first"),
    ("paused_provider", "Проверка модели не завершена: quota_exhausted", "second"),
])
def test_uncertain_or_unqualified_source_cannot_continue(prepared, monkeypatch, status, error, phase):
    _, factory, _, _, _ = prepared
    task_id, _ = failed_second(prepared, monkeypatch)
    with factory.begin() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        task.status, task.error, task.phase = status, error, phase
    with pytest.raises(HTTPException) as rejected:
        invoke(factory, continuation.ContinueRequest(output_limit=16000, operator="owner"), task_id)
    assert rejected.value.status_code == 409
    with factory() as db:
        assert not db.scalars(select(continuation.Continuation)).all()


def test_lineage_detects_changed_original_first_result(prepared, monkeypatch):
    _, factory, _, _, _ = prepared
    task_id, _ = failed_second(prepared, monkeypatch)
    child = invoke(factory, continuation.ContinueRequest(output_limit=16000, operator="owner"), task_id)
    with factory.begin() as db:
        source = db.get(anchor_disclosure.DisclosureTask, task_id)
        changed = copy.deepcopy(source.first_result)
        changed["output"]["reason"] = "Подмена"
        source.first_result = changed
    with factory() as db:
        child = db.get(anchor_disclosure.DisclosureTask, child["id"])
        assert not continuation.lineage_valid(db, child)


def test_http_continuation_is_private_and_idempotent(prepared, monkeypatch):
    client, _, path, _, _ = prepared
    task_id, _ = failed_second(prepared, monkeypatch)
    endpoint = path + "/" + task_id + "/continue"
    data = {"operator": "delegated_codex", "output_limit": 16000}
    headers = {"Idempotency-Key": "http-resume"}
    first = client.post(endpoint, json=data, headers=headers)
    assert first.status_code == 202, first.text
    assert client.post(endpoint, json=data, headers=headers).json()["id"] == first.json()["id"]
    assert client.post(endpoint, json={**data, "output_limit": 8000}, headers=headers).status_code == 409
    assert client.post("/api/v1/auth/logout").status_code == 200
    assert client.post(endpoint, json=data, headers=headers).status_code == 401


def test_continued_proof_local_certificate_survives_unrelated_commit_not_evidence_tampering(prepared, monkeypatch):
    from bookfactory.assertion_anchors import assertion_fingerprint
    from bookfactory.anchor_local_certificate import CreateCertificate, LocalCertificate, create as issue, valid_certificate
    from test_anchor_local_certificate import advance

    _, factory, _, body, bindings = prepared
    with factory.begin() as db:
        anchor = db.get(anchor_disclosure.AssertionTimeAnchor, body["anchor_id"])
        fact = db.get(continuation.literature.Fact, anchor.fact_id)
        fact.predicate = "status"
        anchor.fingerprint = assertion_fingerprint(fact, db.get(continuation.literature.Revision, anchor.revision_id))
        body["expected_fingerprint"] = anchor.fingerprint
    source_id, _ = failed_second(prepared, monkeypatch)
    child_id = invoke(factory, continuation.ContinueRequest(output_limit=16000, operator="owner"), source_id)["id"]
    with factory.begin() as db:
        work = anchor_disclosure.claim(db, child_id)
    with factory.begin() as db:
        anchor_disclosure.complete(db, child_id, work["fence"], synthetic_result(work, bindings[1]))
    with factory() as db:
        child = db.get(anchor_disclosure.DisclosureTask, child_id)
        assert child.status == "succeeded"
        data = CreateCertificate(expected_canon_head_id=child.snapshot["canon_head_id"], expected_snapshot_hash=child.snapshot_hash)
        assert issue(child.project_id, child.scene_id, child.id, data, db)["current"] is True
    advance(factory, child_id)
    with factory() as db:
        child = db.get(anchor_disclosure.DisclosureTask, child_id)
        cert = db.scalar(select(LocalCertificate).where(LocalCertificate.task_id == child_id))
        assert valid_certificate(db, cert, child)
    with factory.begin() as db:
        source = db.get(anchor_disclosure.DisclosureTask, source_id)
        changed = copy.deepcopy(source.first_result)
        changed["output"]["reason"] = "Подмена"
        source.first_result = changed
    with factory() as db:
        child = db.get(anchor_disclosure.DisclosureTask, child_id)
        cert = db.scalar(select(LocalCertificate).where(LocalCertificate.task_id == child_id))
        assert not valid_certificate(db, cert, child)


def test_certificate_historical_mode_preserves_original_evidence_checks(prepared, monkeypatch):
    _, factory, _, _, _ = prepared
    task_id, _ = failed_second(prepared, monkeypatch)
    child_id = invoke(factory, continuation.ContinueRequest(output_limit=16000, operator="owner"), task_id)["id"]
    real_current = anchor_disclosure.current
    monkeypatch.setattr(anchor_disclosure, "current", lambda db, task, *args: False if task.id == task_id else real_current(db, task, *args))
    with factory() as db:
        child = db.get(anchor_disclosure.DisclosureTask, child_id)
        assert not continuation.lineage_valid(db, child)
        assert continuation.lineage_valid(db, child, historical=True)
    with factory.begin() as db:
        original = db.get(anchor_disclosure.DisclosureTask, task_id)
        original.status = "unknown_remote_outcome"
    with factory() as db:
        assert not continuation.lineage_valid(db, db.get(anchor_disclosure.DisclosureTask, child_id), historical=True)


@pytest.mark.parametrize("suffix,eligible", [
    ("", True), (";finish=length;prompt=100;completion=3000;reasoning=2000", True),
    (";finish=unknown", True), (";finish=content_filter", False), (";finish=tool_calls", False),
    (";finish=length;prompt=2147483648", False), (";finish=length;unexpected=secret", False),
])
def test_incomplete_reason_is_strictly_whitelisted(suffix, eligible):
    assert continuation.incomplete_eligible("Проверка модели не завершена: incomplete" + suffix) is eligible


@pytest.mark.skipif(not os.getenv("BOOKFACTORY_TEST_POSTGRES"), reason="Требуется отдельная тестовая PostgreSQL")
def test_postgres_concurrent_continuations_have_one_winner(prepared, monkeypatch):
    _, factory, _, _, _ = prepared
    task_id, _ = failed_second(prepared, monkeypatch)
    barrier = Barrier(2, timeout=10)
    body = continuation.ContinueRequest(output_limit=16000, operator="owner")

    def submit(key):
        barrier.wait()
        try:
            return invoke(factory, body, task_id, key=key)["status"]
        except HTTPException as error:
            return error.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(submit, ["request-a", "request-b"]))
    assert outcomes.count("queued") == 1 and outcomes.count(409) == 1
    with factory() as db:
        assert len(db.scalars(select(continuation.Continuation)).all()) == 1
