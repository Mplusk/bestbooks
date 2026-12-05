"""Synthetic provider records; span validator is isolated, no API calls."""

import copy
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import corrected_span_coverage, portable_effect_bundle
from bookfactory.action_contracts import check_action_contract
from bookfactory.literature import manifest_hash
from test_action_contracts import setup_case


def example(monkeypatch):
    proposal, revision, frame, entities, events = setup_case()
    revision.id, revision.scene_id = "r", "s"
    proposal.update(decision_id="decision", atom_hash="b" * 64)
    for entity in entities:
        entity.description, entity.aliases = "", []
    state = portable_effect_bundle.state_snapshot("p", entities, events)
    proof, reason = check_action_contract("p", proposal, revision, frame, entities, events)
    assert reason is None
    fact = {"subject_entity_id": "letter", "predicate": "holder", "value": "Тим", "quote": revision.text}
    snapshot = {"snapshot_hash": "a" * 64, "effective_facts": [fact]}
    source = {"scene_revision_id": "r", "scene_id": "s", "project_id": "p", "text": revision.text,
              "correction_snapshot": snapshot, "event_proposal": proposal, "typed_fact": fact,
              "world": {"frame": frame}, "event_state_hash": manifest_hash(state),
              "effect_review_context": {"validation_id": "v", "parent_review_run_id": "p1",
                                        "derivative_run_id": "d", "decision_id": "decision", "atom_hash": "b" * 64},
              "event_effect_evidence": {"snapshot_hash": snapshot["snapshot_hash"], "fact_hash": manifest_hash(fact),
                    "proposal_hash": manifest_hash(proposal), "effect_hash": manifest_hash(proof),
                    "quote": revision.text, "formal_proof": proof}}
    bindings, steps = {}, []
    for role, provider, model in (("effect_reviewer_a", "openai", "model-a"),
                                  ("effect_reviewer_b", "deepseek", "model-b")):
        bindings[role] = {"provider": provider, "model": model}
        output = {key: source["event_effect_evidence"][key] for key in
                  ("snapshot_hash", "fact_hash", "proposal_hash", "effect_hash", "quote")}
        output.update(status="PASS", completeness="COMPLETE", reason="Синтетический ответ")
        steps.append({"role": role, "status": "succeeded", "target_revision_id": "r",
                      "source_manifest_hash": manifest_hash(source), "provider": provider,
                      "model": model, "actual_model": model, "transport": "provider", "output": output})
    derivative = {"id": "d", "project_id": "p", "scene_id": "s", "kind": "correction_review",
                  "status": "succeeded", "source": {"correction_snapshot": snapshot},
                  "routing": {"bindings": {}}, "steps": [], "instructions": ""}
    effect = {"id": "e", "project_id": "p", "scene_id": "s", "kind": "effect_review",
              "status": "succeeded", "source": source, "routing": {"bindings": bindings},
              "steps": steps, "instructions": ""}
    monkeypatch.setattr(corrected_span_coverage, "verify", lambda *a: {"synthetic": True})
    return {"state": state, "derivative": derivative, "effect": effect}, revision.text


def test_frozen_real_formal_check_and_synthetic_model_bindings(monkeypatch):
    bundle, text = example(monkeypatch)
    assert portable_effect_bundle.verify(bundle, text)["status"] == "reviewed_complete"


def test_frozen_state_matches_reloaded_database_and_rejects_later_change(isolated_engine, monkeypatch):
    from sqlalchemy.orm import sessionmaker
    from bookfactory import literature
    from bookfactory.semantic import Entity, WorldEvent

    bundle, text = example(monkeypatch)
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    with factory.begin() as db:
        db.add(literature.Project(id="p", title="Синтетический проект", wizard_config={}))
        db.add_all(Entity(**row) for row in bundle["state"]["entities"])
        db.add_all(WorldEvent(**row) for row in bundle["state"]["events"])
    with factory() as db:
        assert portable_effect_bundle.verify_current(db, bundle, text)["status"] == "reviewed_complete"
    with factory.begin() as db:
        db.get(WorldEvent, "after").value = "другой"
    with factory() as db, pytest.raises(ValueError):
        portable_effect_bundle.verify_current(db, bundle, text)


@pytest.mark.parametrize("damage", ["state", "remap", "quote", "model", "transport", "missing", "world"])
def test_frozen_effect_evidence_rejects_tampering(monkeypatch, damage):
    original, text = example(monkeypatch)
    bad = copy.deepcopy(original)
    if damage == "state": bad["state"]["events"][0]["value"] = "подмена"
    if damage == "remap": bad["state"]["events"][0]["entity_id"] = "foreign"
    if damage == "quote": bad["effect"]["steps"][0]["output"]["quote"] = "подмена"
    if damage == "model": bad["effect"]["steps"][1]["actual_model"] = "model-a"
    if damage == "transport": bad["effect"]["steps"][0]["transport"] = "test"
    if damage == "missing": bad["effect"]["steps"].pop()
    if damage == "world": bad["effect"]["source"]["world"]["frame"]["layer"] = "dream"
    with pytest.raises(ValueError):
        portable_effect_bundle.verify(bad, text)
