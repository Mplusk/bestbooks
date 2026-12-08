"""Disposable PostgreSQL races with synthetic model responses only."""
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Barrier
import time
import pytest
import sqlalchemy as sa
from types import SimpleNamespace
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from bookfactory import jobs, literature, semantic_pair_runner, semantic_pair_tasks, lqe_regression
from bookfactory.db import get_db
from test_postgres_integration import postgres  # noqa:F401
from semantic_test_identity import permit_test_identities


def build(postgres,monkeypatch):
    permit_test_identities(monkeypatch)
    # Tests in this module focus on worker fencing; 0073 has separate tests.
    monkeypatch.setattr(semantic_pair_tasks,'fact_review_barrier_supported',lambda db:True)
    app=FastAPI(); app.include_router(literature.router,prefix='/api/v1'); app.include_router(semantic_pair_tasks.router,prefix='/api/v1')
    def override():
        with postgres() as db: yield db
    app.dependency_overrides[get_db]=override
    client=TestClient(app)
    project=client.post('/api/v1/projects',json={'title':'Тест'}).json()['id']
    book=client.post(f'/api/v1/projects/{project}/books',json={'title':'Книга'}).json()['id']
    scene=client.post(f'/api/v1/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Начало'}).json()
    path=f'/api/v1/projects/{project}/scenes/{scene["id"]}'
    second=client.put(path,json={'text':'Изменение','expected_revision_id':scene['revision_id']}).json()
    routes={r:{'connection_id':r,'provider':p,'family':'x','model':m,'credential_generation':1} for r,p,m in
            [('continuity_reviewer','ollama','one'),('style_reviewer','deepseek','two')]}
    monkeypatch.setattr(semantic_pair_tasks,'SessionLocal',postgres)
    monkeypatch.setattr(semantic_pair_tasks,'_routes',lambda *args: routes)
    monkeypatch.setattr(semantic_pair_tasks,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(semantic_pair_tasks,'require_operation',lambda *args,**kwargs: None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *args,**kwargs:nullcontext())
    monkeypatch.setattr(lqe_regression,'evaluate_pair',lambda *args,**kwargs:{'status':'PASS'})
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json={
        'before_revision_id':scene['revision_id'],'after_revision_id':second['revision_id']}).json()['id']
    return client,path,second,task


def test_duplicate_worker_does_not_repeat_reserved_delivery(postgres,monkeypatch):
    client,path,scene,task=build(postgres,monkeypatch); entered=Event(); release=Event(); calls=[]
    def fake(binding,conn,role,source,instructions,previous,configuration):
        calls.append(binding['model'])
        if len(calls)==1:
            entered.set(); assert release.wait(10)
        return {'role':role,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':binding['model'],'transport':'test','output':{},**semantic_pair_runner._manifest(source,configuration)}
    monkeypatch.setattr(jobs,'call',fake)
    with ThreadPoolExecutor(2) as pool:
        first=pool.submit(semantic_pair_tasks.execute,task)
        assert entered.wait(10)
        pool.submit(semantic_pair_tasks.execute,task).result(timeout=10)
        release.set(); first.result(timeout=10)
    result=client.get(path+'/semantic-pair/'+task).json()
    assert calls==['one','two'] and result['status']=='succeeded'
    client.close()


def test_edit_during_call_blocks_result_and_second_call(postgres,monkeypatch):
    client,path,scene,task=build(postgres,monkeypatch); entered=Event(); release=Event(); calls=[]
    def fake(*args,**kwargs):
        calls.append(1); entered.set(); assert release.wait(10)
        binding,_,role,source,_,_,configuration=args
        return {'role':role,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':binding['model'],'transport':'test','output':{},**semantic_pair_runner._manifest(source,configuration)}
    monkeypatch.setattr(jobs,'call',fake)
    with ThreadPoolExecutor(1) as pool:
        first=pool.submit(semantic_pair_tasks.execute,task)
        assert entered.wait(10)
        assert client.put(path,json={'text':'Конкурентная правка','expected_revision_id':scene['revision_id']}).status_code==200
        release.set(); first.result(timeout=10)
    with postgres() as db:
        row=db.get(semantic_pair_tasks.SemanticPairTask,task)
        assert row.status=='stale' and len(row.attempts)==1 and row.attempts[0]['state']=='received_stale'
        assert row.attempts[0]['record']['transport']=='test'
    assert calls==[1] and client.get(path+'/semantic-pair/'+task).json()['is_current'] is False
    client.close()


def test_two_different_keys_cannot_enqueue_same_pair(postgres,monkeypatch):
    client,path,scene,task=build(postgres,monkeypatch)
    revisions=client.get(path+'/revisions').json()
    current=next(x for x in revisions if x['id']==scene['revision_id'])
    body={'before_revision_id':current['parent_id'],'after_revision_id':current['id']}
    with postgres.begin() as db:
        row=db.get(semantic_pair_tasks.SemanticPairTask,task); row.status='failed'; row.attempts=[]
    barrier=Barrier(2,timeout=10)
    def submit(key):
        with TestClient(client.app) as other:
            barrier.wait()
            return other.post(path+'/semantic-pair',headers={'Idempotency-Key':key},json=body).status_code
    with ThreadPoolExecutor(2) as pool:
        statuses=list(pool.map(submit,('key-1','key-2')))
    assert sorted(statuses)==[202,409]
    client.close()


def test_received_answer_waits_for_row_lock_without_repeating_provider(postgres,monkeypatch):
    client,path,scene,task=build(postgres,monkeypatch); entered=Event(); release=Event(); calls=[]
    def fake(binding,conn,role,source,instructions,previous,configuration):
        calls.append(binding['model'])
        if len(calls)==1:
            entered.set(); assert release.wait(10)
        return {'role':role,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':binding['model'],'transport':'test','output':{},**semantic_pair_runner._manifest(source,configuration)}
    monkeypatch.setattr(jobs,'call',fake)
    with ThreadPoolExecutor(1) as pool:
        worker=pool.submit(semantic_pair_tasks.execute,task)
        assert entered.wait(10)
        with postgres() as holder:
            holder.scalar(select(semantic_pair_tasks.SemanticPairTask).where(
                semantic_pair_tasks.SemanticPairTask.id==task).with_for_update())
            release.set()
            # First local lock attempt times out; the next must succeed after
            # releasing the row without sending the model request again.
            time.sleep(2.2)
            assert not worker.done()
            holder.rollback()
        worker.result(timeout=15)
    with postgres() as db:
        row=db.get(semantic_pair_tasks.SemanticPairTask,task)
        assert row.status=='succeeded' and len(row.attempts)==2
        assert all(item['record']['transport']=='test' for item in row.attempts)
    assert calls==['one','two']
    client.close()


def test_first_reservation_retries_local_lock_without_relaxing_source_guard(postgres, monkeypatch):
    from test_semantic_source_guard_postgres import install

    guard = semantic_pair_tasks.fact_review_barrier_supported
    install(postgres, monkeypatch)
    client, path, scene, task = build(postgres, monkeypatch)
    monkeypatch.setattr(semantic_pair_tasks, 'fact_review_barrier_supported', guard)
    with postgres() as db:
        assert guard(db)
        engine = db.get_bind()
    before_reservation, holder_ready, timed_out = Event(), Event(), Event()
    run = semantic_pair_runner.run
    calls = []

    def observe_reservation(*args, prepare, **kwargs):
        def reserve(plan):
            if plan['index'] == 0:
                before_reservation.set()
                assert holder_ready.wait(10)
            return prepare(plan)
        return run(*args, prepare=reserve, **kwargs)

    def observe_timeout(error):
        if getattr(error.original_exception, 'sqlstate', None) == '55P03':
            timed_out.set()

    def synthetic(binding, _connection, role, source, _hint, _previous, configuration):
        calls.append(binding['model'])
        return {'role': role, 'status': 'succeeded', 'provider': binding['provider'],
                'model': binding['model'], 'actual_model': binding['model'], 'transport': 'test',
                'output': {}, **semantic_pair_runner._manifest(source, configuration)}

    monkeypatch.setattr(semantic_pair_runner, 'run', observe_reservation)
    monkeypatch.setattr(jobs, 'call', synthetic)
    sa.event.listen(engine, 'handle_error', observe_timeout)
    try:
        with ThreadPoolExecutor(1) as pool:
            worker = pool.submit(semantic_pair_tasks.execute, task)
            try:
                assert before_reservation.wait(10)
                with postgres() as holder:
                    row = holder.scalar(select(semantic_pair_tasks.SemanticPairTask).where(
                        semantic_pair_tasks.SemanticPairTask.id == task).with_for_update())
                    assert row.status == 'running' and row.attempts == []
                    with pytest.raises(sa.exc.DBAPIError, match='Semantic source guard active'):
                        with holder.begin_nested():
                            holder.execute(sa.text("UPDATE literature_scenes SET title='blocked' WHERE id=:id"),
                                           {'id': scene['id']})
                    holder_ready.set()
                    assert timed_out.wait(10)
                    assert not calls
                worker.result(timeout=15)
            finally:
                holder_ready.set()
        result = client.get(path + '/semantic-pair/' + task).json()
        assert result['status'] == 'succeeded' and result['is_current']
        assert [item['state'] for item in result['attempts']] == ['completed', 'completed']
        assert all(item['record']['transport'] == 'test' for item in result['attempts'])
        assert calls == ['one', 'two']
    finally:
        sa.event.remove(engine, 'handle_error', observe_timeout)
        client.close()


@pytest.mark.parametrize('edit_during_call',[False,True])
def test_fact_review_duplicate_worker_does_not_repeat_delivery(postgres,monkeypatch,edit_during_call):
    """PG fencing with synthetic responses; this does not verify a provider."""
    from bookfactory import semantic_diff_guard, semantic_fact_review
    from test_semantic_fact_review import output
    from semantic_synthetic_bundles import install_synthetic_guard, bundles
    install_synthetic_guard(monkeypatch)
    client,path,scene,previous=build(postgres,monkeypatch)
    with postgres.begin() as db:
        old=db.get(semantic_pair_tasks.SemanticPairTask,previous)
        old.status='failed'; old.attempts=[]
        before_id=old.snapshot['before_revision_id']
    original=semantic_pair_tasks._source
    def fake_source(db,project,scene_id,before,after,branch,fact_reports=None):
        scene_row,old,new,source=original(db,project,scene_id,before,after,branch)
        if fact_reports:
            base={'subject':'Тим','predicate':'идёт','value':'дом','holder':None,'basis_event_id':None}
            facts=[{'output':{'facts':[{**base,'modality':modality,'quote':revision.text}]}}
                   for modality,revision in [('narrated_intention',old),('narrated_observation',new)]]
            assessment={'method':'reviewed-semantic-impact-v1','status':'observed','can_reuse_checks':False,
                'before_revision_id':old.id,'after_revision_id':new.id,'before_revision_hash':old.sha256,
                'after_revision_hash':new.sha256,'before_report_id':fact_reports[0],'after_report_id':fact_reports[1],
                'before_run_id':'one','after_run_id':'two','before_extraction_hash':literature.manifest_hash(facts[0]),
                'after_extraction_hash':literature.manifest_hash(facts[1]),
                'fact_difference':semantic_diff_guard._fact_difference(*facts)}
            source['fact_review_source']=semantic_fact_review.build_source(old,new,assessment)
            source['fact_review_bundles']=bundles(old,new,fact_reports,facts,('one','two'))
        return scene_row,old,new,source
    monkeypatch.setattr(semantic_pair_tasks,'_source',fake_source)
    monkeypatch.setattr(semantic_pair_tasks,'SEMANTIC_FACT_REVIEW_ENABLED',True)
    monkeypatch.setattr(semantic_pair_tasks,'fact_review_barrier_supported',lambda db:True)
    response=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'fact'},json={
        'before_revision_id':before_id,'after_revision_id':scene['revision_id'],
        'before_report_id':'report-a','after_report_id':'report-b'})
    assert response.status_code==202,response.text
    task=response.json()['id']; entered=Event(); release=Event(); calls=[]
    def fake(binding,conn,role,request,instructions,previous,configuration):
        calls.append(binding['model'])
        if len(calls)==1:
            entered.set(); assert release.wait(10)
        return {'role':role,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':binding['model'],'transport':'test',
                'output':output(request['source'],request['prior_assessment']),
                **semantic_pair_runner._fact_manifest(request)}
    monkeypatch.setattr(jobs,'call',fake)
    with ThreadPoolExecutor(2) as pool:
        worker=pool.submit(semantic_pair_tasks.execute,task)
        try:
            assert entered.wait(10)
            # The fact task is committed running while the network is in
            # flight: both settings mutations must fail before touching a key.
            from bookfactory import providers
            from fastapi import HTTPException
            with postgres() as db:
                if db.get_bind().dialect.name=='postgresql':
                    with pytest.raises(HTTPException) as blocked:
                        providers.disable('not-used',db)
                    assert blocked.value.status_code==409
            with postgres() as db:
                if db.get_bind().dialect.name=='postgresql':
                    with pytest.raises(HTTPException) as blocked:
                        providers.rotate('not-used',providers.Rotate(api_key='synthetic-key-123'),db)
                    assert blocked.value.status_code==409
                    monkeypatch.setattr(providers,'SessionLocal',postgres)
                    monkeypatch.setattr(providers,'server_key',lambda name:'synthetic-key' if name=='openai' else None)
                    providers.configured()
                    assert db.get(providers.Connection,'env-openai') is None
            pool.submit(semantic_pair_tasks.execute,task).result(timeout=10)
            if edit_during_call:
                changed=client.put(path,json={'text':'Изменённая версия',
                    'expected_revision_id':scene['revision_id']})
                assert changed.status_code==200
        finally:
            release.set()
        worker.result(timeout=15)
    result=client.get(path+'/semantic-pair/'+task).json()
    if edit_during_call:
        assert calls==['one'] and result['status']=='stale'
        # A stale HTTP view deliberately hides attempts; inspect persisted
        # history, never infer provider evidence from the empty public view.
        with postgres() as db:
            row=db.get(semantic_pair_tasks.SemanticPairTask,task)
            assert row.attempts[0]['state']=='received_stale'
            assert row.attempts[0]['record']['transport']=='test'
        assert result['can_reuse_checks'] is False
        client.close()
        return
    assert calls==['one','two'] and result['status']=='succeeded'
    assert all(item['record']['transport']=='test' for item in result['attempts'])
    assert result['result']['assessment']['items'][0]['status']=='needs_review'
    assert result['can_reuse_checks'] is False
    client.close()


def test_semantic_fact_unknown_blocks_settings_until_attested(postgres,monkeypatch):
    from fastapi import HTTPException
    from bookfactory import providers
    client,path,scene,previous=build(postgres,monkeypatch)
    with postgres.begin() as db:
        prior=db.get(semantic_pair_tasks.SemanticPairTask,previous)
        task=semantic_pair_tasks.SemanticPairTask(id=literature.uid(),project_id=prior.project_id,scene_id=prior.scene_id,
            request_key='unknown-fact',body_hash='fact-hash',status='running',
            snapshot={'project_id':prior.project_id,'scene_id':prior.scene_id,'fact_review_source':{}},
            routes={},configuration={},attempts=[],result=None,error=None,created_at=1,due=0,lease=0,fence=1)
        db.add(task); task_id=task.id
    with postgres() as db:
        with pytest.raises(HTTPException) as blocked:
            providers.disable('not-used',db)
        assert blocked.value.status_code==409
    with postgres.begin() as db:
        task=db.get(semantic_pair_tasks.SemanticPairTask,task_id)
        task.status='unknown_remote_outcome'; task.fence=2
    with postgres() as db:
        with pytest.raises(HTTPException) as blocked:
            providers.rotate('not-used',providers.Rotate(api_key='synthetic-key-123'),db)
        assert blocked.value.status_code==409
    with postgres.begin() as db:
        release=semantic_pair_tasks.attest_stopped_worker(db,task_id,'Проверены и остановлены все старые процессы воркеров',True)
        assert release.fence==2
    with postgres.begin() as db:
        providers.lock_model_configuration(db)
        assert db.get(semantic_pair_tasks.SemanticPairTask,task_id).status=='unknown_remote_outcome'
    client.close()


def test_guarded_blind_dispatch_blocks_source_and_settings(postgres,monkeypatch):
    from fastapi import HTTPException
    from bookfactory import providers
    from test_semantic_source_guard_postgres import install
    install(postgres,monkeypatch)
    client,path,scene,task=build(postgres,monkeypatch)
    entered,release=Event(),Event(); calls=[]
    def fake(binding,conn,role,source,instructions,previous,configuration):
        calls.append(binding['model'])
        if len(calls)==1:
            entered.set(); assert release.wait(10)
        return {'role':role,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':binding['model'],'transport':'test','output':{},
                **semantic_pair_runner._manifest(source,configuration)}
    monkeypatch.setattr(jobs,'call',fake)
    with ThreadPoolExecutor(1) as pool:
        worker=pool.submit(semantic_pair_tasks.execute,task)
        try:
            assert entered.wait(10)
            with postgres() as db:
                with pytest.raises(HTTPException) as blocked:
                    providers.disable('not-used',db)
                assert blocked.value.status_code==409
            with postgres.begin() as db:
                with pytest.raises(sa.exc.DBAPIError,match='Semantic source guard active'):
                    with db.begin_nested():
                        db.execute(sa.text("UPDATE literature_scenes SET title='blocked' WHERE id=:id"),{'id':scene['id']})
        finally:
            release.set()
        worker.result(timeout=15)
    result=client.get(path+'/semantic-pair/'+task).json()
    assert calls==['one','two'] and result['status']=='succeeded'
    assert all(item['record']['transport']=='test' for item in result['attempts'])
    client.close()


def test_historical_blind_unknown_does_not_lock_configuration(postgres,monkeypatch):
    import copy
    from bookfactory import providers
    from test_semantic_source_guard_postgres import install
    install(postgres,monkeypatch)
    client,_path,scene,task=build(postgres,monkeypatch)
    with postgres.begin() as db:
        current=db.get(semantic_pair_tasks.SemanticPairTask,task)
        snapshot=copy.deepcopy(current.snapshot); snapshot.pop('source_guard_version')
        old=semantic_pair_tasks.SemanticPairTask(id=literature.uid(),project_id=current.project_id,scene_id=current.scene_id,
            request_key='historical',body_hash=current.body_hash,status='unknown_remote_outcome',snapshot=snapshot,
            routes=current.routes,configuration=current.configuration,attempts=[],result=None,error='unknown_remote_outcome',
            created_at=1,due=0,lease=0,fence=1)
        db.add(old)
    with postgres.begin() as db:
        providers.lock_model_configuration(db)
        db.execute(sa.text("UPDATE literature_scenes SET title='allowed' WHERE id=:id"),{'id':scene['id']})
    client.close()
