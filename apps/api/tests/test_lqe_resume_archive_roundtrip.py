"""Synthetic transport only. Full archive structures must verify unchanged."""
import copy
import io
import json
import zipfile

import pytest
from bookfactory import jobs, literature, providers, scene_resume, scene_writer_provenance
from bookfactory import scene_stage_evidence as proof
from bookfactory.adapters import Result
from bookfactory.lqe_metrics import KEYS
from test_private_workspace import P, site  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401


@pytest.fixture
def lqe_prefix(trace_job,monkeypatch):
    client,factory,project,connection_id,old_id,bindings=trace_job
    with factory.begin() as db:
        old=db.get(jobs.Run,old_id); book=db.get(literature.Scene,old.scene_id).book_id
        db.add(providers.Catalog(connection_id=connection_id,model='writer',name='writer',raw={},methods=[],probes={
            'responses/stream':{'result':'supported','generation':1},
            'responses/structured':{'result':'supported','generation':1},'resolved/responses':'version-writer'}))
        route=copy.deepcopy(bindings); route['writer']={'connection_id':connection_id,'model':'writer'}
        db.add(providers.Profile(scope=project,preset='custom',bindings=route))
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={
        'title':'Новая','text':'Тим увидел рассвет.'}).json()['id']
    docs=P+f'/projects/{project}/documents'
    for kind in ('style','plan'):
        doc=client.post(docs,json={'kind':kind,'title':kind,'content':'Для теста'}).json()
        assert client.post(docs+'/'+doc['id']+'/approve').status_code==200
    assert client.put(P+f'/projects/{project}/scenes/{scene}/scope',json={'plan_id':doc['id']}).status_code==200
    monkeypatch.setattr(proof,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'ENABLED',True)
    # Test-only identity shim: all saved receipts retain transport='test'.
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:
                        isinstance(receipt,dict) and receipt.get('transport')=='test')
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    calls=[]
    class Transport:
        attempt_log=[]
        def count_tokens(self,*args): return 1
        def generate(self,model,family,*args,**kwargs):
            calls.append(model)
            if model=='selected': value=json.dumps({'facts':[]},ensure_ascii=False)
            elif model in {'reviewer','reviewer2'} and len(calls)<=3:
                value={'findings':[],'summary':'Тест','extraction_span_assessments':[{'span_id':'S1',
                    'status':'NO_SIGNIFICANT_FACTS','reason':'Тест','extracted_quotes':[],'omissions':[]}]}
                if model=='reviewer': value.update(extraction_coverage={'status':'PASS','reason':'Тест'},
                    plan_compliance={'status':'PASS','reason':'Тест','quote':'Тим увидел рассвет.'})
                value=json.dumps(value,ensure_ascii=False)
            else:
                value=json.dumps({'coverage':[{'criterion':key,'status':'CHECKED','quote':'Тим увидел рассвет.',
                    'reason':'Тест'} for key in KEYS],'findings':[],'spelling':'CLEAR','punctuation':'CLEAR',
                    'contradictions':'CLEAR'},ensure_ascii=False)
            return Result(value,'version-'+model,'fixture',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:Transport())
    created=client.post(P+'/jobs',json={'project_id':project,'scene_id':scene,'kind':'write',
        'scene_pipeline':'local-preflight-v1'},headers={'Idempotency-Key':'archive-prefix'})
    assert created.status_code==202,created.text
    origin=created.json()['id']
    for _ in range(5): jobs.execute.run(origin)
    assert client.post(P+f'/jobs/{origin}/pause').status_code==200
    with factory() as db:
        run=db.get(jobs.Run,origin)
        assert run.stage==5 and run.status=='paused_user', (run.stage,run.status,run.error)
        assert all(step.get('transport')=='test' for step in run.steps[1:])
    return client,factory,project,origin,calls


def test_synthetic_prefix_fixture(lqe_prefix):
    client,factory,project,origin,calls=lqe_prefix
    assert len(calls)==4
