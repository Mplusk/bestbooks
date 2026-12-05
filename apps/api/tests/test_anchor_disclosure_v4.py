"""Synthetic v4 evidence and isolated DB only; no external model provider is contacted."""

import copy
import hashlib
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import anchor_disclosure
from bookfactory.anchor_disclosure_v4 import citation_manifest, result_rejection_v4
from bookfactory import anchor_disclosure_worker as worker
from test_private_workspace import site  # noqa: F401
from test_anchor_disclosure_flow import prepared, create  # noqa: F401

CURRENT_CONTRACT = worker.contract_sha256


def make_case():
    text = "Тим нашёл письмо. Письмо было закрыто."
    quotes = ["Тим нашёл письмо.", "Письмо было закрыто."]
    citations = citation_manifest(text, quotes)
    payload = {"scene_text": text, "revision_id": "revision", "anchor_id": "anchor",
               "anchor_version": 1, "fingerprint": "f" * 64, "anchor_quote": quotes[1],
               "fields": {"subject": "Письмо", "value": "закрыто", "predicate": "status"},
               "supporting_quotes": quotes, "citations": citations}
    digest = hashlib.sha256(anchor_disclosure.encoded(payload).encode()).hexdigest()
    ids = [entry["id"] for entry in citations]
    output = {"anchor_id": "anchor", "anchor_version": 1, "fingerprint": "f" * 64,
              "status": "PASS", "reason": "Сопоставление в двух цитатах",
              "field_assessments": [{"field": field, "status": "PASS", "reason": "Связь выражена в тексте",
                                     "citation_ids": ids} for field in payload["fields"]]}
    binding = {"provider": "openai", "model": "offline", "resolved_model": "offline"}
    result = {"provider": "openai", "model": "offline", "actual_model": "offline", "transport": "provider",
              "response_id": "synthetic-only", "source_hash": digest, "output": output}
    return SimpleNamespace(snapshot={"payload": payload}, status="running"), binding, result


def test_v4_mapping_is_unique_offset_bound_and_allows_joint_coreference():
    task, binding, result = make_case()
    payload = task.snapshot["payload"]
    entries = payload["citations"]
    assert len(entries) == len({item["id"] for item in entries}) == 2
    for item in entries:
        assert payload["scene_text"][item["start"]:item["end"]] == item["quote"]
        assert hashlib.sha256(item["quote"].encode()).hexdigest() == item["quote_sha256"]
    assert result_rejection_v4(task, result, binding) is None
    assert "FUTURE_SCENE_SECRET" not in anchor_disclosure.encoded(payload)


@pytest.mark.parametrize("change", ["unknown", "duplicate", "empty", "wrong_type", "unreviewed_field", "test_transport"])
def test_v4_never_accepts_invalid_ids_or_synthetic_transport(change):
    task, binding, result = make_case()
    field = result["output"]["field_assessments"][0]
    if change == "unknown": field["citation_ids"] = ["Q999"]
    elif change == "duplicate": field["citation_ids"] = [field["citation_ids"][0]] * 2
    elif change == "empty": field["citation_ids"] = []
    elif change == "wrong_type": field["citation_ids"] = [True]
    elif change == "unreviewed_field": field["status"] = "INCONCLUSIVE"
    else: result["transport"] = "test"
    assert result_rejection_v4(task, result, binding) is not None


@pytest.mark.parametrize("change", ["id", "offset", "bool_offset", "hash", "quote", "duplicate_id"])
def test_v4_mapping_tamper_fails_even_with_recomputed_payload_hash(change):
    task, binding, result = make_case()
    payload = copy.deepcopy(task.snapshot["payload"])
    if change == "id": payload["citations"][0]["id"] = "other"
    elif change == "offset": payload["citations"][0]["start"] += 1
    elif change == "bool_offset": payload["citations"][1]["start"] = True
    elif change == "hash": payload["citations"][0]["quote_sha256"] = "0" * 64
    elif change == "quote": payload["citations"][0]["quote"] = "Тим"
    else: payload["citations"][1]["id"] = payload["citations"][0]["id"]
    task.snapshot["payload"] = payload
    result["source_hash"] = hashlib.sha256(anchor_disclosure.encoded(payload).encode()).hexdigest()
    assert result_rejection_v4(task, result, binding) is not None


@pytest.mark.parametrize("scene,quotes", [
    ("Тим и Тим", ["Тим"]), ("Тим открыл окно", ["Тим", "Тим"]),
    ("Тим открыл окно", ["несуществующая цитата"]), ("Тим открыл окно", [""]),
])
def test_v4_rejects_ambiguous_or_unapproved_citations(scene, quotes):
    with pytest.raises(ValueError):
        citation_manifest(scene, quotes)


def test_v4_unicode_offsets_count_code_points_not_utf8_bytes():
    text = "📖 Тим нашёл письмо."
    citation = citation_manifest(text, ["Тим нашёл письмо."])[0]
    assert citation["start"] == 2
    assert text[citation["start"]:citation["end"]] == citation["quote"]
    assert citation["quote_sha256"] == hashlib.sha256(citation["quote"].encode("utf-8")).hexdigest()


def test_v4_boolean_offset_cannot_equal_integer_one():
    task, binding, result = make_case()
    payload = task.snapshot["payload"]
    payload["scene_text"] = " " + payload["scene_text"]
    payload["citations"] = citation_manifest(payload["scene_text"], payload["supporting_quotes"])
    assert payload["citations"][0]["start"] == 1
    payload["citations"][0]["start"] = True
    result["source_hash"] = hashlib.sha256(anchor_disclosure.encoded(payload).encode()).hexdigest()
    assert result_rejection_v4(task, result, binding) is not None


def test_v4_worker_sends_frozen_prompt_and_schema_with_synthetic_transport():
    import json
    from bookfactory.anchor_disclosure_v4 import DisclosureReviewV4, INSTRUCTION_V4, V4_CONTRACT_SHA256
    from test_anchor_disclosure_worker import SyntheticAdapter

    task, _, record = make_case()
    payload_text = anchor_disclosure.encoded(task.snapshot["payload"])
    payload_sha = hashlib.sha256(payload_text.encode()).hexdigest()
    adapter = SyntheticAdapter(json.dumps(record["output"], ensure_ascii=False))
    observed = {}
    original_generate = adapter.generate

    def generate(model, family, instruction, payload, output, schema, stream=False):
        observed["schema"] = schema
        return original_generate(model, family, instruction, payload, output, schema, stream)

    adapter.generate = generate
    result = worker.review_disclosure(adapter, SimpleNamespace(provider="deepseek"),
        {"model": "offline", "family": "chatCompletions"}, payload_text, payload_sha,
        contract_hash=V4_CONTRACT_SHA256)
    assert adapter.calls[0][1] == INSTRUCTION_V4
    assert adapter.calls[0][2] == payload_text
    assert observed["schema"] == worker.strict_schema(DisclosureReviewV4)
    assert result["output"] == record["output"]
    assert result["transport"] == "test"


def synthetic_v4_result(work, binding):
    # This record is fabricated locally to exercise success; it is not AI evidence.
    payload = work["payload"]
    ids = [item["id"] for item in payload["citations"]]
    return {"provider": binding["provider"], "model": binding["model"],
            "actual_model": binding["model"], "transport": "provider",
            "response_id": "synthetic-only", "source_hash": work["payload_sha256"],
            "output": {"anchor_id": payload["anchor_id"], "anchor_version": payload["anchor_version"],
                       "fingerprint": payload["fingerprint"], "status": "PASS", "reason": "Тест",
                       "field_assessments": [{"field": field, "status": "PASS", "reason": "Тест",
                                              "citation_ids": ids} for field in payload["fields"]]}}


def test_v4_full_flow_certificate_survives_unrelated_head(prepared, monkeypatch):
    from bookfactory import literature
    from bookfactory.assertion_anchors import assertion_fingerprint
    from bookfactory.jobs import scene_context
    from test_anchor_local_certificate import advance

    monkeypatch.setattr(worker, "contract_sha256", CURRENT_CONTRACT)
    client, factory, path, body, bindings = prepared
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
            assert "FUTURE_SCENE_SECRET" not in work["payload_text"]
        with factory.begin() as db:
            anchor_disclosure.complete(db, task_id, work["fence"], synthetic_v4_result(work, bindings[index]))
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        assert task.status == "succeeded"
        cert_body = {"expected_canon_head_id": task.snapshot["canon_head_id"],
                     "expected_snapshot_hash": task.snapshot_hash}
    cert_path = path + "/" + task_id + "/local-certificate"
    response = client.post(cert_path, json=cert_body)
    assert response.status_code in {200, 201}, response.text
    advance(factory, task_id)
    assert client.get(cert_path).json()["current"] is True
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        assert scene_context(db, task.project_id, task.scene_id)["accepted_scene_anchor_evidence"][0].get("disclosure_proof")


def test_v4_continuation_certificate_rejects_source_tampering(prepared, monkeypatch):
    from sqlalchemy import select
    from bookfactory import anchor_disclosure_continuation as continuation, literature
    from bookfactory.assertion_anchors import assertion_fingerprint
    from bookfactory.anchor_local_certificate import CreateCertificate, LocalCertificate, create as issue, valid_certificate
    import test_anchor_disclosure_continuation as continuation_tests
    from test_anchor_local_certificate import advance

    monkeypatch.setattr(worker, "contract_sha256", CURRENT_CONTRACT)
    monkeypatch.setattr(continuation_tests, "synthetic_result", synthetic_v4_result)
    _, factory, _, body, bindings = prepared
    with factory.begin() as db:
        anchor = db.get(anchor_disclosure.AssertionTimeAnchor, body["anchor_id"])
        fact = db.get(literature.Fact, anchor.fact_id)
        fact.predicate = "status"
        anchor.fingerprint = assertion_fingerprint(fact, db.get(literature.Revision, anchor.revision_id))
        body["expected_fingerprint"] = anchor.fingerprint
    source_id, _ = continuation_tests.failed_second(prepared, monkeypatch)
    child_id = continuation_tests.invoke(factory, continuation.ContinueRequest(output_limit=16000, operator="owner"), source_id)["id"]
    with factory.begin() as db:
        work = anchor_disclosure.claim(db, child_id)
        assert work["phase"] == "second"
    with factory.begin() as db:
        anchor_disclosure.complete(db, child_id, work["fence"], synthetic_v4_result(work, bindings[1]))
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


@pytest.mark.skipif(not os.getenv("BOOKFACTORY_TEST_POSTGRES"), reason="Требуется отдельная тестовая PostgreSQL")
def test_v4_completion_waits_for_revision_and_rejects_stale_result(prepared, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event
    from bookfactory import literature

    monkeypatch.setattr(worker, "contract_sha256", CURRENT_CONTRACT)
    _, factory, _, body, bindings = prepared
    task_id = create(prepared)
    with factory.begin() as db:
        work = anchor_disclosure.claim(db, task_id)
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

    def complete():
        assert held.wait(10)
        contender_started.set()
        with factory.begin() as db:
            anchor_disclosure.complete(db, task_id, work["fence"], synthetic_v4_result(work, bindings[0]))

    with ThreadPoolExecutor(2) as pool:
        writer, contender = pool.submit(update_revision), pool.submit(complete)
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
        assert task.status == "paused_stale" and task.first_result is None
