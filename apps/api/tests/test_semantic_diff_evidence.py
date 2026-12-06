"""Synthetic records only: no real model or external transport is invoked."""

import copy
from types import SimpleNamespace

import pytest

from bookfactory.literature import digest, manifest_hash
from bookfactory.semantic_diff_evidence import ROLES, build_source, request_commitments, verify
from bookfactory import semantic_diff_evidence as semantic_module
from bookfactory import literature
from semantic_test_identity import permit_test_identities

def permit_synthetic(monkeypatch):
    permit_test_identities(monkeypatch)
    monkeypatch.setattr(semantic_module, 'scene_step_identity', literature.scene_step_identity)
    monkeypatch.setattr(semantic_module, 'distinct_scene_reviewers', literature.distinct_scene_reviewers)


def revision(id, text, parent=None, scene="s"):
    return SimpleNamespace(id=id, scene_id=scene, text=text, parent_id=parent, sha256=digest(text))


def fixture():
    before = revision("before", "Тим решил уйти.")
    after = revision("after", "Тим ушёл.", "before")
    context = {"project_id": "p", "scene_id": "s", "scene_revision_id": "after", "text": after.text,
               "canon": [{"subject": "Тим", "value": "персонаж"}]}
    source = build_source("p", "s", None, before, after, "after", context)
    change = {"kind": "changed", "before": {"quote": before.text, "start": 0, "end": len(before.text)},
              "after": {"quote": after.text, "start": 0, "end": len(after.text)}, "description": "Намерение стало событием"}
    output = {"source_hash": manifest_hash(source), "verdict": "changes_detected", "changes": [change], "reason": "Сверка цитат"}
    hashes = request_commitments(source)
    steps = [{"role": role, "status": "succeeded", "provider": provider, "model": model, "actual_model": model,
              "transport": "test", "target_revision_id": "after", "source_manifest_hash": manifest_hash(source),
              **{key: hashes[key] for key in ("source_hash", "prompt_sha256", "schema_sha256")},
              "output": copy.deepcopy(output)} for role, provider, model in zip(ROLES, ("ollama", "deepseek"), ("a", "b"))]
    bindings = {r: {"provider": s["provider"], "model": s["model"]} for r, s in zip(ROLES, steps)}
    run = SimpleNamespace(kind="semantic_diff_review", status="succeeded", error=None, project_id="p", scene_id="s",
                          source=source, steps=steps, routing={"bindings": bindings})
    return before, after, context, run


def check(before, after, context, run):
    return verify(run, "p", "s", None, before, after, "after", context)


def test_synthetic_two_model_observations_never_authorize_reuse(monkeypatch):
    permit_synthetic(monkeypatch)
    before, after, context, run = fixture()
    original = copy.deepcopy(run.source)
    result = check(before, after, context, run)
    assert result["status"] == "changes_detected" and len(result["responses"]) == 2
    assert result["can_reuse_checks"] is False and result["canonical"] is False
    assert run.source == original


def test_disagreement_and_empty_findings_do_not_prove_semantic_equivalence(monkeypatch):
    permit_synthetic(monkeypatch)
    before, after, context, run = fixture()
    run.steps[1]["output"].update(verdict="no_change_detected", changes=[])
    assert check(before, after, context, run)["status"] == "inconclusive"
    run.steps[0]["output"].update(verdict="no_change_detected", changes=[])
    result = check(before, after, context, run)
    assert result["status"] == "no_change_detected" and not result["can_reuse_checks"]


@pytest.mark.parametrize("damage", ["quote", "offset", "source_hash", "head", "scope", "context", "normalized_only"])
def test_forged_source_or_quotation_rejected(damage, monkeypatch):
    permit_synthetic(monkeypatch)
    before, after, context, run = fixture()
    if damage == "quote": run.steps[0]["output"]["changes"][0]["before"]["quote"] = "не существовало"
    if damage == "offset": run.steps[0]["output"]["changes"][0]["before"]["start"] = 1
    if damage == "source_hash": run.steps[0]["output"]["source_hash"] = "0" * 64
    if damage == "head": after.parent_id = "other"
    if damage == "scope": before.scene_id = "foreign"
    if damage == "context": context["canon"] = []
    if damage == "normalized_only":
        after.text = after.text.replace("ё", "е\u0308")
        assert after.sha256 == digest(after.text)
        context["text"] = after.text
    with pytest.raises(ValueError):
        check(before, after, context, run)


@pytest.mark.parametrize("damage", ["same_model", "google", "test", "model", "unknown", "fallback", "duplicate_role", "payload", "prompt", "schema"])
def test_untrusted_or_nonindependent_response_rejected(damage, monkeypatch):
    if damage != 'test': permit_synthetic(monkeypatch)
    before, after, context, run = fixture()
    if damage == "same_model":
        run.steps[1].update(provider="ollama", model="a", actual_model="a")
        run.routing["bindings"][ROLES[1]] = {"provider": "ollama", "model": "a"}
    if damage == "google":
        run.steps[1].update(provider="gemini", model="google", actual_model="google")
        run.routing["bindings"][ROLES[1]] = {"provider": "gemini", "model": "google"}
    if damage == "test": run.steps[0]["transport"] = "test"
    if damage == "model": run.steps[0]["model"] = "different"
    if damage == "unknown": run.error = "unknown_remote_outcome"
    if damage == "fallback": run.steps[0]["fallback_index"] = 0
    if damage == "duplicate_role": run.steps[1]["role"] = ROLES[0]
    if damage == "payload": run.steps[0]["source_hash"] = "0" * 64
    if damage == "prompt": run.steps[0]["prompt_sha256"] = "0" * 64
    if damage == "schema": run.steps[0]["schema_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        check(before, after, context, run)


def test_ambiguous_evidence_is_rejected_even_with_matching_offsets():
    before = revision("before", "да и да")
    after = revision("after", "да", "before")
    context = {"project_id":"p", "scene_id":"s", "scene_revision_id":"after", "text":"да"}
    assert build_source("p", "s", None, before, after, "after", context)["before_text"] == "да и да"
    from bookfactory.semantic_diff_evidence import _span
    with pytest.raises(ValueError): _span({"quote":"да", "start":0, "end":2}, before.text)
