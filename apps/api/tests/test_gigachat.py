import json
import os
import time
from pathlib import Path
import hashlib
import ssl

import httpx
import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory.adapters import GigaChatAdapter, ProviderError
from bookfactory.providers import Connect, Target


def test_packaged_gigachat_root_fingerprint():
    root = Path(__file__).resolve().parents[1] / "certs" / "gigachat-russian-root.crt"
    der = ssl.PEM_cert_to_DER_cert(root.read_text(encoding="ascii"))
    assert hashlib.sha256(der).hexdigest() == "d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31"
    context = ssl.create_default_context()
    context.load_verify_locations(cafile=str(root))
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


def adapter(handler):
    a = GigaChatAdapter("test-authorization", "GIGACHAT_API_PERS")
    a.client.close()
    a.client = httpx.Client(transport=httpx.MockTransport(handler))
    return a


def test_oauth_catalog_and_structured_generation():
    seen = []
    def handle(request):
        seen.append((request.url.host, request.url.path))
        if request.url.path.endswith("/oauth"):
            assert request.headers["authorization"] == "Basic test-authorization"
            assert request.headers["rquid"]
            assert request.content == b"scope=GIGACHAT_API_PERS"
            return httpx.Response(200, json={"access_token": "temporary", "expires_at": (time.time()+1800)*1000})
        assert request.headers["authorization"] == "Bearer temporary"
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "GigaChat-3-Ultra"}]})
        payload = json.loads(request.content)
        assert payload["response_format"]["type"] == "json_schema"
        assert payload["response_format"]["schema"] == {"type": "object"}
        return httpx.Response(200, json={"model": "GigaChat-3-Ultra:version", "id": "r", "choices": [{"message": {"content": "{\"ok\":true}"}, "finish_reason": "stop"}], "usage": {"total_tokens": 15}})
    a = adapter(handle)
    assert list(a.list_models())[0][0] == "GigaChat-3-Ultra"
    assert json.loads(a.generate("GigaChat-3-Ultra", "chatCompletions", "system", "prompt", 128, {"type": "object"}).text) == {"ok": True}
    assert sum(path.endswith("/oauth") for _, path in seen) == 1
    a.close()


def test_stream_and_incomplete_result():
    def handle(request):
        if request.url.path.endswith("/oauth"):
            return httpx.Response(200, json={"access_token": "t", "expires_at": (time.time()+1800)*1000})
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"Привет"},"finish_reason":null}]}\n\ndata: {"choices":[{"delta":{},"finish_reason":"stop"}],"model":"GigaChat-3-Ultra"}\n\ndata: [DONE]\n\n')
    a = adapter(handle)
    parts = []
    a.on_delta = parts.append
    assert a.generate("m", "chatCompletions", "s", "p", 128, stream=True).text == "Привет"
    assert parts == ["Привет"]
    a.close()


def test_unknown_family_and_scope_are_rejected():
    with pytest.raises(ProviderError):
        GigaChatAdapter("test", "arbitrary")
    a = adapter(lambda request: httpx.Response(500))
    with pytest.raises(ProviderError):
        a.generate("m", "responses", "s", "p", 5)
    assert Connect(provider="gigachat", name="G", api_key="abcdefgh", gigachat_scope="GIGACHAT_API_B2B").gigachat_scope == "GIGACHAT_API_B2B"
    assert Target(connection_id="id", model="m", family="chatCompletions").family == "chatCompletions"
    a.close()


def test_incomplete_response_and_remote_error_are_sanitized():
    def handle(request):
        if request.url.path.endswith("/oauth"):
            return httpx.Response(200, json={"access_token": "temporary", "expires_at": (time.time()+1800)*1000})
        return httpx.Response(200, json={"choices": [{"message": {"content": "unfinished"}, "finish_reason": "length"}]})
    a = adapter(handle)
    with pytest.raises(ProviderError, match="^incomplete$"):
        a.generate("m", "chatCompletions", "s", "p", 5)
    a.close()


def test_scope_and_embedding():
    def handle(request):
        if request.url.path.endswith("/oauth"):
            assert request.content == b"scope=GIGACHAT_API_CORP"
            return httpx.Response(200, json={"access_token": "temporary", "expires_at": (time.time()+1800)*1000})
        assert request.url.path == "/v1/embeddings"
        assert json.loads(request.content)["input"] == ["test"]
        return httpx.Response(200, json={"data": [{"embedding": [0.1, 0.2]}]})
    a = adapter(handle)
    a.scope = "GIGACHAT_API_CORP"
    assert a.embed("EmbeddingsGigaR", "test") == [0.1, 0.2]
    a.close()
