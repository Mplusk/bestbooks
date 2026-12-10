"""Synthetic model results only; no external AI calls."""
from types import SimpleNamespace

import pytest
from bookfactory import jobs, literature, lqe_independent, lqe_quality
from bookfactory.lqe_metrics import KEYS


def test_independent_literary_evidence_is_current_and_separate():
    source = {"text": "Кот нашёл письмо.", "scene_revision_id": "revision"}
    review = {"coverage": [{"criterion": key, "status": "CHECKED", "quote": source["text"], "reason": "Да"} for key in KEYS],
              "findings": [], "spelling": "CLEAR", "punctuation": "CLEAR", "contradictions": "CLEAR"}
    quality = lqe_quality.assess(source["text"], review, {})
    first = {"role": "quality", "status": "succeeded", "target_revision_id": "revision",
             "source_manifest_hash": literature.manifest_hash(source), "output": review,
             "provider": "openai", "model": "one", "actual_model": "one", "quality": quality}
    second = {"role": "quality_verifier", "status": "succeeded", "provider": "gemini", "model": "two", "actual_model": "two", "output": review,
              "independent_review_method": lqe_independent.BLIND_REVIEW_METHOD}
    routing = {"quality_verifier_method": lqe_independent.BLIND_REVIEW_METHOD, "bindings": {"quality": {"provider": "openai", "model": "one"}, "quality_verifier": {"provider": "gemini", "model": "two"}}}
    run = SimpleNamespace(steps=[first, second], source=source, routing=routing)
    primary, score, independent = lqe_independent.assess(run, second)
    assert primary == first and score == independent == quality
    with pytest.raises(ValueError, match="устаревшей методике"):
        lqe_independent.assess(SimpleNamespace(steps=[first, second], source=source, routing={"bindings": routing["bindings"]}), second)
    with pytest.raises(ValueError, match="устаревшей методике"):
        lqe_independent.assess(run, {k: v for k, v in second.items() if k != "independent_review_method"})
    with pytest.raises(ValueError):
        lqe_independent.assess(run, {**second, "provider": "openai", "actual_model": "one"})
    with pytest.raises(ValueError):
        lqe_independent.assess(run, {**second, "actual_model": None})
    with pytest.raises(ValueError):
        lqe_independent.assess(run, {**second, "actual_model": "MODELS/One"})
    assert jobs.quality_identity_overlap({"model": "models/Shared"}, {"model": "shared"})
    writer = {"role": "writer", "status": "succeeded", "provider": "gemini", "actual_model": "one"}
    with pytest.raises(ValueError):
        lqe_independent.assess(SimpleNamespace(steps=[writer, first, second], source=source, routing=routing), second)
    source_with_unknown_model = {**source, "provider": "openai"}
    first_with_context = {**first, "source_manifest_hash": literature.manifest_hash(source_with_unknown_model)}
    with pytest.raises(ValueError):
        lqe_independent.assess(SimpleNamespace(steps=[first_with_context, second], source=source_with_unknown_model, routing=routing), second)
    with pytest.raises(ValueError):
        lqe_independent.assess(SimpleNamespace(steps=[{**first, "target_revision_id": "old"}, second], source=source, routing=routing), second)
    changed = {**review, "coverage": [{**c, "status": "NOT_APPLICABLE", "quote": ""} if c["criterion"] == "dialogue" else c for c in review["coverage"]]}
    with pytest.raises(ValueError):
        lqe_independent.assess(run, {**second, "output": changed})
    # In explicit autopilot_ignore_minor_warnings mode, dialogue CHECKED vs NOT_APPLICABLE is accepted,
    # while INCOMPLETE or disagreement on other criteria (e.g., plot) still fails closed.
    auto_routing = {**routing, "configuration": {"policies": {"values": {"autopilot_ignore_minor_warnings": True}}}}
    auto_first = {**first, "quality": lqe_quality.assess(source["text"], review, {"autopilot_ignore_minor_warnings": True})}
    auto_run = SimpleNamespace(steps=[auto_first, second], source=source, routing=auto_routing)
    _, _, auto_second = lqe_independent.assess(auto_run, {**second, "output": changed})
    assert auto_second["blockers"] == []
    incomplete_dialogue = {**review, "coverage": [{**c, "status": "INCOMPLETE", "quote": ""} if c["criterion"] == "dialogue" else c for c in review["coverage"]]}
    with pytest.raises(ValueError):
        lqe_independent.assess(auto_run, {**second, "output": incomplete_dialogue})


def test_comparison_requires_another_model_for_ai_edit_but_accepts_author_edit(monkeypatch):
    from bookfactory import lqe_edits
    edit = {"role": "author_proposal", "regression": {"previous_revision_id": "a", "baseline_revision_id": "a", "comparisons": []},
            "candidate": "new", "targets": [], "labels": {"regression_previous": "A"}, "target_quotes": []}
    monkeypatch.setattr(lqe_edits, "editor_step", lambda run: edit)
    monkeypatch.setattr(lqe_edits, "policy", lambda run: {})
    monkeypatch.setattr(lqe_edits, "lineage", lambda db, run: {"a": "old"})
    monkeypatch.setattr(lqe_edits, "evaluate_pinned_pair", lambda *a, **k: {"status": "PASS", "reasons": []})
    run = SimpleNamespace(steps=[], source={"text": "old"})
    record = {"role": "regression_previous", "provider": "openai", "model": "m", "actual_model": "m", "output": {"targets": []}}
    assert lqe_edits.compare(None, run, record)["status"] == "PASS"
    edit.update(role="editor", provider="openai", actual_model="m")
    assert lqe_edits.compare(None, run, record)["status"] == "REVIEW"
    edit.update(actual_model="different")
    assert lqe_edits.compare(None, run, record)["status"] == "PASS"
