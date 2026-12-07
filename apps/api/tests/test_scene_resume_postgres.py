"""PostgreSQL serialization with synthetic runs; no provider delivery."""
import copy
import importlib.util
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from fastapi.testclient import TestClient

from bookfactory import jobs, literature, scene_resume
from test_postgres_integration import postgres  # noqa:F401
from test_review_reuse_postgres import build
from test_private_workspace import P, site, login  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401


@pytest.mark.parametrize('bad',[
    {'status':'unknown_remote_outcome'},
    {'status':'succeeded','attempts':[{'outcome':'unknown_remote_outcome'}]},
    {'status':'succeeded','attempts':[{'error':'attempt_budget_exhausted'}]},
])
def test_postgres_unknown_origin_never_creates_resume(postgres,monkeypatch,bad):
    client,app,project,old_id,starts=build(postgres,monkeypatch)
    app.include_router(scene_resume.router,prefix='/api/v1')
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    with postgres.begin() as s:
        run=s.get(jobs.Run,old_id);run.steps=[bad]
    try:
        for stage in range(4):
            result=client.post(f'/api/v1/jobs/{old_id}/resume-from/{stage}',headers={'Idempotency-Key':f'unknown-{stage}'})
            assert result.status_code==409 and 'неизвестный исход' in result.text
        with postgres() as s:
            assert not s.scalar(select(scene_resume.SceneResumeIntent.id))
            assert not s.scalar(select(jobs.Run.id).where(jobs.Run.retry_of==old_id))
        assert starts==[]
    finally: client.close()


def test_same_resume_key_is_serialized(postgres,monkeypatch):
    client,app,project,old_id,_=build(postgres,monkeypatch)
    app.include_router(scene_resume.router,prefix='/api/v1')
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    with postgres.begin() as s:
        old=s.get(jobs.Run,old_id);route=copy.deepcopy(old.routing)
        route['sequence']=['extractor','continuity_reviewer','style_reviewer']
        route['bindings']['style_reviewer']={'provider':'ollama','model':'style','fallbacks':[]}
        old.routing=route
    created=[]
    def fake_start(db,data,key=None,retry_of=None,commit=True):
        old=db.get(jobs.Run,retry_of)
        run=jobs.Run(id=literature.uid(),project_id=data.project_id,scene_id=data.scene_id,kind='review',
            request_key=key,retry_of=retry_of,body_hash='b'*64,status='queued',stage=0,
            source=copy.deepcopy(old.source),routing=copy.deepcopy(old.routing),steps=[],instructions=old.instructions)
        db.add(run);db.flush();created.append(run.id);return run
    monkeypatch.setattr(jobs,'start',fake_start)
    barrier=Barrier(2,timeout=10)
    def submit():
        with TestClient(app) as session:
            barrier.wait()
            return session.post(f'/api/v1/jobs/{old_id}/resume-from/0',headers={'Idempotency-Key':'same'})
    with ThreadPoolExecutor(2) as pool:
        futures=[pool.submit(submit) for _ in range(2)]
        results=[f.result(timeout=15) for f in futures]
    assert [r.status_code for r in results]==[202,202]
    assert results[0].json()['id']==results[1].json()['id'] and len(created)==1
    assert client.post(f'/api/v1/jobs/{old_id}/resume-from/1',headers={'Idempotency-Key':'same'}).status_code==409
    with postgres() as s:
        rows=s.scalars(select(scene_resume.SceneResumeIntent)).all()
        assert len(rows)==1 and rows[0].run_id==created[0]
    client.close()


def test_postgres_migration_forbids_mutation_and_nonempty_downgrade(site, monkeypatch):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    client, mailbox, factory = site
    engine = factory.kw['bind']
    if engine.dialect.name != 'postgresql':
        pytest.skip('Requires disposable PostgreSQL')
    login(client, mailbox)
    path = Path(__file__).parents[1] / 'alembic' / 'versions' / '0068_scene_resume_intents.py'
    spec = importlib.util.spec_from_file_location('pg_resume_migration', path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with engine.begin() as conn:
        scene_resume.SceneResumeIntent.__table__.drop(conn)
        monkeypatch.setattr(migration, 'op', Operations(MigrationContext.configure(conn)))
        migration.upgrade()
        # Empty downgrade is permitted; check the trigger function is removed
        # as well, so a subsequent upgrade can recreate it in this schema.
        migration.downgrade()
        migration.upgrade()
    project = client.post(P + '/projects', json={'title': 'Проект'}).json()['id']
    book = client.post(P + f'/projects/{project}/books', json={'title': 'Книга'}).json()['id']
    scene = client.post(P + f'/projects/{project}/books/{book}/scenes',
                        json={'title': 'Сцена', 'text': 'Текст.'}).json()['id']
    with factory.begin() as db:
        origin = jobs.Run(id=literature.uid(), project_id=project, scene_id=scene, kind='review',
                          body_hash='a'*64, status='succeeded', source={}, routing={}, steps=[])
        current = jobs.Run(id=literature.uid(), project_id=project, scene_id=scene, kind='review',
                           body_hash='b'*64, status='queued', source={}, routing={}, steps=[])
        db.add_all([origin, current]); db.flush()
        db.add(scene_resume.SceneResumeIntent(project_id=project, run_id=current.id, origin_run_id=origin.id,
                                             target_stage=0, intent={}, intent_hash='0'*64))
    for sql in ("UPDATE scene_resume_intents SET intent_hash='changed'", 'DELETE FROM scene_resume_intents'):
        with pytest.raises(DBAPIError):
            with engine.begin() as conn:
                conn.execute(text(sql))
    with engine.begin() as conn:
        monkeypatch.setattr(migration, 'op', Operations(MigrationContext.configure(conn)))
        with pytest.raises(RuntimeError, match='Cannot discard'):
            migration.downgrade()
        assert conn.scalar(text('SELECT count(*) FROM scene_resume_intents')) == 1


def test_resume_validation_refreshes_connection_across_sessions(trace_job, monkeypatch):
    """The cached credential generation must never authorize a stale resume."""
    from bookfactory import providers
    from bookfactory.adapters import Result

    client, factory, _, connection_id, old_id, _ = trace_job
    monkeypatch.setattr(scene_resume, 'ENABLED', True)
    monkeypatch.setattr(jobs, 'reusable_extractor_identity', lambda *_: True)
    calls = []

    class TestAdapter:
        attempt_log = []
        def count_tokens(self, *_): return 1
        def generate(self, model, family, *args, **kwargs):
            calls.append(model)
            return Result(json.dumps({'facts': []}), 'version-' + model, 'test-response', {})
        def close(self): pass

    monkeypatch.setattr(jobs, 'adapter', lambda _: TestAdapter())
    jobs.execute.run(old_id)
    with factory.begin() as db:
        origin = db.get(jobs.Run, old_id)
        assert origin.stage == 1 and origin.steps[0]['transport'] == 'test'
        origin.status = 'succeeded'; origin.error = None
    calls.clear()
    response = client.post(P + f'/jobs/{old_id}/resume-from/1', headers={'Idempotency-Key': 'stale-config'})
    assert response.status_code == 202, response.text
    new_id = response.json()['id']
    with factory() as reader:
        run = reader.get(jobs.Run, new_id)
        intent = reader.scalar(select(scene_resume.SceneResumeIntent).where(scene_resume.SceneResumeIntent.run_id == new_id))
        cached = reader.get(providers.Connection, connection_id)
        assert cached.generation == 1
        with factory.begin() as writer:
            writer.get(providers.Connection, connection_id).generation = 2
        assert cached.generation == 1
        assert not scene_resume.valid(reader, run, intent)
        assert cached.generation == 2
    # A cached origin must also be refreshed: a different transaction can
    # invalidate its completion before the materialized checkpoint executes.
    with factory.begin() as writer:
        writer.get(providers.Connection, connection_id).generation = 1
    with factory() as reader:
        run = reader.get(jobs.Run, new_id)
        intent = reader.scalar(select(scene_resume.SceneResumeIntent).where(scene_resume.SceneResumeIntent.run_id == new_id))
        cached_origin = reader.get(jobs.Run, old_id)
        assert cached_origin.status == 'succeeded'
        with factory.begin() as writer:
            writer.get(jobs.Run, old_id).status = 'paused_review'
        assert cached_origin.status == 'succeeded'
        assert not scene_resume.valid(reader, run, intent)
        assert cached_origin.status == 'paused_review'
    jobs.execute.run(new_id)
    with factory() as db:
        current = db.get(jobs.Run, new_id)
        assert current.status == 'paused_review' and current.stage == 1
    assert calls == []


def test_resume_route_rejects_rotated_configuration_without_allocating_run(trace_job, monkeypatch):
    from bookfactory import providers
    from bookfactory.adapters import Result

    client, factory, _, connection_id, old_id, _ = trace_job
    monkeypatch.setattr(scene_resume, 'ENABLED', True)
    monkeypatch.setattr(jobs, 'reusable_extractor_identity', lambda *_: True)
    calls = []

    class TestAdapter:
        attempt_log = []
        def count_tokens(self, *_): return 1
        def generate(self, model, family, *args, **kwargs):
            calls.append(model)
            return Result(json.dumps({'facts': []}), 'version-' + model, 'test-response', {})
        def close(self): pass

    monkeypatch.setattr(jobs, 'adapter', lambda _: TestAdapter())
    jobs.execute.run(old_id)
    with factory.begin() as db:
        origin = db.get(jobs.Run, old_id)
        assert origin.stage == 1 and origin.steps[0]['transport'] == 'test'
        origin.status = 'succeeded'; origin.error = None
        db.get(providers.Connection, connection_id).generation = 2
    calls.clear()
    response = client.post(P + f'/jobs/{old_id}/resume-from/1', headers={'Idempotency-Key': 'rotated'})
    assert response.status_code == 409, response.text
    with factory() as db:
        assert list(db.scalars(select(jobs.Run.id))) == [old_id]
        assert db.scalar(select(scene_resume.SceneResumeIntent.id)) is None
    assert calls == []
