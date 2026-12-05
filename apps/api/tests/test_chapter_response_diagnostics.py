"""Synthetic responses only, no external model or provider calls."""
import json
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
