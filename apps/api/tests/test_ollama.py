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
from bookfactory.adapters import DeepSeekAdapter, OllamaAdapter, ProviderError
from bookfactory.capabilities import generation_limits


def adapter(handler, adapter_type=OllamaAdapter):
    api = adapter_type("test-ollama-key")
    timeout = api.client.timeout
    api.client.close()
    api.client = httpx.Client(
        transport=httpx.MockTransport(handler), headers={"Authorization": "Bearer test-ollama-key"}, timeout=timeout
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


def test_glm_reasoning_effort_is_opt_in_and_limited_to_structured_glm():
    sent = []

    def handle(request):
        body = json.loads(request.content)
        sent.append(body)
        return httpx.Response(200, json={"id": "fixture", "model": body["model"],
            "choices": [{"message": {"content": '{"ok":true}'}, "finish_reason": "stop"}]})

    api = adapter(handle)
    try:
        schema = {"type": "object"}
        api.generate("glm-5.3", "chatCompletions", "test", "x", 64000, schema)
        api.structured_glm_reasoning_effort = "high"
        api.generate("glm-5.3", "chatCompletions", "test", "x", 64000, schema)
        api.generate("glm-5.3-flash", "chatCompletions", "test", "x", 64000, schema)
        api.generate("glm-5.3", "chatCompletions", "test", "x", 64000)
        api.generate("deepseek-v4-pro", "chatCompletions", "test", "x", 64000, schema)
        assert all(body["max_tokens"] == 64000 for body in sent)
        assert [body.get("reasoning_effort") for body in sent] == [None, "high", "high", None, None]
        api.structured_glm_reasoning_effort = "unsupported"
        with pytest.raises(ValueError):
            api.generate("glm-5.3", "chatCompletions", "test", "x", 64000, schema)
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


def test_extractor_incomplete_diagnostics_survive_job_call_without_private_data(monkeypatch):
    from types import SimpleNamespace
    from bookfactory import jobs

    api = adapter(lambda _: httpx.Response(200, json={
        "model": "glm-5.3-flash", "id": "fixture", "choices": [{
            "message": {"content": "private manuscript", "reasoning_content": "private thought"},
            "finish_reason": "length"}],
        "usage": {"completion_tokens": 16000, "prompt_tokens": 300,
                  "completion_tokens_details": {"reasoning_tokens": 15000, "private": "secret"}},
    }))
    monkeypatch.setattr(jobs, "adapter", lambda _: api)
    with pytest.raises(ProviderError, match="^incomplete$") as error:
        jobs.call({"model": "glm-5.3-flash", "family": "chatCompletions", "input_limit": 16000},
                  SimpleNamespace(provider="ollama"), "extractor", {"text": "private"}, "", [])
    evidence = error.value.bookfactory_result
    assert evidence["transport"] == "provider"
    assert evidence["provider_finish_reason"] == "length"
    assert evidence["usage"] == {"completion_tokens": 16000, "prompt_tokens": 300,
                                 "completion_tokens_details": {"reasoning_tokens": 15000}}
    assert "private" not in repr(evidence) and "secret" not in repr(evidence)
    assert OllamaAdapter.incomplete_details("secret", {"completion_tokens": True}) == {"provider_finish_reason": "unknown"}


@pytest.mark.parametrize("adapter_type,limit,structured,read_timeout", [
    (OllamaAdapter, 128000, True, 600),
    (OllamaAdapter, 64000, True, 600),
    (OllamaAdapter, 32000, True, 300),
    (OllamaAdapter, 128000, False, 300),
    (DeepSeekAdapter, 128000, True, 300),
])
def test_long_structured_inference_raises_only_ollama_read_timeout(adapter_type, limit, structured, read_timeout):
    def handle(request):
        body = json.loads(request.content)
        assert body["max_tokens"] == limit
        assert request.extensions["timeout"] == {"connect": 15, "read": read_timeout, "write": 30, "pool": 10}
        return httpx.Response(200, json={"model": body["model"],
            "choices": [{"message": {"content": '{"ok":true}'}, "finish_reason": "stop"}]})

    api = adapter(handle, adapter_type)
    try:
        assert api.generate("glm-5.3", "chatCompletions", "test", "fixture", limit,
                            {"type": "object"} if structured else None).text == '{"ok":true}'
    finally:
        api.close()


@pytest.mark.parametrize("exception,reason", [
    (httpx.ReadTimeout, "read_timeout"),
    (httpx.ConnectTimeout, "connect_timeout"),
    (httpx.ConnectError, "connect_error"),
    (httpx.RemoteProtocolError, "protocol_error"),
])
def test_ollama_unknown_transport_has_bounded_metadata_and_no_retry(monkeypatch, exception, reason):
    from types import SimpleNamespace
    from bookfactory import jobs

    sent = []

    def handle(request):
        sent.append(request)
        assert request.extensions["timeout"]["read"] == 600
        raise exception("private transport diagnostics", request=request)

    api = adapter(handle)
    monkeypatch.setattr(jobs, "adapter", lambda _: api)
    binding = {"provider": "ollama", "model": "glm-5.3", "family": "chatCompletions", "output_limit": 128000}
    with pytest.raises(ProviderError, match="^unknown_remote_outcome$") as caught:
        jobs.call(binding, SimpleNamespace(provider="ollama"), "style_reviewer", {"text": "Текст."}, "", [])
    details = caught.value.bookfactory_result
    assert details["transport_error"] == reason
    assert details["requested_output_limit"] == 128000
    assert "private" not in repr(details)
    assert len(sent) == 1


def test_frozen_flash_extractor_budget_and_effort_preserve_explicit_limits(monkeypatch):
    from types import SimpleNamespace
    from bookfactory import jobs
    from bookfactory.archive_evidence import check_routing

    binding = {"provider": "ollama", "model": "glm-5.3-flash", "family": "chatCompletions",
               "input_limit": 16000, "reasoning_effort": "high", "extraction_output_default": 64000}
    assert generation_limits(binding, 64000, 8000, structured=True) == (16000, 64000)
    assert generation_limits({**binding, "output_limit": 12000}, 64000, 8000, structured=True)[1] == 12000
    assert generation_limits({**binding, "catalog_output_limit": 20000}, 64000, 8000, structured=True)[1] == 20000
    assert generation_limits(binding, 64000, 10000, structured=True, limits_version=1)[1] == 10000
    check_routing({"bindings": {"extractor": binding}})
    sent = []
    def handle(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"model": "glm-5.3-flash", "id": "fixture", "choices": [{
            "message": {"content": '{"facts": []}'}, "finish_reason": "stop"}]})
    api = adapter(handle)
    monkeypatch.setattr(jobs, "adapter", lambda _: api)
    jobs.call(binding, SimpleNamespace(provider="ollama"), "extractor", {"text": "Текст."}, "", [])
    assert sent[0]["max_tokens"] == 64000 and sent[0]["reasoning_effort"] == "high"


def test_ollama_glm_style_explicit_budget_is_not_silently_truncated(monkeypatch):
    from types import SimpleNamespace
    from bookfactory import jobs

    binding = {"provider": "ollama", "model": "glm-5.3", "family": "chatCompletions",
               "input_limit": 100000, "output_limit": 64000, "reasoning_effort": "high"}
    assert generation_limits(binding, 100000, 16000, structured=True, limits_version=1)[1] == 64000
    assert generation_limits({**binding, "catalog_output_limit": 20000}, 100000, 16000, structured=True)[1] == 20000
    assert generation_limits({**binding, "output_limit": 8000}, 100000, 16000, structured=True)[1] == 8000
    assert generation_limits({**binding, "shared_window": 70000}, 100000, 16000, structured=True)[0] == 3952
    sent = []
    def handle(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"model": "glm-5.3", "choices": [{
            "message": {"content": "unfinished"}, "finish_reason": "length"}],
            "usage": {"completion_tokens": 64000}})
    api = adapter(handle)
    monkeypatch.setattr(jobs, "adapter", lambda _: api)
    with pytest.raises(ProviderError, match="incomplete") as error:
        jobs.call(binding, SimpleNamespace(provider="ollama"), "style_reviewer", {"text": "Текст."}, "", [],
                  configuration={"limits": {"version": 1, "values": {"review_output": 16000}}})
    assert sent[0]["max_tokens"] == 64000 and sent[0]["reasoning_effort"] == "high"
    assert error.value.bookfactory_result["requested_output_limit"] == 64000
    # Older frozen routes did not select an effort: resume honors their
    # explicit output budget without retroactively claiming a high setting.
    sent.clear()
    api = adapter(handle)
    monkeypatch.setattr(jobs, "adapter", lambda _: api)
    old_binding = {k: v for k, v in binding.items() if k != "reasoning_effort"}
    with pytest.raises(ProviderError, match="incomplete") as old_error:
        jobs.call(old_binding, SimpleNamespace(provider="ollama"), "style_reviewer", {"text": "Текст."}, "", [],
                  configuration={"limits": {"version": 1, "values": {"review_output": 16000}}})
    assert sent[0]["max_tokens"] == 64000 and "reasoning_effort" not in sent[0]
    assert old_error.value.bookfactory_result["requested_output_limit"] == 64000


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


def test_incomplete_cache_usage_is_bounded_and_excludes_arbitrary_provider_fields():
    from bookfactory.adapters import OllamaAdapter

    result = OllamaAdapter.incomplete_details("length", {
        "prompt_tokens": 120,
        "prompt_tokens_details": {"cached_tokens": 80, "private": "do not retain"},
        "prompt_cache_hit_tokens": 80,
        "unrelated": "do not retain",
    })
    assert result["usage"] == {
        "prompt_tokens": 120,
        "prompt_tokens_details": {"cached_tokens": 80},
        "prompt_cache_hit_tokens": 80,
    }


def test_ollama_probe_populates_context_limit_for_non_seed_models(isolated_engine, monkeypatch):
    sessions = sessionmaker(isolated_engine, expire_on_commit=False)
    monkeypatch.setattr(providers, "SessionLocal", sessions)
    monkeypatch.setenv("APP_SECRET", base64.urlsafe_b64encode(os.urandom(32)).decode())
    with sessions() as db:
        created = providers.connect(providers.Connect(provider="ollama", name="Ollama Cloud", api_key="fixture-only-key"), db)

    def handle(request):
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "mistral-large-4"}]})
        if request.url.path == "/api/show":
            return httpx.Response(200, json={
                "capabilities": ["completion", "tools"],
                "model_info": {"general.architecture": "mistral3", "mistral3.context_length": 1048576},
            })
        return httpx.Response(200, json={"model": "mistral-large-4", "choices": [{
            "message": {"content": '{"ok":true}'}, "finish_reason": "stop",
        }]})

    monkeypatch.setattr(providers, "adapter", lambda _: adapter(handle))
    providers.sync_one(created["id"])
    with sessions() as db:
        before = db.get(providers.Catalog, (created["id"], "mistral-large-4"))
        assert before.input_limit is None
        res = providers.probe(created["id"], providers.Probe(model="mistral-large-4", operation="structured"), db)
        assert res["result"] == "supported"
        after = db.get(providers.Catalog, (created["id"], "mistral-large-4"))
        assert after.input_limit == 1048576
        assert "completion" in after.methods
        # A subsequent catalog sync must not erase probed Ollama context_length/methods.
        conn = db.get(providers.Connection, created["id"])
        conn.due = 0
        db.commit()
    providers.sync_one(created["id"])
    with sessions() as db:
        synced = db.get(providers.Catalog, (created["id"], "mistral-large-4"))
        assert synced.input_limit == 1048576
        assert "completion" in synced.methods


def test_ollama_glm_5_4_structured_uses_high_reasoning_effort():
    from bookfactory import jobs

    for role in ("extractor", "continuity_reviewer", "style_reviewer", "quality", "quality_verifier", "literary_critic", "editor"):
        target = {"model": "glm-5.4"}
        jobs.apply_ollama_glm_policy(role, "ollama", target)
        assert target["reasoning_effort"] == "high"
    glm53_quality = {"model": "glm-5.3"}
    jobs.apply_ollama_glm_policy("literary_critic", "ollama", glm53_quality)
    assert glm53_quality["reasoning_effort"] == "high"
    writer_target = {"model": "glm-5.4"}
    jobs.apply_ollama_glm_policy("writer", "ollama", writer_target)
    assert "reasoning_effort" not in writer_target
    api = adapter(lambda _: httpx.Response(200, json={}))
    try:
        api.structured_glm_reasoning_effort = "high"
        opts = api.request_options("glm-5.4", {"type": "object"}, False)
        assert opts["reasoning_effort"] == "high"
    finally:
        api.close()


def test_gigachat_incomplete_retains_bounded_finish_reason():
    from bookfactory.adapters import GigaChatAdapter

    api = GigaChatAdapter("fixture-key")
    api.token, api.expires = "tok", 10**12
    api.client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={
        "model": "GigaChat-3-Ultra:32.9.16.9",
        "choices": [{"message": {"content": ""}, "finish_reason": "blacklist"}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 10, "raw_secret": "drop"},
    })))
    try:
        with pytest.raises(ProviderError, match="^incomplete$") as err:
            api.generate("GigaChat-3-Ultra", "chatCompletions", "sys", "usr", 1024, {"type": "object"})
        assert err.value.bookfactory_result["provider_finish_reason"] == "blacklist"
        assert err.value.bookfactory_result["usage"] == {"prompt_tokens": 50, "completion_tokens": 10}
        assert "drop" not in repr(err.value.bookfactory_result)
    finally:
        api.close()

