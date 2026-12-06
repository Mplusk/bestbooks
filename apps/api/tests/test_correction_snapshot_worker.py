"""Queue contract for snapshot reviews; providers are not contacted."""

import copy
import hashlib
from types import SimpleNamespace

from test_extraction_decisions import fixture  # noqa: F401
from bookfactory import jobs, literature
from bookfactory.correction_snapshot import build


def test_budget_uses_original_problem_across_snapshot_and_proposal_versions():
    import pytest
    from fastapi import HTTPException

    def snap(digest, start=10, version=1, revision="r"):
        return {"revision_id": revision, "snapshot_hash": digest,
                "omissions": [{"start_offset": start, "end_offset": start + 5}],
                "decisions": [], "effective_omission_proposals": [{"version": version}]}

    prior = [SimpleNamespace(status="paused_review", source={"correction_snapshot": snap(str(i), version=i)})
             for i in range(1, 4)]
    with pytest.raises(HTTPException) as error:
        jobs.require_snapshot_attempt_budget(snap("new-hash", version=9), prior)
    assert error.value.status_code == 409
    # A different passage, or a revision with no linkable quote, is distinct.
    jobs.require_snapshot_attempt_budget(snap("new-hash", start=30), prior)
    jobs.require_snapshot_attempt_budget(snap("new-hash", revision="other"), prior)
    prior[0].status = "running"
    with pytest.raises(HTTPException):
        jobs.require_snapshot_attempt_budget(snap("different-hash", version=11), prior[:1])
    prior[0].status = "unknown_remote_outcome"
    with pytest.raises(HTTPException):
        jobs.require_snapshot_attempt_budget(snap("yet-another-hash", version=10), prior)


def test_budget_retains_identical_omission_across_revisions_without_blocking_other_text():
    import pytest
    from fastapi import HTTPException

    def snap(revision, start, quote):
        return {"revision_id": revision, "omissions": [{"start_offset": start,
                "end_offset": start + len(quote), "quote": quote}], "decisions": []}

    old = snap("old-revision", 12, "Тим нашёл письмо")
    prior = [SimpleNamespace(status="paused_review", source={"correction_snapshot": old}) for _ in range(3)]
    # Inserting earlier text changes offsets and revision, but not the finding.
    with pytest.raises(HTTPException) as error:
        jobs.require_snapshot_attempt_budget(snap("new-revision", 30, "Тим нашёл письмо"), prior)
    assert error.value.status_code == 409
    jobs.require_snapshot_attempt_budget(snap("new-revision", 30, "Соня открыла окно"), prior)
    # An unknown result must also stop the same quotation on another revision.
    prior[0].status = "unknown_remote_outcome"
    with pytest.raises(HTTPException):
        jobs.require_snapshot_attempt_budget(snap("new-revision", 30, "Тим нашёл письмо"), prior[:1])


def test_budget_explains_the_specific_blocked_finding():
    import pytest
    from fastapi import HTTPException

    old = {"revision_id": "r", "omissions": [{"start_offset": 5, "end_offset": 12,
            "quote": "конверт"}], "decisions": []}
    current = {"revision_id": "r", "omissions": old["omissions"] + [{"start_offset": 20,
               "end_offset": 25, "quote": "почта"}], "decisions": []}
    prior = [SimpleNamespace(status="paused_review", source={"correction_snapshot": old}) for _ in range(3)]
    with pytest.raises(HTTPException) as error:
        jobs.require_snapshot_attempt_budget(current, prior)
    assert "трёх попыток" in error.value.detail
    assert "конверт" in error.value.detail
    assert "почта" not in error.value.detail


def test_budget_blocks_overlapping_quote_spans_in_same_revision():
    import pytest
    from fastapi import HTTPException

    def snap(start, end):
        return {"revision_id": "r", "omissions": [{"start_offset": start, "end_offset": end}], "decisions": []}

    prior = [SimpleNamespace(status="paused_review", source={"correction_snapshot": snap(0, 17)})
             for _ in range(3)]
    for changed in (snap(4, 17), snap(0, 12), snap(12, 21), snap(0, 17)):
        with pytest.raises(HTTPException):
            jobs.require_snapshot_attempt_budget(changed, prior)
    jobs.require_snapshot_attempt_budget(snap(17, 25), prior)
    prior[0].status = "unknown_remote_outcome"
    with pytest.raises(HTTPException):
        jobs.require_snapshot_attempt_budget(snap(4, 17), prior[:1])


def test_budget_conservatively_blocks_close_edits_across_revisions():
    import pytest
    from fastapi import HTTPException

    def snap(revision, quote):
        return {"revision_id": revision, "omissions": [{"start_offset": 0,
                "end_offset": len(quote), "quote": quote}], "decisions": []}

    earlier = snap("r1", "Тим нашёл письмо за горшком.")
    prior = [SimpleNamespace(status="paused_review", source={"correction_snapshot": earlier}) for _ in range(3)]
    with pytest.raises(HTTPException) as error:
        jobs.require_snapshot_attempt_budget(snap("r2", "Тим нашел письмо за горшком!"), prior)
    assert error.value.status_code == 409
    # A shorter but still substantial quote must not reset the budget.
    with pytest.raises(HTTPException):
        jobs.require_snapshot_attempt_budget(snap("r2", "нашёл письмо за горшком"), prior)
    jobs.require_snapshot_attempt_budget(snap("r2", "Соня открыла окно на почте."), prior)
    prior[0].status = "unknown_remote_outcome"
    with pytest.raises(HTTPException):
        jobs.require_snapshot_attempt_budget(snap("r2", "Тим нашел письмо за горшком!"), prior[:1])


def test_budget_does_not_conflate_different_decision_slots():
    import pytest
    from fastapi import HTTPException

    def snap(revision, fact_id, slot):
        return {"revision_id": revision, "omissions": [], "decisions": [{"fact_id": fact_id,
                "kind": "correct_assertion", "slot": slot,
                "evidence_snapshot": {"quote": "Тим нашёл конверт."}}]}

    prior = [SimpleNamespace(status="paused_review", source={"correction_snapshot": snap("r1", "f1", "value")})
             for _ in range(3)]
    with pytest.raises(HTTPException):
        jobs.require_snapshot_attempt_budget(snap("r2", "f2", "value"), prior)
    # A fresh extraction can change the fact ID without changing the problem.
    with pytest.raises(HTTPException):
        jobs.require_snapshot_attempt_budget(snap("r1", "f2", "value"), prior)
    jobs.require_snapshot_attempt_budget(snap("r2", "f2", "subject"), prior)
    jobs.require_snapshot_attempt_budget(snap("r1", "f2", "subject"), prior)


def test_snapshot_history_rejects_busy_or_changed_run_set():
    import pytest
    from fastapi import HTTPException

    prior = [SimpleNamespace(id="first"), SimpleNamespace(id="second")]
    class FakeSession:
        def scalars(self, statement):
            return [prior[0]]  # second run was skipped because a worker holds it

    with pytest.raises(HTTPException) as error:
        jobs.lock_snapshot_attempt_history(FakeSession(), "project", "scene", prior)
    assert error.value.status_code == 409


def test_snapshot_queue_freezes_source_and_blocks_google(fixture, monkeypatch):
    from bookfactory import capabilities, providers, settings

    client, factory, project, scene, _, run_id, _, _ = fixture
    client.app.include_router(jobs.router, prefix="/api/v1")
    with factory.begin() as db:
        run = db.get(jobs.Run, run_id)
        source = jobs.scene_context(db, project, scene["id"])
        rev = db.get(literature.Revision, scene["revision_id"])
        quote = "открыл ставни"
        start = rev.text.index(quote)
        omission = {"category": "EXTRACTION_OMISSION", "quote": quote, "start_offset": start,
                    "end_offset": start + len(quote), "quote_sha256": hashlib.sha256(quote.encode()).hexdigest(),
                    "reviewer_role": "continuity_reviewer", "description": "Пропуск", "suggestion": "Уточнить"}
        candidate = build(project, scene["id"], run_id, rev, literature.manifest_hash(source), run.steps[0], [], [omission])
        coverage = {"source_manifest_hash": literature.manifest_hash(source), "extraction_snapshot_v1": candidate}
        report = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene["id"],
                                       revision_id=scene["revision_id"], status="FAIL", issues=[], coverage=coverage)
        db.add(report)
        run.steps = [*run.steps, {"role": "final_validate", "output": {"id": report.id, "coverage": coverage}}]
        report_id = report.id
    base = {"bindings": {"continuity_reviewer": {"connection_id": "a", "model": "model-a"},
                         "style_reviewer": {"connection_id": "b", "model": "model-b"}}}
    monkeypatch.setattr(jobs, "effective", lambda *_: copy.deepcopy(base))
    monkeypatch.setattr(jobs, "get_binding", lambda db, b: (
        SimpleNamespace(id=b["connection_id"], provider="openai" if b["connection_id"] == "a" else "deepseek", generation=1),
        SimpleNamespace(model=b["model"], input_limit=64000, output_limit=8000, probes={}), "responses"))
    monkeypatch.setattr(providers, "require_operation", lambda *a, **k: None)
    monkeypatch.setattr(capabilities, "manual", lambda *a: None)
    monkeypatch.setattr(settings, "snapshot", lambda *_: {})
    url = f"/api/v1/projects/{project}/scenes/{scene['id']}/correction-snapshot-reviews"
    body = {"validation_id": report_id, "expected_snapshot_hash": candidate["snapshot_hash"]}
    assert client.post(url, json={**body, "expected_snapshot_hash": "0" * 64}).status_code == 409
    base["bindings"]["style_reviewer"]["model"] = "model-a"
    assert client.post(url, json=body).status_code == 409
    base["bindings"]["style_reviewer"]["model"] = "model-b"
    monkeypatch.setattr(jobs, "get_binding", lambda db, b: (
        SimpleNamespace(id=b["connection_id"], provider="gemini", generation=1),
        SimpleNamespace(model=b["model"], input_limit=64000, output_limit=8000, probes={}), "interactions"))
    assert client.post(url, json=body).status_code == 409
    monkeypatch.setattr(jobs, "get_binding", lambda db, b: (
        SimpleNamespace(id=b["connection_id"], provider="openai" if b["connection_id"] == "a" else "deepseek", generation=1),
        SimpleNamespace(model=b["model"], input_limit=64000, output_limit=8000, probes={}), "responses"))
    response = client.post(url, json=body)
    assert response.status_code == 202, response.text
    result = response.json()
    assert result["kind"] == "correction_review"
    assert len(result["kind"]) <= jobs.Run.__table__.c.kind.type.length
    assert result["source_manifest"]["correction_snapshot"] == candidate
    assert result["routing_snapshot"]["bindings"]["snapshot_reviewer_a"]["fallbacks"] == []
    issues = client.get(f"/api/v1/jobs/{result['id']}/issues")
    assert issues.status_code == 200, issues.text
    assert issues.json()["items"][0]["source"]["quote"] == quote
    assert issues.json()["items"][0]["runs"][0]["id"] == result["id"]
    assert client.post(url, json=body).status_code == 409

    # Exercise both real worker stages with a simulated adapter. The test
    # transport must never become acceptable provider provenance.
    import json
    from contextlib import nullcontext
    class FakeAdapter:
        on_delta = None
        def count_tokens(self, *args): return 1
        def generate(self, model, family, instruction, payload, *args, **kwargs):
            data = json.loads(payload)
            rows = [{"item_hash": item["item_hash"], "quote": item["quote"],
                     "status": "PASS", "reason": "Подтверждено"}
                    for item in data["проверяемые_элементы"]]
            if "effective_facts_hash" in data:
                candidate_hash = data["источники"]["correction_snapshot"]["snapshot_hash"]
                spans = [{"span_id": part["id"], "status": "COVERED", "reason": "Учтено",
                          "extracted_quotes": ["открыл ставни"], "omissions": []}
                         for part in data["проверяемые_фрагменты"]]
                output = {"snapshot_hash": candidate_hash, "effective_facts_hash": data["effective_facts_hash"],
                          "effective_fact_assessments": rows, "extraction_span_assessments": spans}
                return SimpleNamespace(model=model, response_id="test", usage={}, hops=[], text=json.dumps(output))
            return SimpleNamespace(model=model, response_id="test", usage={}, hops=[],
                text=json.dumps({"snapshot_hash": candidate["snapshot_hash"], "items": rows}))
        def close(self): pass
    monkeypatch.setattr(jobs, "SessionLocal", factory)
    monkeypatch.setattr(jobs, "heartbeat", lambda *a, **k: nullcontext())
    monkeypatch.setattr(jobs, "adapter", lambda c: FakeAdapter())
    monkeypatch.setattr(capabilities, "generation_limits", lambda *a, **k: (64000, 8000))
    monkeypatch.setattr(capabilities, "observe", lambda *a: None)
    jobs.execute.run(result["id"])
    jobs.execute.run(result["id"])
    with factory() as db:
        reviewed = db.get(jobs.Run, result["id"])
        assert [x["role"] for x in reviewed.steps] == ["snapshot_reviewer_a", "snapshot_reviewer_b"]
        assert all(x["transport"] == "test" for x in reviewed.steps)
        assert reviewed.status == "paused_review"

    # Test the successful persistence contract as well. This explicitly mocks
    # the adapter identity; it is not evidence of real provider calls.
    monkeypatch.setattr(jobs, "OpenAIAdapter", FakeAdapter)
    with factory.begin() as db:
        reviewed = db.get(jobs.Run, result["id"])
        reviewed.steps, reviewed.stage, reviewed.status, reviewed.error = [], 0, "queued", None
    jobs.execute.run(result["id"])
    jobs.execute.run(result["id"])
    with factory() as db:
        reviewed = db.get(jobs.Run, result["id"])
        assert reviewed.status == "succeeded", reviewed.error
        assert all(x["transport"] == "provider" for x in reviewed.steps)
    # Reopening an identical verified checkpoint reuses the saved two
    # synthetic responses; it must not enqueue new provider work.
    reused = client.post(url, json=body)
    assert reused.status_code == 202, reused.text
    assert reused.json()['id'] == result['id']
    # Three completed attempts must not prevent reading a fully verified,
    # input-identical checkpoint: no new model call or Run is created.
    extra_ids = []
    with factory.begin() as db:
        reviewed = db.get(jobs.Run, result['id'])
        for _ in range(2):
            extra_id = literature.uid()
            extra_ids.append(extra_id)
            db.add(jobs.Run(id=extra_id, project_id=project, scene_id=scene['id'],
                kind='correction_review', body_hash='test', status='paused_review', stage=0,
                source=copy.deepcopy(reviewed.source), routing=copy.deepcopy(reviewed.routing),
                instructions='', steps=[]))
    reused_after_limit = client.post(url, json=body)
    assert reused_after_limit.status_code == 202, reused_after_limit.text
    assert reused_after_limit.json()['id'] == result['id']
    base['bindings']['style_reviewer']['model'] = 'changed-model'
    assert client.post(url, json=body).status_code == 409
    base['bindings']['style_reviewer']['model'] = 'model-b'
    with factory.begin() as db:
        db.get(jobs.Run, extra_ids[0]).status = 'unknown_remote_outcome'
    assert client.post(url, json=body).status_code == 409
    with factory.begin() as db:
        db.get(jobs.Run, extra_ids[0]).status = 'running'
    assert client.post(url, json=body).status_code == 409
    for status in ('pause_requested', 'cancel_requested'):
        with factory.begin() as db:
            db.get(jobs.Run, extra_ids[0]).status = status
        assert client.post(url, json=body).status_code == 409
    with factory.begin() as db:
        previous = db.get(jobs.Run, extra_ids[0])
        previous.status, previous.error = 'cancelled', 'unknown_remote_outcome'
    assert client.post(url, json=body).status_code == 409
    with factory.begin() as db:
        previous = db.get(jobs.Run, extra_ids[0])
        previous.error = None
        previous.steps = [{'error': 'unknown_remote_outcome'}]
    assert client.post(url, json=body).status_code == 409
    with factory.begin() as db:
        previous = db.get(jobs.Run, extra_ids[0])
        previous.steps = []
        original_source = copy.deepcopy(previous.source)
        previous.source = {'correction_snapshot': None}
    assert client.post(url, json=body).status_code == 409
    with factory.begin() as db:
        previous = db.get(jobs.Run, extra_ids[0])
        corrupt_source = copy.deepcopy(original_source)
        corrupt_source['correction_snapshot']['revision_sha256'] = '0' * 64
        previous.source = corrupt_source
    assert client.post(url, json=body).status_code == 409
    with factory.begin() as db:
        for extra_id in extra_ids:
            db.delete(db.get(jobs.Run, extra_id))
    with factory.begin() as db:
        reviewed = db.get(jobs.Run, result['id'])
        original_steps = copy.deepcopy(reviewed.steps)
        changed_steps = copy.deepcopy(reviewed.steps)
        changed_steps[0]['transport'] = 'test'
        reviewed.steps = changed_steps
    assert client.post(url, json=body).status_code == 409
    with factory.begin() as db:
        db.get(jobs.Run, result['id']).steps = original_steps
    with factory.begin() as db:
        reviewed = db.get(jobs.Run, result['id'])
        changed_steps = copy.deepcopy(reviewed.steps)
        changed_steps[1]['actual_model'] = changed_steps[0]['actual_model']
        reviewed.steps = changed_steps
    assert client.post(url, json=body).status_code == 409
    with factory.begin() as db:
        db.get(jobs.Run, result['id']).steps = original_steps
    base['bindings']['style_reviewer']['model'] = 'changed-model'
    assert client.post(url, json=body).status_code == 409
    base['bindings']['style_reviewer']['model'] = 'model-b'
    from bookfactory import omission_proposals
    proposal = {"source_omission_hash": literature.manifest_hash(omission),
                "subject_entity_id": "subject", "predicate": "location", "value": "ставни", "quote": "открыл ставни"}
    versions = [{"omission_hash": proposal["source_omission_hash"], "proposal_id": "proposal", "version": 1, "evidence_hash": "a" * 64}]
    monkeypatch.setattr(omission_proposals, "latest_for_snapshot", lambda *_: ([proposal], copy.deepcopy(versions)))
    derived_body = {**body, "parent_review_run_id": result["id"]}
    assert client.post(url, json={**derived_body, "omission_proposals": [proposal]}).status_code == 422
    derived_response = client.post(url, json=derived_body)
    assert derived_response.status_code == 202, derived_response.text
    derived = derived_response.json()
    history = client.get(f"/api/v1/jobs/{derived['id']}/issues")
    assert history.status_code == 200, history.text
    assert {x["id"] for x in history.json()["items"][0]["runs"]} == {result["id"], derived["id"]}
    derived_snapshot = derived["source_manifest"]["correction_snapshot"]
    assert derived_snapshot["parent_snapshot_hash"] == candidate["snapshot_hash"]
    assert derived_snapshot["snapshot_hash"] != candidate["snapshot_hash"]
    assert derived["source_manifest"]["omission_proposal_versions"] == versions
    jobs.execute.run(derived["id"])
    jobs.execute.run(derived["id"])
    with factory() as db:
        derived_run = db.get(jobs.Run, derived["id"])
        assert derived_run.status == "succeeded", derived_run.error
        assert all("extraction_span_assessments" in step["output"] for step in derived_run.steps)
    resumed = client.post(url, json=derived_body)
    assert resumed.status_code == 202, resumed.text
    assert resumed.json()['id'] == derived['id']
    versions[0]['version'] = 2
    assert client.post(url, json=derived_body).status_code == 409
    versions[0]['version'] = 1
    with factory.begin() as db:
        derived_run = db.get(jobs.Run, derived["id"])
        derived_run.steps, derived_run.stage, derived_run.status, derived_run.error = [], 0, "queued", None
    jobs.execute.run(derived["id"])
    versions[0]["version"] = 2
    jobs.execute.run(derived["id"])
    with factory() as db:
        assert db.get(jobs.Run, derived["id"]).status == "paused_stale"
    with factory.begin() as db:
        reviewed = db.get(jobs.Run, result["id"])
        reviewed.status = "paused_review"
        for _ in range(2):
            db.add(jobs.Run(id=literature.uid(), project_id=project, scene_id=scene["id"],
                kind="correction_review", body_hash="test", status="paused_review", stage=0,
                source=copy.deepcopy(reviewed.source), routing=copy.deepcopy(reviewed.routing),
                instructions="", steps=[]))
    limit = client.post(url, json=body)
    assert limit.status_code == 409 and "трёх" in limit.json()["detail"]
    changed = client.put(f"/api/v1/projects/{project}/scenes/{scene['id']}",
        json={"text": "Изменённая версия сцены.", "expected_revision_id": scene["revision_id"]})
    assert changed.status_code == 200, changed.text
    stale = client.post(url, json=body)
    assert stale.status_code == 409 and "устарел" in stale.json()["detail"]


def test_snapshot_failure_reports_concrete_model_reason():
    steps = [{"role": "snapshot_reviewer_a", "output": {"items": [
        {"status": "INCONCLUSIVE", "reason": "Цитата не подтверждает, кто забрал письмо"}]}}]
    assert "кто забрал письмо" in jobs.snapshot_review_failure_reason(steps)
    assert "идентичность моделей" in jobs.snapshot_review_failure_reason([])


def test_corrected_assertions_without_omissions_keep_empty_version_evidence(monkeypatch):
    # Synthetic decision-only source, without external model calls.
    from test_corrected_span_coverage import scenario

    run, _, _ = scenario()
    run.source["omission_proposal_versions"] = []
    baseline = {key: copy.deepcopy(value) for key, value in run.source.items()
                if key not in {"correction_snapshot", "corrected_span_method", "omission_proposal_versions"}}
    monkeypatch.setattr(jobs, "scene_context", lambda *args: copy.deepcopy(baseline))
    assert jobs.current_run_source(None, run) == run.source
