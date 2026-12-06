"""Opt-in PostgreSQL locking test; no providers or model calls."""

import os
os.environ.setdefault("DATABASE_URL", "sqlite://")
import pytest

from bookfactory import jobs
from test_postgres_integration import postgres  # noqa: F401
from test_revalidation_extraction_reuse import pending


def test_locked_extractor_candidate_never_triggers_fresh_fallback(postgres, monkeypatch):
    client, base, _, original_id, task_id = pending(postgres.kw["bind"])
    calls = []
    monkeypatch.setattr(jobs, "start", lambda *a, **k: calls.append(True))
    try:
        with postgres() as holder:
            assert jobs.locked(holder, original_id) is not None
            response = client.post(base + f"/revalidations/{task_id}/run")
            assert response.status_code == 200, response.text
            assert response.json()["status"] == "paused_review" and not calls
            holder.rollback()
    finally:
        client.close()


def test_candidate_becoming_unknown_before_lock_never_triggers_fallback(postgres, monkeypatch):
    client, base, _, original_id, task_id = pending(postgres.kw["bind"])
    calls = []
    real_status = jobs.reusable_source_status
    def update_between_reads(run):
        eligible = real_status(run)
        with postgres.begin() as other:
            other.get(jobs.Run, original_id).status = "unknown_remote_outcome"
        return eligible
    monkeypatch.setattr(jobs, "reusable_source_status", update_between_reads)
    monkeypatch.setattr(jobs, "start", lambda *a, **k: calls.append(True))
    try:
        response = client.post(base + f"/revalidations/{task_id}/run")
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "paused_review" and not calls
    finally:
        client.close()


@pytest.mark.parametrize("field", ["revision", "kind", "source_text", "routing", "steps"])
def test_candidate_changes_between_search_and_lock_never_trigger_fallback(postgres, monkeypatch, field):
    client, base, _, original_id, task_id = pending(postgres.kw["bind"])
    calls = []
    real_status = jobs.reusable_source_status
    def update_between_reads(run):
        eligible = real_status(run)
        with postgres.begin() as other:
            row = other.get(jobs.Run, original_id)
            if field == "revision": row.source = {**row.source, "scene_revision_id": "another"}
            if field == "kind": row.kind = "write"
            if field == "source_text": row.source = {**row.source, "text": "changed"}
            if field == "routing": row.routing = {"changed": True}
            if field == "steps": row.steps = [{"status": "succeeded", "changed": True}]
        return eligible
    monkeypatch.setattr(jobs, "reusable_source_status", update_between_reads)
    monkeypatch.setattr(jobs, "start", lambda *a, **k: calls.append(True))
    try:
        response = client.post(base + f"/revalidations/{task_id}/run")
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "paused_review" and not calls
    finally:
        client.close()
