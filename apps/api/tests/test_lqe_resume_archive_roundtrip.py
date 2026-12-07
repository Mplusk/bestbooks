"""Synthetic transport only. Full archive structures must verify unchanged."""
import copy
import io
import json
import os
import zipfile

import pytest
from bookfactory import jobs, literature, providers, scene_resume, scene_writer_provenance
from bookfactory import scene_stage_evidence as proof
from bookfactory.adapters import Result
from bookfactory.lqe_metrics import KEYS
from test_private_workspace import P, site  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401

_real_provider_receipt=scene_writer_provenance.provider_receipt


@pytest.fixture
def lqe_prefix(trace_job,monkeypatch,request):
    client,factory,project,connection_id,old_id,bindings=trace_job
    pg=bool(os.getenv('BOOKFACTORY_TEST_POSTGRES'))
    if pg:
        # Install real PostgreSQL trigger bodies; no guard or lock is mocked.
        from test_specialist_source_guard_postgres import install
        from test_lqe_resume_link import migration
        from alembic.operations import Operations
        from alembic.migration import MigrationContext
        from bookfactory import lqe_resume_link
        install(factory,monkeypatch)
        module=migration()
        with factory.begin() as db:
            db.connection().exec_driver_sql('DROP TABLE lqe_resume_links')
            monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(db.connection())))
            module.upgrade()
        monkeypatch.setattr(lqe_resume_link,'ENABLED',True)
    with factory.begin() as db:
        old=db.get(jobs.Run,old_id); book=db.get(literature.Scene,old.scene_id).book_id
        db.add(providers.Catalog(connection_id=connection_id,model='writer',name='writer',raw={},methods=[],probes={
            'responses/stream':{'result':'supported','generation':1},
            'responses/structured':{'result':'supported','generation':1},'resolved/responses':'version-writer'}))
        route=copy.deepcopy(bindings); route['writer']={'connection_id':connection_id,'model':'writer'}
        db.add(providers.Profile(scope=project,preset='custom',bindings=route))
        db.flush()
        for item in db.query(providers.Catalog).filter(providers.Catalog.connection_id==connection_id):
            item.input_limit=64000
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={
        'title':'Новая','text':'Тим увидел рассвет.'}).json()['id']
    docs=P+f'/projects/{project}/documents'
    for kind in ('style','plan'):
        doc=client.post(docs,json={'kind':kind,'title':kind,'content':'Для теста'}).json()
        assert client.post(docs+'/'+doc['id']+'/approve').status_code==200
    assert client.put(P+f'/projects/{project}/scenes/{scene}/scope',json={'plan_id':doc['id']}).status_code==200
    monkeypatch.setattr(proof,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'ENABLED',True)
    if getattr(request,'param',False):
        from bookfactory import scene_edit_provenance, scene_editor_resume
        monkeypatch.setattr(scene_edit_provenance,'ENABLED',True)
        monkeypatch.setattr(scene_editor_resume,'ENABLED',True)
    # Test-only identity shim: all saved receipts retain transport='test'.
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:
                        isinstance(receipt,dict) and receipt.get('transport')=='test')
    from bookfactory import portable_lqe_resume
    monkeypatch.setattr(portable_lqe_resume,'provider_receipt',scene_writer_provenance.provider_receipt)
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    calls=[]
    class Transport:
        attempt_log=[]
        def count_tokens(self,*args): return 1
        def generate(self,model,family,*args,**kwargs):
            calls.append(model)
            if pg:
                # Exercise the actual wire/receipt hooks with a synthetic adapter.
                self.on_semantic_wire('openai_responses',args[0],args[1],args[3],{})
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


def test_synthetic_prefix_is_ineligible_under_production_receipt_policy(lqe_prefix,monkeypatch):
    from bookfactory import scene_initial_provenance
    _,factory,_,origin,_=lqe_prefix
    with monkeypatch.context() as production:
        production.setattr(scene_writer_provenance,'provider_receipt',_real_provider_receipt)
        with factory() as db:
            run=db.get(jobs.Run,origin)
            assert not scene_initial_provenance.valid(db,run,5,run.fence+1,require_current=True)


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='Requires PostgreSQL with actual fencing triggers')
@pytest.mark.parametrize('lqe_prefix',[False,True],indirect=True)
def test_synthetic_transport_roundtrip_and_tamper(lqe_prefix,tmp_path):
    client,factory,project,origin,calls=lqe_prefix
    before=list(calls)
    options=client.get(P+f'/jobs/{origin}/resume-options')
    assert options.status_code==200,options.text
    assert options.json()['method']=='lqe-resume-options-v1' and options.json()['options'][0]['candidate']
    assert calls==before
    created=client.post(P+f'/jobs/{origin}/resume-from/5',headers={'Idempotency-Key':'new-literary-run'})
    assert created.status_code==202,created.text
    new=created.json()['id']
    assert new!=origin and calls==before
    # A queued or in-flight continuation is never silently exported as complete.
    pending=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert pending.status_code==409,pending.text
    jobs.execute.run(new)
    with factory() as db:
        run=db.get(jobs.Run,new)
        assert run.stage==6 and run.steps[5].get('role')=='quality_verifier', (run.stage,run.status,run.error)
        assert run.steps[5].get('transport')=='test'
    assert calls[:len(before)]==before and len(calls)==len(before)+1
    exported=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert exported.status_code==200,exported.text
    from bookfactory.archive_full import Archive, validate_archive
    with zipfile.ZipFile(io.BytesIO(exported.content)) as zipped:
        archive=Archive.model_validate_json(zipped.read('project.json'))
    intents=[h.data['archived_scene_pipeline_intent'] for h in archive.history if h.kind=='scene_pipeline_intent'
             and h.data['archived_scene_pipeline_intent'].get('run_id') in {origin,new}]
    assert len(intents)==2
    ancestry_enabled=bool(intents[0]['intent']['initial_routing'].get('editor_regression_guard_method'))
    assert all(('editor_ancestry' in item['intent'])==ancestry_enabled for item in intents)
    links=[h for h in archive.history if h.kind=='lqe_resume_link']
    assert len(links)==1 and links[0].data['archived_lqe_resume_link']['run_id']==new
    verifier=[h.data['archived_scene_stage_evidence'] for h in archive.history if h.kind=='scene_stage_evidence'
        and h.data['archived_scene_stage_evidence'].get('run_id')==new]
    assert len(verifier)==1
    assert any(e.get('kind')=='receipt' and e['data']['response']['transport']=='test' for e in verifier[0]['entries'])
    for tamper in ('remove_link','duplicate_link','unknown_status','remove_origin_bundle','change_source','alter_predecessor','remove_fence'):
        broken=archive.model_copy(deep=True)
        link=next(h.data['archived_lqe_resume_link'] for h in broken.history if h.kind=='lqe_resume_link')
        if tamper=='remove_link': broken.history=[h for h in broken.history if h.kind!='lqe_resume_link']
        if tamper=='duplicate_link':
            repeated=next(h.model_copy(deep=True) for h in broken.history if h.kind=='lqe_resume_link')
            repeated.id='other-link'; repeated.data['archived_lqe_resume_link']['id']='other-link'
            broken.history.append(repeated)
        if tamper=='unknown_status':
            next(h.data for h in broken.history if h.kind=='run' and h.data.get('origin_ref')==new)['status']='unknown_remote_outcome'
            next(h.data['archived_scene_pipeline_intent'] for h in broken.history if h.kind=='scene_pipeline_intent'
                 and h.data['archived_scene_pipeline_intent'].get('run_id')==new)['run_status']='unknown_remote_outcome'
        if tamper=='remove_origin_bundle':
            i=next(i for i,h in enumerate(broken.history) if h.kind=='scene_stage_evidence'
                   and h.data['archived_scene_stage_evidence'].get('run_id')==origin)
            broken.history.pop(i)
        if tamper=='change_source':
            link['snapshot']['source']['text']='Подмена.'
            link['snapshot_hash']=literature.manifest_hash(link['snapshot'])
        if tamper=='alter_predecessor':
            link['snapshot']['prefix'][4]['actual_model']='Другая модель'
            link['snapshot_hash']=literature.manifest_hash(link['snapshot'])
        if tamper=='remove_fence':
            stage=next(h.data['archived_scene_stage_evidence'] for h in broken.history if h.kind=='scene_stage_evidence'
                       and h.data['archived_scene_stage_evidence'].get('run_id')==new)
            stage.pop('source_fence_history')
        with pytest.raises(ValueError): validate_archive(broken,allow_original_canon=True)
    from test_restore_original_ids import client_for, post_archive
    restored,engine=client_for(tmp_path/'lqe-restored.db')
    try:
        response=post_archive(restored,exported.content)
        assert response.status_code==201,response.text
        again=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert again.status_code==200,again.text
        with zipfile.ZipFile(io.BytesIO(again.content)) as zipped:
            after=Archive.model_validate_json(zipped.read('project.json'))
        assert next(h.data for h in after.history if h.kind=='lqe_resume_link')==links[0].data
    finally:
        restored.close(); engine.dispose()
