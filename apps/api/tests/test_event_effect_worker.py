"""Synthetic worker wiring; no provider transport or real model is called."""

import copy
import json
from contextlib import nullcontext
from types import SimpleNamespace

from test_extraction_decisions import fixture  # noqa: F401
from bookfactory import action_contracts, capabilities, corrected_span_coverage, event_effect_source, jobs, literature, providers, settings


def test_effect_review_queue_and_durable_worker(fixture, monkeypatch):
    client, factory, project, scene, _, _, _, _ = fixture
    client.app.include_router(jobs.router, prefix="/api/v1")
    proof = {"predicate": "holder", "before_event_id": "before", "after_event_id": "after"}
    quote = "открыл ставни"
    fact = {"subject_entity_id": "item", "predicate": "holder", "value": "Тим", "quote": quote}
    proposal = {"quote": quote, "contract": {"target_entity_id": "item", "after": "Тим"}}
    snapshot = {"snapshot_hash": "a" * 64, "effective_facts": [fact]}
    derivative = SimpleNamespace(project_id=project, scene_id=scene["id"], source={"correction_snapshot": snapshot})
    evidence = {"snapshot_hash": snapshot["snapshot_hash"], "fact_hash": literature.manifest_hash(fact),
                "proposal_hash": literature.manifest_hash(proposal), "effect_hash": literature.manifest_hash(proof),
                "quote": quote, "formal_proof": proof}
    with factory() as db:
        revision = db.get(literature.Revision, scene["revision_id"])
    def build(db, p, s, ctx):
        source = jobs.scene_context(db, p, s)
        return ({**source, "correction_snapshot": snapshot, "event_proposal": proposal, "typed_fact": fact,
                 "event_effect_evidence": copy.deepcopy(evidence), "effect_review_context": ctx},
                (revision, derivative, proposal, {}, [], []))
    monkeypatch.setattr(event_effect_source, "build", build)
    monkeypatch.setattr(action_contracts, "check_action_contract", lambda *a: (proof, None))
    monkeypatch.setattr(corrected_span_coverage, "verify", lambda *a: {"synthetic": True})
    base = {"bindings": {"continuity_reviewer": {"connection_id": "a", "model": "model-a"},
                         "style_reviewer": {"connection_id": "b", "model": "model-b"}}}
    monkeypatch.setattr(jobs, "effective", lambda *_: copy.deepcopy(base))
    def binding(db, b):
        return (SimpleNamespace(id=b["connection_id"], provider="openai" if b["connection_id"] == "a" else "deepseek", generation=1),
                SimpleNamespace(model=b["model"], input_limit=64000, output_limit=8000, probes={}), "responses")
    monkeypatch.setattr(jobs, "get_binding", binding)
    monkeypatch.setattr(providers, "require_operation", lambda *a, **k: None)
    monkeypatch.setattr(capabilities, "manual", lambda *a: None)
    monkeypatch.setattr(settings, "snapshot", lambda *_: {})
    url = f"/api/v1/projects/{project}/scenes/{scene['id']}/event-effect-reviews"
    body = {"validation_id": "v", "derivative_run_id": "d", "parent_review_run_id": "p",
            "decision_id": "decision", "atom_hash": "b" * 64}
    monkeypatch.setattr(jobs, "get_binding", lambda db, b: (SimpleNamespace(id="g", provider="gemini", generation=1),
        SimpleNamespace(model=b["model"], input_limit=64000, output_limit=8000, probes={}), "interactions"))
    assert client.post(url, json=body).status_code == 409
    monkeypatch.setattr(jobs, "get_binding", binding)
    response = client.post(url, json=body)
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]
    assert len(response.json()["kind"]) <= jobs.Run.__table__.c.kind.type.length
    assert client.post(url, json=body).status_code == 409
    assert client.post(url, json={**body, "decision_id": "new-version", "atom_hash": "c" * 64}).status_code == 409
    class FakeAdapter:
        on_delta = None
        def count_tokens(self, *args): return 1
        def generate(self, model, family, instruction, payload, *args, **kwargs):
            item = json.loads(payload)["источники"]["event_effect_evidence"]
            output = {k: item[k] for k in ("snapshot_hash", "fact_hash", "proposal_hash", "effect_hash", "quote")}
            output.update(status="PASS", completeness="COMPLETE", reason="Подтверждено")
            return SimpleNamespace(model=model, response_id="test", usage={}, hops=[], text=json.dumps(output))
        def close(self): pass
    monkeypatch.setattr(jobs, "SessionLocal", factory)
    monkeypatch.setattr(jobs, "heartbeat", lambda *a, **k: nullcontext())
    monkeypatch.setattr(jobs, "adapter", lambda c: FakeAdapter())
    monkeypatch.setattr(capabilities, "generation_limits", lambda *a, **k: (64000, 8000))
    monkeypatch.setattr(capabilities, "observe", lambda *a: None)
    jobs.execute.run(run_id)
    jobs.execute.run(run_id)
    with factory.begin() as db:
        run = db.get(jobs.Run, run_id)
        assert run.status == "paused_review" and all(step["transport"] == "test" for step in run.steps)
        run.status, run.stage, run.steps, run.error = "queued", 0, [], None
    # Explicitly simulate provider identity solely to test the success path.
    monkeypatch.setattr(jobs, "OpenAIAdapter", FakeAdapter)
    jobs.execute.run(run_id)
    jobs.execute.run(run_id)
    with factory() as db:
        run = db.get(jobs.Run, run_id)
        assert run.status == "succeeded", run.error
        assert [step["role"] for step in run.steps] == ["effect_reviewer_a", "effect_reviewer_b"]
    with factory.begin() as db:
        run = db.get(jobs.Run, run_id)
        run.status = "paused_review"
        for index in range(2):
            revised = copy.deepcopy(run.source)
            revised["effect_review_context"]["decision_id"] = "version-" + str(index)
            db.add(jobs.Run(id=literature.uid(), project_id=project, scene_id=scene["id"],
                kind="effect_review", body_hash="test", status="paused_review", stage=0,
                source=revised, routing=copy.deepcopy(run.routing), instructions="", steps=[]))
    rejected = client.post(url, json={**body, "decision_id": "another-version", "atom_hash": "d" * 64})
    assert rejected.status_code == 409 and "трёх" in rejected.json()["detail"]


def test_effect_source_rejects_stale_unregistered_and_unmatched_atoms(monkeypatch):
    import pytest
    from fastapi import HTTPException
    from bookfactory import correction_snapshot_review, extraction_decisions

    quote = "Тим взял письмо."
    revision = SimpleNamespace(id="r", scene_id="s", text=quote)
    atom = {"quote": quote, "actor_entity_id": "tim", "action": "взял", "consequences": "known",
            "consequences_reason": "Передача", "timing": {"at": "10"},
            "contract": {"target_entity_id": "letter", "after": "Тим"}}
    decision = {"id": "d", "kind": "classify_event", "fact_id": "f", "payload": {"atoms": [atom]}}
    parent = {"snapshot_hash": "a" * 64}
    fact = {"subject_entity_id": "letter", "predicate": "holder", "value": "Тим", "quote": quote}
    snapshot = {"parent_snapshot_hash": parent["snapshot_hash"], "snapshot_hash": "b" * 64,
                "decisions": [decision], "effective_facts": [fact]}
    derivative = SimpleNamespace(project_id="p", scene_id="s", source={"correction_snapshot": snapshot})
    report = SimpleNamespace(project_id="p", scene_id="s", revision_id="r", coverage={"extraction_snapshot_v1": parent})
    class Rows:
        def all(self): return []
    class DB:
        def get(self, cls, key):
            return {"Revision": revision, "Validation": report, "Run": derivative}.get(cls.__name__)
        def scalars(self, *args): return Rows()
    context = {"validation_id": "v", "derivative_run_id": "dr", "parent_review_run_id": "pr",
               "decision_id": "d", "atom_hash": literature.manifest_hash(atom)}
    monkeypatch.setattr(literature, "scene", lambda *a: SimpleNamespace(revision_id="r"))
    monkeypatch.setattr(jobs, "scene_context", lambda *a: {"project_id": "p", "scene_id": "s", "scene_revision_id": "r", "text": quote, "world": {"frame": {}}})
    monkeypatch.setattr(jobs, "current_run_source", lambda *a: derivative.source)
    monkeypatch.setattr(correction_snapshot_review, "require", lambda *a: parent["snapshot_hash"])
    monkeypatch.setattr(corrected_span_coverage, "verify", lambda *a: {"synthetic": True})
    monkeypatch.setattr(extraction_decisions, "latest_scene_decisions", lambda *a: [decision])
    monkeypatch.setattr(action_contracts, "check_action_contract", lambda *a: ({"predicate": "holder"}, None))
    source, _ = event_effect_source.build(DB(), "p", "s", context)
    assert source["typed_fact"] == fact and source["event_effect_evidence"]["quote"] == quote
    from bookfactory.portable_effect_bundle import state_snapshot
    assert source["event_state_hash"] == literature.manifest_hash(state_snapshot("p", [], []))
    with pytest.raises(HTTPException):
        event_effect_source.build(DB(), "p", "s", {**context, "atom_hash": "0" * 64})
    monkeypatch.setattr(extraction_decisions, "latest_scene_decisions", lambda *a: [])
    with pytest.raises(HTTPException):
        event_effect_source.build(DB(), "p", "s", context)
