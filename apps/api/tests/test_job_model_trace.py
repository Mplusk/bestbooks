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
        "style_reviewer": {"connection_id": connection_id, "model": "reviewer"},
    }
    with factory.begin() as db:
        db.add(providers.Connection(id=connection_id, provider="openai", name="Тест", generation=1))
        db.flush()
        for model in ("selected", "backup", "reviewer", "new-setting"):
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
