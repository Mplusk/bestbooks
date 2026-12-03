"""Check both SDKs' actual HTTP serialization without contacting paid services."""

import json
import os

import httpx
import pytest
from google import genai
from openai import OpenAI

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import jobs
from bookfactory.adapters import GeminiAdapter, OpenAIAdapter


@pytest.mark.parametrize("family", ["responses", "interactions", "generateContent"])
def test_canonical_schema_survives_native_wire_serialization(family):
    schema = jobs.strict_schema(jobs.Report)
    encoded = json.dumps({"summary": "Проверено", "findings": []}, ensure_ascii=False)
    requests = []

    def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        if family == "responses":
            assert request.url.path.endswith("/responses")
            assert body["text"]["format"]["schema"] == schema
            assert body["text"]["format"]["strict"] and not body["store"]
            assert "generation_config" not in body
            result = {
                "id": "r",
                "object": "response",
                "created_at": 1,
                "status": "completed",
                "model": "offline",
                "output": [
                    {
                        "type": "message",
                        "id": "m",
                        "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": encoded, "annotations": []}],
                    }
                ],
            }
        elif family == "interactions":
            assert request.url.path.endswith("/interactions")
            assert body["response_format"]["schema"] == schema
            assert body["response_format"]["mime_type"] == "application/json" and not body["store"]
            assert "text" not in body
            result = {
                "id": "i",
                "model": "offline",
                "status": "completed",
                "steps": [{"type": "model_output", "content": [{"type": "text", "text": encoded}]}],
            }
        else:
            assert request.url.path.endswith(":generateContent")
            config = body["generationConfig"]
            assert config["responseJsonSchema"] == schema
            assert config["responseMimeType"] == "application/json" and "text" not in body
            result = {
                "modelVersion": "offline",
                "responseId": "g",
                "candidates": [
                    {
                        "content": {"role": "model", "parts": [{"text": encoded}]},
                        "finishReason": "STOP",
                    }
                ],
            }
        return httpx.Response(200, json=result)

    transport = httpx.Client(transport=httpx.MockTransport(respond))
    if family == "responses":
        client = object.__new__(OpenAIAdapter)
        client.client = OpenAI(api_key="offline", http_client=transport, max_retries=0)
    else:
        client = object.__new__(GeminiAdapter)
        client.client = genai.Client(
            api_key="offline",
            http_options={"httpx_client": transport, "retry_options": {"attempts": 1}},
        )
    try:
        result = client.generate("offline", family, "Инструкция", "Сцена", 256, schema=schema)
        assert jobs.Report.model_validate_json(result.text).summary == "Проверено"
        assert len(requests) == 1
    finally:
        client.close()
