"""MockTransport and synthetic records only: no external provider calls."""

import copy
import os
import time
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import jobs, literature
from bookfactory.adapters import GigaChatAdapter

HEADER = "A12B3C45-6789-4ABC-8DEF-0123456789AB"
NORMALIZED = HEADER.lower()


class SyntheticGiga(GigaChatAdapter):
    """Subclass ensures worker labels even a realistic mock transport as test."""


def adapter(cls, response_fn):
    requests = []

    def handle(request):
        requests.append(request)
        if request.url.path.endswith("/oauth"):
            return httpx.Response(200, json={"access_token": "fixture-token",
                                             "expires_at": (time.time() + 1800) * 1000})
        return response_fn()

    instance = cls("fixture-authorization")
    instance.client.close()
    instance.client = httpx.Client(transport=httpx.MockTransport(handle))
    return instance, requests


def response(header, content, *, body_id=None):
    headers = {"x-request-id": header} if header is not None else {}
    body = {"choices": [{"message": {"content": content}, "finish_reason": "stop"}], "model": "GigaChat-3-Ultra", "usage": {"prompt_tokens": 1, "completion_tokens": 1}}
    if body_id is not None:
        body["id"] = body_id
    return httpx.Response(200, headers=headers, json=body)


class WrongSourceGiga(SyntheticGiga):
    def generate(self, *args, **kwargs):
        result = super().generate(*args, **kwargs)
        result.identifier_source = "client_generated"
        return result


def run_extraction(monkeypatch, *, header=HEADER, cls=SyntheticGiga, provider="gigachat", body_id=None):
    api, requests = adapter(cls, lambda: response(header, '{"facts":[]}', body_id=body_id))
    monkeypatch.setattr(jobs, "adapter", lambda _: api)
    result = jobs.call({"model": "GigaChat-3-Ultra", "family": "chatCompletions", "input_limit": 64000},
        SimpleNamespace(provider=provider), "extractor", {"text": "Синтетическая сцена."}, "", [], {})
    return result, requests


def test_extractor_captures_only_actual_response_header_with_mock_transport(monkeypatch):
    result, requests = run_extraction(monkeypatch)
    assert result["response_id"] is None
    assert result.get("provider_request_id") == NORMALIZED
    assert result.get("identifier_source") == "response_header"
    assert result["transport"] == "test"
    assert "x-request-id" not in requests[-1].headers
    run = SimpleNamespace(routing={"bindings": {"extractor": {
        "provider": "gigachat", "model": "GigaChat-3-Ultra"}}})
    assert literature.scene_step_identity(run, "extractor", result) is None


@pytest.mark.parametrize("header", [None, "invalid-untrusted-private-text"])
def test_missing_or_invalid_header_cannot_be_fabricated(monkeypatch, header):
    result, _ = run_extraction(monkeypatch, header=header)
    assert result["response_id"] is None
    assert result.get("provider_request_id") is None
    assert result.get("identifier_source") is None
    assert "invalid-untrusted-private-text" not in repr(result)


def test_non_gigachat_and_untrusted_identifier_source_are_not_attributed(monkeypatch):
    for options in ({"provider": "openai"}, {"cls": WrongSourceGiga}):
        result, _ = run_extraction(monkeypatch, **options)
        assert result.get("provider_request_id") is None
        assert result.get("identifier_source") is None


def test_header_metadata_is_not_attributed_to_other_roles_or_adapter_types(monkeypatch):
    from bookfactory.adapters import Result

    api, _ = adapter(SyntheticGiga, lambda: response(HEADER, '{"findings":[],"summary":"ok"}'))
    monkeypatch.setattr(jobs, "adapter", lambda _: api)
    result = jobs.call({"model": "GigaChat-3-Ultra", "family": "chatCompletions", "input_limit": 64000},
        SimpleNamespace(provider="gigachat"), "style_reviewer", {"text": "Сцена."}, "", [], {})
    assert result.get("provider_request_id") is None and result.get("identifier_source") is None

    class OtherSynthetic:
        def count_tokens(self, *_): return 1
        def generate(self, *_args, **_kwargs):
            return Result('{"facts":[]}', "fixture", None, provider_request_id=NORMALIZED,
                          identifier_source="response_header")
        def close(self): pass
    monkeypatch.setattr(jobs, "adapter", lambda _: OtherSynthetic())
    result = jobs.call({"model": "fixture", "family": "chatCompletions", "input_limit": 64000},
        SimpleNamespace(provider="gigachat"), "extractor", {"text": "Сцена."}, "", [], {})
    assert result.get("provider_request_id") is None and result.get("identifier_source") is None


def test_body_id_remains_separate_from_response_header(monkeypatch):
    result, _ = run_extraction(monkeypatch, body_id="body-fixture")
    assert result["response_id"] == "body-fixture"
    assert result.get("provider_request_id") == NORMALIZED
    assert result.get("identifier_source") == "response_header"


def test_new_result_never_rewrites_historical_steps(isolated_engine, monkeypatch):
    old = {"role": "extractor", "status": "succeeded", "response_id": None,
           "provider": "gigachat", "model": "historical", "transport": "provider"}
    with Session(isolated_engine) as db:
        project = literature.create_project(literature.ProjectCreate(title="Синтетический проект"), db)["id"]
        book = literature.create_book(project, literature.BookCreate(title="Книга"), db)["id"]
        scene = literature.create_scene(project, book, literature.SceneCreate(title="Сцена", text="Текст."), db)
        task = jobs.Run(id=literature.uid(), project_id=project, scene_id=scene["id"], kind="review",
            body_hash="historical-fixture", status="paused_review", stage=0, source={}, routing={},
            instructions="", steps=[copy.deepcopy(old)])
        db.add(task)
        db.commit()
        task_id = task.id
    result, _ = run_extraction(monkeypatch)
    assert result.get("provider_request_id") == NORMALIZED
    with Session(isolated_engine) as db:
        assert db.get(jobs.Run, task_id).steps == [old]
