"""Runs only on an explicitly provisioned disposable PostgreSQL and Redis pair."""

import os
import time
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import dispatcher, jobs, literature, providers
from bookfactory import main  # noqa: F401 — register every model for isolated metadata creation
from bookfactory.db import Base


@pytest.fixture
def postgres(monkeypatch):
    address = os.getenv("BOOKFACTORY_TEST_POSTGRES")
    if not address:
        pytest.skip("Требуется отдельная тестовая PostgreSQL")
    admin = sa.create_engine(address)
    schema = "bf_test_" + uuid4().hex
    with admin.begin() as db:
        db.execute(sa.schema.CreateSchema(schema))
    engine = sa.create_engine(
        address, connect_args={"options": "-csearch_path=" + schema + ",public"}
    )
    try:
        # Create actual tables in the isolated schema even when public also has migrations.
        with engine.begin() as conn:
            Base.metadata.create_all(conn, checkfirst=False)
        factory = sessionmaker(engine, expire_on_commit=False)
        for mod in (jobs, dispatcher, providers):
            monkeypatch.setattr(mod, "SessionLocal", factory)
        yield factory
    finally:
        engine.dispose()
        with admin.begin() as db:
            db.execute(sa.schema.DropSchema(schema, cascade=True))
        admin.dispose()


def test_concurrent_edits_have_one_winner(postgres):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from fastapi import HTTPException

    with postgres() as db:
        project = literature.create_project(literature.ProjectCreate(title="Тест Postgres"), db)[
            "id"
        ]
        book = literature.create_book(project, literature.BookCreate(title="Первая"), db)["id"]
        scene = literature.create_scene(
            project, book, literature.SceneCreate(title="На станции", text="Утро."), db
        )
    ready = Barrier(2, timeout=10)

    def save(text):
        with postgres() as db:
            ready.wait()
            try:
                literature.update_scene(
                    project,
                    scene["id"],
                    literature.SceneUpdate(text=text, expected_revision_id=scene["revision_id"]),
                    db,
                )
            except HTTPException as error:
                return error.status_code
            return 200

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(save, ("Первый текст", "Второй текст"))) == [200, 409]
    with postgres() as db:
        assert len(literature.list_revisions(project, scene["id"], db)) == 2


def test_noop_and_edit_are_serialized_against_expected_revision(postgres):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from fastapi import HTTPException

    with postgres() as db:
        project = literature.create_project(literature.ProjectCreate(title="No-op race"), db)["id"]
        book = literature.create_book(project, literature.BookCreate(title="Book"), db)["id"]
        scene = literature.create_scene(project, book, literature.SceneCreate(title="Scene", text="Утро."), db)
    start = Barrier(2, timeout=10)

    def save(text):
        with postgres() as db:
            start.wait()
            try:
                result = literature.update_scene(project, scene["id"], literature.SceneUpdate(
                    text=text, expected_revision_id=scene["revision_id"]), db)
                return 200, result["revision_id"]
            except HTTPException as error:
                return error.status_code, None

    with ThreadPoolExecutor(2) as pool:
        noop, edit = list(pool.map(save, ("Утро.", "Вечер.")))
    assert edit[0] == 200 and edit[1] != scene["revision_id"]
    assert noop in ((200, scene["revision_id"]), (409, None))
    with postgres() as db:
        assert len(literature.list_revisions(project, scene["id"], db)) == 2
        assert literature.get_scene(project, scene["id"], db)["text"] == "Вечер."


def test_concurrent_accepts_preserve_canon_and_serialize_on_project(postgres, monkeypatch):
    """Two independent transactions must not reaccept one accepted revision."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from fastapi import HTTPException
    from bookfactory import lqe_independent
    from bookfactory.branches import CanonCommit, main_branch

    context = {"text": "Утро."}
    entered, release, contender_started = Event(), Event(), Event()

    def hold_first_review(*_):
        entered.set()
        assert release.wait(10)

    # Isolate transactional acceptance from independently tested model evidence.
    # No external transport or model is called by this test.
    monkeypatch.setattr(literature, "require_current_scene_review_method", hold_first_review)
    monkeypatch.setattr(lqe_independent, "require_latest_for_acceptance", lambda *_: None)
    monkeypatch.setattr(jobs, "scene_context", lambda *_: context)
    with postgres() as db:
        project = literature.create_project(literature.ProjectCreate(title="Canon lock"), db)["id"]
        book = literature.create_book(project, literature.BookCreate(title="Book"), db)["id"]
        scene = literature.create_scene(project, book, literature.SceneCreate(title="Scene", text="Утро."), db)
        fact = literature.Fact(id=literature.uid(), project_id=project, subject="Утро",
            predicate="decorative_detail", value="Утро.", source_type="model_extraction",
            status="proposal", source_revision_id=scene["revision_id"], modality="narrated_observation")
        report = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene["id"],
            revision_id=scene["revision_id"], status="PASS", issues=[], coverage={
                "kind": "final_validation", "branch_id": None, "not_run": [],
                "base_canon_head_id": None, "source_manifest_hash": literature.manifest_hash(context),
                "canon_fact_ids": [fact.id]})
        fact_id, report_id = fact.id, report.id
        db.add_all([fact, report])
        db.commit()

    def accept(second=False):
        if second:
            assert entered.wait(10)
            contender_started.set()
        with postgres() as db:
            try:
                literature.accept_scene(project, scene["id"], literature.Accept(
                    check_id=report_id, expected_revision_id=scene["revision_id"],
                    expected_canon_head_id=None), db)
                return 200
            except HTTPException as error:
                return error.status_code

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(accept)
        second = pool.submit(accept, True)
        try:
            assert entered.wait(10) and contender_started.wait(10)
            assert not second.done(), "Second acceptance bypassed the project transaction lock"
        finally:
            release.set()
        assert first.result(timeout=10) == 200
        assert second.result(timeout=10) == 409

    with postgres() as db:
        commits = db.scalars(sa.select(CanonCommit).where(CanonCommit.project_id == project)).all()
        assert len(commits) == 1 and commits[0].fact_ids == [fact_id]
        assert main_branch(db, project).canon_head_id == commits[0].id
        assert db.get(literature.Fact, fact_id).status == "accepted"


def test_reuse_never_waits_for_or_accepts_locked_source(postgres):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    with postgres() as db:
        project = literature.create_project(literature.ProjectCreate(title="Reuse lock"), db)["id"]
        db.add(jobs.Run(id="old", project_id=project, kind="review", body_hash="original",
                        status="paused_review", source={}, routing={}, steps=[]))
        db.commit()
    locked, release = Event(), Event()

    def hold_source():
        with postgres.begin() as db:
            assert jobs.locked(db, "old") is not None
            locked.set()
            assert release.wait(10)

    def try_reuse():
        assert locked.wait(10)
        with postgres() as db:
            data = jobs.TaskInput(project_id=project, scene_id="s", kind="review", reuse_extraction_run_id="old")
            with pytest.raises(jobs.IncompatibleExtraction):
                jobs.start(db, data)

    with ThreadPoolExecutor(2) as pool:
        holder = pool.submit(hold_source)
        contender = pool.submit(try_reuse)
        try:
            contender.result(timeout=5)
        finally:
            release.set()
        holder.result(timeout=10)


def test_snapshot_checkpoint_history_rejects_busy_row_and_refreshes_after_release(postgres):
    """Two real PostgreSQL transactions exercise SKIP LOCKED, with no model call."""
    from fastapi import HTTPException

    with postgres() as db:
        project = literature.create_project(literature.ProjectCreate(title="Snapshot lock"), db)["id"]
        book = literature.create_book(project, literature.BookCreate(title="Book"), db)["id"]
        scene = literature.create_scene(project, book, literature.SceneCreate(title="Scene", text="Утро."), db)
        import hashlib
        snapshot = {"method": "extraction-candidate-v1", "project_id": project, "scene_id": scene["id"], "revision_id": scene["revision_id"],
                    "revision_sha256": hashlib.sha256("Утро.".encode()).hexdigest()}
        snapshot["snapshot_hash"] = literature.manifest_hash(snapshot)
        db.add(jobs.Run(id="snapshot-lock", project_id=project, scene_id=scene["id"],
                        kind="correction_review", body_hash="test", status="paused_review",
                        source={"scene_revision_id": scene["revision_id"], "text": "Утро.",
                                "correction_snapshot": snapshot}, routing={}, steps=[]))
        db.commit()
    with postgres() as holder, postgres() as reader:
        prior = reader.scalars(sa.select(jobs.Run).where(jobs.Run.id == "snapshot-lock")).all()
        assert jobs.locked(holder, "snapshot-lock") is not None
        literature.project(reader, project, writable=True)
        with pytest.raises(HTTPException) as error:
            jobs.lock_snapshot_attempt_history(reader, project, scene["id"], prior)
        assert error.value.status_code == 409
        holder.get(jobs.Run, "snapshot-lock").status = "unknown_remote_outcome"
        holder.commit()
        rows = jobs.lock_snapshot_attempt_history(reader, project, scene["id"], prior)
        assert len(rows) == 1 and rows[0].status == "unknown_remote_outcome"


def test_actual_redis_worker_and_watchdog(postgres, monkeypatch):
    from celery.contrib.testing.worker import start_worker

    redis_url = os.getenv("BOOKFACTORY_TEST_REDIS")
    if not redis_url:
        pytest.skip("Требуется отдельная тестовая Redis")
    queue = "bf_test_" + uuid4().hex
    monkeypatch.setenv("APP_SECRET", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")
    monkeypatch.setitem(jobs.celery.conf, "broker_url", redis_url)
    monkeypatch.setitem(jobs.celery.conf, "task_default_queue", queue)
    monkeypatch.setitem(jobs.celery.conf, "task_routes", {"bookfactory.execute": {"queue": queue}})

    def fixture_call(binding, connection, role, *_):
        review = {k: {"status": "PASS", "reason": "Соответствует"} for k in ("canon", "source_fidelity", "completeness")}
        return {
            "role": role,
            "status": "succeeded",
            "output": {**review, "findings": []} if role == "proposal_reviewer" else "Авторский план",
            "provider": "openai",
            "model": binding["model"],
            "actual_model": binding["model"],
        }

    monkeypatch.setattr(jobs, "call", fixture_call)
    with postgres() as db:
        p = literature.create_project(literature.ProjectCreate(title="Диагностика очереди"), db)[
            "id"
        ]
        b = literature.create_book(p, literature.BookCreate(title="Серия"), db)["id"]
        s = literature.create_scene(p, b, literature.SceneCreate(title="Первая"), db)["id"]
        c = providers.Connection(
            id=providers.uid(), provider="openai", name="Тест", secret="test-only", enabled=True
        )
        db.add(c)
        db.flush()
        db.add(
            providers.Catalog(
                connection_id=c.id,
                model="fixture",
                name="fixture",
                raw={},
                methods=[],
                probes={"responses/text": {"result": "supported", "generation": 1}},
            )
        )
        db.add(providers.Catalog(connection_id=c.id, model="critic", name="critic", raw={}, methods=[],
                                 probes={"responses/structured": {"result": "supported", "generation": 1}}))
        db.add(
            providers.Profile(
                scope="workspace",
                preset="openai",
                bindings={"planner": {"connection_id": c.id, "model": "fixture"},
                          "style_reviewer": {"connection_id": c.id, "model": "critic"}},
            )
        )
        db.commit()
        data = jobs.TaskInput(project_id=p, scene_id=s, kind="plan")
        r = jobs.start(db, data)
        id = r.id
    from redis import Redis

    with Redis.from_url(redis_url) as broker:
        dispatcher.dispatch()
        assert broker.llen(queue) > 0
        # Drop only this test's broker queue. The dispatcher must reconstruct the
        # undelivered job from PostgreSQL, including after process restart.
        broker.delete(queue)
    with postgres.begin() as db:
        row = db.get(jobs.Run, id)
        assert row.status == "queued"
        row.due = 0
    with start_worker(
        jobs.celery,
        pool="solo",
        concurrency=1,
        queues=[queue],
        perform_ping_check=False,
        shutdown_timeout=10,
    ):
        dispatcher.dispatch()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            dispatcher.dispatch()
            with postgres() as db:
                if db.get(jobs.Run, id).status == "succeeded":
                    break
            time.sleep(0.15)
        with postgres.begin() as db:
            assert db.get(jobs.Run, id).status == "succeeded"
            broken = jobs.Run(
                id=providers.uid(),
                project_id=p,
                scene_id=s,
                kind="plan",
                body_hash="x",
                source={},
                routing={},
                status="running",
                lease=0,
            )
            db.add(broken)
            lost_id = broken.id
        dispatcher.dispatch()
        with postgres() as db:
            assert db.get(jobs.Run, lost_id).status == "unknown_remote_outcome"


def test_global_permits_and_release_after_error(postgres, monkeypatch):
    from bookfactory import permits
    from bookfactory.adapters import ProviderError

    with postgres() as db:
        monkeypatch.setattr(permits, "engine", db.get_bind())
        with permits.permit(), permits.permit():
            with pytest.raises(ProviderError, match="local_capacity"):
                with permits.permit():
                    pytest.fail("Third external call acquired a slot")
        with pytest.raises(RuntimeError):
            with permits.permit():
                raise RuntimeError("interrupted")
        with permits.permit(), permits.permit():
            pass


def test_duplicate_delivery_and_late_completion_are_fenced(postgres, monkeypatch):
    from threading import Event, Thread

    entered, release = Event(), Event()
    calls = []

    def delayed(*_):
        calls.append(True)
        entered.set()
        assert release.wait(10)
        return {
            "role": "planner",
            "status": "succeeded",
            "output": "план",
            "provider": "openai",
            "model": "offline",
        }

    monkeypatch.setattr(jobs, "call", delayed)
    with postgres() as db:
        p = literature.create_project(literature.ProjectCreate(title="Ограждение"), db)["id"]
        b = literature.create_book(p, literature.BookCreate(title="Книга"), db)["id"]
        s = literature.create_scene(p, b, literature.SceneCreate(title="Сцена"), db)["id"]
        c = providers.Connection(
            id=providers.uid(), provider="openai", name="Тест", secret="fixture"
        )
        db.add(c)
        db.flush()
        db.add(
            providers.Catalog(
                connection_id=c.id,
                model="offline",
                name="offline",
                raw={},
                methods=[],
                probes={"responses/text": {"result": "supported", "generation": 1}},
            )
        )
        db.add(providers.Catalog(connection_id=c.id, model="critic", name="critic", raw={}, methods=[],
                                 probes={"responses/structured": {"result": "supported", "generation": 1}}))
        db.add(
            providers.Profile(
                scope="workspace",
                preset="openai",
                bindings={"planner": {"connection_id": c.id, "model": "offline"},
                          "style_reviewer": {"connection_id": c.id, "model": "critic"}},
            )
        )
        db.commit()
        id = jobs.start(db, jobs.TaskInput(project_id=p, scene_id=s, kind="plan")).id
    thread = Thread(target=jobs.execute.run, args=(id,))
    thread.start()
    try:
        assert entered.wait(10)
        jobs.execute.run(id)
        with postgres.begin() as db:
            db.get(jobs.Run, id).lease = 0
        dispatcher.dispatch()
    finally:
        release.set()
        thread.join(10)
    with postgres() as db:
        run = db.get(jobs.Run, id)
        assert not thread.is_alive() and calls == [True]
        assert run.status == "unknown_remote_outcome" and run.stage == 0 and run.steps == []
