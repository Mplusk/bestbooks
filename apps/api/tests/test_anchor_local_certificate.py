"""Synthetic disclosure proofs only; no external model provider is contacted."""

import copy
import os

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from test_anchor_disclosure_flow import prepared, create, synthetic_result, P  # noqa: F401
from test_anchor_disclosure_continuation import failed_second, invoke
from test_private_workspace import site  # noqa: F401
from bookfactory import anchor_disclosure, literature
from bookfactory.anchor_local_certificate import LocalCertificate
from bookfactory.branches import BranchHead, CanonCommit, main_branch
from bookfactory.jobs import scene_context


@pytest.fixture
def proof(prepared):
    from bookfactory.assertion_anchors import assertion_fingerprint

    client, factory, path, body, bindings = prepared
    # Construct a synthetic archived formal fact, not an occurrence lacking its
    # mandatory independent-review coverage. This changes only the test DB.
    with factory.begin() as db:
        anchor = db.get(anchor_disclosure.AssertionTimeAnchor, body["anchor_id"])
        fact = db.get(literature.Fact, anchor.fact_id)
        fact.predicate = "status"
        anchor.fingerprint = assertion_fingerprint(fact, db.get(literature.Revision, anchor.revision_id))
        body["expected_fingerprint"] = anchor.fingerprint
    task_id = create(prepared)
    for index in (0, 1):
        with factory.begin() as db:
            work = anchor_disclosure.claim(db, task_id)
        with factory.begin() as db:
            anchor_disclosure.complete(db, task_id, work["fence"], synthetic_result(work, bindings[index]))
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        assert task.status == "succeeded"
        payload = {"expected_canon_head_id": task.snapshot["canon_head_id"],
                   "expected_snapshot_hash": task.snapshot_hash}
    cert_path = path + "/" + task_id + "/local-certificate"
    return client, factory, cert_path, payload, task_id, body


def issue(proof):
    client, _, path, payload, _, _ = proof
    result = client.post(path, json=payload)
    assert result.status_code in {200, 201}, result.text
    assert result.json()["current"] is True
    return result.json()


def advance_in(db, task_id, *, remove_scene=False, same_scene=False, omit_fact=False, parent_override=None):
    task = db.get(anchor_disclosure.DisclosureTask, task_id)
    literature.project(db, task.project_id, True)
    branch = main_branch(db, task.project_id)
    scene = db.get(literature.Scene, task.scene_id)
    target = scene if same_scene else db.scalar(select(literature.Scene).where(
        literature.Scene.project_id == task.project_id, literature.Scene.id != scene.id))
    validation = literature.Validation(id=literature.uid(), project_id=task.project_id,
        scene_id=target.id, revision_id=target.revision_id, status="PASS", coverage={}, issues=[])
    db.add(validation)
    db.flush()
    snapshot = {scene.id: {"draft_revision_id": scene.revision_id,
                           "accepted_revision_id": None if remove_scene else scene.accepted_revision_id}}
    anchor = db.get(anchor_disclosure.AssertionTimeAnchor, task.anchor_id)
    commit = CanonCommit(id=literature.uid(), project_id=task.project_id, branch_id=branch.id,
        parent_id=branch.canon_head_id if parent_override is None else parent_override,
        scene_id=target.id, revision_id=target.revision_id, validation_id=validation.id,
        snapshot=snapshot, fact_ids=[] if omit_fact or not same_scene else [anchor.fact_id])
    db.add(commit)
    branch.canon_head_id = commit.id
    return commit.id


def advance(factory, task_id, **kwargs):
    """Append a synthetic canon commit; never contacts an AI provider."""
    with factory.begin() as db:
        return advance_in(db, task_id, **kwargs)


def test_certificate_is_owner_only_idempotent_and_does_not_change_canon(proof):
    client, factory, path, payload, task_id, _ = proof
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        before = (copy.deepcopy(task.snapshot), copy.deepcopy(task.first_result), copy.deepcopy(task.second_result),
                  main_branch(db, task.project_id).canon_head_id)
    first = issue(proof)
    again = client.post(path, json=payload)
    assert again.status_code in {200, 201} and again.json()["id"] == first["id"]
    assert client.get(path).json()["current"] is True
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        assert (task.snapshot, task.first_result, task.second_result,
                main_branch(db, task.project_id).canon_head_id) == before
    assert client.post(P + "/auth/logout").status_code == 200
    assert client.get(path).status_code == 401
    assert client.post(path, json=payload).status_code == 401


def test_unrelated_commit_preserves_only_local_proof_not_old_full_review(proof, monkeypatch):
    from bookfactory import lqe_independent

    client, factory, path, _, task_id, _ = proof
    issue(proof)
    with factory.begin() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        old_head = main_branch(db, task.project_id).canon_head_id
        validation = literature.Validation(id=literature.uid(), project_id=task.project_id,
            scene_id=task.scene_id, revision_id=task.revision_id, status="PASS",
            coverage={"kind": "final_validation", "not_run": [], "base_canon_head_id": old_head}, issues=[])
        db.add(validation)
        db.flush()
        validation_id = validation.id
    next_head = advance(factory, task_id)
    assert client.get(path).json()["current"] is True
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        anchors = scene_context(db, task.project_id, task.scene_id)["accepted_scene_anchor_evidence"]
        assert anchors[0].get("disclosure_proof")
        # Isolate the existing head check; synthetic review is not presented as real AI evidence.
        monkeypatch.setattr(literature, "require_current_scene_review_method", lambda *_: None)
        monkeypatch.setattr(lqe_independent, "require_latest_for_acceptance", lambda *_: None)
        with pytest.raises(HTTPException) as error:
            literature.accept_scene(task.project_id, task.scene_id,
                literature.Accept(expected_revision_id=task.revision_id, expected_canon_head_id=next_head,
                                  check_id=validation_id), db)
        assert error.value.status_code == 409 and error.value.detail == "STALE_VALIDATION"


def test_certificate_survives_route_rotation_without_claiming_new_model_checks(proof, monkeypatch):
    client, factory, path, _, task_id, _ = proof
    issue(proof)
    monkeypatch.setattr(anchor_disclosure, "freeze_bindings", lambda *_: (_ for _ in ()).throw(
        HTTPException(409, "Подключение отключено")))
    advance(factory, task_id)
    assert client.get(path).json()["current"] is True
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        assert scene_context(db, task.project_id, task.scene_id)["accepted_scene_anchor_evidence"][0].get("disclosure_proof")


@pytest.mark.parametrize("kind", ["changed_tick", "changed_anchor_version", "fact_superseded", "changed_review", "changed_source_commit", "changed_task_snapshot", "changed_certificate", "source_validation_status", "source_validation_coverage"])
def test_tampering_invalidates_local_certificate(proof, kind):
    client, factory, path, _, task_id, _ = proof
    issue(proof)
    with factory.begin() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        anchor = db.get(anchor_disclosure.AssertionTimeAnchor, task.anchor_id)
        if kind == "changed_tick":
            anchor.at += 1
        elif kind == "changed_anchor_version":
            anchor.version += 1
        elif kind == "fact_superseded":
            db.get(literature.Fact, anchor.fact_id).status = "superseded"
        elif kind == "changed_review":
            changed = copy.deepcopy(task.first_result)
            changed["output"]["reason"] = "Подменённый текст оценки"
            task.first_result = changed
        elif kind == "changed_task_snapshot":
            changed = copy.deepcopy(task.snapshot)
            changed["reason"] = "Подменённое основание"
            task.snapshot, task.snapshot_hash = changed, anchor_disclosure.digest(changed)
        elif kind == "changed_certificate":
            certificate = db.scalar(select(LocalCertificate).where(LocalCertificate.task_id == task_id))
            changed = copy.deepcopy(certificate.payload)
            changed["at"] = "9999"
            certificate.payload = changed
        elif kind in {"source_validation_status", "source_validation_coverage"}:
            source = db.get(CanonCommit, task.snapshot["canon_head_id"])
            validation = db.get(literature.Validation, source.validation_id)
            if kind == "source_validation_status":
                validation.status = "FAIL"
            else:
                validation.coverage = {**validation.coverage, "injected": True}
        else:
            source = db.get(CanonCommit, task.snapshot["canon_head_id"])
            source.fact_ids = []
    response = client.get(path)
    assert response.status_code == 200 and response.json()["current"] is False
    if kind in {"source_validation_status", "source_validation_coverage"}:
        with factory() as db:
            task = db.get(anchor_disclosure.DisclosureTask, task_id)
            try:
                source = scene_context(db, task.project_id, task.scene_id)
            except HTTPException as error:
                assert error.status_code == 409
            else:
                assert all(not item.get("disclosure_proof")
                           for item in source.get("accepted_scene_anchor_evidence", []))


def test_drop_then_readd_or_missing_ancestor_does_not_restore_local_proof(proof):
    client, factory, path, _, task_id, _ = proof
    issue(proof)
    advance(factory, task_id, remove_scene=True)
    advance(factory, task_id)
    assert client.get(path).json()["current"] is False
    # A disconnected chain cannot claim to descend from the source head.
    advance(factory, task_id, parent_override="missing-ancestor")
    assert client.get(path).json()["current"] is False


def test_new_commit_for_same_scene_must_retain_anchored_fact(proof):
    client, factory, path, _, task_id, _ = proof
    issue(proof)
    advance(factory, task_id, same_scene=True, omit_fact=True)
    assert client.get(path).json()["current"] is False


def test_new_commit_for_same_scene_with_same_fact_keeps_local_proof(proof):
    client, factory, path, _, task_id, _ = proof
    issue(proof)
    advance(factory, task_id, same_scene=True)
    assert client.get(path).json()["current"] is True


def test_legacy_v2_certificate_survives_future_worker_contract_change(proof, monkeypatch):
    from bookfactory import anchor_disclosure_worker as worker

    client, factory, path, payload, task_id, _ = proof
    # Construct a historical v2 proof only in the isolated synthetic database.
    with factory.begin() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        snapshot = copy.deepcopy(task.snapshot)
        snapshot["worker_contract_sha256"] = anchor_disclosure.LEGACY_V2_CONTRACT_SHA256
        task.snapshot, task.snapshot_hash = snapshot, anchor_disclosure.digest(snapshot)
        payload["expected_snapshot_hash"] = task.snapshot_hash
    issue(proof)
    monkeypatch.setattr(worker, "INSTRUCTION", "Новый контракт будущей версии")
    monkeypatch.setattr(worker, "strict_schema", lambda _: {"future_schema": True})
    advance(factory, task_id)
    assert client.get(path).json()["current"] is True


def test_cyclic_canon_lineage_cannot_validate_certificate(proof):
    client, factory, path, _, task_id, _ = proof
    issue(proof)
    changed = advance(factory, task_id)
    with factory.begin() as db:
        commit = db.get(CanonCommit, changed)
        commit.parent_id = changed
    assert client.get(path).json()["current"] is False


@pytest.mark.parametrize("tamper", ["first_result", "lineage"])
def test_certificate_of_continuation_survives_unrelated_head_but_not_changed_lineage(prepared, monkeypatch, tamper):
    from bookfactory import anchor_disclosure_continuation as continuation

    client, factory, path, _, _ = prepared
    source_id, original = failed_second(prepared, monkeypatch)
    child_id = invoke(factory, continuation.ContinueRequest(output_limit=16000, operator="delegated_codex"), source_id)["id"]
    with factory.begin() as db:
        work = anchor_disclosure.claim(db, child_id)
        assert work["phase"] == "second" and work["payload_sha256"] == original["payload_sha256"]
    with factory.begin() as db:
        anchor_disclosure.complete(db, child_id, work["fence"], synthetic_result(work, work["binding"]))
    with factory() as db:
        child = db.get(anchor_disclosure.DisclosureTask, child_id)
        assert child.status == "succeeded"
        request = {"expected_canon_head_id": child.snapshot["canon_head_id"],
                   "expected_snapshot_hash": child.snapshot_hash}
    cert_path = path + "/" + child_id + "/local-certificate"
    created = client.post(cert_path, json=request)
    assert created.status_code == 201 and created.json()["current"] is True
    advance(factory, child_id)
    assert client.get(cert_path).json()["current"] is True
    with factory.begin() as db:
        if tamper == "first_result":
            source = db.get(anchor_disclosure.DisclosureTask, source_id)
            changed = copy.deepcopy(source.first_result)
            changed["output"]["reason"] = "Подмена сохранённой первой оценки"
            source.first_result = changed
        else:
            link = db.scalar(select(continuation.Continuation).where(continuation.Continuation.child_task_id == child_id))
            link.first_result_hash = "0" * 64
    assert client.get(cert_path).json()["current"] is False


def test_forged_test_transport_cannot_issue_certificate(proof):
    client, factory, path, payload, task_id, _ = proof
    with factory.begin() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        fake = copy.deepcopy(task.first_result)
        fake["transport"] = "test"
        task.first_result = fake
    assert client.post(path, json=payload).status_code == 409


def test_certificate_cannot_be_accessed_via_another_scene_or_project(proof):
    client, factory, path, payload, task_id, _ = proof
    issue(proof)
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        other_scene = db.scalar(select(literature.Scene.id).where(
            literature.Scene.project_id == task.project_id, literature.Scene.id != task.scene_id))
        project_id, scene_id = task.project_id, task.scene_id
        other_project = literature.create_project(literature.ProjectCreate(title="Отдельный проект"), db)["id"]
    for wrong_path in (path.replace(scene_id, other_scene), path.replace(project_id, other_project)):
        assert client.get(wrong_path).status_code == 404
        assert client.post(wrong_path, json=payload).status_code == 404


def test_certificate_is_not_transferred_or_activated_by_archive_import(proof):
    import io
    import json
    import zipfile

    client, factory, _, _, task_id, _ = proof
    cert = issue(proof)
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        project = task.project_id
    exported = client.get(P + f"/projects/{project}/archive-export")
    assert exported.status_code == 200
    with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert any("доказательств" in item and "не переносятся" in item for item in manifest["limitations"])
        for name in archive.namelist():
            assert cert["id"].encode() not in archive.read(name)
    restored = client.post(P + "/archives/import", files={"file": ("project.zip", exported.content, "application/zip")})
    assert restored.status_code == 201, restored.text
    restored_id = restored.json()["id"]
    with factory() as db:
        assert db.get(literature.Project, restored_id).restored_unverified
    state = client.get(P + f"/projects/{restored_id}/restoration").json()
    confirmed = client.post(P + f"/projects/{restored_id}/restoration/attest",
                            json={"content_sha256": state["content_sha256"], "confirm": True})
    assert confirmed.status_code == 200
    with factory() as db:
        assert not db.scalars(select(LocalCertificate).where(LocalCertificate.project_id == restored_id)).all()
        scene = db.scalar(select(literature.Scene).where(
            literature.Scene.project_id == restored_id, literature.Scene.title == "Сцена"))
        snapshot = scene_context(db, restored_id, scene.id)
        assert all(not item.get("disclosure_proof") for item in snapshot.get("accepted_scene_anchor_evidence", []))


@pytest.mark.skipif(not os.getenv("BOOKFACTORY_TEST_POSTGRES"), reason="Требуется отдельная тестовая PostgreSQL")
def test_postgres_canon_commit_serializes_certificate_issuance(proof):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event

    client, factory, path, payload, task_id, _ = proof
    held, release, contender_started = Event(), Event(), Event()
    def commit_new_head():
        with factory.begin() as db:
            advance_in(db, task_id)
            held.set()
            assert release.wait(10)
    def request_certificate():
        assert held.wait(10)
        contender_started.set()
        return client.post(path, json=payload)
    with ThreadPoolExecutor(2) as pool:
        writer = pool.submit(commit_new_head)
        contender = pool.submit(request_certificate)
        try:
            assert contender_started.wait(10)
            with pytest.raises(TimeoutError):
                contender.result(timeout=0.2)
        finally:
            release.set()
        writer.result(timeout=10)
        result = contender.result(timeout=10)
    assert result.status_code == 409
    with factory() as db:
        assert not db.scalars(select(LocalCertificate).where(LocalCertificate.task_id == task_id)).all()


@pytest.mark.skipif(not os.getenv("BOOKFACTORY_TEST_POSTGRES"), reason="Требуется отдельная тестовая PostgreSQL")
def test_postgres_changed_continuation_lineage_cannot_race_certificate(prepared, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event
    from bookfactory import anchor_disclosure_continuation as continuation

    client, factory, path, _, _ = prepared
    source_id, _ = failed_second(prepared, monkeypatch)
    child_id = invoke(factory, continuation.ContinueRequest(output_limit=16000, operator="owner"), source_id)["id"]
    with factory.begin() as db:
        work = anchor_disclosure.claim(db, child_id)
    with factory.begin() as db:
        anchor_disclosure.complete(db, child_id, work["fence"], synthetic_result(work, work["binding"]))
    with factory() as db:
        child = db.get(anchor_disclosure.DisclosureTask, child_id)
        assert child.status == "succeeded"
        project = child.project_id
        request = {"expected_canon_head_id": child.snapshot["canon_head_id"],
                   "expected_snapshot_hash": child.snapshot_hash}
    cert_path = path + "/" + child_id + "/local-certificate"
    held, release, contender_started = Event(), Event(), Event()
    def tamper():
        with factory.begin() as db:
            literature.project(db, project, True)
            source = db.get(anchor_disclosure.DisclosureTask, source_id)
            changed = copy.deepcopy(source.first_result)
            changed["output"]["reason"] = "Подмена сохранённой первой оценки"
            source.first_result = changed
            held.set()
            assert release.wait(10)
    def request_certificate():
        assert held.wait(10)
        contender_started.set()
        return client.post(cert_path, json=request)
    with ThreadPoolExecutor(2) as pool:
        writer = pool.submit(tamper)
        contender = pool.submit(request_certificate)
        try:
            assert contender_started.wait(10)
            with pytest.raises(TimeoutError):
                contender.result(timeout=0.2)
        finally:
            release.set()
        writer.result(timeout=10)
        result = contender.result(timeout=10)
    assert result.status_code == 409
    with factory() as db:
        assert not db.scalars(select(LocalCertificate).where(LocalCertificate.task_id == child_id)).all()
