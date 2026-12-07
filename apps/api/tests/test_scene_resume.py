"""Synthetic transport; these tests never establish a live provider response."""
import copy
import os
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from bookfactory import jobs, literature, scene_resume
from test_private_workspace import P, site, login  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401


@pytest.fixture
def v2_real_migrations(trace_job,monkeypatch):
    """Use actual immutable journals on a disposable PostgreSQL schema."""
    if not os.getenv('BOOKFACTORY_TEST_POSTGRES'):
        return
    import importlib.util
    from pathlib import Path
    from alembic.operations import Operations
    from alembic.migration import MigrationContext
    factory=trace_job[1]
    from test_specialist_source_guard_postgres import install
    install(factory,monkeypatch)
    for name,table in [('0068_scene_resume_intents','scene_resume_intents')]:
        path=Path(__file__).parents[1]/'alembic'/'versions'/(name+'.py')
        spec=importlib.util.spec_from_file_location(name,path); module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        with factory.begin() as s:
            s.connection().exec_driver_sql('DROP TABLE '+table)
            monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(s.connection())))
            module.upgrade()


def test_resume_route_is_disabled_by_default_and_requires_auth(site):
    client,mailbox,_=site
    path=P+'/jobs/missing/resume-from/1'
    assert client.post(path,headers={'Idempotency-Key':'key'}).status_code==401
    login(client,mailbox)
    assert client.post(path,headers={'Idempotency-Key':'key'}).status_code==404


def test_v2_restart_rechecks_source_and_executes_new_preflight(trace_job,monkeypatch,v2_real_migrations):
    from bookfactory import scene_resume, scene_pipeline_preflight as local
    from test_scene_pipeline_preflight import start_local
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    origin,_=start_local(client,factory,old_id,project)
    jobs.execute.run(origin)
    with factory.begin() as s:
        run=s.get(jobs.Run,origin); assert run.stage==1
        run.status='succeeded'
    options=client.get(P+f'/jobs/{origin}/resume-options').json()
    assert options['method']=='review-resume-v2-options-v1' and options['options'][0]['candidate']
    response=client.post(P+f'/jobs/{origin}/resume-from/0',headers={'Idempotency-Key':'v2-restart'})
    assert response.status_code==202,response.text
    new=response.json()['id']
    assert client.post(P+f'/jobs/{origin}/resume-from/0',headers={'Idempotency-Key':'v2-restart'}).json()['id']==new
    with factory() as s:
        run=s.get(jobs.Run,new)
        assert run.stage==0 and run.steps==[] and run.routing['sequence'][0]==local.ROLE
    calls=[]
    monkeypatch.setattr(jobs,'call',lambda *a,**k:calls.append(True))
    jobs.execute.run(new)
    with factory() as s:
        run=s.get(jobs.Run,new); assert run.stage==1 and run.steps[0]['role']==local.ROLE
        assert local.verify(run.steps[0],run.source,run.project_id,run.scene_id,0,s.get(literature.Revision,run.source['scene_revision_id']))
    assert not calls
    assert client.post(P+f'/jobs/{origin}/resume-from/2',headers={'Idempotency-Key':'unsupported'}).status_code==409


def test_v2_restart_refuses_damaged_local_preflight(trace_job,monkeypatch,v2_real_migrations):
    from bookfactory import scene_resume
    from test_scene_pipeline_preflight import start_local
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    origin,_=start_local(client,factory,old_id,project)
    jobs.execute.run(origin)
    with factory.begin() as s:
        run=s.get(jobs.Run,origin); run.status='succeeded'
        changed=copy.deepcopy(run.steps); changed[0]['source_manifest_hash']='tampered'; run.steps=changed
    assert not client.get(P+f'/jobs/{origin}/resume-options').json()['options'][0]['candidate']
    assert client.post(P+f'/jobs/{origin}/resume-from/0',headers={'Idempotency-Key':'bad'}).status_code==409
    with factory() as s:
        assert not s.scalar(select(scene_resume.SceneResumeIntent.id))


def test_v2_restart_refuses_new_revision(trace_job,monkeypatch,v2_real_migrations):
    from bookfactory import scene_resume
    from test_scene_pipeline_preflight import start_local
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    origin,scene=start_local(client,factory,old_id,project)
    jobs.execute.run(origin)
    with factory.begin() as s:
        run=s.get(jobs.Run,origin); run.status='succeeded'
        revision=run.source['scene_revision_id']
    result=client.put(P+f'/projects/{project}/scenes/{scene}',json={'expected_revision_id':revision,'text':'Изменённый текст.'})
    assert result.status_code==200,result.text
    response=client.post(P+f'/jobs/{origin}/resume-from/0',headers={'Idempotency-Key':'new-revision'})
    assert response.status_code==409,response.text
    with factory() as s:
        assert not s.scalar(select(scene_resume.SceneResumeIntent.id))


def test_v2_restart_checks_source_again_when_worker_runs(trace_job,monkeypatch,v2_real_migrations):
    from bookfactory import scene_resume
    from test_scene_pipeline_preflight import start_local
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    origin,scene=start_local(client,factory,old_id,project)
    jobs.execute.run(origin)
    with factory.begin() as s:
        run=s.get(jobs.Run,origin); run.status='succeeded'
        revision=run.source['scene_revision_id']
    result=client.post(P+f'/jobs/{origin}/resume-from/0',headers={'Idempotency-Key':'before-edit'})
    assert result.status_code==202,result.text
    new=result.json()['id']
    result=client.put(P+f'/projects/{project}/scenes/{scene}',json={'expected_revision_id':revision,'text':'Изменённый текст.'})
    assert result.status_code==200,result.text
    calls=[]; monkeypatch.setattr(jobs,'call',lambda *a,**k:calls.append(True))
    jobs.execute.run(new)
    with factory() as s:
        run=s.get(jobs.Run,new)
        assert run.status=='paused_stale' and run.stage==0 and not run.steps
    assert not calls


def test_v2_restart_rejects_changed_model_assignment(trace_job,monkeypatch,v2_real_migrations):
    from bookfactory import scene_resume,providers
    from test_scene_pipeline_preflight import start_local
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    origin,_=start_local(client,factory,old_id,project)
    jobs.execute.run(origin)
    with factory.begin() as s:
        s.get(jobs.Run,origin).status='succeeded'
        profile=s.scalar(select(providers.Profile).where(providers.Profile.scope==project))
        changed=copy.deepcopy(profile.bindings);changed['extractor']['model']='new-setting';profile.bindings=changed
    response=client.post(P+f'/jobs/{origin}/resume-from/0',headers={'Idempotency-Key':'new-model'})
    assert response.status_code==409,response.text
    with factory() as s:
        assert not s.scalar(select(scene_resume.SceneResumeIntent.id))


def test_v2_resume_after_durable_local_preflight(trace_job,monkeypatch,v2_real_migrations):
    if not os.getenv('BOOKFACTORY_TEST_POSTGRES'): pytest.skip('Требуется PostgreSQL с защитой 0079')
    import json
    from bookfactory import scene_resume,scene_stage_evidence,scene_pipeline_preflight as local
    from bookfactory.adapters import Result
    from test_scene_pipeline_preflight import start_local
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    monkeypatch.setattr(scene_stage_evidence,'ENABLED',True)
    from bookfactory import providers
    with factory.begin() as s:
        for model in s.scalars(select(providers.Catalog)).all(): model.input_limit=64000
    origin,_=start_local(client,factory,old_id,project)
    jobs.execute.run(origin)
    with factory.begin() as s:
        run=s.get(jobs.Run,origin); assert local.checkpoint_matches(s,run,run.steps[0]);run.status='succeeded'
    options=client.get(P+f'/jobs/{origin}/resume-options').json()['options']
    assert options[1]['candidate']
    response=client.post(P+f'/jobs/{origin}/resume-from/1',headers={'Idempotency-Key':'preflight-resume'})
    assert response.status_code==202,response.text
    new=response.json()['id']
    with factory() as s:
        run=s.get(jobs.Run,new); assert run.stage==1 and len(run.steps)==1
        assert local.checkpoint_matches(s,run,run.steps[0])
        assert run.steps[0]==s.get(jobs.Run,origin).steps[0]
    archived=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archived.status_code==200,archived.text
    import io,zipfile
    from bookfactory.archive_full import Archive,validate_archive
    with zipfile.ZipFile(io.BytesIO(archived.content)) as zipped:
        value=Archive.model_validate_json(zipped.read('project.json'))
    validate_archive(value,allow_original_canon=True)
    broken=value.model_copy(deep=True)
    points=[h for h in broken.history if h.kind=='scene_preflight']
    assert len(points)>=2
    broken.history.remove(points[0])
    with pytest.raises(ValueError): validate_archive(broken,allow_original_canon=True)
    calls=[]
    diagnostics=[]
    from bookfactory import specialist_source_guard as guard
    for module,name in [(scene_resume,'valid'),(scene_stage_evidence,'receipt'),(guard,'complete'),(local,'extraction_allowed')]:
        original=getattr(module,name)
        def capture(*args,_f=original,_name=name,**kwargs):
            try:
                result=_f(*args,**kwargs);diagnostics.append((_name,str(result)[:200]));return result
            except Exception as exc:
                diagnostics.append((_name,type(exc).__name__+': '+str(exc)[:200]));raise
        monkeypatch.setattr(module,name,capture)
    class Transport:
        attempt_log=[]
        def count_tokens(self,*args): return 1
        def generate(self,model,family,*args,**kwargs):
            self.on_semantic_wire('openai_responses',args[0],args[1],args[3],{})
            calls.append(model);return Result(json.dumps({'facts':[]}),'version-'+model,'fixture',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:Transport())
    jobs.execute.run(new)
    with factory() as s:
        run=s.get(jobs.Run,new)
        evidence=s.scalars(select(scene_stage_evidence.SceneStageEvidence).where(scene_stage_evidence.SceneStageEvidence.run_id==new)).all()
        assert run.stage==2 and run.steps[-1]['role']=='extractor', (run.status,run.error,diagnostics,[(e.kind,e.data.get('response',{}).get('transport')) for e in evidence])
        assert run.steps[-1]['transport']=='test'
    assert calls==['selected']
    from bookfactory import review_v2_evidence,scene_writer_provenance
    with factory() as s:
        run=s.get(jobs.Run,new)
        assert review_v2_evidence.extractor(s,run) is None  # Test transport is never a real provider receipt.
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda value:isinstance(value,dict) and value.get('transport')=='test')
    with factory() as s:
        run=s.get(jobs.Run,new); proof=review_v2_evidence.extractor(s,run)
        assert proof and proof['record']['transport']=='test' and proof['stage_index']==1
        run.steps=[run.steps[0],{**run.steps[1],'output':{'facts':[{'quote':'tampered'}]}}]
        assert review_v2_evidence.extractor(s,run) is None


def test_v2_resume_never_dispatches_after_new_revision(trace_job,monkeypatch,v2_real_migrations):
    if not os.getenv('BOOKFACTORY_TEST_POSTGRES'): pytest.skip('Требуется PostgreSQL с защитой 0079')
    from bookfactory import scene_resume,scene_stage_evidence
    from test_scene_pipeline_preflight import start_local
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(scene_resume,'ENABLED',True);monkeypatch.setattr(scene_stage_evidence,'ENABLED',True)
    origin,scene=start_local(client,factory,old_id,project)
    jobs.execute.run(origin)
    with factory.begin() as s:
        run=s.get(jobs.Run,origin);run.status='succeeded';revision=run.source['scene_revision_id']
    response=client.post(P+f'/jobs/{origin}/resume-from/1',headers={'Idempotency-Key':'preflight-stale'})
    assert response.status_code==202,response.text
    new=response.json()['id']
    result=client.put(P+f'/projects/{project}/scenes/{scene}',json={'expected_revision_id':revision,'text':'Новая ревизия.'})
    assert result.status_code==200,result.text
    calls=[];monkeypatch.setattr(jobs,'adapter',lambda *_:calls.append('network'))
    jobs.execute.run(new)
    with factory() as s:
        run=s.get(jobs.Run,new); assert run.stage==1 and run.status=='paused_stale'
    assert calls==[]


def test_v2_resume_rejects_tampered_preflight(trace_job,monkeypatch,v2_real_migrations):
    if not os.getenv('BOOKFACTORY_TEST_POSTGRES'): pytest.skip('Требуется PostgreSQL с защитой 0079')
    from bookfactory import scene_resume,scene_stage_evidence
    from test_scene_pipeline_preflight import start_local
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(scene_resume,'ENABLED',True);monkeypatch.setattr(scene_stage_evidence,'ENABLED',True)
    origin,_=start_local(client,factory,old_id,project)
    jobs.execute.run(origin)
    with factory.begin() as s:
        run=s.get(jobs.Run,origin);run.status='succeeded';changed=copy.deepcopy(run.steps)
        changed[0]['output']['word_count']+=1;run.steps=changed
    assert not client.get(P+f'/jobs/{origin}/resume-options').json()['options'][1]['candidate']
    result=client.post(P+f'/jobs/{origin}/resume-from/1',headers={'Idempotency-Key':'bad-local'})
    assert result.status_code==409,result.text
    with factory() as s: assert not s.scalar(select(scene_resume.SceneResumeIntent.id))


def test_v2_paused_origin_transfers_preflight_atomically(trace_job,monkeypatch,v2_real_migrations):
    if not os.getenv('BOOKFACTORY_TEST_POSTGRES'): pytest.skip('Требуется PostgreSQL с защитой 0079')
    import json
    from bookfactory import scene_resume,scene_stage_evidence,providers
    from bookfactory.adapters import Result
    from test_scene_pipeline_preflight import start_local
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(scene_resume,'ENABLED',True);monkeypatch.setattr(scene_stage_evidence,'ENABLED',True)
    with factory.begin() as s:
        for model in s.scalars(select(providers.Catalog)).all(): model.input_limit=64000
    origin,_=start_local(client,factory,old_id,project)
    jobs.execute.run(origin)
    assert client.post(P+f'/jobs/{origin}/pause').status_code==200
    options=client.get(P+f'/jobs/{origin}/resume-options').json()['options']
    assert not options[0]['candidate'] and options[1]['candidate']
    response=client.post(P+f'/jobs/{origin}/resume-from/1',headers={'Idempotency-Key':'paused-transfer'})
    assert response.status_code==202,response.text
    new=response.json()['id']
    assert client.post(P+f'/jobs/{origin}/resume-from/1',headers={'Idempotency-Key':'paused-transfer'}).json()['id']==new
    with factory() as s:
        old=s.get(jobs.Run,origin);run=s.get(jobs.Run,new)
        assert old.status=='cancelled' and run.stage==1 and run.steps==old.steps
        row=s.scalar(select(scene_resume.SceneResumeIntent).where(scene_resume.SceneResumeIntent.run_id==new))
        assert row.intent['version']=='scene-resume-paused-v2' and scene_resume.valid(s,run,row)
    assert client.post(P+f'/jobs/{origin}/resume').status_code==409
    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code==200,archive.text
    calls=[]
    class Transport:
        attempt_log=[]
        def count_tokens(self,*args): return 1
        def generate(self,model,family,*args,**kwargs):
            self.on_semantic_wire('openai_responses',args[0],args[1],args[3],{})
            calls.append(model);return Result(json.dumps({'facts':[]}),'version-'+model,'fixture',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:Transport())
    jobs.execute.run(new)
    with factory() as s:
        run=s.get(jobs.Run,new);assert run.stage==2,(run.status,run.error)
    assert calls==['selected']


def test_v2_paused_origin_with_prior_attempt_is_not_transferred(trace_job,monkeypatch,v2_real_migrations):
    if not os.getenv('BOOKFACTORY_TEST_POSTGRES'): pytest.skip('Требуется PostgreSQL с защитой 0079')
    from bookfactory import scene_resume,scene_stage_evidence
    from test_scene_pipeline_preflight import start_local
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(scene_resume,'ENABLED',True);monkeypatch.setattr(scene_stage_evidence,'ENABLED',True)
    origin,_=start_local(client,factory,old_id,project)
    jobs.execute.run(origin)
    assert client.post(P+f'/jobs/{origin}/pause').status_code==200
    with factory.begin() as s:
        s.add(scene_stage_evidence.SceneStageEvidence(id=literature.uid(),project_id=project,run_id=origin,
            fence=123,kind='start',data={'test':'unresolved'},data_hash=literature.manifest_hash({'test':'unresolved'})))
    assert not client.get(P+f'/jobs/{origin}/resume-options').json()['options'][1]['candidate']
    response=client.post(P+f'/jobs/{origin}/resume-from/1',headers={'Idempotency-Key':'attempt-exists'})
    assert response.status_code==409,response.text
    with factory() as s:
        assert s.get(jobs.Run,origin).status=='paused_user'
        assert not s.scalar(select(scene_resume.SceneResumeIntent.id))


@pytest.mark.parametrize('failure',[None,'auto_cache','auto_unknown','auto_unproven','auto_builder_mismatch','auto_changed_profile','terminal_auto','receipt','apply','style_receipt','style_apply','style_transport',
                                   'deferred_final','deferred_final_save','deferred_final_config','deferred_final_tamper'])
def test_v2_paused_continuity_transfers_extraction_evidence(trace_job,monkeypatch,v2_real_migrations,failure,tmp_path):
    if not os.getenv('BOOKFACTORY_TEST_POSTGRES'): pytest.skip('Требуется PostgreSQL с защитой 0079')
    import io,json,zipfile
    import sqlalchemy as sa
    from bookfactory import scene_resume,scene_stage_evidence,scene_writer_provenance,providers,specialist_source_guard as guard
    from bookfactory import review_final_stage
    from bookfactory.adapters import Result
    from bookfactory.archive_full import Archive,validate_archive
    from test_scene_pipeline_preflight import start_local
    client,factory,project,connection,old_id,_=trace_job
    monkeypatch.setattr(scene_resume,'ENABLED',True);monkeypatch.setattr(scene_stage_evidence,'ENABLED',True)
    monkeypatch.setattr(review_final_stage,'ENABLED',isinstance(failure,str) and (failure.startswith('deferred_final') or failure=='terminal_auto'))
    # Test-only identity shim; receipts and visible steps remain transport=test.
    actual_provider_receipt=scene_writer_provenance.provider_receipt
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda value:isinstance(value,dict) and value.get('transport')=='test')
    with factory.begin() as s:
        for model in s.scalars(select(providers.Catalog)).all(): model.input_limit=64000
    calls=[];checks=[]
    class Transport:
        attempt_log=[]
        def count_tokens(self,*args): return 1
        def generate(self,model,family,*args,**kwargs):
            self.on_semantic_wire('openai_responses',args[0],args[1],args[3],{})
            calls.append(model)
            if model=='reviewer2':
                with factory.begin() as s:
                    for sql,params in [('UPDATE literature_projects SET title=:v WHERE id=:id',{'v':'blocked','id':project}),
                                       ('UPDATE provider_connections SET generation=generation+1 WHERE id=:id',{'id':connection})]:
                        with pytest.raises(sa.exc.DBAPIError):
                            with s.begin_nested(): s.execute(sa.text(sql),params)
                if failure=='style_transport':
                    from bookfactory.adapters import ProviderError
                    raise ProviderError('unknown_remote_outcome')
            if model=='reviewer':
                with factory.begin() as s:
                    row=s.scalar(select(guard.SpecialistSourceFence).where(guard.SpecialistSourceFence.run_id==new))
                    assert row and row.status=='running'
                    for sql,params in [('UPDATE literature_projects SET title=:v WHERE id=:id',{'v':'blocked','id':project}),
                                       ('UPDATE provider_connections SET generation=generation+1 WHERE id=:id',{'id':connection})]:
                        with pytest.raises(sa.exc.DBAPIError):
                            with s.begin_nested(): s.execute(sa.text(sql),params)
                        checks.append(sql)
            if model=='selected': output={'facts':[]}
            else: output={'findings':[],'summary':'Тест','extraction_span_assessments':[{'span_id':'S1',
                'status':'NO_SIGNIFICANT_FACTS','reason':'Тест','extracted_quotes':[],'omissions':[]}],
                'extraction_coverage':{'status':'PASS','reason':'Тест'},
                'plan_compliance':{'status':'PASS','reason':'Тест','quote':'Рассвет.'}}
            return Result(json.dumps(output,ensure_ascii=False),'version-'+model,'fixture',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:Transport())
    origin,_=start_local(client,factory,old_id,project)
    jobs.execute.run(origin);jobs.execute.run(origin)
    with factory() as s:
        run=s.get(jobs.Run,origin);assert run.stage==2,(run.status,run.error)
        from bookfactory.auto_review_reuse import _unresolved_delivery
        assert not _unresolved_delivery(s,[run])
    assert client.post(P+f'/jobs/{origin}/pause').status_code==200
    options=client.get(P+f'/jobs/{origin}/resume-options').json()['options']
    assert options[2]['candidate'],options
    response=client.post(P+f'/jobs/{origin}/resume-from/2',headers={'Idempotency-Key':'continuity-transfer'})
    assert response.status_code==202,response.text
    new=response.json()['id']
    with factory() as s:
        old=s.get(jobs.Run,origin);run=s.get(jobs.Run,new)
        assert old.status=='cancelled' and run.stage==2 and run.steps==old.steps[:2]
        row=s.scalar(select(scene_resume.SceneResumeIntent).where(scene_resume.SceneResumeIntent.run_id==new))
        assert row.intent['version']=='scene-resume-extract-v3' and scene_resume.valid(s,run,row)
    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code==200,archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped: value=Archive.model_validate_json(zipped.read('project.json'))
    validate_archive(value,allow_original_canon=True)
    broken=value.model_copy(deep=True)
    source=[h for h in broken.history if h.kind=='scene_stage_evidence' and
            h.data.get('archived_scene_stage_evidence',{}).get('run_id')==origin]
    assert source
    broken.history.remove(source[0])
    with pytest.raises(ValueError): validate_archive(broken,allow_original_canon=True)
    original_receipt=scene_stage_evidence.receipt_in_transaction
    def receipt_then_check(*args,**kwargs):
        result=original_receipt(*args,**kwargs)
        with factory.begin() as s:
            row=s.scalar(select(guard.SpecialistSourceFence).where(guard.SpecialistSourceFence.run_id==new))
            assert row and row.status=='running'
            with pytest.raises(sa.exc.DBAPIError):
                with s.begin_nested(): s.execute(sa.text('UPDATE provider_connections SET generation=generation+1 WHERE id=:id'),{'id':connection})
        checks.append('after receipt')
        if failure=='receipt': raise ValueError('Synthetic failed receipt')
        return result
    monkeypatch.setattr(scene_stage_evidence,'receipt_in_transaction',receipt_then_check)
    if failure=='apply':
        from fastapi import HTTPException
        def fail_apply(*_args,**_kwargs): raise HTTPException(409,'synthetic review application failure')
        monkeypatch.setattr(literature,'save_ai_review',fail_apply)
    jobs.execute.run(new)
    assert len(checks)==3
    with factory() as s:
        run=s.get(jobs.Run,new)
        fence=s.scalar(select(guard.SpecialistSourceFence).where(guard.SpecialistSourceFence.run_id==new))
        if failure in {'receipt','apply'}:
            assert run.stage==2 and run.status=='unknown_remote_outcome' and fence.status=='unknown_remote_outcome'
            assert not s.scalar(select(scene_stage_evidence.SceneStageEvidence.id).where(
                scene_stage_evidence.SceneStageEvidence.run_id==new,scene_stage_evidence.SceneStageEvidence.kind=='receipt'))
        else:
            assert run.stage==3,(run.status,run.error)
            assert run.steps[-1]['role']=='continuity_reviewer' and run.steps[-1]['transport']=='test'
            assert fence.status=='completed'
    if failure not in {'receipt','apply'}:
        from bookfactory import review_v2_evidence
        with monkeypatch.context() as context:
            context.setattr(scene_writer_provenance,'provider_receipt',actual_provider_receipt)
            with factory() as s:
                assert review_v2_evidence.continuity(s,s.get(jobs.Run,new)) is None
        with factory() as s:
            run=s.get(jobs.Run,new);proof=review_v2_evidence.continuity(s,run)
            assert proof and proof['record']['transport']=='test' and proof['stage_index']==2
            altered=copy.deepcopy(run.steps);altered[2]['output']['summary']='tampered';run.steps=altered
            assert review_v2_evidence.continuity(s,run) is None
        if failure in {'auto_cache','auto_unknown','auto_unproven','auto_builder_mismatch','auto_changed_profile'}:
            monkeypatch.setattr(scene_stage_evidence,'receipt_in_transaction',original_receipt)
            # Fixture only: allow an isolated run to reach succeeded; all model receipts remain test.
            def synthetic_final(db,project_id,scene_id,revision_id,source,steps,run):
                coverage={'kind':'final_validation','not_run':[],'branch_id':source.get('branch_id'),
                          'source_manifest_hash':literature.manifest_hash(source)}
                report=literature.Validation(id=literature.uid(),project_id=project_id,scene_id=scene_id,
                    revision_id=revision_id,status='PASS',coverage=coverage,issues=[])
                db.add(report);db.flush();return literature.validation_json(report)
            monkeypatch.setattr(literature,'final_validate',synthetic_final)
            jobs.execute.run(new)
            with factory.begin() as s:
                current=s.get(jobs.Run,new)
                assert current.status=='succeeded',(current.status,current.error)
                assert all(step.get('transport') in (None,'local','test') for step in current.steps)
                s.get(jobs.Run,old_id).status='cancelled'
                scene=s.get(literature.Scene,current.scene_id)
                body={'project_id':project,'scene_id':scene.id,'kind':'review',
                      'expected_book_id':scene.book_id,'expected_revision_id':scene.revision_id,
                      'scene_pipeline':'local-preflight-v1','review_cache':'reuse_only'}
            previous_calls=len(calls)
            if failure=='auto_unknown':
                with factory.begin() as s:
                    old=s.get(jobs.Run,new)
                    s.add(jobs.Run(id=literature.uid(),project_id=project,scene_id=old.scene_id,
                        kind='review',body_hash='f'*64,status='failed',error='other',stage=3,
                        source=old.source,routing=old.routing,
                        steps=[{'role':'style_reviewer','status':'unknown_remote_outcome'}]))
            if failure=='auto_unproven':
                monkeypatch.setattr(scene_writer_provenance,'provider_receipt',actual_provider_receipt)
            if failure=='auto_builder_mismatch':
                from bookfactory import stage_checkpoints
                monkeypatch.setattr(stage_checkpoints,'review_request_contract_hash',lambda:'f'*64)
            if failure=='auto_changed_profile':
                with factory.begin() as s:
                    s.get(providers.Connection,connection).generation+=1
            with factory() as s:
                before_run_ids=set(s.scalars(select(jobs.Run.id)))
            from bookfactory import scene_resume as resume_module
            original_helper=resume_module._resume_guarded_continuity
            helper_calls=[]
            def helper_trace(*args,**kwargs):
                helper_calls.append('entered')
                try: return original_helper(*args,**kwargs)
                except Exception as exc:
                    helper_calls.append(type(exc).__name__+': '+str(exc));raise
            monkeypatch.setattr(resume_module,'_resume_guarded_continuity',helper_trace)
            response=client.post(P+'/jobs',json=body,headers={'Idempotency-Key':'auto-guarded'})
            if failure in {'auto_unknown','auto_unproven','auto_builder_mismatch','auto_changed_profile'}:
                assert response.status_code==409,(response.text,helper_calls)
                assert len(calls)==previous_calls
                with factory() as s: assert set(s.scalars(select(jobs.Run.id)))==before_run_ids
                return
            assert response.status_code==202,(response.text,helper_calls)
            assert helper_calls==['entered'],helper_calls
            reused=response.json()['id']
            assert len(calls)==previous_calls
            repeat=client.post(P+'/jobs',json=body,headers={'Idempotency-Key':'auto-guarded'})
            assert repeat.status_code==202 and repeat.json()['id']==reused
            with factory() as s:
                current=s.get(jobs.Run,reused); old=s.get(jobs.Run,new)
                assert current.stage==3 and current.steps==old.steps[:3] and old.status=='succeeded'
                link=s.scalar(select(scene_resume.SceneResumeIntent).where(scene_resume.SceneResumeIntent.run_id==reused))
                assert link.intent['version']=='scene-resume-continuity-v1' and scene_resume.valid(s,current,link)
            archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
            assert archive.status_code==200,archive.text
            with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
                validate_archive(Archive.model_validate_json(zipped.read('project.json')),allow_original_canon=True)
            from test_restore_original_ids import client_for,post_archive
            restored,engine=client_for(tmp_path/'auto-guarded.db')
            try:
                restored_result=post_archive(restored,archive.content)
                assert restored_result.status_code==201,restored_result.text
                again=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
                assert again.status_code==200,again.text
            finally:
                restored.close();engine.dispose()
            jobs.execute.run(reused)
            assert len(calls)==previous_calls+1 and calls[-1]=='reviewer2'
            return
        assert client.post(P+f'/jobs/{new}/pause').status_code==200
        options=client.get(P+f'/jobs/{new}/resume-options').json()['options']
        assert options[3]['candidate'],options
        result=client.post(P+f'/jobs/{new}/resume-from/3',headers={'Idempotency-Key':'style-transfer'})
        assert result.status_code==202,result.text
        style_run=result.json()['id']
        with factory() as s:
            previous=s.get(jobs.Run,new); resumed=s.get(jobs.Run,style_run)
            assert previous.status=='cancelled' and resumed.stage==3 and resumed.steps==previous.steps[:3]
            link=s.scalar(select(scene_resume.SceneResumeIntent).where(scene_resume.SceneResumeIntent.run_id==style_run))
            assert link.intent['version']=='scene-resume-continuity-v1' and scene_resume.valid(s,resumed,link)
        archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert archive.status_code==200,archive.text
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped: copied=Archive.model_validate_json(zipped.read('project.json'))
        validate_archive(copied,allow_original_canon=True)
        broken=copied.model_copy(deep=True)
        source=[h for h in broken.history if h.kind=='scene_stage_evidence' and
                h.data.get('archived_scene_stage_evidence',{}).get('run_id')==new]
        assert source
        broken.history.remove(source[0])
        with pytest.raises(ValueError): validate_archive(broken,allow_original_canon=True)
        def style_receipt(*args,**kwargs):
            result=original_receipt(*args,**kwargs)
            with factory.begin() as s:
                s.execute(sa.text("SET LOCAL lock_timeout = '500ms'"))
                for sql,params in [('UPDATE literature_projects SET title=:v WHERE id=:id',{'v':'blocked','id':project}),
                                   ('UPDATE provider_connections SET generation=generation+1 WHERE id=:id',{'id':connection})]:
                    with pytest.raises(sa.exc.DBAPIError):
                        with s.begin_nested(): s.execute(sa.text(sql),params)
            if failure=='style_receipt': raise ValueError('Synthetic failed receipt')
            return result
        monkeypatch.setattr(scene_stage_evidence,'receipt_in_transaction',style_receipt)
        if failure=='style_apply':
            from fastapi import HTTPException
            monkeypatch.setattr(literature,'save_ai_review',lambda *_a,**_k: (_ for _ in ()).throw(HTTPException(409,'synthetic style failure')))
        jobs.execute.run(style_run)
        with factory() as s:
            resumed=s.get(jobs.Run,style_run)
            if failure in {'style_receipt','style_apply','style_transport'}:
                assert resumed.stage==3 and resumed.status=='unknown_remote_outcome'
                assert not s.scalar(select(scene_stage_evidence.SceneStageEvidence.id).where(
                    scene_stage_evidence.SceneStageEvidence.run_id==style_run,scene_stage_evidence.SceneStageEvidence.kind=='receipt'))
            else:
                assert resumed.stage==4,(resumed.status,resumed.error,resumed.steps)
                assert resumed.steps[3]['role']=='style_reviewer' and resumed.steps[3]['transport']=='test'
                proof=review_v2_evidence.style(s,resumed)
                assert proof and proof['record']['transport']=='test' and proof['stage_index']==3
        if failure in {'style_receipt','style_apply','style_transport'}:
            jobs.execute.run(style_run)
        if failure=='terminal_auto':
            # Only the local final is synthetic. All stored remote receipts stay
            # transport=test; normal provider-only qualification must reject them.
            actual_final=literature.final_validate
            def synthetic_final(db,project_id,scene_id,revision_id,source,steps,run):
                coverage={'kind':'final_validation','not_run':[],'branch_id':source.get('branch_id'),
                          'source_manifest_hash':literature.manifest_hash(source)}
                report=literature.Validation(id=literature.uid(),project_id=project_id,scene_id=scene_id,
                    revision_id=revision_id,status='PASS',coverage=coverage,issues=[])
                db.add(report);db.flush();return literature.validation_json(report)
            monkeypatch.setattr(literature,'final_validate',synthetic_final)
            jobs.execute.run(style_run)
            with factory.begin() as s:
                completed=s.get(jobs.Run,style_run)
                assert completed.status=='succeeded' and completed.steps[-1]['status']=='PASS', (completed.status,completed.error)
                assert all(step.get('transport') in (None,'local','test') for step in completed.steps)
                s.get(jobs.Run,old_id).status='cancelled'
                scene=s.get(literature.Scene,completed.scene_id)
                body={'project_id':project,'scene_id':scene.id,'kind':'review','expected_book_id':scene.book_id,
                      'expected_revision_id':scene.revision_id,'scene_pipeline':'local-preflight-v1','review_cache':'reuse_only'}
            previous_calls=len(calls)
            from bookfactory import review_terminal_reuse, stage_checkpoints
            with factory() as s: before_runs=set(s.scalars(select(jobs.Run.id)))
            with monkeypatch.context() as context:
                context.setattr(scene_writer_provenance,'provider_receipt',actual_provider_receipt)
                with factory() as s: assert review_terminal_reuse.proof(s,s.get(jobs.Run,style_run)) is None
                response=client.post(P+'/jobs',json=body,headers={'Idempotency-Key':'terminal-unproven'})
                assert response.status_code==409,response.text
            with monkeypatch.context() as context:
                context.setattr(stage_checkpoints,'review_request_contract_hash',lambda:'f'*64)
                response=client.post(P+'/jobs',json=body,headers={'Idempotency-Key':'terminal-builder'})
                assert response.status_code==409,response.text
            with factory.begin() as s: s.get(providers.Connection,connection).generation+=1
            response=client.post(P+'/jobs',json=body,headers={'Idempotency-Key':'terminal-stale'})
            assert response.status_code==409,response.text
            with factory.begin() as s: s.get(providers.Connection,connection).generation-=1
            with factory.begin() as s:
                source=s.get(jobs.Run,style_run)
                unknown=jobs.Run(id=literature.uid(),project_id=project,scene_id=source.scene_id,kind='review',
                    body_hash='f'*64,status='failed',error='other',stage=3,source=source.source,routing=source.routing,
                    steps=[{'role':'style_reviewer','status':'unknown_remote_outcome'}])
                s.add(unknown); unknown_id=unknown.id
            response=client.post(P+'/jobs',json=body,headers={'Idempotency-Key':'terminal-unknown'})
            assert response.status_code==409,response.text
            with factory.begin() as s: s.delete(s.get(jobs.Run,unknown_id))
            assert len(calls)==previous_calls
            with factory() as s: assert set(s.scalars(select(jobs.Run.id)))==before_runs
            response=client.post(P+'/jobs',json=body,headers={'Idempotency-Key':'terminal-cache'})
            assert response.status_code==202,response.text
            cached=response.json()['id']
            repeat=client.post(P+'/jobs',json=body,headers={'Idempotency-Key':'terminal-cache'})
            assert repeat.status_code==202 and repeat.json()['id']==cached
            with factory() as s:
                previous=s.get(jobs.Run,style_run); current=s.get(jobs.Run,cached)
                link=s.scalar(select(scene_resume.SceneResumeIntent).where(scene_resume.SceneResumeIntent.run_id==cached))
                assert previous.status=='succeeded' and current.stage==4 and current.steps==previous.steps[:4]
                assert link.intent['version']=='scene-resume-final-terminal-v1' and scene_resume.valid(s,current,link)
            with factory.begin() as s:
                s.execute(sa.text('ALTER TABLE scene_resume_intents DISABLE TRIGGER scene_resume_intents_immutable'))
            try:
                jobs.execute.run(cached)
                with factory() as s:
                    current=s.get(jobs.Run,cached)
                    assert current.status in {'paused_review','paused_stale'} and len(current.steps)==4
            finally:
                with factory.begin() as s:
                    s.execute(sa.text('ALTER TABLE scene_resume_intents ENABLE TRIGGER scene_resume_intents_immutable'))
            response=client.post(P+'/jobs',json=body,headers={'Idempotency-Key':'terminal-late-unknown'})
            assert response.status_code==202,response.text
            cached=response.json()['id']
            # An unknown delivery appearing after queueing must block even this
            # local-only continuation; no new final report may be created.
            with factory.begin() as s:
                source=s.get(jobs.Run,style_run)
                unknown=jobs.Run(id=literature.uid(),project_id=project,scene_id=source.scene_id,kind='review',
                    body_hash='e'*64,status='failed',error='other',stage=3,source=source.source,routing=source.routing,
                    steps=[{'role':'style_reviewer','status':'unknown_remote_outcome'}])
                s.add(unknown); late_unknown=unknown.id
                before_validations=len(s.scalars(select(literature.Validation)).all())
            jobs.execute.run(cached)
            with factory() as s:
                current=s.get(jobs.Run,cached)
                assert current.status in {'paused_review','paused_stale'} and len(current.steps)==4
                assert len(s.scalars(select(literature.Validation)).all())==before_validations
            with factory.begin() as s: s.delete(s.get(jobs.Run,late_unknown))
            response=client.post(P+'/jobs',json=body,headers={'Idempotency-Key':'terminal-stale-worker'})
            assert response.status_code==202,response.text
            stale=response.json()['id']
            with factory.begin() as s: s.get(providers.Connection,connection).generation+=1
            jobs.execute.run(stale)
            with factory() as s:
                current=s.get(jobs.Run,stale)
                assert current.status in {'paused_review','paused_stale'} and len(current.steps)==4
                assert len(s.scalars(select(literature.Validation)).all())==before_validations
            with factory.begin() as s: s.get(providers.Connection,connection).generation-=1
            response=client.post(P+'/jobs',json=body,headers={'Idempotency-Key':'terminal-real-final'})
            assert response.status_code==202,response.text
            cached=response.json()['id']
            monkeypatch.setattr(literature,'final_validate',actual_final)
            jobs.execute.run(cached)
            with factory() as s:
                current=s.get(jobs.Run,cached)
                assert current.status in {'succeeded','paused_review'} and len(current.steps)==5,(current.status,current.error)
                assert current.steps[-1]['role']=='final_validate'
            assert len(calls)==previous_calls
            archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
            assert archive.status_code==200,archive.text
            with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped: copied=Archive.model_validate_json(zipped.read('project.json'))
            validate_archive(copied,allow_original_canon=True)
            bad=copied.model_copy(deep=True)
            point=next(h for h in bad.history if h.kind=='scene_final_checkpoint' and
                       h.data['archived_scene_final_checkpoint']['record']['run_id']==style_run)
            bad.history.remove(point)
            with pytest.raises(ValueError): validate_archive(bad,allow_original_canon=True)
            bad=copied.model_copy(deep=True)
            archived_link=next(h.data['archived_scene_resume_intent'] for h in bad.history
                if h.kind=='scene_resume_intent' and h.data['archived_scene_resume_intent']['run_id']==cached)
            archived_link['intent']['style_result_hash']='f'*64
            archived_link['intent_hash']=literature.manifest_hash(archived_link['intent'])
            with pytest.raises(ValueError): validate_archive(bad,allow_original_canon=True)
            from test_restore_original_ids import client_for,post_archive
            restored,engine=client_for(tmp_path/'terminal-auto.db')
            try:
                result=post_archive(restored,archive.content)
                assert result.status_code==201,result.text
                assert restored.get(P+f'/projects/{project}/archive-export?include_evidence=true').status_code==200
            finally:
                restored.close();engine.dispose()
            return
        if isinstance(failure,str) and failure.startswith('deferred_final'):
            with factory() as s:
                pending=s.get(jobs.Run,style_run)
                assert pending.status=='queued' and pending.stage==4 and len(pending.steps)==4
            assert client.post(P+f'/jobs/{style_run}/pause').status_code==200
            options=client.get(P+f'/jobs/{style_run}/resume-options').json()['options']
            assert options[4]['candidate'],options
            copied=client.post(P+f'/jobs/{style_run}/resume-from/4',headers={'Idempotency-Key':'final-transfer'})
            assert copied.status_code==202,copied.text
            final_run=copied.json()['id']
            repeated=client.post(P+f'/jobs/{style_run}/resume-from/4',headers={'Idempotency-Key':'final-transfer'})
            assert repeated.status_code==202 and repeated.json()['id']==final_run
            with factory() as s:
                assert s.get(jobs.Run,style_run).status=='cancelled'
                assert s.get(jobs.Run,final_run).stage==4
            archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
            assert archive.status_code==200,archive.text
            old_steps=None
            if failure=='deferred_final_tamper':
                with factory.begin() as s:
                    old=s.get(jobs.Run,style_run); old_steps=copy.deepcopy(old.steps)
                    modified=copy.deepcopy(old.steps);modified[3]['output']['summary']='Изменено'
                    old.steps=modified
            if failure=='deferred_final_config':
                with factory.begin() as s: s.get(providers.Connection,connection).generation+=1
            with factory() as s:
                before_validations=len(s.scalars(select(literature.Validation)).all())
            if failure=='deferred_final_save':
                from bookfactory import scene_final_checkpoint
                monkeypatch.setattr(scene_final_checkpoint,'capture',lambda *_a,**_k: (_ for _ in ()).throw(ValueError('synthetic checkpoint failure')))
            jobs.execute.run(final_run)
            with factory() as s:
                finished=s.get(jobs.Run,final_run)
                assert finished.stage==4
                if failure=='deferred_final':
                    assert finished.status in {'succeeded','paused_review'}
                    assert len(finished.steps)==5 and finished.steps[-1]['role']=='final_validate'
                else:
                    assert finished.status in {'paused_review','paused_stale'} and len(finished.steps)==4
                    assert len(s.scalars(select(literature.Validation)).all())==before_validations
            if failure=='deferred_final_config':
                with factory.begin() as s: s.get(providers.Connection,connection).generation-=1
            if old_steps is not None:
                with factory.begin() as s: s.get(jobs.Run,style_run).steps=old_steps
        archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert archive.status_code==200,archive.text
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped: copied=Archive.model_validate_json(zipped.read('project.json'))
        validate_archive(copied,allow_original_canon=True)
    assert calls==(['selected','reviewer'] if failure in {'receipt','apply'} else ['selected','reviewer','reviewer2'])
    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code==200,archive.text
    from test_restore_original_ids import post_archive
    from uuid import uuid4
    from sqlalchemy.orm import sessionmaker
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from bookfactory.db import Base,get_db
    admin=sa.create_engine(os.environ['BOOKFACTORY_TEST_POSTGRES']);schema='bf_restore_'+uuid4().hex
    with admin.begin() as conn: conn.execute(sa.schema.CreateSchema(schema))
    engine=sa.create_engine(os.environ['BOOKFACTORY_TEST_POSTGRES'],connect_args={'options':'-csearch_path='+schema+',public'})
    Base.metadata.create_all(engine,checkfirst=False);target=sessionmaker(engine,expire_on_commit=False)
    app=FastAPI();app.include_router(literature.router,prefix='/api/v1')
    def db_override():
        with target() as db: yield db
    app.dependency_overrides[get_db]=db_override
    restored=TestClient(app)
    try:
        restored_result=post_archive(restored,archive.content)
        assert restored_result.status_code==201,restored_result.text
        again=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert again.status_code==200,again.text
    finally:
        restored.close();engine.dispose()
        with admin.begin() as conn: conn.execute(sa.schema.DropSchema(schema,cascade=True))
        admin.dispose()


@pytest.mark.parametrize('failure',[None,'transport','receipt','apply'])
def test_v2_resume_wire_fences_source_and_configuration(trace_job,monkeypatch,v2_real_migrations,failure):
    if not os.getenv('BOOKFACTORY_TEST_POSTGRES'): pytest.skip('Требуется PostgreSQL с защитой 0079')
    import json
    import sqlalchemy as sa
    from bookfactory import scene_resume,scene_stage_evidence,specialist_source_guard as guard
    from bookfactory.adapters import Result
    from test_scene_pipeline_preflight import start_local
    client,factory,project,connection,old_id,_=trace_job
    monkeypatch.setattr(scene_resume,'ENABLED',True);monkeypatch.setattr(scene_stage_evidence,'ENABLED',True)
    from bookfactory import providers
    with factory.begin() as s:
        for model in s.scalars(select(providers.Catalog)).all(): model.input_limit=64000
    origin,_=start_local(client,factory,old_id,project)
    jobs.execute.run(origin)
    with factory.begin() as s: s.get(jobs.Run,origin).status='succeeded'
    response=client.post(P+f'/jobs/{origin}/resume-from/1',headers={'Idempotency-Key':'fence-case'})
    assert response.status_code==202,response.text
    new=response.json()['id'];checks=[]
    original_receipt=scene_stage_evidence.receipt_in_transaction
    def receipt_then_check(*args,**kwargs):
        result=original_receipt(*args,**kwargs)
        with factory.begin() as s:
            row=s.scalar(select(guard.SpecialistSourceFence).where(guard.SpecialistSourceFence.run_id==new))
            assert row and row.status=='running'
            with pytest.raises(sa.exc.DBAPIError):
                with s.begin_nested(): s.execute(sa.text('UPDATE provider_connections SET generation=generation+1 WHERE id=:id'),{'id':connection})
            checks.append('after receipt')
        if failure=='receipt': raise ValueError('Synthetic transaction failure after receipt')
        return result
    monkeypatch.setattr(scene_stage_evidence,'receipt_in_transaction',receipt_then_check)
    class Transport:
        attempt_log=[]
        def count_tokens(self,*args): return 1
        def generate(self,model,family,*args,**kwargs):
            self.on_semantic_wire('openai_responses',args[0],args[1],args[3],{})
            with factory.begin() as s:
                row=s.scalar(select(guard.SpecialistSourceFence).where(guard.SpecialistSourceFence.run_id==new))
                assert row and row.status=='running'
                for sql,params in [('UPDATE literature_projects SET title=:v WHERE id=:id',{'v':'blocked','id':project}),
                                   ('UPDATE provider_connections SET generation=generation+1 WHERE id=:id',{'id':connection})]:
                    with pytest.raises(sa.exc.DBAPIError):
                        with s.begin_nested(): s.execute(sa.text(sql),params)
                    checks.append(sql)
            if failure=='transport': raise RuntimeError('Synthetic interrupted transport')
            return Result(json.dumps({'facts':[]}),'version-'+model,'fixture',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:Transport())
    if failure=='apply':
        from fastapi import HTTPException
        def fail_apply(*_args,**_kwargs): raise HTTPException(409,'synthetic application failure')
        monkeypatch.setattr(literature,'save_ai_extractions',fail_apply)
    jobs.execute.run(new)
    assert len(checks)==(2 if failure=='transport' else 3)
    with factory.begin() as s:
        row=s.scalar(select(guard.SpecialistSourceFence).where(guard.SpecialistSourceFence.run_id==new))
        run=s.get(jobs.Run,new)
        if failure:
            assert row.status=='unknown_remote_outcome' and run.status=='unknown_remote_outcome'
            assert not s.scalar(select(scene_stage_evidence.SceneStageEvidence.id).where(
                scene_stage_evidence.SceneStageEvidence.run_id==new,scene_stage_evidence.SceneStageEvidence.kind=='receipt'))
            monkeypatch.setattr(guard,'ENABLED',False)  # Simulate reloaded settings; DB fence must survive.
            with pytest.raises(sa.exc.DBAPIError):
                with s.begin_nested(): s.execute(sa.text('UPDATE provider_connections SET generation=generation+1 WHERE id=:id'),{'id':connection})
        else:
            assert row.status=='completed' and run.stage==2, (run.status,run.error)
    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code==200,archive.text


def test_v2_restart_race_with_scene_edit_postgres(trace_job,monkeypatch,v2_real_migrations):
    if not os.getenv('BOOKFACTORY_TEST_POSTGRES'):
        pytest.skip('Требуется отдельная PostgreSQL')
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from sqlalchemy import event
    from fastapi import HTTPException
    from bookfactory import scene_resume
    from test_scene_pipeline_preflight import start_local
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    origin,scene=start_local(client,factory,old_id,project)
    jobs.execute.run(origin)
    with factory.begin() as s:
        run=s.get(jobs.Run,origin); run.status='succeeded'; revision=run.source['scene_revision_id']
    entered=Event()
    engine=factory.kw['bind']
    def observe(conn,cursor,statement,parameters,context,executemany):
        if 'FOR UPDATE' in statement.upper() and 'literature_projects' in statement and context.execution_options.get('race_probe'):
            entered.set()
    # Mark only the worker connection: signal as its lock request is issued.
    event.listen(engine,'before_cursor_execute',observe)
    def restart():
        with factory() as s:
            s.connection(execution_options={'race_probe':True})
            try: return scene_resume.resume(origin,0,'race-key',s)
            except HTTPException as error: return error.status_code
    try:
        with ThreadPoolExecutor(1) as pool, factory() as holder:
            literature.project(holder,project,writable=True)
            future=pool.submit(restart)
            assert entered.wait(10)
            literature.update_scene(project,scene,literature.SceneUpdate(text='Изменено в гонке.',expected_revision_id=revision),holder)
            assert future.result(timeout=15)==409
    finally:
        event.remove(engine,'before_cursor_execute',observe)
    with factory() as s:
        assert not s.scalar(select(scene_resume.SceneResumeIntent.id))


def test_v2_restart_archive_roundtrip(trace_job,monkeypatch,tmp_path,v2_real_migrations):
    from bookfactory import scene_resume
    from test_scene_pipeline_preflight import start_local
    from test_restore_original_ids import client_for,post_archive
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    origin,_=start_local(client,factory,old_id,project)
    jobs.execute.run(origin)
    with factory.begin() as s:
        s.get(jobs.Run,origin).status='succeeded'
    response=client.post(P+f'/jobs/{origin}/resume-from/0',headers={'Idempotency-Key':'archive-restart'})
    assert response.status_code==202,response.text
    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code==200,archive.text
    admin=None; schema=None
    if os.getenv('BOOKFACTORY_TEST_POSTGRES'):
        import sqlalchemy as sa
        from uuid import uuid4
        from sqlalchemy.orm import sessionmaker
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from bookfactory.db import Base,get_db
        admin=sa.create_engine(os.environ['BOOKFACTORY_TEST_POSTGRES']);schema='bf_restore_'+uuid4().hex
        with admin.begin() as conn: conn.execute(sa.schema.CreateSchema(schema))
        engine=sa.create_engine(os.environ['BOOKFACTORY_TEST_POSTGRES'],connect_args={'options':'-csearch_path='+schema+',public'})
        Base.metadata.create_all(engine,checkfirst=False)
        target=sessionmaker(engine,expire_on_commit=False)
        app=FastAPI();app.include_router(literature.router,prefix='/api/v1')
        def db_override():
            with target() as db: yield db
        app.dependency_overrides[get_db]=db_override
        restored=TestClient(app)
    else:
        restored,engine=client_for(tmp_path/'review-v2.db')
    try:
        result=post_archive(restored,archive.content)
        assert result.status_code==201,result.text
    finally:
        restored.close();engine.dispose()
        if admin:
            with admin.begin() as conn: conn.execute(sa.schema.DropSchema(schema,cascade=True))
            admin.dispose()


def test_intent_binds_source_route_prefix_and_origin(site,monkeypatch):
    client,mailbox,factory=site
    login(client,mailbox)
    project=client.post(P+'/projects',json={'title':'Проект'}).json()['id']
    book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Текст.'}).json()
    source={'project_id':project,'scene_id':scene['id'],'scene_revision_id':scene['revision_id'],'text':'Текст.','branch_id':None}
    binding={'provider':'ollama','model':'synthetic','fallbacks':[]}
    route={'sequence':['extractor','continuity_reviewer','style_reviewer'],
           'bindings':{r:binding for r in ('extractor','continuity_reviewer','style_reviewer')}}
    original_step={'role':'extractor','status':'succeeded','transport':'test'}
    with factory.begin() as s:
        old=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='review',body_hash='a'*64,
            status='succeeded',source=copy.deepcopy(source),routing=copy.deepcopy(route),steps=[original_step])
        new=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='review',body_hash='b'*64,
            status='queued',request_key='key',retry_of=old.id,stage=1,source=copy.deepcopy(source),routing=copy.deepcopy(route),
            steps=[{'role':'extractor','status':'reused','transport':'test','origin_run_id':old.id,
                    'reused_for_manifest_hash':literature.manifest_hash(source)}])
        s.add_all([old,new]);s.flush()
        value=scene_resume._snapshot(old,new,1,'key')
        row=scene_resume.SceneResumeIntent(project_id=project,run_id=new.id,origin_run_id=old.id,target_stage=1,
            intent=value,intent_hash=literature.manifest_hash(value))
        s.add(row);s.flush(); old_id,new_id,row_id=old.id,new.id,row.id
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    monkeypatch.setattr(jobs,'valid_reused_extraction',lambda *_:True)
    from bookfactory import revalidation
    monkeypatch.setattr(revalidation,'_routing_is_current',lambda *_:True)
    with factory() as s:
        old,new,row=s.get(jobs.Run,old_id),s.get(jobs.Run,new_id),s.get(scene_resume.SceneResumeIntent,row_id)
        assert scene_resume.valid(s,new,row)
        from bookfactory.portable_scene_resume import build, verify
        archived=build(s,row)
        altered=copy.deepcopy(archived);altered['intent']['prefix'][0]['origin_run_id']='tampered'
        altered['intent_hash']=literature.manifest_hash(altered['intent'])
        with pytest.raises(ValueError): verify(altered)
        new.steps=[{**new.steps[0],'transport':'provider'}]
        assert not scene_resume.valid(s,new,row)
        new.steps=copy.deepcopy(value['prefix'])
        new.source={**new.source,'text':'Подмена'}
        assert not scene_resume.valid(s,new,row)
        new.source=copy.deepcopy(source);new.routing={**new.routing,'sequence':['extractor']}
        assert not scene_resume.valid(s,new,row)
        new.routing=copy.deepcopy(route);old.steps=[{**old.steps[0],'transport':'provider'}]
        assert not scene_resume.valid(s,new,row)


def test_unsupported_target_fails_before_creating_run(site,monkeypatch):
    client,mailbox,factory=site;login(client,mailbox)
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    project=client.post(P+'/projects',json={'title':'Проект'}).json()['id']
    book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Текст.'}).json()
    with factory.begin() as s:
        old=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='review',body_hash='a'*64,
                     status='succeeded',source={},routing={},steps=[]);s.add(old);s.flush();old_id=old.id
    assert client.post(P+f'/jobs/{old_id}/resume-from/4',headers={'Idempotency-Key':'key'}).status_code==409
    with factory() as s:
        assert not s.scalar(select(scene_resume.SceneResumeIntent.id))
        assert len(s.scalars(select(jobs.Run)).all())==1


@pytest.mark.parametrize('bad',[
    {'status':'unknown_remote_outcome'}, {'status':'succeeded','error':'unknown_remote_outcome'},
    {'status':'succeeded','attempts':[{'outcome':'unknown_remote_outcome'}]},
    {'status':'succeeded','attempts':[{'error':'attempt_budget_exhausted'}]},
    {'status':'succeeded','attempts':'corrupt'}, {'status':'succeeded','attempts':[{'error':{}}]},
])
@pytest.mark.parametrize('target',[0,1,2,3])
def test_unknown_origin_never_creates_any_resume_or_calls_provider(site,monkeypatch,bad,target):
    client,mailbox,factory=site; login(client,mailbox)
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    project=client.post(P+'/projects',json={'title':'Проект'}).json()['id']
    book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Текст.'}).json()['id']
    with factory.begin() as s:
        old=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene,kind='review',body_hash='a'*64,
                     status='succeeded',source={},routing={},steps=[bad]);s.add(old);s.flush();old_id=old.id
    monkeypatch.setattr(jobs,'start',lambda *_a,**_k:pytest.fail('Unknown origin must not start a run'))
    result=client.post(P+f'/jobs/{old_id}/resume-from/{target}',headers={'Idempotency-Key':'unknown'})
    assert result.status_code==409 and 'неизвестный исход' in result.text
    with factory() as s:
        assert not s.scalar(select(scene_resume.SceneResumeIntent.id))
        assert len(s.scalars(select(jobs.Run.id)).all())==1


def test_known_origin_history_rejects_malformed_and_accepts_real_attempt_shapes():
    value=SimpleNamespace(status='succeeded',error=None,steps=[
        {'role':'writer','status':'succeeded','attempts':[{'operation':'generate','attempt':1}]},
        {'role':'final_validate','status':'PASS'}])
    assert scene_resume.known_origin_history(value)
    value.steps.append({'status':['unknown_remote_outcome']})
    assert not scene_resume.known_origin_history(value)


def test_review_resume_options_are_owner_scoped_read_only_and_only_candidates(site,monkeypatch):
    client,mailbox,factory=site
    assert client.get(P+'/jobs/missing/resume-options').status_code==401
    login(client,mailbox)
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    from bookfactory import review_reuse
    monkeypatch.setattr(review_reuse,'REVIEW_REUSE_ENABLED',False)
    project=client.post(P+'/projects',json={'title':'Проект'}).json()['id']
    book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Текст.'}).json()
    names=['extractor','continuity_reviewer','style_reviewer']
    bindings={role:{'provider':'ollama','model':role} for role in names}
    # Labels below are fabricated metadata, not a real provider response.
    steps=[{'role':role,'stage_index':index,'status':'succeeded','provider':'ollama','model':role,
            'actual_model':role,'transport':'provider'} for index,role in enumerate(names)]
    steps.append({'role':'final_validate','status':'PASS'})
    with factory.begin() as s:
        old=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='review',body_hash='a'*64,
            status='succeeded',source={'branch_id':None},routing={'sequence':names,'bindings':bindings},steps=steps)
        s.add(old);s.flush();old_id=old.id
    monkeypatch.setattr(jobs,'start',lambda *_a,**_k:pytest.fail('GET must not start a run'))
    result=client.get(P+f'/jobs/{old_id}/resume-options')
    assert result.status_code==200,result.text
    data=result.json(); assert data['executable_graph'] is False
    assert [row['role'] for row in data['options']]==[*names,'final_validate']
    assert [row['candidate'] for row in data['options']]==[True,True,False,False]
    assert all(row['completed_result_recorded'] for row in data['options'])
    assert all(isinstance(row['reason'],str) and row['reason'] for row in data['options'])
    assert all('провер' in row['reason'] for row in data['options'] if row['candidate'])
    # Explicitly fabricated checkpoint metadata exercises only selection;
    # POST still performs the real preflight and these are not provider proofs.
    from bookfactory import review_reuse_chain, stage_checkpoints
    monkeypatch.setattr(review_reuse,'REVIEW_REUSE_ENABLED',True)
    monkeypatch.setattr(stage_checkpoints,'REVIEW_CHECKPOINTS_AVAILABLE',True)
    monkeypatch.setattr(review_reuse_chain,'ENABLED',True)
    checkpoints=[{'stage_index':1,'transport':'provider','resume_candidate':True},
                 {'stage_index':2,'transport':'test','resume_candidate':True}]
    monkeypatch.setattr(stage_checkpoints,'list_checkpoints',lambda *_:{'checkpoints':checkpoints})
    data=client.get(P+f'/jobs/{old_id}/resume-options').json()
    assert [row['candidate'] for row in data['options']]==[True,True,True,False]
    checkpoints[1]['transport']='provider'
    data=client.get(P+f'/jobs/{old_id}/resume-options').json()
    assert [row['candidate'] for row in data['options']]==[True,True,True,True]
    with factory.begin() as s:
        run=s.get(jobs.Run,old_id); altered=copy.deepcopy(run.steps)
        altered[0]['error']='unknown_remote_outcome'; run.steps=altered
    result=client.get(P+f'/jobs/{old_id}/resume-options').json()
    assert not any(row['candidate'] for row in result['options'])
    with factory() as s:
        assert not s.scalar(select(scene_resume.SceneResumeIntent.id))
        assert len(s.scalars(select(jobs.Run.id)).all())==1


def test_literary_resume_options_are_advisory_read_only_and_reject_unknown(site,monkeypatch):
    from sqlalchemy import event
    from bookfactory import lqe_resume_link, scene_initial_provenance, scene_pipeline_intent, scene_pipeline_preflight, scene_stage_evidence, scene_writer_provenance, specialist_source_guard
    client,mailbox,factory=site
    assert client.get(P+'/jobs/missing/resume-options').status_code==401
    login(client,mailbox)
    project=client.post(P+'/projects',json={'title':'Проект'}).json()['id']
    book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Текст.'}).json()['id']
    seq=list(scene_initial_provenance.SEQUENCE)
    steps=[{'role':role,'stage_index':index,'status':'succeeded'} for index,role in enumerate(seq[:5])]
    with factory.begin() as s:
        run=jobs.Run(id='lqe-origin',project_id=project,scene_id=scene,kind='write',body_hash='a'*64,
            status='paused_user',stage=5,source={'branch_id':None},routing={'sequence':seq,
                'bindings':{r:{'provider':'ollama','model':r} for r in seq[1:]}},steps=steps)
        s.add(run);s.flush()
        s.add(scene_pipeline_intent.ScenePipelineIntent(project_id=project,run_id=run.id,intent={},intent_hash='test'))
        s.add(scene_pipeline_preflight.SceneLocalCheckpoint(project_id=project,run_id=run.id,stage_index=0,record={},record_hash='test'))
        for fence,role in enumerate(seq[1:5],1):
            for kind,data in [('start',{'role':role}),('receipt',{'response':{'transport':'test'}})]:
                s.add(scene_stage_evidence.SceneStageEvidence(project_id=project,run_id=run.id,fence=fence,
                    kind=kind,data=data,data_hash='test'))
        s.add(scene_stage_evidence.SceneStageEvidence(project_id=project,run_id=run.id,fence=4,
            kind='quality_result',data={'method':'scene-quality-result-v1'},data_hash='test'))
    for module in (scene_resume,lqe_resume_link,scene_stage_evidence,scene_writer_provenance):
        monkeypatch.setattr(module,'ENABLED',True)
    # Test-only identity shim: fabricated test rows are never provider proof.
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:receipt.get('transport')=='test')
    monkeypatch.setattr(lqe_resume_link,'storage_installed',lambda _db:True)
    monkeypatch.setattr(specialist_source_guard,'installed',lambda _db:True)
    monkeypatch.setattr(jobs,'start',lambda *_a,**_k:pytest.fail('GET must not start a run'))
    monkeypatch.setattr(jobs,'call',lambda *_a,**_k:pytest.fail('GET must not call a model'))
    writes=[]; engine=factory.kw['bind']
    def observe(_conn,_cursor,statement,_parameters,_context,_executemany):
        # Authentication refreshes its own session timestamp on normal HTTP GET.
        normalized=statement.lstrip().upper()
        if normalized.split(None,1)[0] in {'INSERT','UPDATE','DELETE'} and not normalized.startswith('UPDATE LOGIN_CREDENTIALS SET TOUCHED='):
            writes.append(statement)
    event.listen(engine,'before_cursor_execute',observe)
    try: response=client.get(P+'/jobs/lqe-origin/resume-options')
    finally: event.remove(engine,'before_cursor_execute',observe)
    assert response.status_code==200,response.text
    body=response.json(); assert body['method']=='lqe-resume-options-v1' and body['executable_graph'] is False
    assert len(body['options'])==1 and body['options'][0]['stage_index']==5 and body['options'][0]['candidate']
    assert not writes
    # An advisory candidate is not authority, and POST still enforces CSRF.
    response=client.post(P+'/jobs/lqe-origin/resume-from/5',headers={'X-CSRF-Token':'invalid','Idempotency-Key':'a'})
    assert response.status_code==403
    with factory.begin() as s:
        s.add(scene_stage_evidence.SceneStageEvidence(project_id=project,run_id='lqe-origin',fence=5,
            kind='wire',data={},data_hash='test'))
    response=client.get(P+'/jobs/lqe-origin/resume-options')
    assert not response.json()['options'][0]['candidate']
    assert 'неизвестная' in response.json()['options'][0]['reason']


def test_resume_migration_prevents_modification_and_downgrade(site,monkeypatch):
    import importlib.util
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    client,mailbox,factory=site;login(client,mailbox)
    engine=factory.kw['bind']
    if engine.dialect.name!='sqlite': pytest.skip('SQLite-specific trigger')
    p=Path(__file__).parents[1]/'alembic'/'versions'/'0068_scene_resume_intents.py'
    spec=importlib.util.spec_from_file_location('resume_migration',p)
    migration=importlib.util.module_from_spec(spec);spec.loader.exec_module(migration)
    with engine.begin() as conn:
        scene_resume.SceneResumeIntent.__table__.drop(conn)
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
        migration.upgrade()
    project=client.post(P+'/projects',json={'title':'Проект'}).json()['id']
    book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Текст.'}).json()
    with factory.begin() as s:
        a=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='review',body_hash='a'*64,
                   status='succeeded',source={},routing={},steps=[])
        b=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='review',body_hash='b'*64,
                   status='queued',source={},routing={},steps=[])
        s.add_all([a,b]);s.flush()
        s.add(scene_resume.SceneResumeIntent(project_id=project,run_id=b.id,origin_run_id=a.id,target_stage=0,
                                             intent={},intent_hash='0'*64))
    for sql in ("UPDATE scene_resume_intents SET intent_hash='changed'",'DELETE FROM scene_resume_intents'):
        with pytest.raises(DBAPIError):
            with engine.begin() as conn: conn.execute(text(sql))
    with engine.begin() as conn:
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
        with pytest.raises(RuntimeError,match='Cannot discard'): migration.downgrade()


@pytest.mark.parametrize('target',[0,1,2,3])
def test_review_resume_materializes_checkpoint_without_model_call(trace_job,monkeypatch,target,tmp_path):
    import json
    from bookfactory import review_reuse, review_reuse_chain, stage_checkpoints
    from bookfactory.adapters import Result
    from semantic_test_identity import permit_test_identities
    client,factory,project,connection_id,old_id,_=trace_job
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    monkeypatch.setattr(stage_checkpoints,'REVIEW_CHECKPOINTS_AVAILABLE',True)
    monkeypatch.setattr(review_reuse,'REVIEW_REUSE_ENABLED',True)
    monkeypatch.setattr(review_reuse_chain,'ENABLED',True)
    permit_test_identities(monkeypatch)
    monkeypatch.setattr(jobs,'reusable_extractor_identity',lambda *_:True)
    calls=[]
    class TestAdapter:
        attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,family,*args,**kwargs):
            calls.append(model)
            output={'facts':[]} if model=='selected' else {'findings':[],'summary':'ok',
                'extraction_coverage':{'status':'PASS','reason':'ok'},
                'plan_compliance':{'status':'PASS','reason':'ok','quote':'Рассвет.'},'extraction_span_assessments':[]}
            return Result(json.dumps(output),'version-'+model,'test-response',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:TestAdapter())
    jobs.execute.run(old_id);jobs.execute.run(old_id)
    if target==3: jobs.execute.run(old_id)
    with factory.begin() as s:
        old=s.get(jobs.Run,old_id)
        assert old.stage==(3 if target==3 else 2) and old.steps[2 if target==3 else 1]['transport']=='test'
        old.status='succeeded';old.error=None
    calls.clear()
    if target==2:
        with monkeypatch.context() as guards:
            guards.setattr(scene_resume,'_snapshot',lambda *_: (_ for _ in ()).throw(ValueError('synthetic failure')))
            failed=client.post(P+f'/jobs/{old_id}/resume-from/{target}',headers={'Idempotency-Key':'failed-resume'})
            assert failed.status_code==409
        with factory() as s:
            assert set(s.scalars(select(jobs.Run.id)))=={old_id}
            assert not s.scalar(select(scene_resume.SceneResumeIntent.id))
            assert not s.scalar(select(stage_checkpoints.StageReuseIntent.id))
    response=client.post(P+f'/jobs/{old_id}/resume-from/{target}',headers={'Idempotency-Key':'new-resume'})
    assert response.status_code==202,response.text
    new_id=response.json()['id']
    repeat=client.post(P+f'/jobs/{old_id}/resume-from/{target}',headers={'Idempotency-Key':'new-resume'})
    assert repeat.status_code==202 and repeat.json()['id']==new_id
    with monkeypatch.context() as guards:
        guards.setattr(scene_resume,'ENABLED',False)
        recovered=client.post(P+f'/jobs/{old_id}/resume-from/{target}',headers={'Idempotency-Key':'new-resume'})
        assert recovered.status_code==202 and recovered.json()['id']==new_id
    assert not calls
    if target==0:
        # A previous queued request can be looked up idempotently after origin
        # corruption, but its worker must not contact a model on that basis.
        with factory.begin() as s:
            s.get(jobs.Run,old_id).error='unknown_remote_outcome'
        recovered=client.post(P+f'/jobs/{old_id}/resume-from/{target}',headers={'Idempotency-Key':'new-resume'})
        assert recovered.status_code==202 and recovered.json()['id']==new_id
        jobs.execute.run(new_id)
        with factory.begin() as s:
            current=s.get(jobs.Run,new_id)
            assert current.status=='paused_review' and current.stage==0 and not calls
            current.status='queued';current.error=None
            s.get(jobs.Run,old_id).error=None
    if target==2:
        from bookfactory import providers
        with factory.begin() as s:
            s.get(providers.Connection,connection_id).generation+=1
        jobs.execute.run(new_id)
        with factory.begin() as s:
            current=s.get(jobs.Run,new_id)
            assert current.status=='paused_review' and current.stage==1 and not calls
        stale_archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert stale_archive.status_code==200,stale_archive.text
        with factory.begin() as s:
            s.get(providers.Connection,connection_id).generation-=1
            current=s.get(jobs.Run,new_id);current.status='queued';current.error=None
    if target in (2,3): jobs.execute.run(new_id)
    if target==3: jobs.execute.run(new_id)
    with factory() as s:
        current=s.get(jobs.Run,new_id)
        assert current.stage==({0:0,1:1,2:2,3:3}[target]),(current.status,current.error)
        if target: assert current.steps[target-1]['status']=='reused' and current.steps[target-1]['transport']=='test'
        row=s.scalar(select(scene_resume.SceneResumeIntent).where(scene_resume.SceneResumeIntent.run_id==new_id))
        assert row and row.target_stage==target and scene_resume.valid(s,current,row)
    assert not calls
    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code==200,archive.text
    if target in (2,3):
        import io,zipfile
        from bookfactory.archive_full import Archive,validate_archive
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
            data=Archive.model_validate_json(zipped.read('project.json'))
        data.history=[item for item in data.history if item.kind != ('review_reuse_intent' if target==2 else 'review_reuse_chain_intent')]
        with pytest.raises(ValueError): validate_archive(data,allow_original_canon=True)
    from test_restore_original_ids import client_for, post_archive
    from bookfactory.history import ArchiveHistory
    from sqlalchemy.orm import Session
    restored,engine=client_for(tmp_path/f'resume-{target}.db')
    try:
        imported=post_archive(restored,archive.content)
        assert imported.status_code==201,imported.text
        with Session(engine) as s:
            assert s.scalar(select(scene_resume.SceneResumeIntent.id)) is None
            assert s.scalar(select(jobs.Run.id)) is None
            history=s.scalar(select(ArchiveHistory).where(ArchiveHistory.kind=='scene_resume_intent'))
            assert history.data['archived_scene_resume_intent']['target_stage']==target
        assert restored.get(P+f'/projects/{project}/archive-export?include_evidence=true').status_code==200
    finally:
        restored.close();engine.dispose()
