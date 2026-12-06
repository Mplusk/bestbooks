"""Synthetic responses only, no external model or provider calls."""
import json
import copy
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import chapter_audits
from test_lqe_chapters import client, setup  # noqa: F401


@pytest.mark.parametrize("response", [
    '{"sensitive_test_marker": "private text"}',
    '{"malformed": ',
])
def test_received_invalid_chapter_output_is_not_unknown_remote_outcome(client, monkeypatch, response):  # noqa: F811
    _, path, _, _, raw, _, _ = setup(client, monkeypatch)
    calls = []

    class Transport:
        def count_tokens(self, *_): return 100
        def generate(self, model, family, system, payload, limit, schema):
            calls.append(model)
            return SimpleNamespace(text=response, model="resolved-" + model, response_id="response")
        def close(self): pass

    monkeypatch.setattr(chapter_audits, "adapter", lambda _: Transport())
    run = client.post(path).json()["id"]
    chapter_audits.audit_chapter.run(run)
    report = client.get(path).json()["reports"][0]
    assert report["status"] == "paused_provider"
    assert report["error"] == "invalid_structured_output"
    assert report.get("report") is None
    assert "private text" not in json.dumps(report)
    assert calls == ["m"]

    # A new explicitly queued task with valid output still advances normally.
    response = json.dumps(raw)
    run = client.post(path).json()["id"]
    chapter_audits.audit_chapter.run(run)
    chapter_audits.audit_chapter.run(run)
    report = client.get(path).json()["reports"][0]
    assert report["status"] == "PASS"
    assert calls == ["m", "m", "v"]


def test_invalid_second_response_keeps_first_assessment(client, monkeypatch):  # noqa: F811
    _, path, _, _, raw, _, _ = setup(client, monkeypatch)
    calls = []

    class Transport:
        def count_tokens(self, *_): return 100
        def generate(self, model, family, system, payload, limit, schema):
            calls.append(model)
            return SimpleNamespace(text=json.dumps(raw) if model == "m" else "{}",
                                   model="resolved-" + model, response_id="response")
        def close(self): pass

    monkeypatch.setattr(chapter_audits, "adapter", lambda _: Transport())
    run = client.post(path).json()["id"]
    chapter_audits.audit_chapter.run(run)
    chapter_audits.audit_chapter.run(run)
    report = client.get(path).json()["reports"][0]
    assert report["status"] == "paused_provider" and report["error"] == "invalid_structured_output"
    assert report["primary_status"] == "PASS" and report["report"]["output"]["transitions"] == raw["transitions"]
    assert calls == ["m", "v"]


def test_ollama_glm_chapter_gets_thinking_budget_without_overriding_explicit_limit(client, monkeypatch):  # noqa: F811
    from bookfactory import providers

    _, path, _, _, raw, _, _ = setup(client, monkeypatch)
    requested = {"limit": None}
    monkeypatch.setattr(providers, "effective", lambda *_: {
        "preset": "custom", "version": 1,
        "bindings": {
            "style_reviewer": {"model": "deepseek-v4-pro", "connection_id": "c"},
            "continuity_reviewer": {"model": "glm-5.3", "connection_id": "c", "output_limit": requested["limit"]},
        },
    })
    binding = (SimpleNamespace(generation=1, provider="ollama"),
               SimpleNamespace(input_limit=64000, output_limit=None, probes={}), "chatCompletions")
    monkeypatch.setattr(providers, "get_binding", lambda *_: binding)
    monkeypatch.setattr(chapter_audits, "get_binding", lambda *_: binding)
    calls = []
    efforts = []

    class Transport:
        def count_tokens(self, *_): return 100
        def generate(self, model, family, system, payload, limit, schema):
            calls.append((model, limit))
            efforts.append(getattr(self, "structured_glm_reasoning_effort", None))
            output = copy.deepcopy(raw)
            passages = json.loads(payload).get("passage_catalog", [])
            if passages:
                ids = {x["text"]: x["id"] for x in passages}
                for item in output["coverage"] + output["findings"]:
                    item["quote"] = ids[item["quote"]]
                for item in output["transitions"]:
                    item["left_quote"] = ids[item["left_quote"]]
                    item["right_quote"] = ids[item["right_quote"]]
            return SimpleNamespace(text=json.dumps(output), model=model, response_id="fixture")
        def close(self): pass

    monkeypatch.setattr(chapter_audits, "adapter", lambda _: Transport())
    run = client.post(path).json()["id"]
    chapter_audits.audit_chapter.run(run)
    chapter_audits.audit_chapter.run(run)
    assert calls[-1] == ("glm-5.3", 64000)
    assert efforts[-2:] == [None, "high"]
    with client.factory() as db:
        audit = db.get(chapter_audits.ChapterAudit, run)
        assert audit.verification_binding["reasoning_effort"] == "high"
        from bookfactory import lqe_chapters
        assert lqe_chapters.ensure_current(db, audit)
        saved_report = copy.deepcopy(audit.verification_report)
        without_evidence = copy.deepcopy(saved_report)
        without_evidence["output"].pop("_passage_method")
        audit.verification_report = without_evidence
        assert not lqe_chapters.ensure_current(db, audit)
        audit.verification_report = saved_report
        audit.verification_binding = {k: v for k, v in audit.verification_binding.items() if k != "reasoning_effort"}
        from fastapi import HTTPException
        with pytest.raises(HTTPException):
            lqe_chapters.current_manifest(db, audit)

    binding[1].output_limit = 16000
    run = client.post(path).json()["id"]
    chapter_audits.audit_chapter.run(run)
    chapter_audits.audit_chapter.run(run)
    assert calls[-1] == ("glm-5.3", 16000)

    requested["limit"] = 4096
    run = client.post(path).json()["id"]
    chapter_audits.audit_chapter.run(run)
    chapter_audits.audit_chapter.run(run)
    assert calls[-1] == ("glm-5.3", 4096)

    binding[1].output_limit = None
    requested["limit"] = 32000
    run = client.post(path).json()["id"]
    chapter_audits.audit_chapter.run(run)
    chapter_audits.audit_chapter.run(run)
    assert calls[-1] == ("glm-5.3", 32000)

    requested["limit"] = 64000
    run = client.post(path).json()["id"]
    chapter_audits.audit_chapter.run(run)
    chapter_audits.audit_chapter.run(run)
    assert calls[-1] == ("glm-5.3", 64000)

    binding[1].output_limit = 16000
    run = client.post(path).json()["id"]
    chapter_audits.audit_chapter.run(run)
    chapter_audits.audit_chapter.run(run)
    assert calls[-1] == ("glm-5.3", 16000)


def test_ollama_incomplete_verifier_keeps_primary_and_safe_diagnostics(client, monkeypatch):  # noqa: F811
    from bookfactory.adapters import OllamaAdapter

    _, path, _, _, raw, _, _ = setup(client, monkeypatch)
    calls = []

    class Transport(OllamaAdapter):
        def __init__(self): pass
        def count_tokens(self, *_): return 100
        def generate(self, model, family, system, payload, limit, schema):
            calls.append(model)
            if model == "v":
                raise self.incomplete("length", model, "fixture", {
                    "completion_tokens": 8000, "reasoning": "private words"})
            return SimpleNamespace(text=json.dumps(raw), model=model, response_id="fixture")
        def close(self): pass

    monkeypatch.setattr(chapter_audits, "adapter", lambda _: Transport())
    run = client.post(path).json()["id"]
    chapter_audits.audit_chapter.run(run)
    chapter_audits.audit_chapter.run(run)
    report = client.get(path).json()["reports"][0]
    assert report["status"] == "paused_provider"
    assert report["error"] == "incomplete/length output=8000"
    assert report["primary_status"] == "PASS" and report["report"]["output"]
    assert "private words" not in json.dumps(report)
    assert calls == ["m", "v"]
