"""Isolated HTTP/transaction tests with synthetic model records, never live providers."""

import copy
import hashlib
import json
import os

import pytest
from sqlalchemy import select

from test_private_workspace import site, login, P  # noqa: F401
from test_reviewer_anchor_evidence import accepted_fixture
from bookfactory import anchor_disclosure, literature
from bookfactory.branches import main_branch


@pytest.fixture
def prepared(site, monkeypatch):
    # These historical flow tests exercise the frozen v3 wire contract. New
    # v4 tests restore the current contract explicitly before creating tasks.
    from bookfactory import anchor_disclosure_worker as worker
    monkeypatch.setattr(worker, "contract_sha256", lambda: worker.V3_CONTRACT_SHA256)
    client, mailbox, factory = site
    login(client, mailbox)
    bindings = [
        {"provider": "openai", "model": "offline-a", "resolved_model": "offline-a", "connection_id": "a", "family": "responses", "credential_generation": 1},
        {"provider": "deepseek", "model": "offline-b", "resolved_model": "offline-b", "connection_id": "b", "family": "chatCompletions", "credential_generation": 1},
    ]
    monkeypatch.setattr(anchor_disclosure, "freeze_bindings", lambda *_: copy.deepcopy(bindings))
    with factory() as db:
        project = literature.create_project(literature.ProjectCreate(title="Мир"), db)["id"]
        book = literature.create_book(project, literature.BookCreate(title="Книга"), db)["id"]
        scene = literature.create_scene(project, book, literature.SceneCreate(title="Сцена", text="Тим открыл окно."), db)
        literature.create_scene(project, book, literature.SceneCreate(title="Другая", text="FUTURE_SCENE_SECRET"), db)
        branch = main_branch(db, project)
        anchor, _ = accepted_fixture(db, project, scene, "Тим открыл окно.", branch, 1000, value="окно открыто")
        db.commit()
        body = {"operator": "delegated_codex", "expected_revision_id": scene["revision_id"],
                "expected_canon_head_id": branch.canon_head_id, "anchor_id": anchor.id,
                "expected_anchor_version": anchor.version, "expected_fingerprint": anchor.fingerprint,
                "fields": ["value"], "supporting_quotes": ["Тим открыл окно."], "reason": "Сопоставление по сцене",
                "reviewers": [{"connection_id": "a", "model": "offline-a", "family": "responses"},
                              {"connection_id": "b", "model": "offline-b", "family": "chatCompletions"}]}
    path = P + f"/projects/{project}/scenes/{scene['id']}/anchor-disclosures"
    return client, factory, path, body, bindings


def create(prepared, key="one"):
    client, _, path, body, _ = prepared
    response = client.post(path, json=body, headers={"Idempotency-Key": key})
    assert response.status_code == 202, response.text
    return response.json()["id"]


def synthetic_result(work, binding, transport="provider"):
    # This is a deliberately constructed isolated test record, not a model call.
    # `provider` exercises the accepting branch; a separate test proves that a
    # real synthetic transport is rejected before it can count as evidence.
    payload = work["payload"]
    quote = payload["supporting_quotes"][0]
    return {"provider": binding["provider"], "model": binding["model"], "actual_model": binding["model"],
            "transport": transport, "response_id": "synthetic-test", "source_hash": work["payload_sha256"],
            "output": {"anchor_id": payload["anchor_id"], "anchor_version": payload["anchor_version"],
                       "fingerprint": payload["fingerprint"], "quote": payload["anchor_quote"],
                       "status": "PASS", "reason": "Изолированная тестовая оценка", "supporting_quotes": [quote],
                       "field_assessments": [{"field": field, "status": "PASS", "reason": "Тест", "quote": quote}
                                             for field in payload["fields"]]}}


def test_authorized_scope_idempotency_and_scene_only_payload(prepared):
    client, factory, path, body, _ = prepared
    task_id = create(prepared)
    assert create(prepared) == task_id
    assert client.post(path, json=body, headers={"Idempotency-Key": "other"}).status_code == 409
    assert client.post(path, json={**body, "reason": "другое"}, headers={"Idempotency-Key": "one"}).status_code == 409
    with factory.begin() as db:
        work = anchor_disclosure.claim(db, task_id)
        assert work is not None
        encoded = work["payload_text"]
        assert hashlib.sha256(encoded.encode()).hexdigest() == work["payload_sha256"]
        assert "FUTURE_SCENE_SECRET" not in encoded
        assert json.loads(encoded)["fields"]["value"] == "окно открыто"
        assert "canon" not in encoded


def test_synthetic_transport_never_becomes_confirmed_proof(prepared):
    _, factory, _, _, bindings = prepared
    task_id = create(prepared)
    with factory.begin() as db:
        work = anchor_disclosure.claim(db, task_id)
    with factory.begin() as db:
        anchor_disclosure.complete(db, task_id, work["fence"], synthetic_result(work, bindings[0], transport="test"))
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        assert task.status == "paused_review" and task.first_result is None


def test_actual_worker_marks_synthetic_transport_and_never_uses_google(prepared, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from bookfactory import anchor_disclosure_worker as worker, permits
    from bookfactory.adapters import Result

    _, factory, _, _, _ = prepared
    task_id = create(prepared)
    # Model an already queued v3 task after the default is upgraded to v4.
    monkeypatch.setattr(worker, "contract_sha256", lambda: worker.V4_CONTRACT_SHA256)
    calls = []
    class Synthetic:
        def count_tokens(self, *_): return 10
        def close(self): pass
        def generate(self, model, family, instruction, payload, output, schema, stream=False):
            data = json.loads(payload)
            assert instruction == worker.INSTRUCTION
            assert schema == worker.strict_schema(worker.DisclosureReview)
            calls.append(data)
            quote = data["supporting_quotes"][0]
            result = {"anchor_id": data["anchor_id"], "anchor_version": data["anchor_version"],
                      "fingerprint": data["fingerprint"], "quote": data["anchor_quote"],
                      "status": "PASS", "reason": "Тест", "supporting_quotes": [quote],
                      "field_assessments": [{"field": field, "status": "PASS", "reason": "Тест", "quote": quote}
                                            for field in data["fields"]]}
            return Result(json.dumps(result, ensure_ascii=False), model, "fixture")
    monkeypatch.setattr(worker, "SessionLocal", factory)
    monkeypatch.setattr(worker, "get_binding", lambda *_: (
        SimpleNamespace(provider="openai", generation=1), SimpleNamespace(probes={"resolved/responses": "offline-a"}), "responses"))
    monkeypatch.setattr(worker, "adapter", lambda _: Synthetic())
    monkeypatch.setattr(worker, "heartbeat", lambda *_: nullcontext())
    monkeypatch.setattr(permits, "permit", lambda: nullcontext())
    worker.review_anchor_disclosure.run(task_id)
    assert len(calls) == 1 and "FUTURE_SCENE_SECRET" not in json.dumps(calls[0])
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        assert task.status == "paused_review" and task.first_result is None


def test_incomplete_or_duplicate_field_results_never_count(prepared):
    _, factory, _, _, bindings = prepared
    task_id = create(prepared)
    with factory.begin() as db:
        work = anchor_disclosure.claim(db, task_id)
    result = synthetic_result(work, bindings[0])
    result["output"]["field_assessments"] = []
    with factory.begin() as db:
        anchor_disclosure.complete(db, task_id, work["fence"], result)
    with factory() as db:
        assert db.get(anchor_disclosure.DisclosureTask, task_id).status == "paused_review"


def test_v3_allows_field_quote_from_input_even_when_not_repeated_in_summary(prepared):
    # Synthetic evidence only: two unique operator-approved citations in one scene.
    _, factory, _, body, bindings = prepared
    body["supporting_quotes"] = ["Тим открыл окно.", "Тим"]
    task_id = create(prepared)
    with factory.begin() as db:
        work = anchor_disclosure.claim(db, task_id)
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        record = synthetic_result(work, bindings[0])
        record["output"]["field_assessments"][0]["quote"] = "Тим"
        assert record["output"]["supporting_quotes"] == ["Тим открыл окно."]
        assert anchor_disclosure.result_rejection(task, record, bindings[0]) is None
        anchor_disclosure.complete(db, task_id, work["fence"], record)
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        assert task.status == "queued" and task.phase == "second"


@pytest.mark.parametrize("change, code", [
    ({"status": "UNKNOWN"}, "field_status_invalid"),
    ({"reason": "  "}, "field_reason_missing"),
    ({"quote": "неразрешённая цитата"}, "field_quote_not_input"),
    ({"status": "FAIL"}, "field_verdict_conflict"),
])
def test_v3_reports_exact_safe_field_rejection(prepared, change, code):
    _, factory, _, _, bindings = prepared
    task_id = create(prepared)
    with factory.begin() as db:
        work = anchor_disclosure.claim(db, task_id)
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        record = synthetic_result(work, bindings[0])
        record["output"]["field_assessments"][0].update(change)
        assert anchor_disclosure.result_rejection(task, record, bindings[0]) == code
        anchor_disclosure.complete(db, task_id, work["fence"], record)
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        assert task.status == "paused_review" and code in task.error
        assert "неразрешённая цитата" not in task.error


def test_v3_rejects_nonunique_input_quote_even_if_approved():
    from types import SimpleNamespace
    from bookfactory.anchor_disclosure_worker import V3_CONTRACT_SHA256
    payload = {"scene_text": "Тим пришёл. Тим ушёл.", "anchor_id": "a", "anchor_version": 1,
               "fingerprint": "f", "anchor_quote": "Тим пришёл.", "fields": {"subject": "Тим"},
               "supporting_quotes": ["Тим пришёл.", "Тим"]}
    task = SimpleNamespace(snapshot={"payload": payload, "worker_contract_sha256": V3_CONTRACT_SHA256}, status="running")
    work = {"payload": payload, "payload_sha256": hashlib.sha256(anchor_disclosure.encoded(payload).encode()).hexdigest()}
    binding = {"provider": "openai", "model": "offline", "resolved_model": "offline"}
    record = synthetic_result(work, binding)
    record["output"]["field_assessments"][0]["quote"] = "Тим"
    assert anchor_disclosure.result_rejection(task, record, binding) == "field_quote_ambiguous"


def test_legacy_v2_succeeded_proof_keeps_strict_validation_but_cannot_resume(prepared, monkeypatch):
    from bookfactory import anchor_disclosure_worker as worker
    from bookfactory.jobs import scene_context

    client, factory, path, body, bindings = prepared
    body["supporting_quotes"] = ["Тим открыл окно.", "Тим"]
    task_id = create(prepared)
    for index in (0, 1):
        with factory.begin() as db:
            work = anchor_disclosure.claim(db, task_id)
        with factory.begin() as db:
            anchor_disclosure.complete(db, task_id, work["fence"], synthetic_result(work, bindings[index]))
    with factory.begin() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        assert task.status == "succeeded"
        snapshot = copy.deepcopy(task.snapshot)
        snapshot["worker_contract_sha256"] = anchor_disclosure.LEGACY_V2_CONTRACT_SHA256
        task.snapshot, task.snapshot_hash = snapshot, anchor_disclosure.digest(snapshot)
        db.flush()
        assert anchor_disclosure.current(db, task)
        assert scene_context(db, task.project_id, task.scene_id)["accepted_scene_anchor_evidence"][0]["disclosure_proof"]["task_id"] == task_id
        # A future prompt/schema change does not erase the proven old contract.
        with monkeypatch.context() as future:
            future.setattr(worker, "INSTRUCTION", "Новый контракт будущей версии")
            future.setattr(worker, "strict_schema", lambda _: {"future_schema": True})
            assert anchor_disclosure.current(db, task)
            assert scene_context(db, task.project_id, task.scene_id)["accepted_scene_anchor_evidence"][0]["disclosure_proof"]["task_id"] == task_id
        unrelated = copy.deepcopy(snapshot)
        unrelated["worker_contract_sha256"] = "0" * 64
        task.snapshot, task.snapshot_hash = unrelated, anchor_disclosure.digest(unrelated)
        db.flush()
        assert not anchor_disclosure.current(db, task)
        task.snapshot, task.snapshot_hash = snapshot, anchor_disclosure.digest(snapshot)
        db.flush()
        original = copy.deepcopy(task.first_result)
        tampered = copy.deepcopy(original)
        tampered["output"]["field_assessments"][0]["quote"] = "Тим"
        task.first_result = tampered
        db.flush()
        assert not anchor_disclosure.verified_result(task, tampered, task.snapshot["bindings"][0])
        assert "disclosure_proof" not in scene_context(db, task.project_id, task.scene_id)["accepted_scene_anchor_evidence"][0]
        task.first_result = original
        task.status = "queued"
        db.flush()
        assert anchor_disclosure.claim(db, task_id) is None
        assert task.status == "paused_stale"
        task.status, task.fence = "running", 99
        db.flush()
        anchor_disclosure.complete(db, task_id, 99, original)
        assert task.status == "paused_stale"


def test_missing_provider_response_identity_never_counts(prepared):
    _, factory, _, _, bindings = prepared
    task_id = create(prepared)
    with factory.begin() as db:
        work = anchor_disclosure.claim(db, task_id)
    result = synthetic_result(work, bindings[0])
    result["response_id"] = None
    with factory.begin() as db:
        anchor_disclosure.complete(db, task_id, work["fence"], result)
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        assert task.status == "paused_review" and task.first_result is None


def test_gigachat_response_header_is_bounded_and_never_promotes_test_transport(prepared):
    # Pure synthetic records exercise verifier logic only, without provider calls.
    _, factory, _, _, bindings = prepared
    task_id = create(prepared)
    with factory.begin() as db:
        work = anchor_disclosure.claim(db, task_id)
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        binding = dict(bindings[0], provider="gigachat")
        record = synthetic_result(work, binding)
        record.update(provider="gigachat", response_id=None,
                      provider_request_id="a12b3c45-6789-4abc-8def-0123456789ab",
                      identifier_source="response_header")
        assert anchor_disclosure.result_rejection(task, record, binding) is None
        for change in (
            {"provider_request_id": None},
            {"provider_request_id": "invalid-private-text"},
            {"identifier_source": "client_generated"},
        ):
            assert anchor_disclosure.result_rejection(task, record | change, binding) == "response_id_missing"
        assert anchor_disclosure.result_rejection(task, record | {"transport": "test"}, binding) == "transport_unverified"
        other = dict(binding, provider="deepseek")
        assert anchor_disclosure.result_rejection(task, record | {"provider": "deepseek"}, other) == "response_id_missing"
        assert anchor_disclosure.result_rejection(task, record | {"actual_model": "unexpected"}, binding) == "actual_model_mismatch"
        assert anchor_disclosure.result_rejection(task, record | {"source_hash": "other"}, binding) == "source_hash_mismatch"


def test_rejection_diagnostic_is_fixed_and_never_contains_raw_model_text(prepared):
    _, factory, _, _, bindings = prepared
    task_id = create(prepared)
    with factory.begin() as db:
        work = anchor_disclosure.claim(db, task_id)
    record = synthetic_result(work, bindings[0])
    record["output"]["supporting_quotes"] = ["PRIVATE_MODEL_CONTENT"]
    with factory.begin() as db:
        anchor_disclosure.complete(db, task_id, work["fence"], record)
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        assert task.status == "paused_review" and task.first_result is None
        assert "supporting_quotes_invalid" in task.error
        assert "PRIVATE_MODEL_CONTENT" not in task.error


def test_two_synthetic_records_remain_bound_to_one_frozen_snapshot(prepared, monkeypatch):
    client, factory, path, body, bindings = prepared
    task_id = create(prepared)
    with factory.begin() as db:
        first = anchor_disclosure.claim(db, task_id)
    with factory.begin() as db:
        anchor_disclosure.complete(db, task_id, first["fence"], synthetic_result(first, bindings[0]))
    with factory.begin() as db:
        second = anchor_disclosure.claim(db, task_id)
        assert second["phase"] == "second" and second["payload_sha256"] == first["payload_sha256"]
    with factory.begin() as db:
        anchor_disclosure.complete(db, task_id, second["fence"], synthetic_result(second, bindings[1]))
    # Explicitly selected reviewers do not inherit later workspace routing.
    from bookfactory import providers
    def routing_not_needed(*_args, **_kwargs):
        raise AssertionError("Disclosures must not depend on workspace role routing")
    monkeypatch.setattr(providers, "effective", routing_not_needed)
    # A verified proof is not purchased again for the same unchanged anchor.
    assert client.post(path, json=body, headers={"Idempotency-Key": "again"}).status_code == 409
    assert client.get(path + "/" + task_id).json()["proof_current"] is True
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        assert task.status == "succeeded"
        assert task.snapshot["approval"] == "declared_unverified"
        assert task.first_result["actual_model"] != task.second_result["actual_model"]
        from bookfactory.jobs import scene_context
        first_context = scene_context(db, task.project_id, task.scene_id)
        anchor = first_context["accepted_scene_anchor_evidence"][0]
        assert anchor["value"] == "окно открыто" and not anchor["redacted_fields"]
        assert anchor["disclosure_proof"]["task_id"] == task_id
        assert literature.manifest_hash(scene_context(db, task.project_id, task.scene_id)) == literature.manifest_hash(first_context)
    changed_bindings = copy.deepcopy(bindings)
    changed_bindings[1]["model"] = "another-model"
    monkeypatch.setattr(anchor_disclosure, "freeze_bindings", lambda *_: copy.deepcopy(changed_bindings))
    history = client.get(path + "/" + task_id).json()
    assert history["status"] == "succeeded" and history["proof_current"] is False
    preview = client.get(path).json()
    assert any("value" in item["redacted_fields"] for item in preview["anchors"])
    assert next(item for item in preview["tasks"] if item["id"] == task_id)["proof_current"] is False
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        from bookfactory.jobs import scene_context
        anchor = scene_context(db, task.project_id, task.scene_id)["accepted_scene_anchor_evidence"][0]
        assert "value" in anchor["redacted_fields"] and "disclosure_proof" not in anchor
    monkeypatch.setattr(anchor_disclosure, "freeze_bindings", lambda *_: copy.deepcopy(bindings))
    # Even a still-valid change to the review reason must invalidate old scene snapshots.
    with factory.begin() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        changed = copy.deepcopy(task.first_result)
        changed["output"]["reason"] = "Другая допустимая формулировка тестовой оценки"
        task.first_result = changed
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        from bookfactory.jobs import scene_context
        changed_context = scene_context(db, task.project_id, task.scene_id)
        assert changed_context["accepted_scene_anchor_evidence"][0]["value"] == "окно открыто"
        assert literature.manifest_hash(changed_context) != literature.manifest_hash(first_context)
    # Tampering with a stored result makes the proof unusable on the next read.
    with factory.begin() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        changed = copy.deepcopy(task.first_result)
        changed["output"]["fingerprint"] = "0" * 64
        task.first_result = changed
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        from bookfactory.jobs import scene_context
        anchor = scene_context(db, task.project_id, task.scene_id)["accepted_scene_anchor_evidence"][0]
        assert "value" in anchor["redacted_fields"] and "disclosure_proof" not in anchor


def test_uncertain_remote_outcome_does_not_restart_automatically(prepared):
    client, factory, path, body, _ = prepared
    task_id = create(prepared)
    with factory.begin() as db:
        work = anchor_disclosure.claim(db, task_id)
    with factory.begin() as db:
        anchor_disclosure.complete(db, task_id, work["fence"], error="unknown_remote_outcome")
    with factory.begin() as db:
        assert anchor_disclosure.claim(db, task_id) is None
        assert db.get(anchor_disclosure.DisclosureTask, task_id).status == "unknown_remote_outcome"
    assert client.post(path, json=body, headers={"Idempotency-Key": "another"}).status_code == 409


def test_unknown_outcome_takes_priority_over_changed_context_and_blocks_retry(prepared):
    client, factory, path, body, _ = prepared
    task_id = create(prepared)
    with factory.begin() as db:
        work = anchor_disclosure.claim(db, task_id)
    with factory.begin() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        project = literature.project(db, task.project_id, True)
        project.description = "Изменённый контекст"
    with factory.begin() as db:
        anchor_disclosure.complete(db, task_id, work["fence"], error="unknown_remote_outcome")
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        assert task.status == "unknown_remote_outcome" and task.first_result is None
    assert client.post(path, json=body, headers={"Idempotency-Key": "fresh-key"}).status_code == 409


def test_idempotency_key_cannot_return_task_through_another_scene(prepared):
    client, factory, path, body, _ = prepared
    create(prepared)
    with factory() as db:
        anchor = db.get(anchor_disclosure.AssertionTimeAnchor, body["anchor_id"])
        another_scene = db.scalar(select(literature.Scene.id).where(
            literature.Scene.project_id == anchor.project_id, literature.Scene.id != anchor.scene_id))
    assert another_scene
    other_path = path.replace(body_scene(path), another_scene)
    assert client.post(other_path, json=body, headers={"Idempotency-Key": "one"}).status_code == 409


def test_unauthenticated_disclosure_routes_are_private(site):
    client, _, _ = site
    path = P + "/projects/unknown/scenes/unknown/anchor-disclosures"
    assert client.post(path, json={}, headers={"Idempotency-Key": "x"}).status_code == 401
    assert client.get(path + "/unknown").status_code == 401


def test_preview_is_scoped_limited_and_omits_internal_snapshot(prepared):
    from uuid import uuid4

    client, factory, path, _, _ = prepared
    task_id = create(prepared)
    with factory() as db:
        original = db.get(anchor_disclosure.DisclosureTask, task_id)
        for i in range(24):
            db.add(anchor_disclosure.DisclosureTask(
                id=str(uuid4()), project_id=original.project_id, scene_id=original.scene_id,
                revision_id=original.revision_id, anchor_id=original.anchor_id,
                request_key="historical-" + str(i), body_hash=original.body_hash,
                status="paused_review", phase="first", snapshot=copy.deepcopy(original.snapshot),
                snapshot_hash=original.snapshot_hash, created_at=original.created_at + i + 1,
            ))
        db.commit()
        other_project = literature.create_project(literature.ProjectCreate(title="Другой"), db)["id"]
        other_book = literature.create_book(other_project, literature.BookCreate(title="Книга"), db)["id"]
        other_scene = literature.create_scene(other_project, other_book,
            literature.SceneCreate(title="Другая", text="FUTURE_SCENE_SECRET"), db)["id"]
    preview = client.get(path)
    assert preview.status_code == 200
    data = preview.json()
    assert len(data["tasks"]) == 20
    assert all("snapshot" not in item and "payload" not in item and "scene_text" not in item for item in data["tasks"])
    assert "FUTURE_SCENE_SECRET" not in preview.text and '"scene_text"' not in preview.text
    assert client.get(path.replace(body_scene(path), other_scene)).status_code == 404


def body_scene(path):
    return path.split("/scenes/", 1)[1].split("/", 1)[0]


def test_explicit_reviewer_binding_ignores_routing_but_detects_credential_and_probe_changes(monkeypatch):
    from types import SimpleNamespace
    from bookfactory import capabilities, providers
    connection = {
        "a": SimpleNamespace(id="a", provider="openai", generation=1),
        "b": SimpleNamespace(id="b", provider="deepseek", generation=1),
    }
    model = {
        "a": SimpleNamespace(model="offline-a", probes={"resolved/responses": "resolved-a"}, input_limit=12000, output_limit=3000),
        "b": SimpleNamespace(model="offline-b", probes={"resolved/chatCompletions": "resolved-b"}, input_limit=12000, output_limit=3000),
    }
    requested = [{"connection_id": "a", "model": "offline-a", "family": "responses"},
                 {"connection_id": "b", "model": "offline-b", "family": "chatCompletions"}]
    monkeypatch.setattr(providers, "get_binding", lambda _, binding: (
        connection[binding["connection_id"]], model[binding["connection_id"]], binding["family"]))
    monkeypatch.setattr(providers, "require_operation", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(capabilities, "manual", lambda *_args: None)
    monkeypatch.setattr(providers, "effective", lambda *_args: (_ for _ in ()).throw(AssertionError("routing must not be used")))
    frozen = anchor_disclosure.freeze_bindings(None, requested)
    connection["b"].generation = 2
    assert anchor_disclosure.freeze_bindings(None, requested) != frozen
    connection["b"].generation = 1
    model["b"].probes["resolved/chatCompletions"] = "new-version"
    assert anchor_disclosure.freeze_bindings(None, requested) != frozen


def test_archive_does_not_transfer_disclosure_proofs(prepared):
    import io
    import zipfile
    from bookfactory.jobs import scene_context
    from bookfactory.assertion_anchors import assertion_fingerprint

    client, factory, _, body, bindings = prepared
    # This fixture needs a formally archived fact rather than a synthetic
    # scene-occurrence without its required occurrence coverage.
    with factory.begin() as db:
        anchor = db.get(anchor_disclosure.AssertionTimeAnchor, body["anchor_id"])
        fact = db.get(literature.Fact, anchor.fact_id)
        fact.predicate = "status"
        anchor.fingerprint = assertion_fingerprint(fact, db.get(literature.Revision, anchor.revision_id))
        body["expected_fingerprint"] = anchor.fingerprint
    body["reason"] = "DISCLOSURE_ONLY_PRIVATE_TEST_MARKER"
    task_id = create(prepared)
    for index in (0, 1):
        with factory.begin() as db:
            work = anchor_disclosure.claim(db, task_id)
        with factory.begin() as db:
            anchor_disclosure.complete(db, task_id, work["fence"], synthetic_result(work, bindings[index]))
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        project = task.project_id
        assert task.status == "succeeded"
        assert scene_context(db, project, task.scene_id)["accepted_scene_anchor_evidence"][0].get("disclosure_proof")
    exported = client.get(P + f"/projects/{project}/archive-export")
    assert exported.status_code == 200
    with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert any("доказательств" in limitation and "не переносятся" in limitation for limitation in manifest["limitations"])
        for name in archive.namelist():
            assert b"DISCLOSURE_ONLY_PRIVATE_TEST_MARKER" not in archive.read(name)
        assert "anchor_disclosure_tasks" not in json.loads(archive.read("project.json"))
    imported = client.post(P + "/archives/import", files={"file": ("project.zip", exported.content, "application/zip")})
    assert imported.status_code == 201, imported.text
    restored_id = imported.json()["id"]
    with factory() as db:
        assert db.get(literature.Project, restored_id).restored_unverified
        assert not db.scalars(select(anchor_disclosure.DisclosureTask).where(
            anchor_disclosure.DisclosureTask.project_id == restored_id)).all()
    status = client.get(P + f"/projects/{restored_id}/restoration").json()
    confirm = client.post(P + f"/projects/{restored_id}/restoration/attest",
                          json={"content_sha256": status["content_sha256"], "confirm": True})
    assert confirm.status_code == 200, confirm.text
    with factory() as db:
        assert not db.scalars(select(anchor_disclosure.DisclosureTask).where(
            anchor_disclosure.DisclosureTask.project_id == restored_id)).all()
        restored_scene = db.scalar(select(literature.Scene).where(
            literature.Scene.project_id == restored_id, literature.Scene.title == "Сцена"))
        restored_source = scene_context(db, restored_id, restored_scene.id)
        assert all("disclosure_proof" not in item
                   for item in restored_source.get("accepted_scene_anchor_evidence", []))


def test_stale_fence_and_changed_revision_do_not_commit_success(prepared):
    _, factory, _, body, bindings = prepared
    task_id = create(prepared)
    with factory.begin() as db:
        work = anchor_disclosure.claim(db, task_id)
    result = synthetic_result(work, bindings[0])
    with factory.begin() as db:
        anchor_disclosure.complete(db, task_id, work["fence"] + 1, result)
    with factory() as db:
        assert db.get(anchor_disclosure.DisclosureTask, task_id).status == "running"
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        literature.update_scene(task.project_id, task.scene_id,
                                literature.SceneUpdate(text="Тим закрыл окно.", expected_revision_id=body["expected_revision_id"]), db)
    with factory.begin() as db:
        anchor_disclosure.complete(db, task_id, work["fence"], result)
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        assert task.status == "paused_stale" and task.first_result is None


@pytest.mark.skipif(not os.getenv("BOOKFACTORY_TEST_POSTGRES"), reason="Требуется отдельная тестовая PostgreSQL")
def test_postgres_parallel_new_requests_and_duplicate_delivery_are_serialized(prepared):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from fastapi import HTTPException

    _, factory, _, body, _ = prepared
    request = anchor_disclosure.Request(**body)
    with factory() as db:
        anchor = db.get(anchor_disclosure.AssertionTimeAnchor, body["anchor_id"])
        project, scene = anchor.project_id, anchor.scene_id
    barrier = Barrier(2, timeout=10)
    def create_concurrently(key):
        with factory() as db:
            barrier.wait()
            try:
                result = anchor_disclosure.start(project, scene, request, key, db)
                return (202, result["id"])
            except HTTPException as error:
                return (error.status_code, None)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(create_concurrently, ["parallel-a", "parallel-b"]))
    assert sorted(status for status, _ in results) == [202, 409]
    task_id = next(task_id for status, task_id in results if status == 202)
    barrier2 = Barrier(2, timeout=10)
    def claim_concurrently(_):
        with factory.begin() as db:
            barrier2.wait()
            return anchor_disclosure.claim(db, task_id)
    with ThreadPoolExecutor(2) as pool:
        claims = list(pool.map(claim_concurrently, range(2)))
    assert sum(work is not None for work in claims) == 1


@pytest.mark.skipif(not os.getenv("BOOKFACTORY_TEST_POSTGRES"), reason="Требуется отдельная тестовая PostgreSQL")
def test_postgres_claim_waits_for_revision_commit_and_marks_source_stale(prepared):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event

    _, factory, _, body, _ = prepared
    task_id = create(prepared)
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        project, scene = task.project_id, task.scene_id
    held, release, contender_started = Event(), Event(), Event()
    def update_revision():
        with factory() as db:
            literature.project(db, project, True)
            held.set()
            assert release.wait(10)
            literature.update_scene(project, scene,
                                    literature.SceneUpdate(text="Тим закрыл окно.", expected_revision_id=body["expected_revision_id"]), db)
    def claim():
        assert held.wait(10)
        contender_started.set()
        with factory.begin() as db:
            return anchor_disclosure.claim(db, task_id)
    with ThreadPoolExecutor(2) as pool:
        writer = pool.submit(update_revision)
        contender = pool.submit(claim)
        try:
            assert contender_started.wait(10)
            with pytest.raises(TimeoutError):
                contender.result(timeout=0.2)
        finally:
            release.set()
        writer.result(timeout=10)
        assert contender.result(timeout=10) is None
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        assert task.status == "paused_stale" and task.first_result is None


@pytest.mark.skipif(not os.getenv("BOOKFACTORY_TEST_POSTGRES"), reason="Требуется отдельная тестовая PostgreSQL")
def test_postgres_unknown_outcome_remains_unknown_after_concurrent_context_change(prepared):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event

    client, factory, path, body, _ = prepared
    task_id = create(prepared)
    with factory.begin() as db:
        work = anchor_disclosure.claim(db, task_id)
        project_id = db.get(anchor_disclosure.DisclosureTask, task_id).project_id
    held, release, contender_started = Event(), Event(), Event()
    def update_context():
        with factory.begin() as db:
            project = literature.project(db, project_id, True)
            project.description = "Изменённый контекст"
            held.set()
            assert release.wait(10)
    def record_unknown():
        assert held.wait(10)
        contender_started.set()
        with factory.begin() as db:
            anchor_disclosure.complete(db, task_id, work["fence"], error="unknown_remote_outcome")
    with ThreadPoolExecutor(2) as pool:
        writer = pool.submit(update_context)
        contender = pool.submit(record_unknown)
        try:
            assert contender_started.wait(10)
            with pytest.raises(TimeoutError):
                contender.result(timeout=0.2)
        finally:
            release.set()
        writer.result(timeout=10)
        contender.result(timeout=10)
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        assert task.status == "unknown_remote_outcome" and task.first_result is None
    assert client.post(path, json=body, headers={"Idempotency-Key": "fresh-key"}).status_code == 409
