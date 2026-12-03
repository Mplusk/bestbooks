import json
import os
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import text_suggestions as subject
from bookfactory.adapters import ProviderError, Result


def db():
    return SimpleNamespace(commit=lambda: None)


@pytest.fixture
def fake(monkeypatch):
    calls = []
    c = SimpleNamespace(id="connection", provider="deepseek")
    m = SimpleNamespace(model="fake-model", input_limit=64000, output_limit=8000)
    monkeypatch.setattr(subject.providers, "effective", lambda db, p, b: {"bindings": {"planner": {"connection_id": "connection", "model": "fake-model"}}})
    monkeypatch.setattr(subject.providers, "get_binding", lambda db, binding: (c, m, "chatCompletions"))
    monkeypatch.setattr(subject.providers, "require_operation", lambda *a, **k: calls.append(("probe", k)))
    monkeypatch.setattr(subject, "manual", lambda *a: None)
    monkeypatch.setattr(subject, "policies", lambda db: {"values": {}})
    monkeypatch.setattr(subject, "permit", lambda: nullcontext())
    class Adapter:
        network_attempts = 0
        def count_tokens(self, model, text):
            return 100
        def generate(self, model, family, system, payload, limit, schema, stream=False):
            calls.append(("generate", json.loads(payload), self.network_attempts, stream))
            return Result(json.dumps({"variants": ["Первый", "Второй", "Третий"]}), model, None)
        def close(self):
            calls.append(("close",))
    monkeypatch.setattr(subject.providers, "adapter", lambda c: Adapter())
    return calls


def test_unsaved_workspace_suggestions_use_context_and_do_not_retry(fake):
    req = subject.Request(field="Название книги", context="Сказка о коте", count=3)
    out = subject.suggest(req, db())
    assert out == {"variants": ["Первый", "Второй", "Третий"], "provider": "deepseek", "model": "fake-model", "transport": "provider"}
    assert fake[0] == ("probe", {"operation": "structured"})
    assert fake[1][1]["context"] == "Сказка о коте"
    assert fake[1][2:] == (1, False)
    assert fake[-1] == ("close",)


def test_cross_project_book_is_rejected_before_provider(fake, monkeypatch):
    monkeypatch.setattr(subject.literature, "project", lambda db, p: SimpleNamespace(title="A", description="B"))
    def reject(*args):
        raise HTTPException(404, "Книга не найдена")
    monkeypatch.setattr(subject.literature, "book", reject)
    with pytest.raises(HTTPException) as exc:
        subject.suggest(subject.Request(project_id="p", book_id="other", field="Имя"), db())
    assert exc.value.status_code == 404
    assert fake == []


def test_incomplete_variants_rejected(fake, monkeypatch):
    class Partial:
        def count_tokens(self, *a): return 1
        def generate(self, *a, **k): return Result('{"variants":[" "]}', "m", None)
        def close(self): pass
    monkeypatch.setattr(subject.providers, "adapter", lambda c: Partial())
    with pytest.raises(HTTPException) as exc:
        subject.suggest(subject.Request(field="Идея"), db())
    assert exc.value.status_code == 502
    assert "invalid_structured_output" in exc.value.detail


def test_route_requires_owner():
    from fastapi.testclient import TestClient
    from bookfactory.main import app
    response = TestClient(app).post("/api/v1/text-suggestions", json={"field": "Идея"})
    assert response.status_code == 401
