"""Synthetic candidate evidence only: no model calls and no canon writes."""

import copy
import hashlib
import json
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import correction_snapshot
from bookfactory.literature import manifest_hash


def input_data():
    text = "Лиса заметила конверт. Лиса убрала конверт в сумку."
    rev = SimpleNamespace(id="r", scene_id="s", text=text, sha256=hashlib.sha256(text.encode()).hexdigest())
    raw = {"facts": [{"subject": "Лиса", "predicate": "scene_occurrence", "quote": "Лиса заметила конверт."}]}
    extractor = {"output": raw, "source_manifest_hash": "a" * 64, "target_revision_id": "r", "extraction": {"ids": ["f"], "rejected": []}}
    decision = {"id": "d", "project_id": "p", "scene_id": "s", "run_id": "run", "revision_id": "r", "kind": "classify_event", "fact_id": "f", "version": 1,
                "original_manifest_hash": "a" * 64, "original_output_hash": manifest_hash(raw),
                "evidence_snapshot": copy.deepcopy(raw["facts"][0]),
                "payload": {"atoms": [{"quote": "Лиса заметила конверт."}]}}
    quote = "Лиса убрала конверт в сумку."
    start = text.index(quote)
    issue = {"category": "EXTRACTION_OMISSION", "quote": quote, "start_offset": start,
             "end_offset": start + len(quote), "quote_sha256": hashlib.sha256(quote.encode()).hexdigest(),
             "reviewer_role": "continuity_reviewer", "span_id": "S1",
             "description": "Пропущено перемещение", "suggestion": "Отдельно проверить местонахождение"}
    return rev, "a" * 64, extractor, [decision], [issue]


def test_frozen_candidate_preserves_original_and_omissions_outside_original_quote():
    rev, source, extractor, decisions, omissions = input_data()
    snapshot = correction_snapshot.build("p", "s", "run", rev, source, extractor, decisions, omissions)
    stored = copy.deepcopy(snapshot)
    extractor["output"]["facts"][0]["predicate"] = "tampered"
    decisions[0]["payload"]["atoms"][0]["quote"] = "tampered"
    omissions[0]["quote"] = "tampered"
    assert snapshot == stored
    assert snapshot["status"] == "pending_review"
    assert snapshot["omissions"][0]["quote"] not in snapshot["original_output"]["facts"][0]["quote"]
    assert snapshot["snapshot_hash"] == manifest_hash({k: v for k, v in snapshot.items() if k != "snapshot_hash"})


def test_snapshot_roundtrip_retains_each_reviewer_for_the_same_omission():
    rev, source, extractor, decisions, omissions = input_data()
    second = copy.deepcopy(omissions[0])
    second["reviewer_role"] = "style_reviewer"
    omissions.append(second)
    snapshot = correction_snapshot.build("p", "s", "run", rev, source, extractor, decisions, omissions)
    restored = json.loads(json.dumps(snapshot, ensure_ascii=False))
    assert restored == snapshot
    assert [item["reviewer_role"] for item in restored["omissions"]] == [
        "continuity_reviewer", "style_reviewer"]
    assert manifest_hash(restored["omissions"][0]) != manifest_hash(restored["omissions"][1])
    assert restored["snapshot_hash"] == manifest_hash({k: v for k, v in restored.items() if k != "snapshot_hash"})


@pytest.mark.parametrize("mutation", ["revision", "quote", "offset", "id", "duplicate", "rejected", "run", "project"])
def test_scope_and_quote_corruption_are_rejected(mutation):
    rev, source, extractor, decisions, omissions = input_data()
    if mutation == "revision": decisions[0]["revision_id"] = "other"
    if mutation == "quote": omissions[0]["quote"] = "выдумка"
    if mutation == "offset": omissions[0]["start_offset"] += 1
    if mutation == "id": decisions[0]["fact_id"] = "other"
    if mutation == "duplicate": decisions.append(copy.deepcopy(decisions[0]))
    if mutation == "rejected": extractor["extraction"]["rejected"] = ["bad"]
    if mutation == "run": decisions[0]["run_id"] = "other"
    if mutation == "project": decisions[0]["project_id"] = "other"
    with pytest.raises(ValueError):
        correction_snapshot.build("p", "s", "run", rev, source, extractor, decisions, omissions)
