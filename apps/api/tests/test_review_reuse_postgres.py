"""PostgreSQL idempotency and lock-order checks, without provider calls."""
import hashlib
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from threading import Barrier, Event
from contextlib import nullcontext
from types import SimpleNamespace
import pytest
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
    app.include_router(jobs.router,prefix='/api/v1')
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
    plan={'method':'review-stage-plan-v1','project_id':project,'run_id':old_id,'scene_id':scene['id'],
          'revision_id':scene['revision_id'],'stage_index':1,'fence':1,'role':'continuity_reviewer',
          'source_snapshot':source,'routing_snapshot':routing,
          'source_manifest_hash':literature.manifest_hash(source),'routing_hash':literature.manifest_hash(routing),
          'binding_hash':literature.manifest_hash(routing['bindings']['continuity_reviewer']),
          'request_hash':None,'prompt_hash':None,'schema_hash':None,'predecessor_hashes':[],
          'request_builder_sha256':'0'*64}
    plan_hash=literature.manifest_hash(plan)
    dispatch={'method':'review-stage-dispatch-v1','plan_id':plan_id,'plan_hash':plan_hash,
              'request_hash':None,'prompt_hash':None,'schema_hash':None}
    dispatch_hash=literature.manifest_hash(dispatch)
    record={'role':'continuity_reviewer','status':'succeeded','stage_index':1,'transport':'test','output':{'findings':[]}}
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
    # This fixture isolates database locks, not model identity. Its record is
    # explicitly test transport and never gains production authority.
    monkeypatch.setattr(review_reuse,'origin_identity',lambda *_: {'transport':'test'})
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


@pytest.mark.parametrize('remove_marker', [False, True])
def test_worker_reuse_does_not_start_while_project_is_locked(postgres,monkeypatch,remove_marker):
    from bookfactory import providers, permits, voice_signals
    client,app,project,old_id,_=build(postgres,monkeypatch)
    response=client.post(f'/api/v1/jobs/{old_id}/resume-review-from/1',headers={'Idempotency-Key':'new'})
    assert response.status_code == 202
    new_id=response.json()['id']
    if remove_marker:
        # The immutable intent alone must still protect the invalid route.
        with postgres.begin() as s:
            run=s.get(jobs.Run,new_id)
            run.routing={k:v for k,v in run.routing.items() if k != 'review_reuse'}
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
        assert calls == [] and run.status == 'queued' and run.stage == 1 and run.fence == 0
        assert run.steps == []
        assert not s.scalar(select(stage_checkpoints.StageReuseDecision.id))
    client.close()


@pytest.mark.parametrize('missing', [False, True])
def test_worker_reuse_archived_or_missing_project_before_preflight(postgres,monkeypatch,missing):
    client,app,project,old_id,_=build(postgres,monkeypatch)
    response=client.post(f'/api/v1/jobs/{old_id}/resume-review-from/1',headers={'Idempotency-Key':'new'})
    assert response.status_code == 202
    new_id=response.json()['id']
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    calls=[]
    monkeypatch.setattr(jobs,'call',lambda *a,**k: calls.append('unexpected'))
    if missing:
        # A real missing Project is prevented by FK; emulate an unavailable
        # row without disabling PostgreSQL's referential protections.
        monkeypatch.setattr(jobs,'_lock_review_reuse_project',lambda *_: None)
    else:
        with postgres.begin() as s:
            s.get(literature.Project,project).status='archived'
    jobs.execute.run(new_id)
    with postgres() as s:
        run=s.get(jobs.Run,new_id)
        assert calls == [] and run.steps == [] and run.fence == 0
        if missing:
            assert run.status == 'queued'
        else:
            assert run.status == 'paused_review' and 'архивирован' in run.error
        assert s.scalar(select(stage_checkpoints.StageReuseDecision.id)) is None
    client.close()


@pytest.mark.parametrize('candidate', [True, False])
def test_worker_reuse_project_locked_after_preflight_preserves_lease(postgres,monkeypatch,candidate):
    from bookfactory import dispatcher, providers, permits, voice_signals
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
    entered, release = Event(), Event()
    calls=[]
    def fake_call(*a,**k):
        calls.append('synthetic')
        entered.set()
        if not release.wait(5):
            raise RuntimeError('Test did not release synthetic call')
        if not candidate:
            raise ValueError('synthetic pre-materialization failure')
        return {'role':'continuity_reviewer','status':'reuse_candidate','provider':'ollama','model':'fake',
                '_private_review_inputs':{'payload':'{}','prompt':'system','schema':{}}}
    monkeypatch.setattr(jobs,'call',fake_call)
    try:
        with ThreadPoolExecutor(1) as pool:
            future=pool.submit(jobs.execute.run,new_id)
            assert entered.wait(5), 'Worker did not reach synthetic call'
            with postgres.begin() as holder:
                literature.project(holder,project,writable=True)
                with postgres() as s:
                    before=s.get(jobs.Run,new_id)
                    expected_lease=before.lease
                    assert before.status == 'running' and before.fence == 1 and before.steps == []
                    validation_count=len(s.scalars(select(literature.Validation.id)).all())
                release.set()
                bounded_result(future, 'Finalization with locked project')
                with postgres() as s:
                    run=s.get(jobs.Run,new_id)
                    assert run.status == 'running' and run.fence == 1 and run.lease == expected_lease and run.steps == []
                    assert len(s.scalars(select(literature.Validation.id)).all()) == validation_count
                    assert s.scalar(select(stage_checkpoints.StageReuseDecision.id)) is None
    finally:
        release.set()
    assert calls == ['synthetic']
    # A lost lease remains conservative: it cannot retry a possibly sent call.
    with postgres.begin() as s:
        run=s.get(jobs.Run,new_id)
        run.lease=0
    scheduled=[]
    monkeypatch.setattr(dispatcher.execute,'delay',lambda run_id: scheduled.append(run_id))
    dispatcher.dispatch()
    with postgres() as s:
        run=s.get(jobs.Run,new_id)
        assert run.status == 'unknown_remote_outcome' and run.fence == 2
        assert s.scalar(select(stage_checkpoints.StageReuseDecision.id)) is None
    assert scheduled == []
    client.close()


@pytest.mark.parametrize(('unknown','cancel'), [(False,False), (True,False), (True,True)])
def test_worker_reuse_project_archived_during_synthetic_call(postgres,monkeypatch,unknown,cancel):
    from bookfactory import providers, permits, voice_signals
    from bookfactory.adapters import ProviderError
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
    entered, release = Event(), Event()
    def fake_call(*a,**k):
        entered.set()
        if not release.wait(5): raise RuntimeError('Test did not release synthetic call')
        if unknown:
            exc=ProviderError('unknown_remote_outcome')
            exc.bookfactory_attempts=[{'transport':'test','outcome':'unknown_remote_outcome'}]
            exc.bookfactory_result={'transport':'test','response_id':'synthetic-unknown'}
            raise exc
        return {'role':'continuity_reviewer','status':'reuse_candidate','provider':'ollama','model':'fake',
                '_private_review_inputs':{'payload':'{}','prompt':'system','schema':{}}}
    monkeypatch.setattr(jobs,'call',fake_call)
    try:
        with ThreadPoolExecutor(1) as pool:
            future=pool.submit(jobs.execute.run,new_id)
            assert entered.wait(5)
            with postgres.begin() as s:
                s.get(literature.Project,project).status='archived'
                if cancel: s.get(jobs.Run,new_id).status='cancel_requested'
            release.set()
            bounded_result(future, 'Finalization of archived project')
    finally:
        release.set()
    with postgres() as s:
        run=s.get(jobs.Run,new_id)
        if unknown:
            assert run.status == run.error == 'unknown_remote_outcome'
            assert len(run.steps) == 1 and run.steps[0]['error'] == 'unknown_remote_outcome'
            assert run.steps[0]['transport'] == 'test' and run.steps[0]['response_id'] == 'synthetic-unknown'
            assert run.steps[0]['attempts'] == [{'transport':'test','outcome':'unknown_remote_outcome'}]
        else:
            assert run.status == 'paused_review' and 'архивирован' in run.error and run.steps == []
        assert s.scalar(select(stage_checkpoints.StageReuseDecision.id)) is None
    client.close()


@pytest.mark.parametrize('status', ['queued', 'running'])
def test_dispatcher_skips_reuse_while_project_is_locked(postgres,monkeypatch,status):
    from bookfactory import dispatcher
    client,app,project,old_id,_=build(postgres,monkeypatch)
    response=client.post(f'/api/v1/jobs/{old_id}/resume-review-from/1',headers={'Idempotency-Key':'new'})
    assert response.status_code == 202
    new_id=response.json()['id']
    with postgres.begin() as s:
        run=s.get(jobs.Run,new_id)
        run.status=status
        run.lease=0
        run.due=0
    queued=[]
    monkeypatch.setattr(dispatcher.execute,'delay',lambda run_id: queued.append(run_id))
    with ThreadPoolExecutor(1) as pool:
        with postgres.begin() as holder:
            literature.project(holder,project,writable=True)
            bounded_result(pool.submit(dispatcher.dispatch), 'Dispatcher with locked project')
            with postgres() as s:
                run=s.get(jobs.Run,new_id)
                assert run.status == status and run.fence == 0 and run.lease == 0 and run.due == 0
    assert queued == []
    client.close()


def test_retry_denies_any_reuse_marker_or_intent_and_preserves_ordinary_retry(postgres,monkeypatch):
    client,app,project,old_id,starts=build(postgres,monkeypatch)
    response=client.post(f'/api/v1/jobs/{old_id}/resume-review-from/1',headers={'Idempotency-Key':'new'})
    assert response.status_code == 202
    new_id=response.json()['id']
    with postgres.begin() as s:
        run=s.get(jobs.Run,new_id)
        run.status='unknown_remote_outcome'
    path=f'/api/v1/jobs/{new_id}'
    assert client.post(path+'/retry').status_code == 409
    assert client.post(path+'/cancel').status_code == 409
    with postgres.begin() as s:
        run=s.get(jobs.Run,new_id)
        assert run.status == 'unknown_remote_outcome'
        # Historical cancelled runs still cannot bypass the immutable intent.
        run.status='cancelled'
    assert client.post(path+'/retry').status_code == 409
    with postgres.begin() as s:
        run=s.get(jobs.Run,new_id)
        run.status='unknown_remote_outcome'
        saved_routing=run.routing
        run.routing={k:v for k,v in run.routing.items() if k != 'review_reuse'}
        marker_only=jobs.Run(id=literature.uid(),project_id=project,scene_id=run.scene_id,kind='review',
            body_hash='m'*64,status='unknown_remote_outcome',stage=1,source=run.source,routing=saved_routing,steps=[])
        ordinary=jobs.Run(id=literature.uid(),project_id=project,scene_id=run.scene_id,kind='review',
            body_hash='n'*64,status='unknown_remote_outcome',stage=1,source=run.source,
            routing={k:v for k,v in saved_routing.items() if k != 'review_reuse'},steps=[])
        s.add_all([marker_only,ordinary]); s.flush()
        marker_id,ordinary_id=marker_only.id,ordinary.id
    assert client.post(path+'/retry').status_code == 409  # immutable intent only
    assert client.post(f'/api/v1/jobs/{marker_id}/retry').status_code == 409  # marker only
    # build() substitutes jobs.start: this checks action routing only, not a
    # real retry transaction or provider delivery for an ordinary Run.
    assert client.post(f'/api/v1/jobs/{ordinary_id}/retry').status_code == 200
    assert starts == ['new', None]
    client.close()


@pytest.mark.parametrize('locked_row', ['project', 'run'])
def test_reuse_heartbeat_skips_locked_project_or_run(postgres,monkeypatch,locked_row):
    client,app,project,old_id,_=build(postgres,monkeypatch)
    response=client.post(f'/api/v1/jobs/{old_id}/resume-review-from/1',headers={'Idempotency-Key':'new'})
    assert response.status_code == 202
    new_id=response.json()['id']
    with postgres.begin() as s:
        run=s.get(jobs.Run,new_id)
        run.status='running'; run.fence=1; run.lease=42
        # Cover an immutable intent with no marker.
        run.routing={k:v for k,v in run.routing.items() if k != 'review_reuse'}
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    monkeypatch.setattr(jobs,'now',lambda:100)
    with ThreadPoolExecutor(1) as pool:
        with postgres.begin() as holder:
            if locked_row == 'project':
                literature.project(holder,project,writable=True)
            else:
                holder.scalar(select(jobs.Run).where(jobs.Run.id==new_id).with_for_update())
            bounded_result(pool.submit(jobs._heartbeat_once,new_id,1), 'Heartbeat with locked '+locked_row)
    with postgres() as s:
        run=s.get(jobs.Run,new_id)
        assert run.status == 'running' and run.lease == 42 and run.fence == 1
    jobs._heartbeat_once(new_id,1)
    with postgres() as s:
        assert s.get(jobs.Run,new_id).lease == 199
    client.close()


@pytest.mark.parametrize(('action','status'), [('pause','queued'), ('resume','paused_user'), ('cancel','queued')])
@pytest.mark.parametrize('locked_row', ['project','run'])
def test_reuse_actions_reject_busy_rows_without_side_effects(postgres,monkeypatch,action,status,locked_row):
    client,app,project,old_id,_=build(postgres,monkeypatch)
    response=client.post(f'/api/v1/jobs/{old_id}/resume-review-from/1',headers={'Idempotency-Key':'new'})
    assert response.status_code == 202
    new_id=response.json()['id']
    with postgres.begin() as s:
        run=s.get(jobs.Run,new_id); run.status=status
        before_events=len(s.scalars(select(jobs.Event.id).where(jobs.Event.run_id==new_id)).all())
    with ThreadPoolExecutor(1) as pool:
        with postgres.begin() as holder:
            if locked_row == 'project': literature.project(holder,project,writable=True)
            else: holder.scalar(select(jobs.Run).where(jobs.Run.id==new_id).with_for_update())
            reply=bounded_result(pool.submit(client.post,f'/api/v1/jobs/{new_id}/{action}'), 'Busy action')
            assert reply.status_code == 409
    with postgres() as s:
        assert s.get(jobs.Run,new_id).status == status
        assert len(s.scalars(select(jobs.Event.id).where(jobs.Event.run_id==new_id)).all()) == before_events
    client.close()


@pytest.mark.parametrize('locked_row', ['project','run'])
def test_reuse_preview_drops_busy_output_without_interrupting(postgres,monkeypatch,locked_row):
    from bookfactory.adapters import ProviderError
    client,app,project,old_id,_=build(postgres,monkeypatch)
    response=client.post(f'/api/v1/jobs/{old_id}/resume-review-from/1',headers={'Idempotency-Key':'new'})
    assert response.status_code == 202
    new_id=response.json()['id']
    with postgres.begin() as s:
        run=s.get(jobs.Run,new_id); run.status='running'; run.fence=1
        before_events=len(s.scalars(select(jobs.Event.id).where(jobs.Event.run_id==new_id)).all())
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    buf=jobs.PreviewBuffer(new_id,1)
    with ThreadPoolExecutor(1) as pool:
        with postgres.begin() as holder:
            if locked_row == 'project': literature.project(holder,project,writable=True)
            else: holder.scalar(select(jobs.Run).where(jobs.Run.id==new_id).with_for_update())
            bounded_result(pool.submit(buf.add,'x'*40000), 'Busy preview')
            assert buf.pending == ''
    with postgres() as s:
        assert s.get(jobs.Run,new_id).preview is None
        assert len(s.scalars(select(jobs.Event.id).where(jobs.Event.run_id==new_id)).all()) == before_events
    stale=jobs.PreviewBuffer(new_id,0)
    with pytest.raises(ProviderError,match='cancelled_by_user'):
        stale.add('x'*800)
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
        for model in (stage_checkpoints.StageReuseChainIntent,stage_checkpoints.StageReuseDecision,stage_checkpoints.StageReuseIntent,
                      stage_checkpoints.StageCheckpoint,stage_checkpoints.StageAttemptDispatch,stage_checkpoints.StageAttemptPlan):
            model.__table__.drop(connection)
        monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(connection)))
        module.upgrade()
        # The current API reads this later table while this test exercises the
        # older 0058 migration in isolation.
        stage_checkpoints.StageReuseChainIntent.__table__.create(connection)
    client,_,_,old_id,_=build(postgres,monkeypatch)
    response=client.post(f'/api/v1/jobs/{old_id}/resume-review-from/1',headers={'Idempotency-Key':'new'})
    assert response.status_code == 202
    for sql in ("UPDATE stage_reuse_intents SET intent_hash = 'changed'", "DELETE FROM stage_reuse_intents"):
        with pytest.raises(DBAPIError):
            with engine.begin() as connection: connection.execute(text(sql))
    client.close()
