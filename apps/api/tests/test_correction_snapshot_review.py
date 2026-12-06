"""Synthetic provider records exercise rejection; no remote calls are made."""

import copy
import hashlib
import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory.correction_snapshot_review import require, verify
from bookfactory.literature import manifest_hash


def scenario():
    text = "Тим нашёл письмо."
    revision = SimpleNamespace(id="r", scene_id="s", text=text, sha256=hashlib.sha256(text.encode()).hexdigest())
    omission = {"quote": text, "start_offset": 0, "end_offset": len(text),
                "quote_sha256": hashlib.sha256(text.encode()).hexdigest()}
    snapshot = {"method": "extraction-candidate-v1", "status": "pending_review",
                "project_id": "p", "scene_id": "s", "review_run_id": "old", "origin_run_id": "old",
                "revision_id": "r", "revision_sha256": hashlib.sha256(text.encode()).hexdigest(),
                "source_manifest_hash": "a" * 64, "original_output": {"facts": []},
                "original_output_hash": manifest_hash({"facts": []}), "decisions": [], "omissions": [omission]}
    snapshot["snapshot_hash"] = manifest_hash(snapshot)
    source = {"scene_revision_id": "r", "correction_snapshot": copy.deepcopy(snapshot)}
    steps = []
    bindings = {}
    for role, provider, model in (("snapshot_reviewer_a", "openai", "model-a"),
                                  ("snapshot_reviewer_b", "deepseek", "model-b")):
        bindings[role] = {"provider": provider, "model": model}
        steps.append({"role": role, "status": "succeeded", "target_revision_id": "r",
                      "source_manifest_hash": manifest_hash(source), "provider": provider,
                      "model": model, "actual_model": model, "transport": "provider",
                      "output": {"snapshot_hash": snapshot["snapshot_hash"], "items": [
                          {"item_hash": manifest_hash(omission), "quote": text,
                           "status": "PASS", "reason": "Подтверждено цитатой"}]}})
    return SimpleNamespace(project_id="p", scene_id="s", kind="correction_review", status="succeeded",
                           source=source, steps=steps, routing={"bindings": bindings}), snapshot, revision


def test_snapshot_reviews_are_bound_to_actual_models_and_exact_source():
    run, snapshot, revision = scenario()
    assert verify(run, snapshot, revision, "a" * 64) == snapshot["snapshot_hash"]


@pytest.mark.parametrize("damage", ["snapshot", "source", "revision", "baseline", "transport",
                                    "same_model", "route", "review_hash", "quote", "item", "status", "future"])
def test_rejects_stale_or_forged_snapshot_review(damage):
    run, snapshot, revision = scenario()
    baseline = "a" * 64
    if damage == "snapshot": snapshot["omissions"][0]["quote"] = "подмена"
    if damage == "source": run.source["correction_snapshot"]["status"] = "changed"
    if damage == "revision": revision.text += " Позже."
    if damage == "baseline": baseline = "b" * 64
    if damage == "transport": run.steps[0]["transport"] = "test"
    if damage == "same_model": run.steps[1]["actual_model"] = "model-a"
    if damage == "route": run.steps[0]["model"] = "wrong"
    if damage == "review_hash": run.steps[0]["output"]["snapshot_hash"] = "0" * 64
    if damage == "quote": run.steps[0]["output"]["items"][0]["quote"] = "подмена"
    if damage == "item": run.steps[0]["output"]["items"][0]["item_hash"] = "0" * 64
    if damage == "status": run.steps[0]["output"]["items"][0]["status"] = "INCONCLUSIVE"
    if damage == "future": run.status = "running"
    with pytest.raises(HTTPException):
        verify(run, snapshot, revision, baseline)


def bound_scenario():
    run, snapshot, revision = scenario()
    original_source = {"scene_revision_id": revision.id, "text": revision.text}
    snapshot["source_manifest_hash"] = manifest_hash(original_source)
    snapshot["snapshot_hash"] = manifest_hash({k: v for k, v in snapshot.items() if k != "snapshot_hash"})
    run.source["correction_snapshot"] = copy.deepcopy(snapshot)
    for step in run.steps:
        step["source_manifest_hash"] = manifest_hash(run.source)
        step["output"]["snapshot_hash"] = snapshot["snapshot_hash"]
    coverage = {"source_manifest_hash": snapshot["source_manifest_hash"], "extraction_snapshot_v1": snapshot}
    report = SimpleNamespace(id="v", coverage=coverage)
    original = SimpleNamespace(id="old", project_id="p", scene_id="s", source=original_source, steps=[
        {"role": "extractor", "status": "succeeded", "target_revision_id": "r",
         "source_manifest_hash": manifest_hash(original_source), "output": {"facts": []}, "extraction": {"ids": []}},
        {"role": "final_validate", "output": {"id": "v", "coverage": coverage}},
    ])
    snapshot["original_fact_ids"] = []
    # This field is part of the frozen snapshot, so update all bound hashes.
    snapshot["snapshot_hash"] = manifest_hash({k: v for k, v in snapshot.items() if k != "snapshot_hash"})
    run.source["correction_snapshot"] = copy.deepcopy(snapshot)
    for step in run.steps:
        step["source_manifest_hash"] = manifest_hash(run.source)
        step["output"]["snapshot_hash"] = snapshot["snapshot_hash"]
    class DB:
        def get(self, cls, key):
            return {"old": original, "new": run}.get(key)
    return DB(), run, snapshot, revision, report, original


def test_review_must_reference_the_original_validation_and_extractor():
    db, run, snapshot, revision, report, original = bound_scenario()
    assert require(db, "p", "s", revision, report, "new") == snapshot["snapshot_hash"]


@pytest.mark.parametrize("damage", ["project", "scene", "original_output", "original_ids", "origin", "report", "missing_review"])
def test_review_rejects_foreign_or_inconsistent_source_records(damage):
    db, run, snapshot, revision, report, original = bound_scenario()
    review_id = "new"
    if damage == "project": original.project_id = "other"
    if damage == "scene": original.scene_id = "other"
    if damage == "original_output": original.steps[0]["output"] = {"facts": ["changed"]}
    if damage == "original_ids": original.steps[0]["extraction"]["ids"] = ["changed"]
    if damage == "origin": snapshot["origin_run_id"] = "other"
    if damage == "report": original.steps[1]["output"]["id"] = "other"
    if damage == "missing_review": review_id = None
    with pytest.raises(HTTPException):
        require(db, "p", "s", revision, report, review_id)
