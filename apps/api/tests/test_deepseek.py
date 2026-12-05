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
        assert body["thinking"] == {"type": "disabled"}
        assert body["max_tokens"] == 256
        assert '"ok"' in body["messages"][0]["content"] and "JSON" in body["messages"][0]["content"]
        return httpx.Response(200, json={"model": "deepseek-flash", "id": "r", "choices": [{"message": {"content": '{"ok":true}', "reasoning_content": "do not leak"}, "finish_reason": "stop"}]})
    a = adapter(handle)
    m = list(a.list_models())[0]
    assert m[0] == "deepseek-flash" and m[-2:] == (128000, 8000)
    assert a.generate(m[0], "chatCompletions", "test", "payload", 256, {"properties": {"ok": {"type": "boolean"}}}).text == '{"ok":true}'
    a.close()


def test_stream_reasoning_is_not_text():
    def handle(req):
        assert "thinking" not in json.loads(req.content)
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


@pytest.mark.parametrize("reason", ["length", "content_filter", "tool_calls", "insufficient_system_resource", "aborted", "unexpected"])
def test_incomplete_response_retains_only_safe_metadata(reason):
    response_id = "88beaa90-17fd-45fc-939c-2ef75e2d913c"
    def handle(req):
        return httpx.Response(200, json={"id": response_id, "model": "deepseek-flash",
            "choices": [{"message": {"content": "private manuscript", "reasoning_content": "private reasoning"},
                         "finish_reason": reason}],
            "usage": {"prompt_tokens": 30, "completion_tokens": 50, "total_tokens": 80,
                "secret": "do not retain", "completion_tokens_details": {"reasoning_tokens": 40, "extra": "secret"}}})
    a = adapter(handle)
    with pytest.raises(ProviderError, match="^incomplete$") as error:
        a.generate("deepseek-flash", "chatCompletions", "system", "private", 50)
    evidence = error.value.bookfactory_result
    assert evidence == {"provider_finish_reason": reason if reason != "unexpected" else "unknown",
        "actual_model": "deepseek-flash", "response_id": response_id,
        "usage": {"prompt_tokens": 30, "completion_tokens": 50, "total_tokens": 80,
                  "completion_tokens_details": {"reasoning_tokens": 40}}}
    assert "private" not in repr(evidence) and "secret" not in repr(evidence)
    a.close()


def test_incomplete_metadata_through_job_call_is_sanitized_and_uses_fake_transport(monkeypatch):
    from types import SimpleNamespace
    from bookfactory import jobs
    class FixtureDeepSeek(DeepSeekAdapter):
        pass
    a = FixtureDeepSeek("test-secret")
    a.client.close()
    calls = []
    def handle(req):
        calls.append(req.url.path)
        return httpx.Response(200, json={"id": "88beaa90-17fd-45fc-939c-2ef75e2d913c", "model": "deepseek-flash",
            "choices": [{"message": {"content": "private text"}, "finish_reason": "length"}],
            "usage": {"completion_tokens": 50, "completion_tokens_details": {"reasoning_tokens": 45}}})
    a.client = httpx.Client(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(jobs, "adapter", lambda _: a)
    with pytest.raises(ProviderError, match="^incomplete$") as error:
        jobs.call({"model": "deepseek-flash", "family": "chatCompletions", "input_limit": 16000},
                  SimpleNamespace(provider="deepseek"), "style_reviewer", {"text": "private"}, "", [])
    evidence = error.value.bookfactory_result
    assert calls == ["/chat/completions"]
    assert evidence["transport"] == "test" and evidence["provider_finish_reason"] == "length"
    assert evidence["actual_model"] == "deepseek-flash" and evidence["usage"]["completion_tokens_details"]["reasoning_tokens"] == 45
    assert "private" not in repr(evidence)


def test_malformed_incomplete_diagnostics_are_dropped():
    metadata = DeepSeekAdapter.incomplete_details({"bad": "private"}, "deepseek-sk-secret", "chatcmpl-secret",
        {"completion_tokens": True, "prompt_tokens": -1, "total_tokens": "private",
         "completion_tokens_details": {"reasoning_tokens": 2**64}})
    assert metadata == {"provider_finish_reason": "unknown"}
