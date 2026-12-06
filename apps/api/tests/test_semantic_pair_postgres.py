"""Disposable PostgreSQL races with synthetic model responses only."""
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Barrier
import time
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
    monkeypatch.setattr(semantic_pair_tasks,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1),SimpleNamespace(),b['family']))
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
