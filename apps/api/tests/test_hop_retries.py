from types import SimpleNamespace
import pytest
from bookfactory import adapters
from bookfactory.adapters import GeminiAdapter, ProviderError


def response(status, token, text):
    return SimpleNamespace(
        status=status,
        continuation_token=token,
        model="v",
        id="id",
        usage=None,
        output_text=text,
        steps=[],
    )


def test_retry_after_retries_same_continuation_without_replaying_initial(monkeypatch):
    waits = []
    monkeypatch.setattr(adapters.time, "sleep", waits.append)
    calls = []

    def create(**args):
        calls.append(args.copy())
        if len(calls) == 1:
            return response("requires_continuation", "next", "А")
        if len(calls) == 2:
            error = RuntimeError()
            error.status_code = 429
            error.response = SimpleNamespace(headers={"retry-after": "4"})
            raise error
        return response("completed", None, "Б")

    a = object.__new__(GeminiAdapter)
    a.client = SimpleNamespace(interactions=SimpleNamespace(create=create))
    a.attempt_log = []
    result = a.interact("model", "s", "original", 128, None, False)
    assert result.text == "АБ" and waits == [4.0]
    assert [c.get("continuation_token") for c in calls] == [None, "next", "next"]
    assert [attempt["attempt"] for attempt in a.attempt_log] == [1, 1, 2]
    assert all(
        c["input"] == "original" and not c["store"] and "previous_interaction_id" not in c
        for c in calls
    )


def test_partial_stream_cannot_retry(monkeypatch):
    calls = []

    def generator():
        calls.append(True)
        yield "часть"
        err = RuntimeError()
        err.status_code = 429
        raise err

    with pytest.raises(ProviderError, match="unknown_remote_outcome"):
        list(adapters.stream_hop(SimpleNamespace(), generator, "stream"))
    assert calls == [True]


def test_openai_partial_stream_is_unknown_and_never_automatically_replayed():
    calls = []; fragments = []
    class OpenStream:
        def __enter__(self):
            calls.append(True)
            return self
        def __exit__(self, *args):
            return False
        def __iter__(self):
            yield SimpleNamespace(type="response.output_text.delta", delta="часть")
            exc = RuntimeError("synthetic 429"); exc.status_code = 429
            raise exc
    api = object.__new__(adapters.OpenAIAdapter)
    api.client = SimpleNamespace(responses=SimpleNamespace(stream=lambda **_: OpenStream()))
    api.attempt_log = []; api.on_delta = fragments.append
    with pytest.raises(ProviderError, match="unknown_remote_outcome"):
        api.generate("model", "responses", "system", "original", 128, stream=True)
    assert calls == [True] and fragments == ["часть"]


def test_long_retry_after_continuation_does_not_restart_initial_call():
    calls = []

    def create(**args):
        calls.append(args.copy())
        if len(calls) == 1:
            return response("requires_continuation", "next", "Первая часть")
        exc = RuntimeError("synthetic 429")
        exc.status_code = 429
        exc.response = SimpleNamespace(headers={"retry-after": "120"})
        raise exc

    api = object.__new__(GeminiAdapter)
    api.client = SimpleNamespace(interactions=SimpleNamespace(create=create))
    api.attempt_log = []
    with pytest.raises(ProviderError, match="unknown_remote_outcome"):
        api.interact("model", "system", "original", 128, None, False)
    assert [call.get("continuation_token") for call in calls] == [None, "next"]


def test_each_continuation_has_its_own_bounded_transport_attempts(monkeypatch):
    monkeypatch.setattr(adapters.time, "sleep", lambda _: None)
    calls = []

    def create(**args):
        calls.append(args.get("continuation_token"))
        if len(calls) in {2, 4}:
            exc = RuntimeError("synthetic 429")
            exc.status_code = 429
            exc.response = SimpleNamespace(headers={"retry-after": "0"})
            raise exc
        if len(calls) == 1:
            return response("requires_continuation", "first", "А")
        if len(calls) == 3:
            return response("requires_continuation", "second", "Б")
        return response("completed", None, "В")

    api = object.__new__(GeminiAdapter)
    api.client = SimpleNamespace(interactions=SimpleNamespace(create=create))
    api.attempt_log = []
    api.network_attempts = 3
    assert api.interact("model", "system", "original", 128, None, False).text == "АБВ"
    assert calls == [None, "first", "first", "second", "second"]


@pytest.mark.parametrize("header", ["NaN", "Infinity", "9999999999999999999999"])
def test_unrepresentable_retry_after_does_not_schedule_or_replay(header):
    calls = []

    def operation():
        calls.append(True)
        exc = RuntimeError("synthetic 429")
        exc.status_code = 429
        exc.response = SimpleNamespace(headers={"retry-after": header})
        raise exc

    with pytest.raises(ProviderError, match="retry_after_unrepresentable"):
        adapters.request_hop(SimpleNamespace(attempt_log=[]), operation, "request")
    assert calls == [True]


def test_stream_stops_at_continuation_limit_and_preserves_stateless_input():
    calls = []

    def create(**args):
        calls.append(args)
        hop = len(calls)
        return [
            SimpleNamespace(
                event_type="interaction.delta", delta=SimpleNamespace(type="text", text="А")
            ),
            SimpleNamespace(
                event_type="interaction.completed",
                interaction=response("requires_continuation", f"next-{hop}", "А"),
            ),
        ]

    api = object.__new__(GeminiAdapter)
    api.client = SimpleNamespace(interactions=SimpleNamespace(create=create))
    with pytest.raises(ProviderError, match="incomplete/continuation_hops limit=256"):
        api.interact("model", "system", "Статический вход", 256, None, True)
    assert [call.get("continuation_token") for call in calls] == [None, "next-1", "next-2"]
    assert all(
        call["input"] == "Статический вход"
        and not call["store"]
        and not call["automatic_continuation"]
        and "previous_interaction_id" not in call
        for call in calls
    )


@pytest.mark.parametrize("model,field,level", [
    ("gemini-4-carbon", "facts", "medium"),
    ("gemini-4-carbon", "occurrence_assessments", "medium"),
    ("gemini-4-carbon", "comparisons", None),
    ("other", "facts", None),
])
def test_scene_reasoning_budget_keeps_comparison_default(model, field, level):
    calls = []

    def create(**args):
        calls.append(args)
        return response("completed", None, "{}")

    adapter = object.__new__(GeminiAdapter)
    adapter.client = SimpleNamespace(interactions=SimpleNamespace(create=create))
    adapter.attempt_log = []
    adapter.generate("models/" + model, "interactions", "s", "t", 16000,
                     {"type": "object", "properties": {field: {"type": "array"}}})
    config = calls[0]["generation_config"]
    assert config["max_output_tokens"] == 16000
    assert config.get("thinking_level") == level


@pytest.mark.parametrize("status,reason", [
    ("budget_exceeded", "provider_budget_exceeded"),
    ("incomplete", "provider_incomplete"),
    ("requires_continuation", "missing_continuation_token"),
    ("private-status", "provider_unknown"),
])
def test_incomplete_interaction_reports_only_safe_diagnostics(status, reason):
    result = response(status, None, "private draft")
    result.errors = [{"message": "private error"}]
    result.usage = SimpleNamespace(total_output_tokens=45, total_thought_tokens=123)
    api = object.__new__(GeminiAdapter)
    api.client = SimpleNamespace(interactions=SimpleNamespace(create=lambda **_: result))
    with pytest.raises(ProviderError) as error:
        api.interact("model", "system", "input", 256, None, False)
    assert adapters.normalize_error(error.value) == f"incomplete/{reason} limit=256 output=45 thought=123"


def test_interaction_deadline_prevents_another_paid_hop(monkeypatch):
    elapsed = iter([0, 0, 721])
    monkeypatch.setattr(adapters, "time", SimpleNamespace(monotonic=lambda: next(elapsed)))
    calls = []

    def create(**args):
        calls.append(args)
        return response("requires_continuation", "private-token", "partial")

    api = object.__new__(GeminiAdapter)
    api.client = SimpleNamespace(interactions=SimpleNamespace(create=create))
    with pytest.raises(ProviderError, match="incomplete/continuation_deadline limit=256"):
        api.interact("model", "system", "input", 256, None, False)
    assert len(calls) == 1
