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
