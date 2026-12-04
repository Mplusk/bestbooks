from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from bookfactory import adapters


@pytest.mark.parametrize("value", ["true", "1", "0", "no", "off", "", "typo"])
def test_google_block_prevents_client_construction_and_preserves_connection(monkeypatch, value):
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    from bookfactory import providers
    monkeypatch.setenv("BOOKFACTORY_BLOCK_GOOGLE_API", value)
    calls = []
    monkeypatch.setattr(adapters.genai, "Client", lambda **kw: calls.append(kw))
    connection = SimpleNamespace(provider="gemini", enabled=True, secret="preserved")
    with pytest.raises(HTTPException, match="Google API") as error:
        providers.adapter(connection)
    assert error.value.status_code == 409
    assert adapters.normalize_error(error.value) == "Google API отключён настройкой сервера"
    with pytest.raises(adapters.ProviderError, match="Google API отключён"):
        adapters.GeminiAdapter("not-a-real-key")
    assert connection.enabled and connection.secret == "preserved" and not calls


def test_google_block_applies_to_existing_adapters_and_all_operations(monkeypatch):
    monkeypatch.setenv("BOOKFACTORY_BLOCK_GOOGLE_API", "true")
    api = object.__new__(adapters.GeminiAdapter)
    api.client = SimpleNamespace()
    operations = [lambda: list(api.list_models()), lambda: api.count_tokens("x", "x"),
                  lambda: api.embed("x", "x"),
                  lambda: api.generate("x", "interactions", "x", "x", 1),
                  lambda: api.generate("x", "generateContent", "x", "x", 1, stream=True),
                  lambda: api.interact("x", "x", "x", 1, None, False)]
    for operation in operations:
        with pytest.raises(adapters.ProviderError, match="Google API отключён"):
            operation()


def test_google_block_is_explicitly_reversible(monkeypatch):
    monkeypatch.setenv("BOOKFACTORY_BLOCK_GOOGLE_API", "false")
    client = SimpleNamespace()
    monkeypatch.setattr(adapters.genai, "Client", lambda **kw: client)
    assert adapters.GeminiAdapter("not-a-real-key").client is client


def test_google_is_blocked_when_setting_is_absent(monkeypatch):
    monkeypatch.delenv("BOOKFACTORY_BLOCK_GOOGLE_API", raising=False)
    called = []
    monkeypatch.setattr(adapters.genai, "Client", lambda **kw: called.append(kw))
    with pytest.raises(adapters.ProviderError, match="Google API отключён"):
        adapters.GeminiAdapter("not-a-real-key")
    assert not called


def test_frozen_job_route_cannot_construct_google_transport(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    monkeypatch.setenv("BOOKFACTORY_BLOCK_GOOGLE_API", "true")
    from bookfactory import jobs
    c = SimpleNamespace(provider="gemini", enabled=True, secret="preserved")
    with pytest.raises(HTTPException, match="Google API"):
        jobs.call({"model": "old-frozen-route"}, c, "extractor", {}, "", [])
    assert c.secret == "preserved"
