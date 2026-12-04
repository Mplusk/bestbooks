"""Synthetic provider records: these tests do not contact any model."""

import copy
import hashlib
import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory.corrected_span_coverage import METHOD, build_effective_snapshot, verify
from bookfactory.fact_span_coverage import METHOD as SPAN_METHOD, manifest, spans
from bookfactory.literature import manifest_hash


def scenario():
    revision, candidate, _ = build_input()
    text = revision.text
    snapshot = build_effective_snapshot(candidate, revision)
    facts = snapshot["effective_facts"]
    source = {"project_id": "p", "scene_id": "s", "scene_revision_id": "r", "text": text,
              "correction_snapshot": snapshot, "corrected_span_method": METHOD}
    bindings, steps = {}, []
    for role, provider, model in (("snapshot_reviewer_a", "openai", "model-a"),
                                  ("snapshot_reviewer_b", "deepseek", "model-b")):
        bindings[role] = {"provider": provider, "model": model}
        steps.append({"role": role, "status": "succeeded", "target_revision_id": "r",
            "source_manifest_hash": manifest_hash(source), "provider": provider, "model": model,
            "actual_model": model, "transport": "provider", "extraction_span_method": SPAN_METHOD,
            "extraction_span_manifest": manifest(text), "output": {"snapshot_hash": snapshot["snapshot_hash"],
                "effective_facts_hash": manifest_hash(facts), "effective_fact_assessments": [
                    {"item_hash": manifest_hash(fact), "quote": fact["quote"], "status": "PASS", "reason": "Подтверждено"} for fact in facts],
                "extraction_span_assessments": [{"span_id": spans(text)[0]["id"], "status": "COVERED",
                    "reason": "Факт сохранён", "extracted_quotes": [facts[-1]["quote"]], "omissions": []}]}})
    run = SimpleNamespace(project_id="p", scene_id="s", kind="correction_review", status="succeeded", source=source,
                          steps=steps, routing={"bindings": bindings})
    return run, snapshot, revision


def test_frozen_two_model_coverage_contract():
    run, snapshot, revision = scenario()
    result = verify(run, snapshot, revision)
    assert result["snapshot_hash"] == snapshot["snapshot_hash"]
    assert result["span_coverage"]["span_count"] == 1


@pytest.mark.parametrize("damage", ["snapshot", "facts", "missing_span", "invented_quote", "transport",
                                     "same_model", "provider", "assessment", "revision", "running"])
def test_incomplete_or_forged_evidence_never_passes(damage):
    run, snapshot, revision = scenario()
    if damage == "snapshot": snapshot["effective_facts"][0]["value"] = "другое"
    if damage == "facts": run.steps[0]["output"]["effective_facts_hash"] = "0" * 64
    if damage == "missing_span": run.steps[0]["output"]["extraction_span_assessments"] = []
    if damage == "invented_quote": run.steps[0]["output"]["extraction_span_assessments"][0]["extracted_quotes"] = ["Выдумка"]
    if damage == "transport": run.steps[0]["transport"] = "test"
    if damage == "same_model": run.steps[1]["actual_model"] = "model-a"
    if damage == "provider": run.routing["bindings"]["snapshot_reviewer_a"]["provider"] = "gemini"
    if damage == "assessment": run.steps[1]["output"]["effective_fact_assessments"][0]["status"] = "FAIL"
    if damage == "revision": revision.text += " Позже."
    if damage == "running": run.status = "running"
    with pytest.raises(HTTPException):
        verify(run, snapshot, revision)


def test_current_snapshot_without_typed_effective_facts_fails_closed():
    run, snapshot, revision = scenario()
    del snapshot["effective_facts"]
    snapshot["snapshot_hash"] = manifest_hash({k: v for k, v in snapshot.items() if k != "snapshot_hash"})
    with pytest.raises(HTTPException):
        verify(run, snapshot, revision)


def build_input():
    from bookfactory.correction_snapshot import build
    from test_correction_snapshot import input_data
    rev, source, extractor, decisions, omissions = input_data()
    decisions[0]["kind"] = "correct_assertion"
    decisions[0]["payload"] = {"corrections": [{"subject_entity_id": "fox", "predicate": "location",
        "value": "почта", "quote": "Лиса заметила конверт."}]}
    snapshot = build("p", "s", "run", rev, source, extractor, decisions, [])
    return rev, snapshot, omissions


def test_effective_snapshot_preserves_raw_and_binds_typed_atom():
    revision, source, _ = build_input()
    before = copy.deepcopy(source)
    result = build_effective_snapshot(source, revision)
    assert source == before
    assert result["parent_snapshot_hash"] == source["snapshot_hash"]
    assert result["effective_facts"][0] == source["original_output"]["facts"][0]
    corrected = result["effective_facts"][1]
    atom = source["decisions"][0]["payload"]["corrections"][0]
    assert corrected["provenance_atom"] == atom and corrected["provenance_atom_hash"] == manifest_hash(atom)
    assert revision.text[corrected["start_offset"]:corrected["end_offset"]] == corrected["quote"]
    assert result["status"] == "pending_review"


def test_classified_event_prepares_typed_transition_without_approving_it():
    revision, source, _ = build_input()
    decision = source["decisions"][0]
    decision["kind"] = "classify_event"
    atom = {"quote": "Лиса заметила конверт.", "action": "взяла", "actor_entity_id": "fox",
            "consequences": "known", "timing": {"at": "10"},
            "contract": {"kind": "holder_transition", "target_entity_id": "letter",
                         "before": "никто", "after": "Лиса", "effects_complete": True}}
    decision["payload"] = {"atoms": [atom]}
    source["snapshot_hash"] = manifest_hash({k: v for k, v in source.items() if k != "snapshot_hash"})
    result = build_effective_snapshot(source, revision)
    fact = result["effective_facts"][-1]
    assert (fact["subject_entity_id"], fact["predicate"], fact["value"]) == ("letter", "holder", "Лиса")
    assert fact["provenance_atom"] == atom and fact["provenance_atom_hash"] == manifest_hash(atom)
    assert result["status"] == "pending_review"
    atom["consequences"] = "unknown"
    source["snapshot_hash"] = manifest_hash({k: v for k, v in source.items() if k != "snapshot_hash"})
    with pytest.raises(ValueError):
        build_effective_snapshot(source, revision)


def test_omission_requires_explicit_typed_proposal_bound_to_exact_quote():
    revision, source, omissions = build_input()
    source["omissions"] = omissions
    source["snapshot_hash"] = manifest_hash({k: v for k, v in source.items() if k != "snapshot_hash"})
    with pytest.raises(ValueError):
        build_effective_snapshot(source, revision)
    proposal = {"source_omission_hash": manifest_hash(omissions[0]), "subject_entity_id": "letter",
                "predicate": "location", "value": "сумка", "quote": omissions[0]["quote"]}
    result = build_effective_snapshot(source, revision, [proposal])
    assert result["effective_facts"][-1]["source_omission_hash"] == manifest_hash(omissions[0])
    assert result["status"] == "pending_review"
    proposal["timing"] = {"at": "101", "calendar_id": "story", "layer": "reality",
        "justification": "Во время события", "quote": omissions[0]["quote"],
        "start_offset": omissions[0]["start_offset"], "end_offset": omissions[0]["end_offset"],
        "quote_sha256": omissions[0]["quote_sha256"]}
    assert build_effective_snapshot(source, revision, [proposal])["effective_facts"][-1]["timing"] == proposal["timing"]
    proposal["timing"]["quote_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        build_effective_snapshot(source, revision, [proposal])
    proposal.pop("timing")
    proposal["quote"] = "подмена"
    with pytest.raises(ValueError):
        build_effective_snapshot(source, revision, [proposal])


def test_identical_reviewer_omissions_share_one_fact_and_preserve_both_sources():
    import copy
    revision, source, omissions = build_input()
    first = copy.deepcopy(omissions[0])
    second = {**copy.deepcopy(first), "reviewer_role": "style_reviewer"}
    assert manifest_hash(first) != manifest_hash(second)
    source["omissions"] = [first, second]
    source["snapshot_hash"] = manifest_hash({k: v for k, v in source.items() if k != "snapshot_hash"})
    typed = {"subject_entity_id": "letter", "predicate": "location", "value": "сумка", "quote": first["quote"]}
    proposals = [{**typed, "source_omission_hash": manifest_hash(item)} for item in (first, second)]
    result = build_effective_snapshot(source, revision, proposals)
    facts = [fact for fact in result["effective_facts"] if fact.get("source_omission_hash")]
    assert len(facts) == 1
    assert facts[0]["supporting_omission_hashes"] == sorted(manifest_hash(item) for item in (first, second))
    assert sorted(facts[0]["supporting_omission_proposals"], key=lambda item: item["source_omission_hash"]) == sorted(proposals, key=lambda item: item["source_omission_hash"])
    assert result["effective_omission_proposals"] == proposals

    timing = {"at": "101", "calendar_id": "story", "layer": "reality",
              "justification": "Первый довод", "quote": first["quote"],
              "start_offset": first["start_offset"], "end_offset": first["end_offset"],
              "quote_sha256": first["quote_sha256"]}
    proposals[0]["timing"] = copy.deepcopy(timing)
    proposals[1]["timing"] = {**timing, "justification": "Другой довод"}
    facts = [fact for fact in build_effective_snapshot(source, revision, proposals)["effective_facts"]
             if fact.get("source_omission_hash")]
    assert len(facts) == 1
    assert {item["timing"]["justification"] for item in facts[0]["supporting_omission_proposals"]} == {"Первый довод", "Другой довод"}
    proposals[1]["timing"]["at"] = "102"
    facts = [fact for fact in build_effective_snapshot(source, revision, proposals)["effective_facts"]
             if fact.get("source_omission_hash")]
    assert len(facts) == 2
    proposals[1]["timing"]["at"] = "101"

    # Conflicting facts must remain separate for independent review.
    proposals[1]["value"] = "стол"
    result = build_effective_snapshot(source, revision, proposals)
    facts = [fact for fact in result["effective_facts"] if fact.get("source_omission_hash")]
    assert len(facts) == 2
    assert all("supporting_omission_hashes" not in fact for fact in facts)


@pytest.mark.parametrize("damage", ["omission", "fact", "quote", "project", "output", "revision"])
def test_effective_snapshot_rejects_unproven_corrections(damage):
    revision, source, omissions = build_input()
    if damage == "omission": source["omissions"] = omissions
    if damage == "fact": source["decisions"][0]["fact_id"] = "other"
    if damage == "quote": source["decisions"][0]["payload"]["corrections"][0]["quote"] = "выдумка"
    if damage == "project": source["decisions"][0]["project_id"] = "other"
    if damage == "output": source["original_output"]["facts"][0]["subject"] = "подмена"
    if damage == "revision": revision.text += " Позже."
    if damage != "revision": source["snapshot_hash"] = manifest_hash({k: v for k, v in source.items() if k != "snapshot_hash"})
    with pytest.raises(ValueError):
        build_effective_snapshot(source, revision)
