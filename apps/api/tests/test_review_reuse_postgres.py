"""PostgreSQL idempotency and lock-order checks, without provider calls."""
import hashlib
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from threading import Barrier
from contextlib import nullcontext
from types import SimpleNamespace
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from bookfactory import jobs, literature, review_reuse, stage_checkpoints
from bookfactory.db import get_db
from test_postgres_integration import postgres  # noqa:F401


def build(postgres, monkeypatch):
    from bookfactory import portable_stage_checkpoint
    engine = postgres.kw['bind']
    if engine.dialect.name == 'postgresql':
        # Put a bound on *each* test connection, including pooled connections.
        # SET in autocommit mode persists across the transaction being tested.
        def set_test_timeouts(connection, *_):
            previous = connection.autocommit
            try:
                connection.autocommit = True
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '2s'")
                    cursor.execute("SET statement_timeout = '4s'")
            finally:
                connection.autocommit = previous
        event.listen(engine, 'checkout', set_test_timeouts)
    app=FastAPI()
    app.include_router(literature.router,prefix='/api/v1')
    app.include_router(review_reuse.router,prefix='/api/v1')
    def override():
        with postgres() as db: yield db
    app.dependency_overrides[get_db]=override
    client=TestClient(app)
    project=client.post('/api/v1/projects',json={'title':'Мир'}).json()['id']
    book=client.post(f'/api/v1/projects/{project}/books',json={'title':'Книга'}).json()['id']
    scene=client.post(f'/api/v1/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Текст.'}).json()
    source={'project_id':project,'scene_id':scene['id'],'scene_revision_id':scene['revision_id'],'text':'Текст.','branch_id':None}
    routing={'sequence':['extractor','continuity_reviewer'],'bindings':{
        'extractor':{'provider':'deepseek','model':'fake-extractor'},
        'continuity_reviewer':{'provider':'ollama','model':'fake','family':'test','credential_generation':1,'fallbacks':[]}}}
    old_id, plan_id, cp_id, dispatch_id, report_id=(literature.uid() for _ in range(5))
    plan={'role':'continuity_reviewer','source_snapshot':source,'routing_snapshot':routing,'revision_id':scene['revision_id']}
    plan_hash=literature.manifest_hash(plan)
    dispatch={'method':'review-stage-dispatch-v1','plan_id':plan_id,'plan_hash':plan_hash,
              'request_hash':None,'prompt_hash':None,'schema_hash':None}
    dispatch_hash=literature.manifest_hash(dispatch)
    record={'role':'continuity_reviewer','status':'succeeded','stage_index':1,'output':{'findings':[]}}
    commitment={'method':'review-stage-checkpoint-v1','plan_id':plan_id,'plan_hash':plan_hash,
                'dispatch_id':dispatch_id,'dispatch_hash':dispatch_hash,'validation_id':report_id,
                'record_hash':literature.manifest_hash(record),'output_hash':literature.manifest_hash(record['output']),
                'role':'continuity_reviewer','transport':'test','reusable':False}
    with postgres.begin() as s:
        s.add(jobs.Run(id=old_id,project_id=project,scene_id=scene['id'],kind='review',body_hash='x'*64,
                       status='succeeded',stage=2,source=source,routing=routing,steps=[record],instructions=''))
        s.flush()
        s.add(stage_checkpoints.StageAttemptPlan(id=plan_id,project_id=project,run_id=old_id,fence=1,stage_index=1,
            plan=plan,plan_hash=plan_hash))
        s.flush()
        s.add(stage_checkpoints.StageAttemptDispatch(id=dispatch_id,project_id=project,run_id=old_id,fence=1,
            plan_id=plan_id,dispatch=dispatch,dispatch_hash=dispatch_hash))
        s.add(literature.Validation(id=report_id,project_id=project,scene_id=scene['id'],revision_id=scene['revision_id'],
            status='INCONCLUSIVE',coverage={},issues=[]))
        s.add(stage_checkpoints.StageCheckpoint(id=cp_id,project_id=project,run_id=old_id,stage_index=1,
            commitment=commitment,commitment_hash=literature.manifest_hash(commitment)))
    monkeypatch.setattr(review_reuse,'REVIEW_REUSE_ENABLED',True)
    # This PostgreSQL fixture isolates row locking/idempotency; complete stage
    # evidence validation is exercised by the SQLite HTTP+archive test.
    monkeypatch.setattr(portable_stage_checkpoint,'build',lambda *a,**k:{})
    starts=[]
    def fake_start(db,data,key=None,retry_of=None,commit=True):
        starts.append(key)
        row=jobs.Run(id=literature.uid(),project_id=data.project_id,scene_id=data.scene_id,kind='review',
            body_hash=hashlib.sha256(data.model_dump_json(exclude_none=True).encode()).hexdigest(),
            request_key=key,retry_of=retry_of,status='queued',stage=1,source=source,routing=routing,steps=[])
        db.add(row); db.flush(); return row
    monkeypatch.setattr(jobs,'start',fake_start)
    return client,app,project,old_id,starts


def bounded_result(future, label, timeout=5):
    try:
        return future.result(timeout=timeout)
    except FutureTimeout as exc:
        raise AssertionError(f'{label}: worker did not finish in {timeout}s; holder will be released') from exc


def test_concurrent_same_key_returns_same_run_and_different_key_never_duplicates(postgres,monkeypatch):
    client,app,project,old_id,starts=build(postgres,monkeypatch)
    barrier=Barrier(2,timeout=10)
    path=f'/api/v1/jobs/{old_id}/resume-review-from/1'
    def submit():
        with TestClient(app) as other:
            barrier.wait()
            response=other.post(path,headers={'Idempotency-Key':'same'})
            return response.status_code,response.json()
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(submit) for _ in range(2)]
        values = [bounded_result(future, 'Concurrent resume', timeout=15) for future in futures]
    assert [v[0] for v in values] == [202,202]
    assert values[0][1]['id'] == values[1][1]['id'] and starts == ['same']
    assert client.post(path,headers={'Idempotency-Key':'different'}).status_code == 409
    with postgres.begin() as s:
        run=s.get(jobs.Run,values[0][1]['id']); run.stage=2; run.status='succeeded'
    again=client.post(path,headers={'Idempotency-Key':'same'})
    assert again.status_code == 202 and again.json()['id'] == values[0][1]['id']
    with postgres() as s:
        assert len(s.scalars(select(jobs.Run).where(jobs.Run.retry_of==old_id)).all()) == 1
    client.close()


def test_busy_origin_run_fails_without_waiting_under_project_lock(postgres,monkeypatch):
    client,app,_,old_id,_=build(postgres,monkeypatch)
    path=f'/api/v1/jobs/{old_id}/resume-review-from/1'
    with ThreadPoolExecutor(1) as pool:
        with postgres.begin() as holder:
            holder.scalar(select(jobs.Run).where(jobs.Run.id==old_id).with_for_update())
            result=bounded_result(pool.submit(client.post,path,headers={'Idempotency-Key':'locked'}),
                                  'Resume with locked origin')
            assert result.status_code == 409
    client.close()


def test_reuse_materialization_does_not_wait_for_busy_origin(postgres,monkeypatch):
    client,app,project,old_id,_=build(postgres,monkeypatch)
    response=client.post(f'/api/v1/jobs/{old_id}/resume-review-from/1',headers={'Idempotency-Key':'new'})
    assert response.status_code == 202
    new_id=response.json()['id']
    def attempt():
        try:
            with postgres.begin() as s:
                literature.project(s,project,writable=True)
                run=s.scalar(select(jobs.Run).where(jobs.Run.id==new_id).with_for_update())
                plan_id=run.routing['review_reuse']['plan_id']
                review_reuse.materialize(s,run,plan_id,'continuity_reviewer',{},'{}','system',{},0)
        except ValueError:
            return 'rejected'
    with ThreadPoolExecutor(1) as pool:
        with postgres.begin() as holder:
            holder.scalar(select(jobs.Run).where(jobs.Run.id==old_id).with_for_update())
            assert bounded_result(pool.submit(attempt), 'Materialization with locked origin') == 'rejected'
    with postgres() as s:
        assert s.scalar(select(stage_checkpoints.StageReuseDecision.id)) is None
    client.close()


def test_worker_reuse_does_not_commit_while_project_is_locked(postgres,monkeypatch):
    from bookfactory import providers, permits, voice_signals
    client,app,project,old_id,_=build(postgres,monkeypatch)
    response=client.post(f'/api/v1/jobs/{old_id}/resume-review-from/1',headers={'Idempotency-Key':'new'})
    assert response.status_code == 202
    new_id=response.json()['id']
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    monkeypatch.setattr(jobs,'get_binding',lambda *_:(SimpleNamespace(provider='ollama',generation=1),None,'test'))
    monkeypatch.setattr(jobs,'current_run_source',lambda _db,run:run.source)
    monkeypatch.setattr(providers,'require_operation',lambda *a,**k:None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *a,**k:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda *a,**k:nullcontext())
    monkeypatch.setattr(voice_signals,'frozen_reference_current',lambda *a:True)
    monkeypatch.setattr(voice_signals,'previous_examples_current',lambda *a:True)
    calls=[]
    def fake_call(*a,**k):
        calls.append('synthetic')
        return {'role':'continuity_reviewer','status':'reuse_candidate','provider':'ollama','model':'fake',
                '_private_review_inputs':{'payload':'{}','prompt':'system','schema':{}}}
    monkeypatch.setattr(jobs,'call',fake_call)
    with ThreadPoolExecutor(1) as pool:
        with postgres.begin() as holder:
            literature.project(holder,project,writable=True)
            bounded_result(pool.submit(jobs.execute.run,new_id), 'Worker with locked project')
    with postgres() as s:
        run=s.get(jobs.Run,new_id)
        assert calls == ['synthetic'] and run.status == 'paused_review'
        assert not s.scalar(select(stage_checkpoints.StageReuseDecision.id))
    client.close()


def test_migration_makes_reuse_intent_immutable_postgresql(postgres,monkeypatch):
    import importlib.util
    from pathlib import Path
    import pytest
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0058_stage_checkpoints.py'
    spec=importlib.util.spec_from_file_location('reuse_intent_migration_test',path)
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    engine=postgres.kw['bind']
    with engine.begin() as connection:
        for model in (stage_checkpoints.StageReuseDecision,stage_checkpoints.StageReuseIntent,
                      stage_checkpoints.StageCheckpoint,stage_checkpoints.StageAttemptDispatch,stage_checkpoints.StageAttemptPlan):
            model.__table__.drop(connection)
        monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(connection)))
        module.upgrade()
    client,_,_,old_id,_=build(postgres,monkeypatch)
    response=client.post(f'/api/v1/jobs/{old_id}/resume-review-from/1',headers={'Idempotency-Key':'new'})
    assert response.status_code == 202
    for sql in ("UPDATE stage_reuse_intents SET intent_hash = 'changed'", "DELETE FROM stage_reuse_intents"):
        with pytest.raises(DBAPIError):
            with engine.begin() as connection: connection.execute(text(sql))
    client.close()
