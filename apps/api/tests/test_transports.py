import json
from types import SimpleNamespace
import httpx
import pytest
from openai import OpenAI
from bookfactory.adapters import OpenAIAdapter, GeminiAdapter, ProviderError, normalize_error


def test_openai_responses_native_strict_and_no_sdk_retries():
    calls = []

    def mock(request):
        body = json.loads(request.content)
        calls.append(body)
        assert request.url.path == "/v1/responses"
        response = {
            "id": "resp_fake",
            "object": "response",
            "created_at": 1,
            "status": "completed",
            "model": "offline",
            "output": [
                {
                    "type": "message",
                    "id": "msg",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": "{}", "annotations": []}],
                }
            ],
        }
        return httpx.Response(200, json=response)

    a = object.__new__(OpenAIAdapter)
    a.client = OpenAI(
        api_key="offline",
        base_url="https://api.openai.com/v1",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(mock)),
    )
    result = a.generate(
        "offline",
        "responses",
        "инструкция",
        "проверка",
        256,
        {"type": "object", "properties": {}, "additionalProperties": False},
    )
    assert result.text == "{}" and result.response_id == "resp_fake"
    assert len(calls) == 1 and calls[0]["store"] is False
    assert calls[0]["text"]["format"]["strict"] is True
    assert "generation_config" not in calls[0]
    a.close()


def test_gemini_pagination_repeated_token_is_failure():
    class Pager:
        page = []
        config = {"page_token": "duplicate"}

        def next_page(self):
            pass

    a = object.__new__(GeminiAdapter)
    a.client = SimpleNamespace(models=SimpleNamespace(list=lambda config: Pager()))
    with pytest.raises(ProviderError, match="catalog_pagination_error"):
        list(a.list_models())


def test_gemini_stream_requires_terminal_event():
    a = object.__new__(GeminiAdapter)
    a.client = SimpleNamespace(interactions=SimpleNamespace(create=lambda **kwargs: []))
    with pytest.raises(ProviderError, match="unknown_remote_outcome"):
        a.generate("models/x", "interactions", "s", "p", 128, stream=True)


def test_embeddings_validate_single_result_per_input():
    a = object.__new__(GeminiAdapter)
    a.client = SimpleNamespace(
        models=SimpleNamespace(embed_content=lambda **kwargs: SimpleNamespace(embeddings=[]))
    )
    with pytest.raises(ProviderError, match="embedding_cardinality"):
        a.embed("models/x", "единственный фрагмент")


def test_empty_openai_refusal_is_distinct():
    response = SimpleNamespace(
        status="completed",
        output=[SimpleNamespace(content=[SimpleNamespace(type="refusal")])],
        output_text="",
    )
    a = object.__new__(OpenAIAdapter)
    a.client = SimpleNamespace(responses=SimpleNamespace(create=lambda **kwargs: response))
    with pytest.raises(ProviderError, match="safety_block"):
        a.generate("m", "responses", "s", "p", 128)


@pytest.mark.parametrize(
    "code,outcome",
    [
        (401, "auth"),
        (403, "permission"),
        (404, "model_unavailable"),
        (400, "schema_unsupported"),
        (429, "rate_limit"),
        (503, "unknown_remote_outcome"),
    ],
)
def test_failure_categories(code, outcome):
    error = RuntimeError()
    error.status_code = code
    assert normalize_error(error) == outcome
