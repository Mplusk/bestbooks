"""Ollama Cloud integration using synthetic HTTP responses only."""

import base64
import json
import os

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("DATABASE_URL", "sqlite://")

from bookfactory import providers
from bookfactory.adapters import OllamaAdapter, ProviderError
from bookfactory.capabilities import generation_limits


def adapter(handler):
    api = OllamaAdapter("test-ollama-key")
    api.client.close()
    api.client = httpx.Client(
        transport=httpx.MockTransport(handler), headers={"Authorization": "Bearer test-ollama-key"}
    )
    return api


def test_catalog_adds_only_confirmed_exact_alias_and_reads_context():
    def handle(request):
        assert request.url.host == "ollama.com"
        assert request.headers["authorization"] == "Bearer test-ollama-key"
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "glm-5.3"}, {"id": "deepseek-v4-pro:0813"}]})
        if request.url.path == "/v1/models/deepseek-v4-pro":
            return httpx.Response(200, json={"id": "deepseek-v4-pro"})
        assert request.url.path == "/api/show"
        assert json.loads(request.content)["model"] in {"glm-5.3", "deepseek-v4-pro"}
        return httpx.Response(200, json={
            "capabilities": ["completion", "thinking"],
            "model_info": {"general.architecture": "arch", "arch.context_length": 1048576},
        })

    api = adapter(handle)
    try:
        rows = {row[0]: row for row in api.list_models()}
        assert set(rows) == {"glm-5.3", "deepseek-v4-pro", "deepseek-v4-pro:0813"}
        assert rows["glm-5.3"][3:] == (["completion", "thinking"], 1048576, None)
        assert rows["deepseek-v4-pro"][3:] == (["completion", "thinking"], 1048576, None)
        assert rows["deepseek-v4-pro:0813"][3:] == ([], None, None)
    finally:
        api.close()


def test_catalog_does_not_invent_retired_alias():
    def handle(request):
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "deepseek-v4-pro:0813"}]})
        assert request.url.path == "/v1/models/deepseek-v4-pro"
        return httpx.Response(404)

    api = adapter(handle)
    try:
        assert [row[0] for row in api.list_models()] == ["deepseek-v4-pro:0813"]
    finally:
        api.close()


def test_structured_response_uses_prompt_and_keeps_actual_identity():
    def handle(request):
        assert request.url == "https://ollama.com/v1/chat/completions"
        body = json.loads(request.content)
        assert body["model"] == "deepseek-v4-pro"
        assert body["max_tokens"] == 32000
        assert not {"response_format", "format", "thinking"} & body.keys()
        assert '{"type": "object"}' in body["messages"][0]["content"]
        assert body["messages"][1] == {"role": "user", "content": "fixture text"}
        return httpx.Response(200, json={
            "id": "chatcmpl-fixture", "model": "deepseek-v4-pro:0813",
            "choices": [{"message": {"content": '{"ok":true}', "reasoning_content": "hidden"}, "finish_reason": "stop"}],
        })

    api = adapter(handle)
    try:
        result = api.generate("deepseek-v4-pro", "chatCompletions", "test", "fixture text", 32000, {"type": "object"})
        assert result.text == '{"ok":true}'
        assert result.model == "deepseek-v4-pro:0813"
        assert result.response_id == "chatcmpl-fixture"
    finally:
        api.close()


def test_stream_exposes_only_content_and_preserves_returned_identity():
    def handle(request):
        body = json.loads(request.content)
        assert body["stream"] is True and body["stream_options"] == {"include_usage": True}
        events = [
            {"model": "glm-5.3", "id": "fixture", "choices": [{"delta": {"reasoning_content": "hidden", "content": "Да"}}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"completion_tokens": 12}},
        ]
        return httpx.Response(200, text="".join("data: " + json.dumps(event) + "\n\n" for event in events) + "data: [DONE]\n\n")

    api = adapter(handle)
    chunks = []
    api.on_delta = chunks.append
    try:
        result = api.generate("glm-5.3", "chatCompletions", "test", "fixture text", 128, stream=True)
        assert chunks == [result.text] == ["Да"]
        assert result.model == "glm-5.3"
        assert result.usage == {"completion_tokens": 12}
    finally:
        api.close()


def test_incomplete_response_exposes_only_bounded_diagnostics():
    api = adapter(lambda _: httpx.Response(200, json={
        "model": "glm-5.3", "id": "fixture", "choices": [{
            "message": {"content": "private manuscript"}, "finish_reason": "length"}],
        "usage": {"completion_tokens": 8000, "reasoning": "private thinking"},
    }))
    try:
        with pytest.raises(ProviderError, match="incomplete") as exc:
            api.generate("glm-5.3", "chatCompletions", "test", "fixture", 8000, {"type": "object"})
        assert exc.value.bookfactory_result == {"provider_finish_reason": "length", "usage": {"completion_tokens": 8000}}
        assert "private" not in repr(exc.value.bookfactory_result)
    finally:
        api.close()


@pytest.mark.parametrize("status, reply, finish, code", [
    (401, "", "stop", "auth"),
    (402, "", "stop", "quota_exhausted"),
    (200, '{"ok":', "length", "incomplete"),
    (200, "```json Object ```", "stop", "invalid_structured_output"),
    (200, '[{"ok":true}]', "stop", "invalid_structured_output"),
])
def test_failures_do_not_return_a_preview(status, reply, finish, code):
    api = adapter(lambda _: httpx.Response(status, json={"model": "glm-5.3", "choices": [{
        "message": {"content": reply}, "finish_reason": finish,
    }]}))
    try:
        with pytest.raises(ProviderError, match="^" + code + "$"):
            api.generate("glm-5.3", "chatCompletions", "test", "fixture text", 128, {"type": "object"})
    finally:
        api.close()


def test_connection_and_role_require_real_structured_probe(isolated_engine, monkeypatch):
    sessions = sessionmaker(isolated_engine, expire_on_commit=False)
    monkeypatch.setattr(providers, "SessionLocal", sessions)
    monkeypatch.setenv("APP_SECRET", base64.urlsafe_b64encode(os.urandom(32)).decode())
    with sessions() as db:
        created = providers.connect(providers.Connect(provider="ollama", name="Ollama Cloud", api_key="fixture-only-key"), db)
        connection = db.get(providers.Connection, created["id"])
        assert created["provider"] == "ollama" and "fixture-only-key" not in repr(created) + connection.secret
        live_adapter = providers.adapter(connection)
        assert type(live_adapter) is OllamaAdapter
        live_adapter.close()

    current_reply = {"content": '{"ok":1}', "model": "glm-5.3"}

    def handle(request):
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "glm-5.3"}]})
        if request.url.path == "/api/show":
            return httpx.Response(200, json={"capabilities": ["completion"]})
        return httpx.Response(200, json={"model": current_reply["model"], "choices": [{
            "message": {"content": current_reply["content"]}, "finish_reason": "stop",
        }]})

    monkeypatch.setattr(providers, "adapter", lambda _: adapter(handle))
    providers.sync_one(created["id"])
    target = {"connection_id": created["id"], "model": "glm-5.3"}
    payload = providers.Probe(model=target["model"], operation="structured")
    with sessions() as db:
        with pytest.raises(HTTPException, match="выполните проверку модели"):
            providers.require_operation(*providers.get_binding(db, target), "architect")
        assert providers.probe(created["id"], payload, db)["result"] == "invalid_structured_output"
        current_reply.update(content='{"ok":true}', model=None)
        assert providers.probe(created["id"], payload, db)["result"] == "invalid_model_identity"
        current_reply["model"] = "glm-5.3-flash"
        assert providers.probe(created["id"], payload, db)["result"] == "invalid_model_identity"
        current_reply["model"] = "glm-5.3"
        assert providers.probe(created["id"], payload, db)["result"] == "supported"
        providers.require_operation(*providers.get_binding(db, target), "architect")
        with pytest.raises(HTTPException, match="Эмбеддинги"):
            providers.require_operation(*providers.get_binding(db, target), "embeddings")


def test_ollama_deepseek_structured_role_keeps_requested_32000_limit():
    binding = {"provider": "ollama", "model": "deepseek-v4-pro", "input_limit": 1048576, "output_limit": 32000}
    assert generation_limits(binding, 64000, 8000, unknown_output=8000, structured=True) == (64000, 32000)
    assert generation_limits({**binding, "catalog_output_limit": 12000}, 64000, 8000, structured=True) == (64000, 12000)
