"""GigaChat token-count tests use MockTransport only, never provider calls."""
import json
import os
import time
from types import SimpleNamespace

import httpx
import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import jobs
from bookfactory.adapters import GigaChatAdapter, ProviderError
from test_lqe_chapters import client, setup  # noqa: F401


def test_large_scene_uses_provider_token_count_and_keeps_complete_context(monkeypatch):
    seen = []
    scene = "Знакомая тропинка вела к мосту. " * 400
    canon = "Письмо осталось закрытым."

    def handle(request):
        body = json.loads(request.content) if request.url.path != "/api/v2/oauth" else None
        if request.url.path == "/api/v2/oauth":
            return httpx.Response(200, json={"access_token": "fixture",
                                             "expires_at": (time.time() + 1800) * 1000})
        if request.url.path == "/v1/tokens/count":
            assert request.headers["authorization"] == "Bearer fixture"
            assert body["model"] == "GigaChat-3-Ultra"
            assert scene in body["input"][0] and canon in body["input"][0]
            assert len(body["input"][0].encode("utf-8")) > 16000
            seen.append("count")
            return httpx.Response(200, json=[{"object": "tokens", "tokens": 4000, "characters": len(body["input"][0])}])
        assert request.url.path == "/v1/chat/completions"
        prompt = json.loads(body["messages"][1]["content"])
        assert prompt["источники"]["text"] == scene
        assert prompt["источники"]["canon"] == canon
        seen.append("generate")
        return httpx.Response(200, json={
            "model": "GigaChat-3-Ultra", "id": "test-id",
            "choices": [{"message": {"content": json.dumps({
                "spelling": "CLEAR", "punctuation": "CLEAR", "contradictions": "CLEAR",
                "coverage": [], "findings": []})}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 4000, "completion_tokens": 30},
        })

    api = GigaChatAdapter("test-authorization")
    api.client.close()
    api.client = httpx.Client(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(jobs, "adapter", lambda _: api)
    result = jobs.call({"model": "GigaChat-3-Ultra", "family": "chatCompletions"},
                       SimpleNamespace(provider="gigachat"), "quality",
                       {"text": scene, "canon": canon}, "", [], {})
    assert result["token_count"] == 4000
    assert seen == ["count", "generate"]


@pytest.mark.parametrize("response", [
    {"tokens": 1}, [], [{"tokens": 0}], [{"tokens": True}], [{"tokens": -1}],
    [{"tokens": "12"}], [{}, {}],
])
def test_invalid_count_does_not_send_oversized_context(monkeypatch, response):
    called = []

    def handle(request):
        if request.url.path == "/api/v2/oauth":
            return httpx.Response(200, json={"access_token": "fixture",
                                             "expires_at": (time.time() + 1800) * 1000})
        called.append(request.url.path)
        if request.url.path == "/v1/tokens/count":
            return httpx.Response(200, json=response)
        pytest.fail("Generation must not run when conservative fallback exceeds limit")

    api = GigaChatAdapter("test-authorization")
    api.client.close()
    api.client = httpx.Client(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(jobs, "adapter", lambda _: api)
    with pytest.raises(ProviderError, match="context_overflow_required"):
        jobs.call({"model": "GigaChat-3-Ultra", "family": "chatCompletions"},
                  SimpleNamespace(provider="gigachat"), "quality",
                  {"text": "Русская строка. " * 3000}, "", [], {})
    assert called == ["/v1/tokens/count"]


def test_chapter_review_uses_same_token_count_without_dropping_scenes(client, monkeypatch):  # noqa: F811
    from bookfactory import chapter_audits, providers

    base, path, first, second, raw, _, _ = setup(client, monkeypatch)
    gigachat_binding = (SimpleNamespace(generation=1, provider="gigachat"),
                        SimpleNamespace(input_limit=64000, output_limit=8000), "chatCompletions")
    monkeypatch.setattr(providers, "get_binding", lambda *_: gigachat_binding)
    monkeypatch.setattr(chapter_audits, "get_binding", lambda *_: gigachat_binding)
    # Keep the full oversized input while using a realistic short unique
    # quotation in each provider finding. Echoing the entire scene in every
    # field creates a multi-megabyte synthetic answer unrelated to token count.
    quote = "На рассвете старый сторож поднял фонарь."
    text = quote + " " + "Сторож провёл друзей по тропинке. " * 1500
    changed = client.put(
        base + "/scenes/" + first["id"],
        json={"expected_revision_id": first["revision_id"], "text": text},
    ).json()
    for row in raw["coverage"]:
        row["quote"] = quote
    raw["transitions"][0].update(left_revision_id=changed["revision_id"], left_quote=quote)
    seen = []

    def handle(request):
        if request.url.path == "/api/v2/oauth":
            return httpx.Response(200, json={"access_token": "fixture",
                                             "expires_at": (time.time() + 1800) * 1000})
        body = json.loads(request.content)
        if request.url.path == "/v1/tokens/count":
            assert text in body["input"][0] and second["text"] in body["input"][0]
            assert len(body["input"][0].encode("utf-8")) > 64000
            seen.append("count")
            return httpx.Response(200, json=[{"tokens": 4000}])
        assert request.url.path == "/v1/chat/completions"
        scenes = json.loads(body["messages"][1]["content"])["scenes"]
        assert [x["text"] for x in scenes] == [text, second["text"]]
        seen.append("generate")
        return httpx.Response(200, json={
            "model": "fixture-" + body["model"],
            "choices": [{"message": {"content": json.dumps(raw)}, "finish_reason": "stop"}],
        })

    def transport(_):
        api = GigaChatAdapter("test-authorization")
        api.client.close()
        api.client = httpx.Client(transport=httpx.MockTransport(handle))
        return api

    monkeypatch.setattr(chapter_audits, "adapter", transport)
    run_id = client.post(path).json()["id"]
    chapter_audits.audit_chapter.run(run_id)
    chapter_audits.audit_chapter.run(run_id)
    report = client.get(path).json()["reports"][0]
    assert report["status"] == "PASS", (report, seen)
    assert seen == ["count", "generate", "count", "generate"]
