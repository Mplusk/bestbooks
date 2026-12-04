"""Synthetic provenance and rejection tests; no external API calls."""

import copy
import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import action_contracts, corrected_span_coverage, event_effect_review
from bookfactory.literature import manifest_hash


def scenario(monkeypatch):
    # These mocks isolate the event-review binding. Actual span and world-state
    # validators have their own tests; no test transport counts as a model call.
    proof = {"predicate": "holder", "before_event_id": "before", "after_event_id": "after"}
    monkeypatch.setattr(action_contracts, "check_action_contract", lambda *args: (proof, None))
    monkeypatch.setattr(corrected_span_coverage, "verify", lambda *args: {"status": "synthetic"})
    fact = {"subject_entity_id": "letter", "predicate": "holder", "value": "Тим", "quote": "Тим взял письмо."}
    proposal = {"quote": fact["quote"], "contract": {"target_entity_id": "letter", "after": "Тим"}}
    snapshot = {"snapshot_hash": "a" * 64, "effective_facts": [fact]}
    derivative = SimpleNamespace(project_id="p", scene_id="s", source={"correction_snapshot": snapshot})
    revision = SimpleNamespace(id="r", scene_id="s", text="Тим взял письмо.")
    evidence = {"snapshot_hash": snapshot["snapshot_hash"], "fact_hash": manifest_hash(fact),
                "proposal_hash": manifest_hash(proposal), "effect_hash": manifest_hash(proof),
                "quote": fact["quote"], "formal_proof": proof}
    source = {"scene_revision_id": "r", "scene_id": "s", "project_id": "p", "text": revision.text,
              "event_effect_evidence": copy.deepcopy(evidence), "correction_snapshot": copy.deepcopy(snapshot),
              "event_proposal": copy.deepcopy(proposal), "typed_fact": copy.deepcopy(fact)}
    bindings, steps = {}, []
    for role, provider, model in (("effect_reviewer_a", "openai", "model-a"),
                                  ("effect_reviewer_b", "deepseek", "model-b")):
        bindings[role] = {"provider": provider, "model": model}
        steps.append({"role": role, "status": "succeeded", "target_revision_id": "r",
            "source_manifest_hash": manifest_hash(source), "provider": provider, "model": model,
            "actual_model": model, "transport": "provider", "output": {
                **{k: evidence[k] for k in ("snapshot_hash", "fact_hash", "proposal_hash", "effect_hash", "quote")},
                "status": "PASS", "completeness": "COMPLETE", "reason": "Основано на цитате"}})
    run = SimpleNamespace(kind="effect_review", status="succeeded", project_id="p", scene_id="s",
                          source=source, routing={"bindings": bindings}, steps=steps)
    return revision, derivative, run, proposal


def test_bound_independent_reviews_return_a_qualified_result(monkeypatch):
    revision, derivative, run, proposal = scenario(monkeypatch)
    result = event_effect_review.verify(None, "p", revision, derivative, run, proposal, {}, [], [])
    assert result["status"] == "reviewed_complete" and result["limitations"]


@pytest.mark.parametrize("damage", ["quote", "hash", "unknown", "same_model", "test_transport", "google", "stale", "missing", "wrong_fact"])
def test_event_effects_never_pass_on_unproven_evidence(monkeypatch, damage):
    revision, derivative, run, proposal = scenario(monkeypatch)
    if damage == "quote": run.steps[1]["output"]["quote"] = "Подмена"
    if damage == "hash": run.steps[1]["output"]["effect_hash"] = "0" * 64
    if damage == "unknown": run.steps[1]["output"]["completeness"] = "UNKNOWN"
    if damage == "same_model": run.steps[1]["actual_model"] = "model-a"
    if damage == "test_transport": run.steps[1]["transport"] = "test"
    if damage == "google":
        run.steps[1]["provider"] = "gemini"
        run.routing["bindings"]["effect_reviewer_b"]["provider"] = "gemini"
    if damage == "stale": run.source["event_effect_evidence"]["proposal_hash"] = "0" * 64
    if damage == "missing": run.steps.pop()
    if damage == "wrong_fact": derivative.source["correction_snapshot"]["effective_facts"][0]["value"] = "Соня"
    with pytest.raises(HTTPException):
        event_effect_review.verify(None, "p", revision, derivative, run, proposal, {}, [], [])


def test_formal_conflict_blocks_even_two_positive_reviews(monkeypatch):
    revision, derivative, run, proposal = scenario(monkeypatch)
    monkeypatch.setattr(action_contracts, "check_action_contract", lambda *args: (None, "action_contract_state"))
    with pytest.raises(HTTPException):
        event_effect_review.verify(None, "p", revision, derivative, run, proposal, {}, [], [])
