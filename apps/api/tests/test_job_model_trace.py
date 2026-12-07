"""Exercise the locked route and response evidence with a synthetic adapter."""

from contextlib import nullcontext
import os

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import jobs, permits, providers
from bookfactory.adapters import ProviderError, Result
from test_private_workspace import P, login, site as site


@pytest.fixture
def trace_job(site, monkeypatch):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + "/projects", json={"title": "Роман"}).json()["id"]
    book = client.post(P + f"/projects/{project}/books", json={"title": "Книга"}).json()["id"]
    scene = client.post(P + f"/projects/{project}/books/{book}/scenes", json={"title": "Утро", "text": "Рассвет."}).json()["id"]
    connection_id = providers.uid()
    bindings = {
        "extractor": {"connection_id": connection_id, "model": "selected", "fallbacks": [
            {"connection_id": connection_id, "model": "backup", "reasons": ["model_unavailable"]},
        ]},
        "continuity_reviewer": {"connection_id": connection_id, "model": "reviewer"},
        "style_reviewer": {"connection_id": connection_id, "model": "reviewer2"},
    }
    with factory.begin() as db:
        db.add(providers.Connection(id=connection_id, provider="openai", name="Тест", generation=1))
        db.flush()
        for model in ("selected", "backup", "reviewer", "reviewer2", "new-setting"):
            db.add(providers.Catalog(connection_id=connection_id, model=model, name=model, raw={}, methods=[], probes={
                "responses/structured": {"result": "supported", "generation": 1},
                "resolved/responses": "version-" + model,
            }))
        db.add(providers.Profile(scope=project, preset="custom", bindings=bindings))
    monkeypatch.setattr(permits, "permit", lambda *_: nullcontext())
    monkeypatch.setattr(jobs, "heartbeat", lambda *_: nullcontext())
    created = client.post(P + "/jobs", json={"project_id": project, "scene_id": scene, "kind": "review"})
    assert created.status_code == 202, created.text
    return client, factory, project, connection_id, created.json()["id"], bindings


def adapter(monkeypatch, responses):
    calls = []

    class FixtureTransport:
        def count_tokens(self, *_):
            return 100

        def generate(self, model, family, *args, **kwargs):
            calls.append((model, family))
            answer = responses.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return Result('{"facts": []}', answer, "fixture-response")

        def close(self):
            pass

    monkeypatch.setattr(jobs, "adapter", lambda _: FixtureTransport())
    return calls


def test_editor_is_stopped_before_a_fourth_provider_call(trace_job, monkeypatch):
    client, factory, _, _, run_id, _ = trace_job
    with factory.begin() as db:
        run = db.get(jobs.Run, run_id)
        run.kind = "write"
        run.routing = {**run.routing, "sequence": ["editor"], "configuration": {
            "policies": {"values": {"repair_rounds": 5}}}}
        run.steps = [{"role": "editor", "status": status} for status in ("succeeded", "failed", "succeeded")]
        run.stage = 0
    calls = adapter(monkeypatch, [])
    jobs.execute.run(run_id)
    detail = client.get(P + "/jobs/" + run_id).json()
    assert calls == []
    assert detail["status"] == "paused_review"
    assert "этапов редактора" in detail["error"] and "3" in detail["error"]


def test_frozen_model_is_sent_and_actual_model_is_recorded(trace_job, monkeypatch):
    client, factory, project, connection_id, run_id, bindings = trace_job
    calls = adapter(monkeypatch, ["version-selected"])
    with factory.begin() as db:
        db.add(providers.Profile(scope=project, preset="custom", bindings={
            **bindings, "extractor": {"connection_id": connection_id, "model": "new-setting"},
        }))
    jobs.execute.run(run_id)
    detail = client.get(P + "/jobs/" + run_id).json()
    assert calls == [("selected", "responses")]
    assert detail["routing_snapshot"]["bindings"]["extractor"]["model"] == "selected"
    step = detail["steps"][0]
    assert step["model"] == "selected" and step["actual_model"] == "version-selected"
    assert step["transport"] == "test" and step["fallback_index"] is None


def test_job_detail_exposes_usage_with_test_transport_separately(trace_job):
    client, factory, _, _, run_id, _ = trace_job
    with factory.begin() as db:
        run = db.get(jobs.Run, run_id)
        run.steps = [{"role": "extractor", "status": "succeeded", "provider": "ollama",
                      "model": "chosen", "actual_model": "actual", "transport": "test",
                      "usage": {"prompt_tokens": 60, "completion_tokens": 7}}]
    response = client.get(P + "/jobs/" + run_id)
    assert response.status_code == 200
    summary = response.json()["usage_summary"]
    assert summary["totals_by_transport"]["test"]["input_tokens"] == 60
    assert summary["totals_by_transport"]["provider"]["input_tokens"] is None
    assert summary["calls"][0]["actual_model"] == "actual"


def test_new_credentials_do_not_silently_change_a_queued_request(trace_job, monkeypatch):
    client, factory, _, connection_id, run_id, _ = trace_job
    calls = adapter(monkeypatch, [])
    with factory.begin() as db:
        db.get(providers.Connection, connection_id).generation = 2
        db.get(providers.Catalog, (connection_id, "selected")).probes = {
            "responses/structured": {"result": "supported", "generation": 2},
        }
    jobs.execute.run(run_id)
    detail = client.get(P + "/jobs/" + run_id).json()
    assert calls == []
    assert detail["status"] == "paused_stale" and "Подключение модели изменилось" in detail["error"]


def test_incomplete_diagnostic_is_recorded_on_failed_step(trace_job, monkeypatch):
    client, _, _, _, run_id, _ = trace_job
    error = ProviderError("incomplete")
    error.bookfactory_attempts = [{"operation": "chat_completions", "attempt": 1}]
    error.bookfactory_result = {"transport": "test", "provider_finish_reason": "length",
        "actual_model": "deepseek-flash", "response_id": "88beaa90-17fd-45fc-939c-2ef75e2d913c",
        "usage": {"completion_tokens": 60, "completion_tokens_details": {"reasoning_tokens": 50}}}
    def fail(*_args, **_kwargs):
        raise error
    monkeypatch.setattr(jobs, "call", fail)
    jobs.execute.run(run_id)
    detail = client.get(P + "/jobs/" + run_id).json()
    assert detail["status"] == "paused_provider" and detail["error"] == "incomplete"
    step = detail["steps"][0]
    assert step["status"] == "failed" and step["transport"] == "test"
    assert step["provider_finish_reason"] == "length" and step["usage"]["completion_tokens"] == 60
    assert step["actual_model"] == "deepseek-flash" and step["response_id"] == error.bookfactory_result["response_id"]


def test_new_flash_extractor_route_freezes_effort_and_budget_without_provider_call(trace_job):
    client, factory, project, connection_id, _, _ = trace_job
    with factory.begin() as db:
        connection = db.get(providers.Connection, connection_id)
        connection.provider = "ollama"
        profile = db.query(providers.Profile).filter_by(scope=project, preset="custom").one()
        profile.bindings = {
            "extractor": {"connection_id": connection_id, "model": "glm-5.3-flash", "output_limit": 64000},
            "continuity_reviewer": {"connection_id": connection_id, "model": "reviewer"},
            "style_reviewer": {"connection_id": connection_id, "model": "glm-5.3", "output_limit": 64000},
        }
        for model in ("glm-5.3-flash", "reviewer", "glm-5.3"):
            row = db.query(providers.Catalog).filter_by(connection_id=connection_id, model=model).first()
            if not row:
                row = providers.Catalog(connection_id=connection_id, model=model, name=model, raw={}, methods=[])
                db.add(row)
            row.probes = {"chatCompletions/structured": {"result": "supported", "generation": 1},
                          "resolved/chatCompletions": "version-" + model}
        book = db.query(jobs.literature.Book).filter_by(project_id=project).one()
        book_id = book.id
    scene = client.post(P + f"/projects/{project}/books/{book_id}/scenes", json={"title": "Новая", "text": "Сцена."}).json()["id"]
    created = client.post(P + "/jobs", json={"project_id": project, "scene_id": scene, "kind": "review"})
    assert created.status_code == 202, created.text
    with factory() as db:
        bindings = db.get(jobs.Run, created.json()["id"]).routing["bindings"]
        target = bindings["extractor"]
        assert target["output_limit"] == 64000
        assert target["reasoning_effort"] == "high" and target["extraction_output_default"] == 128000
        assert bindings["style_reviewer"]["output_limit"] == 64000
        assert bindings["style_reviewer"]["reasoning_effort"] == "high"


def test_known_identical_reviewer_models_are_rejected_before_provider_calls(trace_job, monkeypatch):
    client, factory, project, connection_id, run_id, bindings = trace_job
    with factory() as db:
        scene_id = db.get(jobs.Run, run_id).scene_id
    monkeypatch.setattr(jobs, "call", lambda *_args, **_kwargs: pytest.fail("No provider call expected"))
    reviewer = {"connection_id": connection_id, "model": "reviewer"}
    with factory.begin() as db:
        db.add(providers.Profile(scope=project, preset="custom", bindings={
            **bindings, "continuity_reviewer": reviewer, "style_reviewer": reviewer,
        }))
    refused = client.post(P + "/jobs", json={"project_id": project, "scene_id": scene_id, "kind": "review"})
    assert refused.status_code == 409 and "одной фактической модели" in refused.json()["detail"]
    with factory.begin() as db:
        db.add(providers.Profile(scope=project, preset="openai", bindings={
            **bindings, "continuity_reviewer": reviewer, "style_reviewer": reviewer,
        }))
    refused_preset = client.post(P + "/jobs", json={"project_id": project, "scene_id": scene_id, "kind": "review"})
    assert refused_preset.status_code == 409 and "одной фактической модели" in refused_preset.json()["detail"]
    # A distinct resolved backup makes independence possible, but the normal
    # runtime evidence check must still inspect the actual responses.
    with factory.begin() as db:
        db.add(providers.Profile(scope=project, preset="custom", bindings={
            **bindings, "continuity_reviewer": reviewer,
            "style_reviewer": {**reviewer, "fallbacks": [{"connection_id": connection_id,
                "model": "reviewer2", "reasons": ["model_unavailable"]}]},
        }))
    allowed = client.post(P + "/jobs", json={"project_id": project, "scene_id": scene_id, "kind": "review"})
    assert allowed.status_code == 202, allowed.text


def test_provider_version_drift_preserves_trace_but_stops_the_stage(trace_job, monkeypatch):
    client, _, _, _, run_id, _ = trace_job
    calls = adapter(monkeypatch, ["different-actual-version"])
    jobs.execute.run(run_id)
    detail = client.get(P + "/jobs/" + run_id).json()
    assert calls == [("selected", "responses")]
    assert detail["status"] == "paused_stale" and detail["completed_steps"] == 0
    step = detail["steps"][0]
    assert step["status"] == "model_version_changed" and step["actual_model"] == "different-actual-version"
    assert "extraction" not in step


def test_manually_resuming_failed_backup_keeps_the_same_route(trace_job, monkeypatch):
    client, _, _, _, run_id, _ = trace_job
    calls = adapter(monkeypatch, [ProviderError("model_unavailable"), ProviderError("permission"), "version-backup"])
    jobs.execute.run(run_id)
    jobs.execute.run(run_id)
    assert client.get(P + "/jobs/" + run_id).json()["status"] == "paused_provider"
    assert client.post(P + "/jobs/" + run_id + "/resume").status_code == 200
    jobs.execute.run(run_id)
    detail = client.get(P + "/jobs/" + run_id).json()
    assert calls == [("selected", "responses"), ("backup", "responses"), ("backup", "responses")]
    assert [s["fallback_index"] for s in detail["steps"]] == [None, 0, 0]
    assert detail["steps"][-1]["actual_model"] == "version-backup"
