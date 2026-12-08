import json
import os
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import text_suggestions as subject
from bookfactory.adapters import Result


@pytest.fixture
def fake(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'suggestions.db'}")
    subject.SuggestionTask.__table__.create(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(subject, "SessionLocal", factory)
    calls = []
    gen = {"connection_id": "a", "model": "author"}
    rev = {"connection_id": "b", "model": "reviewer"}
    monkeypatch.setattr(subject.providers, "effective", lambda *a: {"bindings": {"planner": gen, "style_reviewer": rev}})
    def binding(db, b):
        return (SimpleNamespace(id=b["connection_id"], provider=b["connection_id"], generation=1),
                SimpleNamespace(model=b["model"], input_limit=64000, output_limit=8000), "test")
    monkeypatch.setattr(subject.providers, "get_binding", binding)
    monkeypatch.setattr(subject.providers, "require_operation", lambda *a, **k: None)
    monkeypatch.setattr(subject, "manual", lambda *a: None)
    monkeypatch.setattr(subject, "limits", lambda db: {"version": 0, "values": {}})
    monkeypatch.setattr(subject, "permit", lambda: nullcontext())
    answers = {
        "author": {"variants": ["Первый", "Второй"]},
        "reviewer": {"verdicts": [{"index": 1, "status": "PASS", "reason": "Подходит"}, {"index": 2, "status": "REJECT", "reason": "Не соответствует теме"}]},
    }
    class Adapter:
        network_attempts = 0
        def count_tokens(self, model, text): return 100
        def generate(self, model, family, system, payload, limit, schema, stream=False):
            calls.append((model, json.loads(payload), self.network_attempts, stream, limit))
            return Result(json.dumps(answers[model], ensure_ascii=False), model, None)
        def close(self): pass
    monkeypatch.setattr(subject.providers, "adapter", lambda c: Adapter())
    yield factory, calls, answers, gen, rev
    engine.dispose()


def create(fake):
    factory, _, _, _, _ = fake
    with factory() as db:
        return subject.suggest(subject.Request(field="Название", count=2), "stable-key", db)


def test_reviewed_variants_are_durable_idempotent_and_unsaved(fake):
    factory, calls, _, _, _ = fake
    initial = create(fake)
    assert create(fake)["id"] == initial["id"]
    with factory() as db:
        with pytest.raises(HTTPException):
            subject.suggest(subject.Request(field="Другое", count=2), "stable-key", db)
    subject.run_one(initial["id"])
    with factory() as db:
        state = subject.get_suggestions(initial["id"], db)
        assert state["status"] == "queued" and "variants" not in state
    subject.run_one(initial["id"])
    subject.run_one(initial["id"])
    with factory() as db:
        result = subject.get_suggestions(initial["id"], db)
    assert result["variants"] == ["Первый"]
    assert result["review_model"] == "reviewer" and len(calls) == 2
    assert result["transport"] == "test"
    assert all(call[2:] == (1, False, 8000) for call in calls)
    assert calls[1][1]["variants"] == ["Первый", "Второй"]


def test_incomplete_review_never_returns_variants(fake):
    factory, _, answers, _, _ = fake
    answers["reviewer"] = {"verdicts": [{"index": 1, "status": "PASS", "reason": "Да"}]}
    task = create(fake)
    subject.run_one(task["id"])
    subject.run_one(task["id"])
    with factory() as db:
        result = subject.get_suggestions(task["id"], db)
    assert result["status"] == "failed" and "variants" not in result


def test_same_model_is_rejected_before_provider_request(fake):
    factory, calls, _, gen, rev = fake
    rev.update(gen)
    with factory() as db:
        with pytest.raises(HTTPException) as exc:
            subject.suggest(subject.Request(field="Идея"), "same", db)
    assert exc.value.status_code == 409 and calls == []


def test_shared_style_model_uses_the_proven_different_continuity_reviewer(fake, monkeypatch):
    factory, calls, _, generator, reviewer = fake
    reviewer.update(connection_id=generator["connection_id"])
    monkeypatch.setattr(subject.providers, "effective", lambda *a: {"bindings": {
        "planner": generator, "style_reviewer": generator, "continuity_reviewer": reviewer,
    }})
    validated = []
    monkeypatch.setattr(subject.providers, "require_operation", lambda connection, model, family, role, **_: validated.append(role))
    task = create(fake)
    with factory() as db:
        snapshot = db.get(subject.SuggestionTask, task["id"]).snapshot
        assert snapshot["bindings"][1]["role"] == "continuity_reviewer"
    subject.run_one(task["id"])
    subject.run_one(task["id"])
    with factory() as db:
        result = subject.get_suggestions(task["id"], db)
    assert result["variants"] == ["Первый"] and result["review_model"] == "reviewer"
    assert result["provider"] == result["review_provider"]
    assert [call[0] for call in calls] == ["author", "reviewer"]
    assert validated[-2:] == ["planner", "continuity_reviewer"]


def test_legacy_queued_suggestion_keeps_its_review_binding(fake):
    factory, calls, _, _, _ = fake
    task = create(fake)
    with factory.begin() as db:
        record = db.get(subject.SuggestionTask, task["id"])
        bindings = [dict(binding) for binding in record.snapshot["bindings"]]
        for binding in bindings:
            binding["generation"] = binding.pop("credential_generation")
            binding["resolved"] = binding.pop("resolved_model")
            binding.pop("role")
        snapshot = dict(record.snapshot)
        snapshot.pop("limits")
        record.snapshot = {**snapshot, "bindings": bindings, "policy": {}}
    subject.run_one(task["id"])
    subject.run_one(task["id"])
    with factory() as db:
        assert subject.get_suggestions(task["id"], db)["variants"] == ["Первый"]
    assert [call[0] for call in calls] == ["author", "reviewer"]
    assert [call[4] for call in calls] == [8000, 8000]


def test_suggestion_freezes_technical_limits_and_respects_model_cap(fake, monkeypatch):
    factory, calls, _, _, _ = fake
    saved = {"version": 2, "values": {"context_tokens": 128000, "review_output": 128000}}
    monkeypatch.setattr(subject, "limits", lambda db: saved)
    default_binding = subject.providers.get_binding

    def binding(db, target):
        connection, model, family = default_binding(db, target)
        model.input_limit = 128000
        model.output_limit = 32000 if target["model"] == "reviewer" else None
        return connection, model, family

    monkeypatch.setattr(subject.providers, "get_binding", binding)
    task = create(fake)
    monkeypatch.setattr(subject, "limits", lambda db: {"version": 3, "values": {"review_output": 16000}})
    subject.run_one(task["id"])
    subject.run_one(task["id"])
    with factory() as db:
        record = db.get(subject.SuggestionTask, task["id"])
        result = subject.get_suggestions(task["id"], db)
        assert record.snapshot["limits"] == saved
    assert result["transport"] == "test" and result["status"] == "succeeded"
    assert [(call[0], call[4]) for call in calls] == [("author", 128000), ("reviewer", 32000)]


def test_gemini_model_prefix_and_case_are_normalized():
    assert subject.model_identity(" Gemini ", " MODELS/Gemini-1 ") == subject.model_identity("gemini", "gemini-1")


def test_aliases_that_resolve_to_the_same_actual_model_are_blocked(fake, monkeypatch):
    factory, _, answers, _, _ = fake
    def binding(db, b):
        return (SimpleNamespace(id=b["connection_id"], provider="same", generation=1),
                SimpleNamespace(model=b["model"], input_limit=64000, output_limit=8000), "test")
    monkeypatch.setattr(subject.providers, "get_binding", binding)
    class SameModel:
        def count_tokens(self, *a): return 100
        def generate(self, model, *args, **kwargs):
            return Result(json.dumps(answers[model], ensure_ascii=False), "underlying-model", None)
        def close(self): pass
    monkeypatch.setattr(subject.providers, "adapter", lambda c: SameModel())
    task = create(fake)
    subject.run_one(task["id"])
    subject.run_one(task["id"])
    with factory() as db:
        result = subject.get_suggestions(task["id"], db)
    assert result["status"] == "failed" and "variants" not in result


def test_suggestions_do_not_show_a_response_from_a_different_pinned_model(fake, monkeypatch):
    factory, calls, _, _, _ = fake

    def binding(db, target):
        return (SimpleNamespace(id=target["connection_id"], provider="ollama", generation=1),
                SimpleNamespace(model=target["model"], input_limit=64000, output_limit=8000,
                                probes={"resolved/test": "pinned-" + target["model"]}), "test")

    monkeypatch.setattr(subject.providers, "get_binding", binding)
    task = create(fake)
    subject.run_one(task["id"])
    with factory() as db:
        result = subject.get_suggestions(task["id"], db)
    assert result["status"] == "failed" and "variants" not in result
    assert "другую версию модели" in result["error"]
    assert [call[0] for call in calls] == ["author"]


def test_expired_running_task_is_unknown_and_never_resent(fake):
    factory, calls, _, _, _ = fake
    task = create(fake)
    with factory.begin() as db:
        obj = db.get(subject.SuggestionTask, task["id"])
        obj.status, obj.lease = "running", 0
    with factory() as db:
        assert subject.candidate(db) is None
        assert subject.get_suggestions(task["id"], db)["status"] == "unknown_remote_outcome"
    subject.run_one(task["id"])
    assert not calls


def test_changed_project_context_invalidates_result(fake, monkeypatch):
    factory, _, _, _, _ = fake
    project = SimpleNamespace(title="До", description="Мир")
    monkeypatch.setattr(subject.literature, "project", lambda *a: project)
    with factory() as db:
        task = subject.suggest(subject.Request(project_id="p", field="Имя", count=2), "project-key", db)
    subject.run_one(task["id"])
    subject.run_one(task["id"])
    with factory() as db:
        assert subject.get_suggestions_by_key("project-key", db)["context_current"]
    project.title = "После"
    with factory() as db:
        assert not subject.get_suggestions_by_key("project-key", db)["context_current"]


def test_book_from_another_project_is_rejected_before_provider_request(fake, monkeypatch):
    factory, calls, _, _, _ = fake
    monkeypatch.setattr(subject.literature, "project", lambda *a: SimpleNamespace(title="A", description="B"))
    def reject(*args):
        raise HTTPException(404, "Книга не найдена")
    monkeypatch.setattr(subject.literature, "book", reject)
    with factory() as db, pytest.raises(HTTPException) as exc:
        subject.suggest(subject.Request(project_id="p", book_id="other", field="Имя"), "wrong-book", db)
    assert exc.value.status_code == 404 and calls == []


def test_route_requires_owner():
    from fastapi.testclient import TestClient
    from bookfactory.main import app
    response = TestClient(app).post("/api/v1/text-suggestions", json={"field": "Идея"})
    assert response.status_code == 401
