import json
import os
import httpx
import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory.adapters import DeepSeekAdapter, ProviderError
from bookfactory.model_compatibility import compatibility
from bookfactory.providers import Connect, Target


def adapter(handler):
    a = DeepSeekAdapter("test-secret")
    a.client.close()
    a.client = httpx.Client(transport=httpx.MockTransport(handler), headers={"Authorization": "Bearer test-secret"})
    return a


def test_catalog_and_json_mode():
    def handle(req):
        assert req.headers["authorization"] == "Bearer test-secret"
        if req.url.path == "/models":
            return httpx.Response(200, json={"data": [{"id": "deepseek-flash", "context_window": 128000, "max_output_tokens": 8000}]})
        assert req.url.host == "api.deepseek.com" and req.url.path == "/chat/completions"
        body = json.loads(req.content)
        assert body["response_format"] == {"type": "json_object"}
        assert '"ok"' in body["messages"][0]["content"] and "JSON" in body["messages"][0]["content"]
        return httpx.Response(200, json={"model": "deepseek-flash", "id": "r", "choices": [{"message": {"content": '{"ok":true}', "reasoning_content": "do not leak"}, "finish_reason": "stop"}]})
    a = adapter(handle)
    m = list(a.list_models())[0]
    assert m[0] == "deepseek-flash" and m[-2:] == (128000, 8000)
    assert a.generate(m[0], "chatCompletions", "test", "payload", 256, {"properties": {"ok": {"type": "boolean"}}}).text == '{"ok":true}'
    a.close()


def test_stream_reasoning_is_not_text():
    def handle(req):
        return httpx.Response(200, text='data: {"choices":[{"delta":{"reasoning_content":"hidden","content":"Да"},"finish_reason":null}]}\n\ndata: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
    a = adapter(handle)
    parts = []
    a.on_delta = parts.append
    assert a.generate("m", "chatCompletions", "s", "p", 128, stream=True).text == "Да"
    assert parts == ["Да"]
    a.close()


@pytest.mark.parametrize("status,body,expected", [
    (402, {}, "quota_exhausted"),
    (401, {}, "auth"),
    (200, {"choices": [{"message": {"content": "  "}, "finish_reason": "stop"}]}, "empty_result"),
    (200, {"choices": [{"message": {"content": "{"}, "finish_reason": "length"}]}, "incomplete"),
    (200, {"choices": [{"message": {"content": "not json"}, "finish_reason": "stop"}]}, "invalid_structured_output"),
])
def test_fail_closed(status, body, expected):
    a = adapter(lambda req: httpx.Response(status, json=body))
    with pytest.raises(ProviderError, match="^" + expected + "$"):
        a.generate("m", "chatCompletions", "s", "p", 128, {"type": "object"})
    a.close()


def test_provider_contract():
    assert Connect(provider="deepseek", name="DS", api_key="12345678").provider == "deepseek"
    assert Target(connection_id="id", model="m", family="chatCompletions").family == "chatCompletions"
    assert compatibility("deepseek", [], {})["embeddings"]["state"] == "unsupported"
