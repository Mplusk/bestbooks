"""Synthetic writer continuation; no provider call or production authority."""
import copy
import io
import json
import os
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Barrier, Event
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from bookfactory import jobs, literature, scene_pipeline_intent, scene_resume
from bookfactory import scene_stage_evidence as proof, scene_writer_provenance
from bookfactory.adapters import Result
from test_private_workspace import P, site  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401


@pytest.mark.parametrize('scenario',['ok','paused_origin','paused_rollback','campaign_origin','unknown_origin','attempt_budget','same_author','fact_changed','same_author_style','same_author_quality','same_author_verifier','same_critic_verifier',
    pytest.param('validation_race',marks=pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='PostgreSQL required')),
    pytest.param('style_validation_race',marks=pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='PostgreSQL required')),
    pytest.param('verifier_validation_race',marks=pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='PostgreSQL required')),
    pytest.param('paused_concurrent',marks=pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='PostgreSQL required'))])
def test_continue_after_proven_writer_without_rewriting(trace_job, monkeypatch, tmp_path, scenario):
    from bookfactory import capabilities, permits, providers
    client, factory, project, _, old_id, _ = trace_job
    with factory() as db:
        book = db.get(literature.Scene, db.get(jobs.Run, old_id).scene_id).book_id
    scene = client.post(P + f'/projects/{project}/books/{book}/scenes', json={'title': 'Новая', 'text': ''}).json()
    binding = {'provider':'ollama', 'model':'synthetic', 'family':'test', 'fallbacks':[]}
    reviewer = {'provider':'ollama', 'model':'synthetic-reviewer', 'resolved_model':'synthetic-reviewer',
                'family':'test', 'fallbacks':[]}
    critic = {'provider':'ollama', 'model':'synthetic-critic', 'resolved_model':'synthetic-critic',
              'family':'test', 'fallbacks':[]}
    checker = {'provider':'ollama', 'model':'synthetic-checker', 'resolved_model':'synthetic-checker',
               'family':'test', 'fallbacks':[]}
    with factory.begin() as db:
        source = jobs.scene_context(db, project, scene['id'])
        from bookfactory.lqe_independent import BLIND_REVIEW_METHOD
        routing = {'scene_pipeline':'local-preflight-v1','quality_verifier_method':BLIND_REVIEW_METHOD,
                   'sequence':['writer','scene_local_preflight','extractor','continuity_reviewer','style_reviewer','quality','quality_verifier'],
                   'bindings':{'writer':binding,'extractor':binding,'continuity_reviewer':reviewer,'style_reviewer':reviewer,
                               'quality':critic,'quality_verifier':checker},
                   'configuration':{}}
        origin = jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='write',
                          body_hash='2'*64,status='queued',fence=0,stage=0,source=source,routing=routing,steps=[])
        db.add(origin); db.flush(); scene_pipeline_intent.attach(db,origin); origin_id=origin.id
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    monkeypatch.setattr(proof,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:receipt.get('transport')=='test')
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    monkeypatch.setattr(jobs,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda *_:nullcontext())
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(capabilities,'observe',lambda *_a,**_k:None)
    monkeypatch.setattr(jobs,'get_binding',lambda *_:(SimpleNamespace(id='synthetic',provider='ollama',generation=1),None,'test'))
    calls=[]
    class Transport:
        attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,*args,**kwargs):
            calls.append(model)
            if len(calls)==3 and scenario=='fact_changed':
                with factory.begin() as db:
                    fact=db.scalar(select(literature.Fact).where(literature.Fact.project_id==project,
                        literature.Fact.source_revision_id==jobs.scene_context(db,project,scene['id'])['scene_revision_id']))
                    fact.value='подмена'
            if len(calls)==4 and scenario=='validation_race':
                sent.set(); assert release.wait(10)
            if len(calls)==5 and scenario=='style_validation_race':
                sent.set(); assert release.wait(10)
            if len(calls)==6 and scenario=='verifier_validation_race':
                sent.set(); assert release.wait(10)
            from bookfactory.lqe_metrics import KEYS
            result=('Тим увидел рассвет.' if len(calls)==1 else json.dumps({'facts':[
                {'subject':'Тим','predicate':'sees','value':'рассвет',
                 'quote':'Тим увидел рассвет.','modality':'narrated_observation'}]},ensure_ascii=False)
                 if len(calls)==2 else json.dumps({'findings':[],'summary':'Проверка'},ensure_ascii=False)
                 if len(calls)==4 else json.dumps({'coverage':[{'criterion':key,'status':'CHECKED',
                     'quote':'Тим увидел рассвет.','reason':'Тест'} for key in KEYS],
                     'findings':[],'spelling':'CLEAR','punctuation':'CLEAR','contradictions':'CLEAR'},ensure_ascii=False)
                 if len(calls) in {5,6} else json.dumps({'findings':[],'summary':'Проверка',
                    'extraction_coverage':{'status':'PASS','reason':'Тест'},
                    'plan_compliance':{'status':'PASS','reason':'Тест','quote':'Тим увидел рассвет.'}},ensure_ascii=False))
            actual=('synthetic-critic' if len(calls)==6 and scenario=='same_critic_verifier' else
                    'synthetic' if ((len(calls)==3 and scenario=='same_author')
                          or (len(calls)==4 and scenario=='same_author_style')
                          or (len(calls)==5 and scenario=='same_author_quality')
                          or (len(calls)==6 and scenario=='same_author_verifier')) else model)
            return Result(result,actual,'fixture')
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:Transport())
    jobs.execute.run(origin_id)
    with factory.begin() as db:
        origin=db.get(jobs.Run,origin_id)
        assert origin.stage==1 and origin.steps[0]['transport']=='test'
        origin.status=('paused_user' if scenario in {'paused_origin','paused_concurrent','paused_rollback','campaign_origin'} else
                       'unknown_remote_outcome' if scenario=='unknown_origin' else
                       'paused_provider' if scenario=='attempt_budget' else 'succeeded')
        origin.error=('unknown_remote_outcome' if scenario=='unknown_origin' else
                      'attempt_budget_exhausted' if scenario=='attempt_budget' else None)
    def fake_start(db,data,key=None,retry_of=None,commit=True,*,writer_resume_origin_id=None):
        origin=db.get(jobs.Run,retry_of); routing=copy.deepcopy(origin.routing); routing['sequence']=routing['sequence'][1:]
        run=jobs.Run(id=literature.uid(),project_id=data.project_id,scene_id=data.scene_id,kind='write',
                     body_hash='3'*64,status='queued',stage=0,source=copy.deepcopy(origin.source),routing=routing,
                     steps=[],instructions=origin.instructions,request_key=key,retry_of=retry_of)
        db.add(run); db.flush(); scene_pipeline_intent.attach(db,run); return run
    monkeypatch.setattr(jobs,'start',fake_start)
    if scenario=='paused_rollback':
        from bookfactory import writer_resume
        def invalid_snapshot(*args,**kwargs): raise ValueError('synthetic rollback')
        monkeypatch.setattr(writer_resume,'snapshot',invalid_snapshot)
    if scenario=='campaign_origin':
        from bookfactory.campaigns import Campaign
        chapter=client.post(P+f'/projects/{project}/books/{book}/chapters',json={'title':'Глава'}).json()['id']
        with factory.begin() as db:
            db.add(Campaign(project_id=project,chapter_id=chapter,request_key='campaign-test',body_hash='b'*64,
                            scene_ids=[scene['id']],kind='write',job_id=origin_id,status='paused_user'))
    if scenario=='paused_concurrent':
        barrier=Barrier(2,timeout=10)
        def submit():
            barrier.wait()
            return client.post(P+f'/jobs/{origin_id}/resume-from/1',headers={'Idempotency-Key':'after-writer'})
        with ThreadPoolExecutor(2) as pool:
            responses=[future.result(timeout=15) for future in [pool.submit(submit),pool.submit(submit)]]
        assert any(item.status_code==202 for item in responses)
        assert all(item.status_code in {202,409} for item in responses)
        response=next(item for item in responses if item.status_code==202)
        assert len({item.json()['id'] for item in responses if item.status_code==202})==1
    else:
        response=client.post(P+f'/jobs/{origin_id}/resume-from/1',headers={'Idempotency-Key':'after-writer'})
    if scenario in {'unknown_origin','attempt_budget','paused_rollback','campaign_origin'}:
        assert response.status_code==409
        with factory() as db:
            assert db.scalar(select(scene_resume.SceneResumeIntent.id).where(scene_resume.SceneResumeIntent.origin_run_id==origin_id)) is None
            assert db.get(jobs.Run,origin_id).status==('unknown_remote_outcome' if scenario=='unknown_origin' else
                                                      'paused_provider' if scenario=='attempt_budget' else 'paused_user')
        assert calls==['synthetic']
        return
    assert response.status_code==202,response.text
    new_id=response.json()['id']
    assert calls==['synthetic']
    assert client.post(P+f'/jobs/{origin_id}/resume-from/1',headers={'Idempotency-Key':'after-writer'}).json()['id']==new_id
    assert client.post(P+f'/jobs/{origin_id}/resume-from/2',headers={'Idempotency-Key':'after-writer'}).status_code==409
    if scenario in {'paused_origin','paused_concurrent'}:
        with factory() as db:
            assert db.get(jobs.Run,origin_id).status=='cancelled'
        assert client.post(P+f'/jobs/{origin_id}/resume').status_code==409
        assert client.post(P+f'/jobs/{origin_id}/resume-from/1',headers={'Idempotency-Key':'different'}).status_code==409
    with factory() as db:
        run=db.get(jobs.Run,new_id)
        intent=db.scalar(select(scene_resume.SceneResumeIntent).where(scene_resume.SceneResumeIntent.run_id==new_id))
        assert intent.intent['version']=='writer-resume-v1' and scene_resume.valid(db,run,intent)
        assert run.routing['sequence'][0]=='scene_local_preflight'
        assert run.source['scene_revision_id']!=source['scene_revision_id']
        from bookfactory import writer_resume
        assert writer_resume.reviewers_resolved_independent(db,db.get(jobs.Run,origin_id),run.routing)
        same=copy.deepcopy(run.routing)
        same['bindings']['continuity_reviewer']['resolved_model']='synthetic'
        assert not writer_resume.reviewers_resolved_independent(db,db.get(jobs.Run,origin_id),same)
        missing=copy.deepcopy(run.routing)
        missing['bindings']['style_reviewer'].pop('resolved_model')
        assert not writer_resume.reviewers_resolved_independent(db,db.get(jobs.Run,origin_id),missing)
        fallback=copy.deepcopy(run.routing)
        fallback['bindings']['style_reviewer']['fallbacks']=[{'provider':'ollama','model':'alias','resolved_model':'synthetic'}]
        assert not writer_resume.reviewers_resolved_independent(db,db.get(jobs.Run,origin_id),fallback)
        replacement=SimpleNamespace(**{key:getattr(run,key) for key in ('id','kind','project_id','scene_id',
            'retry_of','source','instructions','body_hash','stage','steps')},
            routing={**copy.deepcopy(run.routing),'configuration':{'tampered':True}})
        with pytest.raises(ValueError):
            writer_resume.snapshot(db,db.get(jobs.Run,origin_id),replacement,'after-writer')
        routing=copy.deepcopy(run.routing)
        run.routing={**routing,'configuration':{'tampered':True}}
        assert not scene_resume.valid(db,run,intent)
    from bookfactory.branches import BranchHead, main_branch
    with factory.begin() as db:
        head=db.get(BranchHead,(main_branch(db,project).id,scene['id']))
        accepted=head.accepted_revision_id
        head.accepted_revision_id=source['scene_revision_id']
        db.get(literature.Scene,scene['id']).accepted_revision_id=source['scene_revision_id']
    with factory() as db:
        run=db.get(jobs.Run,new_id)
        intent=db.scalar(select(scene_resume.SceneResumeIntent).where(scene_resume.SceneResumeIntent.run_id==new_id))
        assert not scene_resume.valid(db,run,intent)
    with factory.begin() as db:
        db.get(BranchHead,(main_branch(db,project).id,scene['id'])).accepted_revision_id=accepted
        db.get(literature.Scene,scene['id']).accepted_revision_id=accepted
    jobs.execute.run(new_id)
    with factory() as db:
        run=db.get(jobs.Run,new_id)
        assert run.stage==1,(run.status,run.error)
        assert run.steps[0]['role']=='scene_local_preflight'
    assert calls==['synthetic']
    jobs.execute.run(new_id)
    with factory() as db:
        run=db.get(jobs.Run,new_id)
        assert run.stage==2,(run.status,run.error)
        assert run.steps[1]['role']=='extractor' and run.steps[1]['transport']=='test'
        assert run.steps[1]['extraction']['status']=='PROPOSED'
        proposed=db.scalars(select(literature.Fact).where(literature.Fact.id.in_(run.steps[1]['extraction']['ids']))).all()
        assert len(proposed)==1 and proposed[0].status!='accepted' and proposed[0].quote=='Тим увидел рассвет.'
        evidence=db.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==new_id)).all()
        assert {'start','plan','dispatch','receipt','extract_result'} <= {row.kind for row in evidence}
    assert calls==['synthetic','synthetic']
    jobs.execute.run(new_id)
    with factory() as db:
        run=db.get(jobs.Run,new_id)
        if scenario in {'same_author','fact_changed'}:
            assert run.stage==2 and run.status=='paused_stale' and 'фактическая модель' in run.error
            assert db.scalar(select(literature.Validation.id).where(literature.Validation.scene_id==scene['id'])) is None
            assert not any(row.kind=='review_result' for row in db.scalars(select(proof.SceneStageEvidence).where(
                proof.SceneStageEvidence.run_id==new_id)))
            return
        assert run.stage==3,(run.status,run.error)
        assert run.steps[2]['role']=='continuity_reviewer' and run.steps[2]['actual_model']=='synthetic-reviewer'
    assert calls==['synthetic','synthetic','synthetic-reviewer']
    sent,release=Event(),Event()
    if scenario=='validation_race':
        with ThreadPoolExecutor(1) as pool:
            future=pool.submit(jobs.execute.run,new_id)
            try:
                assert sent.wait(10)
                with factory.begin() as db:
                    run=db.get(jobs.Run,new_id)
                    validation=db.get(literature.Validation,run.steps[2]['validation_id'])
                    validation.issues=[{'reason':'changed concurrently'}]
            finally:
                release.set()
            future.result(timeout=15)
    else:
        jobs.execute.run(new_id)
    with factory() as db:
        run=db.get(jobs.Run,new_id)
        if scenario in {'same_author_style','validation_race'}:
            assert run.stage==3 and run.status=='paused_stale' and 'фактическая модель' in run.error
            assert not any(row.kind=='review_result' and row.data.get('method')=='scene-style-result-v1'
                for row in db.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==new_id)))
            return
        assert run.stage==4 and run.status=='queued', (run.status,run.error)
        assert run.steps[3]['role']=='style_reviewer' and run.steps[3]['actual_model']=='synthetic-reviewer'
    assert calls==['synthetic','synthetic','synthetic-reviewer','synthetic-reviewer']
    sent,release=Event(),Event()
    if scenario=='style_validation_race':
        with ThreadPoolExecutor(1) as pool:
            future=pool.submit(jobs.execute.run,new_id)
            try:
                assert sent.wait(10)
                with factory.begin() as db:
                    run=db.get(jobs.Run,new_id)
                    validation=db.get(literature.Validation,run.steps[3]['validation_id'])
                    validation.issues=[{'reason':'changed concurrently'}]
            finally:
                release.set()
            future.result(timeout=15)
    else:
        jobs.execute.run(new_id)
    with factory() as db:
        run=db.get(jobs.Run,new_id)
        if scenario in {'same_author_quality','style_validation_race'}:
            assert run.stage==4 and run.status=='paused_stale' and 'фактическая модель' in run.error
            assert not any(row.kind=='quality_result' for row in db.scalars(select(proof.SceneStageEvidence).where(
                proof.SceneStageEvidence.run_id==new_id)))
            return
        assert run.stage==5 and run.status=='queued', (run.status,run.error)
        assert run.steps[4]['role']=='quality' and run.steps[4]['actual_model']=='synthetic-critic'
    assert calls==['synthetic','synthetic','synthetic-reviewer','synthetic-reviewer','synthetic-critic']
    sent,release=Event(),Event()
    if scenario=='verifier_validation_race':
        with ThreadPoolExecutor(1) as pool:
            future=pool.submit(jobs.execute.run,new_id)
            try:
                assert sent.wait(10)
                with factory.begin() as db:
                    run=db.get(jobs.Run,new_id)
                    validation=db.get(literature.Validation,run.steps[3]['validation_id'])
                    validation.issues=[{'reason':'changed concurrently'}]
            finally:
                release.set()
            future.result(timeout=15)
    else:
        jobs.execute.run(new_id)
    with factory() as db:
        run=db.get(jobs.Run,new_id)
        if scenario in {'same_author_verifier','same_critic_verifier','verifier_validation_race'}:
            assert run.stage==5 and run.status=='paused_stale' and 'фактическая модель' in run.error
            assert not any(row.kind=='quality_result' and row.data.get('method')=='scene-quality-verifier-result-v1'
                for row in db.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==new_id)))
            return
        assert run.stage==6 and run.status=='paused_review', (run.status,run.error)
        assert run.steps[5]['role']=='quality_verifier' and run.steps[5]['actual_model']=='synthetic-checker'
        assert run.steps[6]['role']=='final_validate' and run.steps[6]['status']=='INCONCLUSIVE'
        assert db.get(literature.Scene,scene['id']).accepted_revision_id==accepted
    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code==200,archive.text
    from bookfactory.archive_full import Archive, validate_archive
    for changed in ('actual_model','provider','raw_response'):
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
            altered=Archive.model_validate_json(zipped.read('project.json'))
        writer=next(item for item in altered.history if item.kind=='scene_stage_evidence'
                    and item.data.get('archived_scene_stage_evidence',{}).get('run_id')==origin_id
                    and any(entry.get('kind')=='transition' for entry in item.data['archived_scene_stage_evidence'].get('entries',[])))
        receipt=next(entry for entry in writer.data['archived_scene_stage_evidence']['entries'] if entry.get('kind')=='receipt')
        receipt['data']['response'][changed]={'actual_model':'synthetic-checker','provider':'gemini',
                                              'raw_response':'подменённый текст'}[changed]
        with pytest.raises(ValueError):
            validate_archive(altered,allow_original_canon=True)
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        altered=Archive.model_validate_json(zipped.read('project.json'))
    altered.history=[item for item in altered.history if not (item.kind=='scene_stage_evidence'
        and item.data.get('archived_scene_stage_evidence',{}).get('run_id')==origin_id)]
    with pytest.raises(ValueError):
        validate_archive(altered,allow_original_canon=True)
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        altered=Archive.model_validate_json(zipped.read('project.json'))
    altered.history=[item for item in altered.history if not (item.kind=='scene_stage_evidence'
        and item.data.get('archived_scene_stage_evidence',{}).get('run_id')==new_id
        and any(entry.get('kind')=='extract_result' for entry in item.data['archived_scene_stage_evidence'].get('entries',[])))]
    with pytest.raises(ValueError):
        validate_archive(altered,allow_original_canon=True)
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        altered=Archive.model_validate_json(zipped.read('project.json'))
    altered.history=[item for item in altered.history if not (item.kind=='scene_stage_evidence'
        and item.data.get('archived_scene_stage_evidence',{}).get('run_id')==new_id
        and any(entry.get('kind')=='review_result' for entry in item.data['archived_scene_stage_evidence'].get('entries',[])))]
    with pytest.raises(ValueError):
        validate_archive(altered,allow_original_canon=True)
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        altered=Archive.model_validate_json(zipped.read('project.json'))
    altered.history=[item for item in altered.history if not (item.kind=='scene_stage_evidence'
        and item.data.get('archived_scene_stage_evidence',{}).get('run_id')==new_id
        and any(entry.get('kind')=='review_result' and entry.get('data',{}).get('method')=='scene-style-result-v1'
                for entry in item.data['archived_scene_stage_evidence'].get('entries',[])))]
    with pytest.raises(ValueError):
        validate_archive(altered,allow_original_canon=True)
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        altered=Archive.model_validate_json(zipped.read('project.json'))
    altered.history=[item for item in altered.history if not (item.kind=='scene_stage_evidence'
        and item.data.get('archived_scene_stage_evidence',{}).get('run_id')==new_id
        and any(entry.get('kind')=='quality_result' for entry in item.data['archived_scene_stage_evidence'].get('entries',[])))]
    with pytest.raises(ValueError):
        validate_archive(altered,allow_original_canon=True)
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        altered=Archive.model_validate_json(zipped.read('project.json'))
    altered.history=[item for item in altered.history if not (item.kind=='scene_stage_evidence'
        and item.data.get('archived_scene_stage_evidence',{}).get('run_id')==new_id
        and any(entry.get('kind')=='quality_result' and entry.get('data',{}).get('method')=='scene-quality-verifier-result-v1'
                for entry in item.data['archived_scene_stage_evidence'].get('entries',[])))]
    with pytest.raises(ValueError):
        validate_archive(altered,allow_original_canon=True)
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        altered=Archive.model_validate_json(zipped.read('project.json'))
    for item in altered.history:
        if item.kind=='scene_stage_evidence' and item.data.get('archived_scene_stage_evidence',{}).get('run_id')==new_id:
            stage=item.data['archived_scene_stage_evidence']
            stage['entries']=[entry for entry in stage.get('entries',[]) if entry.get('kind')!='final_result']
    with pytest.raises(ValueError):
        validate_archive(altered,allow_original_canon=True)
    from test_restore_original_ids import client_for, post_archive
    restored,engine=client_for(tmp_path/'writer-resume.db')
    try:
        result=post_archive(restored,archive.content)
        assert result.status_code==201,result.text
        assert restored.get(P+f'/projects/{project}/archive-export?include_evidence=true').status_code==200
    finally:
        restored.close(); engine.dispose()
