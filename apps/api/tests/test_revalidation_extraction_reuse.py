"""Synthetic revalidation provenance; no model/network is called."""

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")

import pytest
from bookfactory import jobs, literature, revalidation
from test_private_workspace import site  # noqa: F401
from test_job_model_trace import adapter, trace_job  # noqa: F401
from test_revalidation_storylines import client_for


def pending(engine, *, old_status="paused_review"):
    client = client_for(engine)
    project = client.post("/api/v1/projects", json={"title": "Мир"}).json()["id"]
    base = f"/api/v1/projects/{project}"
    book = client.post(base + "/books", json={"title": "Книга"}).json()["id"]
    scene = client.post(base + f"/books/{book}/scenes", json={"title": "Сцена", "text": "Текст."}).json()
    with client.factory.begin() as db:
        run = jobs.Run(id=literature.uid(), project_id=project, scene_id=scene["id"], kind="review",
            body_hash="synthetic", status=old_status, source={"scene_revision_id": scene["revision_id"]},
            routing={}, steps=[])
        task = revalidation.Revalidation(id=literature.uid(), project_id=project, trigger_id="change:one",
            trigger_kind="world_event", scene_id=scene["id"], revision_id=scene["revision_id"], status="pending")
        db.add_all([run, task])
        return client, base, scene, run.id, task.id


def test_unanchored_revalidation_prefers_existing_extraction(isolated_engine, monkeypatch):
    with_client = pending(isolated_engine)
    client, base, scene, original_id, task_id = with_client
    calls = []
    try:
        def fake_start(db, data, key=None, commit=False):
            calls.append(data.reuse_extraction_run_id)
            assert data.reuse_extraction_run_id == original_id
            run = jobs.Run(id=literature.uid(), project_id=data.project_id, scene_id=data.scene_id,
                kind="review", status="queued", body_hash="synthetic", stage=1,
                source={"scene_revision_id": scene["revision_id"]}, routing={}, steps=[])
            db.add(run); db.flush()
            return run
        monkeypatch.setattr(jobs, "start", fake_start)
        response = client.post(base + f"/revalidations/{task_id}/run")
        assert response.status_code == 200 and response.json()["status"] == "queued"
        assert calls == [original_id]
    finally:
        client.close()


def test_incompatible_unanchored_source_keeps_full_review_fallback(isolated_engine, monkeypatch):
    client, base, scene, original_id, task_id = pending(isolated_engine)
    calls = []
    try:
        def fake_start(db, data, key=None, commit=False):
            calls.append(data.reuse_extraction_run_id)
            if data.reuse_extraction_run_id:
                raise jobs.IncompatibleExtraction()
            run = jobs.Run(id=literature.uid(), project_id=data.project_id, scene_id=data.scene_id,
                kind="review", status="queued", body_hash="synthetic", stage=0,
                source={"scene_revision_id": scene["revision_id"]}, routing={}, steps=[])
            db.add(run); db.flush()
            return run
        monkeypatch.setattr(jobs, "start", fake_start)
        response = client.post(base + f"/revalidations/{task_id}/run")
        assert response.status_code == 200 and response.json()["status"] == "queued"
        assert calls == [original_id, None]
    finally:
        client.close()


def test_failed_retry_keeps_old_run_link_and_later_unknown_stops(isolated_engine, monkeypatch):
    from fastapi import HTTPException
    client, base, _, original_id, task_id = pending(isolated_engine)
    calls = []
    try:
        with client.factory.begin() as db:
            task = db.get(revalidation.Revalidation, task_id)
            task.status, task.run_id = "paused_review", original_id
        def fake_start(db, data, key=None, commit=False):
            calls.append(data.reuse_extraction_run_id)
            if data.reuse_extraction_run_id:
                raise jobs.IncompatibleExtraction()
            raise HTTPException(409, "Нет провайдера")
        monkeypatch.setattr(jobs, "start", fake_start)
        failed = client.post(base + f"/revalidations/{task_id}/run").json()
        assert failed["status"] == "paused_provider" and failed["run_id"] == original_id
        assert calls == [original_id, None]
        with client.factory.begin() as db:
            db.get(jobs.Run, original_id).status = "unknown_remote_outcome"
        stopped = client.post(base + f"/revalidations/{task_id}/run").json()
        assert stopped["status"] == "paused_review" and stopped["run_id"] == original_id
        assert calls == [original_id, None]
    finally:
        client.close()


@pytest.mark.parametrize("where", ["status", "error", "step", "step_status", "broken_link", "source_shape", "steps_shape"])
def test_uncertain_previous_revalidation_never_retries(isolated_engine, monkeypatch, where):
    client, base, scene, original_id, task_id = pending(isolated_engine)
    try:
        with client.factory.begin() as db:
            task = db.get(revalidation.Revalidation, task_id)
            task.status, task.run_id = "paused_review", original_id
            previous = db.get(jobs.Run, original_id)
            if where == "status": previous.status = "unknown_remote_outcome"
            if where == "error": previous.status, previous.error = "cancelled", "unknown_remote_outcome"
            if where == "step": previous.steps = [{"status": "failed", "error": "unknown_remote_outcome"}]
            if where == "step_status": previous.steps = [{"status": "unknown_remote_outcome"}]
            if where == "broken_link": previous.source = {"scene_revision_id": "other"}
            if where == "source_shape": previous.source = ["not-a-dictionary"]
            if where == "steps_shape": previous.steps = ["not-a-step"]
        calls = []
        monkeypatch.setattr(jobs, "start", lambda *a, **k: calls.append(True))
        response = client.post(base + f"/revalidations/{task_id}/run")
        assert response.status_code == 200 and response.json()["status"] == "paused_review"
        assert response.json()["run_id"] == original_id and response.json()["attempts"] == 0
        assert not calls
    finally:
        client.close()


@pytest.mark.parametrize("corruption", ["unknown_step", "source_shape", "steps_shape"])
def test_refresh_does_not_promote_or_retry_corrupt_succeeded_run(isolated_engine, monkeypatch, corruption):
    client, base, _, original_id, task_id = pending(isolated_engine)
    try:
        with client.factory.begin() as db:
            task = db.get(revalidation.Revalidation, task_id)
            task.status, task.run_id = "running", original_id
            previous = db.get(jobs.Run, original_id)
            previous.status = "succeeded"
            if corruption == "unknown_step": previous.steps = [{"status": "unknown_remote_outcome"}]
            if corruption == "source_shape": previous.source = ["not-a-dictionary"]
            if corruption == "steps_shape": previous.steps = ["not-a-step"]
        calls = []
        monkeypatch.setattr(jobs, "start", lambda *a, **k: calls.append(True))
        response = client.post(base + f"/revalidations/{task_id}/run")
        assert response.status_code == 200 and response.json()["status"] == "paused_review", response.text
        assert response.json()["run_id"] == original_id and not calls
    finally:
        client.close()


def test_refresh_rejects_active_run_of_another_revision(isolated_engine, monkeypatch):
    client, base, _, original_id, task_id = pending(isolated_engine)
    try:
        with client.factory.begin() as db:
            task = db.get(revalidation.Revalidation, task_id)
            task.status, task.run_id = "running", original_id
            previous = db.get(jobs.Run, original_id)
            previous.status, previous.source = "queued", {"scene_revision_id": "another"}
        calls = []
        monkeypatch.setattr(jobs, "start", lambda *a, **k: calls.append(True))
        response = client.post(base + f"/revalidations/{task_id}/run")
        assert response.status_code == 200 and response.json()["status"] == "paused_review", response.text
        assert response.json()["run_id"] == original_id and not calls
    finally:
        client.close()


@pytest.mark.parametrize("simulate_provider_evidence", [False, True])
def test_real_start_gate_preserves_provenance_and_queues_reviewers(trace_job, monkeypatch, simulate_provider_evidence):
    """The adapter is fake even when this test isolates a provider identity gate."""
    client, factory, project, _, original_id, _ = trace_job
    model_calls = adapter(monkeypatch, ["version-selected"])
    jobs.execute.run(original_id)
    assert model_calls == [("selected", "responses")]
    with factory.begin() as db:
        run = db.get(jobs.Run, original_id)
        assert run.steps[0]["transport"] == "test"
        run.status = "paused_review"
        scene_id, revision_id = run.scene_id, run.source["scene_revision_id"]
        task = revalidation.Revalidation(id=literature.uid(), project_id=project, trigger_id="change:one",
            trigger_kind="world_event", scene_id=scene_id, revision_id=revision_id, status="pending")
        db.add(task); task_id = task.id
    if simulate_provider_evidence:
        # Isolate compatibility logic while leaving persisted transport=test.
        real = literature.scene_step_identity
        def fake_provider(run, role, step):
            return real(run, role, {**step, "transport": "provider"})
        monkeypatch.setattr(literature, "scene_step_identity", fake_provider)
    response = client.post(f"/api/v1/projects/{project}/revalidations/{task_id}/run")
    assert response.status_code == 200 and response.json()["status"] == "queued", response.text
    with factory() as db:
        next_run = db.get(jobs.Run, response.json()["run_id"])
        if simulate_provider_evidence:
            assert next_run.stage == 1 and next_run.steps[0]["status"] == "reused"
            assert next_run.steps[0]["origin_run_id"] == original_id
            assert next_run.steps[0]["transport"] == "test"
            assert next_run.routing["sequence"][next_run.stage:] == ["continuity_reviewer", "style_reviewer"]
        else:
            assert next_run.stage == 0 and not next_run.steps
    assert model_calls == [("selected", "responses")]
