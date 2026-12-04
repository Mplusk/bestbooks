"""Synthetic transports only; no external model provider is contacted."""

import hashlib
import json
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory.adapters import DeepSeekAdapter, ProviderError, Result
from bookfactory.anchor_disclosure_worker import INSTRUCTION, review_disclosure, safe_provider_error


class SyntheticAdapter:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def count_tokens(self, model, text):
        return 10

    def generate(self, model, family, instruction, payload, output, schema, stream=False):
        self.calls.append((model, instruction, payload, stream))
        return Result(self.response, "model-confirmed", "response-1")


def input_data():
    payload = json.dumps({"scene_text": "Тим открыл окно.", "anchor_id": "anchor",
                          "anchor_version": 1, "fingerprint": "hash", "anchor_quote": "Тим открыл окно.",
                          "fields": {"subject": "Тим"}, "supporting_quotes": ["Тим открыл окно."]},
                         ensure_ascii=False, separators=(",", ":"))
    output = json.dumps({"anchor_id": "anchor", "anchor_version": 1, "fingerprint": "hash",
                         "quote": "Тим открыл окно.", "status": "PASS", "reason": "Подтверждено цитатой",
                         "supporting_quotes": ["Тим открыл окно."],
                         "field_assessments": [{"field": "subject", "status": "PASS", "reason": "Имя в цитате", "quote": "Тим открыл окно."}]}, ensure_ascii=False)
    return payload, hashlib.sha256(payload.encode()).hexdigest(), output


def test_scene_only_payload_and_synthetic_transport_are_preserved():
    payload, sha, output = input_data()
    api = SyntheticAdapter(output)
    result = review_disclosure(api, SimpleNamespace(provider="deepseek"),
                               {"model": "deepseek-flash", "family": "chatCompletions"}, payload, sha)
    assert result["transport"] == "test"
    assert result["source_hash"] == sha and result["actual_model"] == "model-confirmed"
    assert api.network_attempts == 1 and len(api.calls) == 1
    assert api.calls[0][1] == INSTRUCTION and api.calls[0][2] == payload
    assert "canon" not in api.calls[0][2] and "future_secret" not in api.calls[0][2]


def test_tampered_snapshot_is_rejected_before_provider_call():
    payload, _, output = input_data()
    api = SyntheticAdapter(output)
    with pytest.raises(ProviderError, match="invalid_structured_output"):
        review_disclosure(api, SimpleNamespace(provider="deepseek"),
                          {"model": "deepseek-flash", "family": "chatCompletions"}, payload, "0" * 64)
    assert not api.calls


def test_google_is_forbidden_before_any_call_even_if_configured():
    payload, sha, output = input_data()
    api = SyntheticAdapter(output)
    with pytest.raises(ProviderError, match="provider_blocked"):
        review_disclosure(api, SimpleNamespace(provider="gemini"),
                          {"model": "anything", "family": "generateContent"}, payload, sha)
    assert not api.calls


def test_incomplete_or_unattributed_response_is_not_a_valid_report():
    payload, sha, _ = input_data()
    api = SyntheticAdapter('{"status":"PASS"}')
    with pytest.raises(ProviderError, match="invalid_structured_output"):
        review_disclosure(api, SimpleNamespace(provider="deepseek"),
                          {"model": "deepseek-flash", "family": "chatCompletions"}, payload, sha)


def test_incomplete_diagnostic_keeps_only_bounded_numeric_metadata():
    api = object.__new__(DeepSeekAdapter)  # No HTTP client or provider call.
    error = ProviderError("incomplete")
    error.bookfactory_result = {"provider_finish_reason": "length", "actual_model": "PRIVATE_TEXT",
                                "response_id": "PRIVATE_ID", "usage": {"prompt_tokens": 12,
                                "completion_tokens": 3000, "completion_tokens_details": {"reasoning_tokens": 2800},
                                "unsafe": "PRIVATE_TEXT"}, "raw": "PRIVATE_TEXT"}
    assert safe_provider_error(error, api) == "incomplete;finish=length;prompt=12;completion=3000;reasoning=2800"
    error.bookfactory_result = {"provider_finish_reason": "PRIVATE_TEXT", "usage": {"prompt_tokens": True,
                                "completion_tokens": 2147483648}}
    assert safe_provider_error(error, api) == "incomplete;finish=unknown"
    assert safe_provider_error(ProviderError("incomplete"), api) == "incomplete"
    assert safe_provider_error(ValueError("PRIVATE_TEXT"), api) == "unknown_remote_outcome"
