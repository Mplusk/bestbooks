"""Synthetic HTTP transport only: never calls a model or a network service."""

import json
import hashlib
import os
import time
from types import SimpleNamespace

import httpx
import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory.adapters import GigaChatAdapter, ProviderError
from bookfactory.anchor_disclosure import encoded, verified_result
from bookfactory.anchor_disclosure_worker import review_disclosure
from test_anchor_disclosure_worker import input_data


HEADER = "A12B3C45-6789-4ABC-8DEF-0123456789AB"
NORMALIZED = HEADER.lower()


class SyntheticGiga(GigaChatAdapter):
    """Subclass ensures worker labels even a realistic mock transport as test."""


def adapter(cls, response):
    requests = []

    def handle(request):
        requests.append(request)
        if request.url.path.endswith("/oauth"):
            return httpx.Response(200, json={"access_token": "fixture-token",
                                             "expires_at": (time.time() + 1800) * 1000})
        return response()

    instance = cls("fixture-authorization")
    instance.client.close()
    instance.client = httpx.Client(transport=httpx.MockTransport(handle))
    return instance, requests


def response(header, output="{}", status=200, body_id=None):
    body = {"model": "GigaChat-3-Ultra:version", "choices": [
        {"message": {"content": output}, "finish_reason": "stop"}]}
    if body_id is not None:
        body["id"] = body_id
    return httpx.Response(status, headers={"X-Request-ID": header} if header else {}, json=body)


def test_actual_adapter_reads_only_server_response_header_without_fabricating_body_id():
    api, requests = adapter(GigaChatAdapter, lambda: response(HEADER))
    try:
        result = api.generate("GigaChat-3-Ultra", "chatCompletions", "test", "{}", 128)
        assert result.response_id is None
        assert result.provider_request_id == NORMALIZED
        assert result.identifier_source == "response_header"
        assert "x-request-id" not in requests[-1].headers
    finally:
        api.close()


@pytest.mark.parametrize("header", [None, "not-a-uuid-secret-contents"])
def test_no_valid_response_identifier_is_fabricated(header):
    api, _ = adapter(GigaChatAdapter, lambda: response(header))
    try:
        result = api.generate("GigaChat-3-Ultra", "chatCompletions", "test", "{}", 128)
        assert result.response_id is None and result.provider_request_id is None
        assert result.identifier_source is None
        assert "not-a-uuid-secret-contents" not in repr(result)
    finally:
        api.close()


def test_worker_propagates_header_but_synthetic_transport_cannot_validate_proof():
    payload, _, output = input_data()
    payload = encoded(json.loads(payload))
    sha = hashlib.sha256(payload.encode()).hexdigest()
    api, requests = adapter(SyntheticGiga, lambda: response(HEADER, output))
    binding = {"provider": "gigachat", "model": "GigaChat-3-Ultra",
               "resolved_model": "GigaChat-3-Ultra:version", "family": "chatCompletions"}
    try:
        report = review_disclosure(api, SimpleNamespace(provider="gigachat"), binding, payload, sha)
        assert report["transport"] == "test"
        assert report["provider_request_id"] == NORMALIZED
        assert report["identifier_source"] == "response_header" and report["response_id"] is None
        from bookfactory.anchor_disclosure_worker import V3_CONTRACT_SHA256
        task = SimpleNamespace(snapshot={"payload": json.loads(payload), "worker_contract_sha256": V3_CONTRACT_SHA256})
        assert not verified_result(task, report, binding)
        # Isolate the provenance boundary: with only the marker changed in
        # this in-memory fixture, all remaining response evidence is complete.
        # Never persist this altered copy or call a real provider.
        assert verified_result(task, {**report, "transport": "provider"}, binding)
        generation = json.loads(requests[-1].content)
        assert generation["messages"][1]["content"] == payload
    finally:
        api.close()


def test_error_diagnostic_never_exposes_untrusted_response():
    secret = "fixture-provider-secret-do-not-log"
    api, _ = adapter(GigaChatAdapter, lambda: httpx.Response(500, headers={"X-Request-ID": secret}, text=secret))
    try:
        with pytest.raises(ProviderError) as error:
            api.generate("GigaChat-3-Ultra", "chatCompletions", "test", "{}", 128)
        assert str(error.value) == "unknown_remote_outcome"
        assert secret not in str(error.value)
    finally:
        api.close()
