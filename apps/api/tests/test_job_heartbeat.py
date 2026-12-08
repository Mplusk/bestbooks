"""Lease recovery and fencing without provider calls."""

import logging
from threading import Event

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from test_job_model_trace import trace_job  # noqa: F401
from test_private_workspace import site  # noqa: F401
from bookfactory import jobs


def test_heartbeat_retries_db_failure_without_logging_sql(monkeypatch, caplog):
    finished = Event()
    attempts = []

    class ImmediateTicks:
        def wait(self, timeout):
            return finished.is_set()

        def set(self):
            finished.set()

    class LostConnection(Exception):
        sqlstate = "08006"

    def renew(id, fence, model):
        attempts.append((id, fence, model))
        if len(attempts) == 1:
            raise OperationalError("private SQL", {"private": "binding"}, LostConnection("private server response"))
        finished.set()

    monkeypatch.setattr(jobs, "ThreadEvent", ImmediateTicks)
    monkeypatch.setattr(jobs, "_heartbeat_once", renew)
    with caplog.at_level(logging.WARNING, logger=jobs.__name__):
        with jobs.heartbeat("fixture", 6):
            assert finished.wait(2)

    assert attempts == [("fixture", 6, jobs.Run), ("fixture", 6, jobs.Run)]
    assert "OperationalError, SQLSTATE=08006" in caplog.text
    assert "private" not in caplog.text


def test_heartbeat_renews_only_current_fence(trace_job, monkeypatch):
    _, factory, _, _, run_id, _ = trace_job
    monkeypatch.setattr(jobs, "now", lambda: 100)
    with factory.begin() as db:
        run = db.get(jobs.Run, run_id)
        run.status, run.fence, run.lease = "running", 3, 90

    jobs._heartbeat_once(run_id, 2)
    with factory() as db:
        assert db.get(jobs.Run, run_id).lease == 90
    jobs._heartbeat_once(run_id, 3)
    with factory() as db:
        assert db.get(jobs.Run, run_id).lease == 199


def test_postgres_heartbeat_has_a_bounded_lock_wait(trace_job, monkeypatch):
    _, factory, _, _, run_id, _ = trace_job
    monkeypatch.setattr(jobs, "now", lambda: 100)
    with factory.begin() as db:
        if db.get_bind().dialect.name != "postgresql":
            pytest.skip("Требуется PostgreSQL")
        run = db.get(jobs.Run, run_id)
        run.status, run.fence, run.lease = "running", 3, 90

    with factory.begin() as holder:
        holder.scalar(select(jobs.Run).where(jobs.Run.id == run_id).with_for_update())
        with pytest.raises(OperationalError) as failure:
            jobs._heartbeat_once(run_id, 3)
        assert failure.value.orig.sqlstate == "55P03"
        assert holder.get(jobs.Run, run_id).lease == 90

    jobs._heartbeat_once(run_id, 3)
    with factory() as db:
        assert db.get(jobs.Run, run_id).lease == 199
