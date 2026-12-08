"""Protected in-place review continuation; no external model is called."""
import copy
import io
import json
import os
import zipfile

import pytest
import sqlalchemy as sa
from sqlalchemy import select

from bookfactory import jobs, literature, providers, scene_resume, scene_stage_evidence, scene_writer_provenance
from bookfactory.adapters import Result
from test_job_model_trace import trace_job  # noqa:F401
from test_private_workspace import P, site  # noqa:F401
from test_scene_resume import v2_real_migrations  # noqa:F401


def test_review_paused_before_initial_preflight(trace_job, monkeypatch, v2_real_migrations):
    if not os.getenv('BOOKFACTORY_TEST_POSTGRES'):
        pytest.skip('Требуется PostgreSQL')
    from bookfactory import inplace_resume
    from test_scene_pipeline_preflight import start_local

    client, factory, project, _, old_id, _ = trace_job
    monkeypatch.setattr(scene_resume, 'ENABLED', True)
    monkeypatch.setattr(scene_stage_evidence, 'ENABLED', True)
    with factory.begin() as db:
        db.execute(sa.text("CREATE FUNCTION protect_inplace_resume() RETURNS trigger AS $$ "
                           "BEGIN RAISE EXCEPTION 'Inplace resume decision is immutable'; END; $$ LANGUAGE plpgsql"))
        db.execute(sa.text('CREATE TRIGGER inplace_resume_immutable BEFORE UPDATE OR DELETE '
                           'ON scene_inplace_resume_decisions FOR EACH ROW EXECUTE FUNCTION protect_inplace_resume()'))
    monkeypatch.setattr(jobs, 'adapter', lambda *_: pytest.fail('Initial preflight must not call a model'))
    run_id, _ = start_local(client, factory, old_id, project)
    url = P + f'/jobs/{run_id}'
    assert client.post(url+'/pause').status_code==200
    preview=client.get(url+'/resume-here').json()
    assert preview['available'] and preview['stage_index']==0,preview
    for key in ('initial-boundary', 'same-boundary-after-pause'):
        resumed=client.post(url+'/resume-here/0', headers={'Idempotency-Key': key})
        assert resumed.status_code==202 and resumed.json()['id']==run_id,resumed.text
        if key=='initial-boundary':
            assert client.post(url+'/pause').status_code==200
    with factory.begin() as db:
        db.get(jobs.Run,old_id).status='running'
    jobs.execute.run(run_id)
    with factory.begin() as db:
        queued=db.get(jobs.Run,run_id)
        assert queued.status=='queued' and queued.stage==0 and queued.inplace_resume_fence==0
        db.get(jobs.Run,old_id).status='queued'
    jobs.execute.run(run_id)
    with factory() as db:
        run=db.get(jobs.Run,run_id)
        decisions=db.scalars(select(inplace_resume.InplaceResumeDecision).where(
            inplace_resume.InplaceResumeDecision.run_id==run_id)).all()
        assert len(decisions)==1 and decisions[0].stage==0 and decisions[0].snapshot['steps']==[]
        assert run.stage==1 and run.inplace_resume_fence is None and run.steps[0]['role']=='scene_local_preflight'
    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code==200,archive.text[:600]
    from bookfactory.archive_full import Archive, validate_archive
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        replay=Archive.model_validate_json(zipped.read('project.json'))
    validate_archive(replay, allow_original_canon=True)
    assert any(item.kind=='scene_inplace_resume'
               and item.data['archived_scene_inplace_resume']['stage']==0 for item in replay.history)


@pytest.mark.parametrize('case',['success','rotated','stale_source','late_fact','unknown','late_unknown',
                                 'prior_attempt','fact_changed','storage','late_storage'])
def test_review_resume_after_extraction(trace_job,monkeypatch,v2_real_migrations,tmp_path,case):
    if not os.getenv('BOOKFACTORY_TEST_POSTGRES'): pytest.skip('Требуется PostgreSQL')
    from bookfactory import inplace_resume, review_inplace_resume
    from bookfactory.archive_full import Archive,validate_archive
    from test_scene_pipeline_preflight import start_local
    client,factory,project,connection,old_id,_=trace_job
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    monkeypatch.setattr(scene_stage_evidence,'ENABLED',True)
    # This installs the exact migration trigger on the isolated schema.
    with factory.begin() as s:
        s.execute(sa.text("CREATE FUNCTION protect_inplace_resume() RETURNS trigger AS $$ "
                          "BEGIN RAISE EXCEPTION 'Inplace resume decision is immutable'; END; $$ LANGUAGE plpgsql"))
        s.execute(sa.text('CREATE TRIGGER inplace_resume_immutable BEFORE UPDATE OR DELETE '
                          'ON scene_inplace_resume_decisions FOR EACH ROW EXECUTE FUNCTION protect_inplace_resume()'))
        for model in s.scalars(select(providers.Catalog)).all(): model.input_limit=64000
    real_receipt=scene_writer_provenance.provider_receipt
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:
                        isinstance(receipt,dict) and receipt.get('transport')=='test')
    calls=[]
    class Transport:
        attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,family,prompt,payload,limit,schema,stream=False):
            calls.append(model)
            self.on_semantic_wire('openai_responses',prompt,payload,schema,{})
            if model=='selected':
                output={'facts':[{'subject':'Утро','predicate':'status','value':'Рассвет','quote':'Рассвет.',
                                  'modality':'narrated_observation','holder':None,'basis_event_id':None}]}
            else:
                assert model=='reviewer'
                output={'findings':[],'summary':'Тест','extraction_coverage':{'status':'PASS','reason':'Тест'},
                        'plan_compliance':{'status':'PASS','reason':'Тест','quote':'Рассвет.'},
                        'extraction_span_assessments':[{'span_id':'S1','status':'COVERED','reason':'Тест',
                            'extracted_quotes':['Рассвет.'],'omissions':[]}]}
            return Result(json.dumps(output,ensure_ascii=False),'version-'+model,'fixture')
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:Transport())
    run_id,scene_id=start_local(client,factory,old_id,project)
    jobs.execute.run(run_id);jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='queued' and run.stage==2,(run.status,run.error,calls)
        assert run.steps[1]['transport']=='test' and len(run.steps[1]['extraction']['ids'])==1
        fact_id=run.steps[1]['extraction']['ids'][0]; prefix=copy.deepcopy(run.steps)
        assert s.get(literature.Fact,fact_id).status=='proposal'
        assert review_inplace_resume.storage_installed(s)
    assert client.post(P+f'/jobs/{run_id}/pause').status_code==200
    # Test transport cannot qualify without the explicit test-only identity shim.
    with monkeypatch.context() as context:
        context.setattr(scene_writer_provenance,'provider_receipt',real_receipt)
        assert not client.get(P+f'/jobs/{run_id}/resume-here').json()['available']
    if case=='unknown':
        with factory.begin() as s:
            run=s.get(jobs.Run,run_id); run.steps=[*run.steps,{'role':'continuity_reviewer','status':'unknown_remote_outcome'}]
    elif case=='prior_attempt':
        with factory.begin() as s:
            run=s.get(jobs.Run,run_id)
            scene_stage_evidence._append(s,project,run_id,run.fence+1,'start',{'role':'continuity_reviewer','stage_index':2})
    elif case=='fact_changed':
        with factory.begin() as s: s.get(literature.Fact,fact_id).value='Подмена'
    elif case=='storage':
        with factory.begin() as s: s.execute(sa.text('ALTER TABLE scene_inplace_resume_decisions DISABLE TRIGGER inplace_resume_immutable'))
    try:
        preview=client.get(P+f'/jobs/{run_id}/resume-here')
        assert preview.status_code==200,preview.text
        if case in {'unknown','prior_attempt','fact_changed','storage'}:
            assert not preview.json()['available']
            assert client.post(P+f'/jobs/{run_id}/resume-here/2',headers={'Idempotency-Key':'review-same-run'}).status_code==409
            assert calls==['selected']
            return
        assert preview.json()['available'],preview.text
        response=client.post(P+f'/jobs/{run_id}/resume-here/2',headers={'Idempotency-Key':'review-same-run'})
        assert response.status_code==202 and response.json()['id']==run_id,response.text
        repeated=client.post(P+f'/jobs/{run_id}/resume-here/2',headers={'Idempotency-Key':'review-same-run'})
        assert repeated.status_code==202 and repeated.json()['id']==run_id
        with factory() as s:
            decision=s.scalar(select(inplace_resume.InplaceResumeDecision).where(inplace_resume.InplaceResumeDecision.run_id==run_id))
            assert decision and decision.stage==2 and decision.snapshot['steps']==prefix
        late_unknown=None
        if case=='rotated':
            with factory.begin() as s: s.get(providers.Connection,connection).generation+=1
        elif case=='stale_source':
            with factory.begin() as s: s.get(literature.Project,project).title='Изменённый проект'
        elif case=='late_fact':
            with factory.begin() as s: s.get(literature.Fact,fact_id).value='Подмена'
        elif case=='late_storage':
            with factory.begin() as s: s.execute(sa.text('ALTER TABLE scene_inplace_resume_decisions DISABLE TRIGGER inplace_resume_immutable'))
        elif case=='late_unknown':
            with factory.begin() as s:
                current=s.get(jobs.Run,run_id)
                late=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene_id,kind='review',body_hash='f'*64,
                    status='failed',error='other',stage=2,source=current.source,routing=current.routing,
                    steps=[{'role':'continuity_reviewer','status':'unknown_remote_outcome'}])
                s.add(late);late_unknown=late.id
        jobs.execute.run(run_id)
        with factory() as s:
            run=s.get(jobs.Run,run_id)
            if case in {'rotated','stale_source','late_fact','late_storage','late_unknown'}:
                assert run.status=='paused_stale' and run.stage==2 and run.steps==prefix,(run.status,run.error)
                assert calls==['selected']
                return
            assert run.stage==3 and run.status=='queued',(run.status,run.error,calls)
            assert run.steps[:2]==prefix and run.steps[-1]['role']=='continuity_reviewer'
            assert run.steps[-1]['transport']=='test' and s.get(literature.Fact,fact_id).status=='proposal'
        assert calls==['selected','reviewer']
        archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert archive.status_code==200,archive.text
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
            saved=Archive.model_validate_json(zipped.read('project.json'))
        validate_archive(saved,allow_original_canon=True)
        forged=saved.model_copy(deep=True)
        entry=next(h.data['archived_scene_inplace_resume'] for h in forged.history if h.kind=='scene_inplace_resume')
        entry['snapshot']['steps'][1]['extraction']['ids']=['forged']
        entry['snapshot']['steps_hash']=literature.manifest_hash(entry['snapshot']['steps'])
        entry['snapshot_hash']=literature.manifest_hash(entry['snapshot'])
        with pytest.raises(ValueError): validate_archive(forged,allow_original_canon=True)
        from test_restore_original_ids import client_for,post_archive
        restored,engine=client_for(tmp_path/'review-inplace.db')
        try:
            result=post_archive(restored,archive.content)
            assert result.status_code==201,result.text
            again=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
            assert again.status_code==200,again.text
            with zipfile.ZipFile(io.BytesIO(again.content)) as zipped:
                replay=Archive.model_validate_json(zipped.read('project.json'))
            assert any(h.kind=='scene_inplace_resume' for h in replay.history)
        finally:
            restored.close();engine.dispose()
    finally:
        if case in {'storage','late_storage'}:
            with factory.begin() as s: s.execute(sa.text('ALTER TABLE scene_inplace_resume_decisions ENABLE TRIGGER inplace_resume_immutable'))

@pytest.mark.parametrize('stage',[1,3,4])
@pytest.mark.parametrize('case',['success','prior_attempt','unknown','late_stale','late_unknown','checkpoint_exists'])
def test_review_other_inplace_boundaries(trace_job,monkeypatch,v2_real_migrations,tmp_path,stage,case):
    if not os.getenv('BOOKFACTORY_TEST_POSTGRES'): pytest.skip('Требуется PostgreSQL')
    from bookfactory import inplace_resume,review_final_stage
    if case=='checkpoint_exists' and stage!=4: pytest.skip('Только локальный итог')
    from bookfactory.archive_full import Archive,validate_archive
    from test_scene_pipeline_preflight import start_local
    client,factory,project,connection,old_id,_=trace_job
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    monkeypatch.setattr(scene_stage_evidence,'ENABLED',True)
    monkeypatch.setattr(review_final_stage,'ENABLED',True)
    with factory.begin() as s:
        s.execute(sa.text("CREATE FUNCTION protect_inplace_resume() RETURNS trigger AS $$ "
                          "BEGIN RAISE EXCEPTION 'Inplace resume decision is immutable'; END; $$ LANGUAGE plpgsql"))
        s.execute(sa.text('CREATE TRIGGER inplace_resume_immutable BEFORE UPDATE OR DELETE '
                          'ON scene_inplace_resume_decisions FOR EACH ROW EXECUTE FUNCTION protect_inplace_resume()'))
        for model in s.scalars(select(providers.Catalog)).all(): model.input_limit=64000
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:
                        isinstance(receipt,dict) and receipt.get('transport')=='test')
    calls=[]
    class Transport:
        attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,family,prompt,payload,limit,schema,stream=False):
            calls.append(model)
            self.on_semantic_wire('openai_responses',prompt,payload,schema,{})
            if model=='selected': output={'facts':[]}
            else: output={'findings':[],'summary':'Тест','extraction_coverage':{'status':'PASS','reason':'Тест'},
                'plan_compliance':{'status':'PASS','reason':'Тест','quote':'Рассвет.'},
                'extraction_span_assessments':[{'span_id':'S1','status':'NO_SIGNIFICANT_FACTS',
                    'reason':'Тест','extracted_quotes':[],'omissions':[]}]}
            return Result(json.dumps(output,ensure_ascii=False),'version-'+model,'fixture',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:Transport())
    if stage==4:
        # Test-only local result, model receipts remain explicitly transport=test.
        def synthetic_final(db,project_id,scene_id,revision_id,source,steps,run):
            coverage={'kind':'final_validation','not_run':[],'branch_id':source.get('branch_id'),
                      'source_manifest_hash':literature.manifest_hash(source)}
            report=literature.Validation(id=literature.uid(),project_id=project_id,scene_id=scene_id,
                revision_id=revision_id,status='PASS',coverage=coverage,issues=[])
            db.add(report);db.flush();return literature.validation_json(report)
        monkeypatch.setattr(literature,'final_validate',synthetic_final)
    run_id,scene_id=start_local(client,factory,old_id,project)
    for _ in range(stage): jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='queued' and run.stage==stage,(run.status,run.error,calls)
        prefix=copy.deepcopy(run.steps)
    assert client.post(P+f'/jobs/{run_id}/pause').status_code==200
    if case=='unknown':
        with factory.begin() as s:
            run=s.get(jobs.Run,run_id); run.steps=[*run.steps,{'role':'unknown','status':'unknown_remote_outcome'}]
    elif case=='prior_attempt':
        with factory.begin() as s:
            run=s.get(jobs.Run,run_id)
            scene_stage_evidence._append(s,project,run_id,run.fence+1,'start',{'role':'unknown','stage_index':stage})
    elif case=='checkpoint_exists':
        from bookfactory.scene_pipeline_preflight import SceneLocalCheckpoint
        with factory.begin() as s:
            s.add(SceneLocalCheckpoint(project_id=project,run_id=run_id,stage_index=4,record={},record_hash='f'*64))
    before=list(calls)
    preview=client.get(P+f'/jobs/{run_id}/resume-here')
    assert preview.status_code==200,preview.text
    if case in {'prior_attempt','unknown','checkpoint_exists'}:
        assert not preview.json()['available']
        assert client.post(P+f'/jobs/{run_id}/resume-here/{stage}',headers={'Idempotency-Key':'review-other'}).status_code==409
        assert calls==before
        return
    assert preview.json()['available'],preview.text
    response=client.post(P+f'/jobs/{run_id}/resume-here/{stage}',headers={'Idempotency-Key':'review-other'})
    assert response.status_code==202 and response.json()['id']==run_id,response.text
    if case=='late_stale':
        with factory.begin() as s: s.get(providers.Connection,connection).generation+=1
    elif case=='late_unknown':
        with factory.begin() as s:
            current=s.get(jobs.Run,run_id)
            s.add(jobs.Run(id=literature.uid(),project_id=project,scene_id=scene_id,kind='review',body_hash='f'*64,
                status='failed',error='other',stage=stage,source=current.source,routing=current.routing,
                steps=[{'role':'other','status':'unknown_remote_outcome'}]))
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        if case in {'late_stale','late_unknown'}:
            assert run.status=='paused_stale' and run.stage==stage and run.steps==prefix,(run.status,run.error)
            assert calls==before
            return
        if stage==4:
            assert run.stage==4 and run.status=='succeeded',(run.status,run.error,calls)
            assert run.steps[:stage]==prefix and run.steps[-1]['role']=='final_validate'
        else:
            assert run.stage==stage+1 and run.status=='queued',(run.status,run.error,calls)
            assert run.steps[:stage]==prefix and run.steps[-1]['transport']=='test'
        decision=s.scalar(select(inplace_resume.InplaceResumeDecision).where(inplace_resume.InplaceResumeDecision.run_id==run_id))
        assert decision and decision.stage==stage and decision.snapshot['steps']==prefix
    assert len(calls)==len(before)+(0 if stage==4 else 1)
    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code==200,archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped: saved=Archive.model_validate_json(zipped.read('project.json'))
    validate_archive(saved,allow_original_canon=True)
    if stage==4:
        broken=saved.model_copy(deep=True)
        point=next(h.data['archived_scene_final_checkpoint'] for h in broken.history if h.kind=='scene_final_checkpoint')
        assert point['record']['resume_ref']['method']=='review-final-inplace-v1'
        point['record']['resume_ref']['id']='forged'
        point['record_hash']=literature.manifest_hash(point['record'])
        with pytest.raises(ValueError): validate_archive(broken,allow_original_canon=True)
    forged=saved.model_copy(deep=True)
    entry=next(h.data['archived_scene_inplace_resume'] for h in forged.history if h.kind=='scene_inplace_resume')
    entry['snapshot']['steps'][0]['output']['word_count']+=1
    entry['snapshot']['steps_hash']=literature.manifest_hash(entry['snapshot']['steps'])
    entry['snapshot_hash']=literature.manifest_hash(entry['snapshot'])
    with pytest.raises(ValueError): validate_archive(forged,allow_original_canon=True)
    from test_restore_original_ids import client_for,post_archive
    restored,engine=client_for(tmp_path/f'review-inplace-{stage}.db')
    try:
        result=post_archive(restored,archive.content)
        assert result.status_code==201,result.text
        again=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert again.status_code==200,again.text
        with zipfile.ZipFile(io.BytesIO(again.content)) as zipped: replay=Archive.model_validate_json(zipped.read('project.json'))
        assert any(h.kind=='scene_inplace_resume' for h in replay.history)
    finally:
        restored.close();engine.dispose()


@pytest.mark.parametrize('rotate_connection', [False, True])
def test_review_final_with_unused_model_roles(
    trace_job, monkeypatch, v2_real_migrations, rotate_connection,
):
    from bookfactory import review_final_stage, scene_pipeline_preflight
    from test_scene_pipeline_preflight import start_local

    client, factory, project, connection, old_id, _ = trace_job
    monkeypatch.setattr(scene_stage_evidence, 'ENABLED', True)
    monkeypatch.setattr(review_final_stage, 'ENABLED', True)
    # This shim permits only the explicitly synthetic transport to exercise
    # storage. The production check still requires provider-backed receipts.
    provider_receipt = scene_writer_provenance.provider_receipt
    monkeypatch.setattr(scene_writer_provenance, 'provider_receipt',
                        lambda value: isinstance(value, dict) and value.get('transport') == 'test'
                        and not provider_receipt(value))
    with factory.begin() as s:
        profile = s.scalar(select(providers.Profile).where(providers.Profile.scope == project))
        profile.bindings = {
            **profile.bindings,
            'writer': {'connection_id': connection, 'model': 'new-setting'},
            'editor': {'connection_id': connection, 'model': 'new-setting'},
        }
        for model in s.scalars(select(providers.Catalog)).all():
            model.input_limit = 64000

    calls = []

    class Transport:
        attempt_log = []

        def count_tokens(self, *_):
            return 1

        def generate(self, model, family, prompt, payload, limit, schema, stream=False):
            calls.append(model)
            self.on_semantic_wire('openai_responses', prompt, payload, schema, {})
            if model == 'selected':
                output = {'facts': []}
            else:
                output = {
                    'findings': [], 'summary': 'Пример.',
                    'extraction_coverage': {'status': 'PASS', 'reason': 'Пример.'},
                    'plan_compliance': {'status': 'PASS', 'reason': 'Пример.', 'quote': 'Рассвет.'},
                    'extraction_span_assessments': [{
                        'span_id': 'S1', 'status': 'NO_SIGNIFICANT_FACTS', 'reason': 'Пример.',
                        'extracted_quotes': [], 'omissions': [],
                    }],
                }
            return Result(json.dumps(output, ensure_ascii=False), 'version-' + model, 'fixture', {})

        def close(self):
            pass

    monkeypatch.setattr(jobs, 'adapter', lambda _: Transport())
    run_id, _ = start_local(client, factory, old_id, project)
    for _ in range(4):
        jobs.execute.run(run_id)
    with factory.begin() as s:
        run = s.get(jobs.Run, run_id)
        assert run.status == 'queued' and run.stage == 4, (run.status, run.error)
        assert 'credential_generation' not in run.routing['bindings']['editor']
        if rotate_connection:
            s.get(providers.Connection, connection).generation += 1

    jobs.execute.run(run_id)
    with factory() as s:
        run = s.get(jobs.Run, run_id)
        checkpoint = s.scalar(select(scene_pipeline_preflight.SceneLocalCheckpoint).where(
            scene_pipeline_preflight.SceneLocalCheckpoint.run_id == run_id,
            scene_pipeline_preflight.SceneLocalCheckpoint.stage_index == 4,
        ))
        assert [step['transport'] for step in run.steps[1:4]] == ['test'] * 3
        if rotate_connection:
            assert run.status == 'paused_review' and not checkpoint
            assert run.error == 'Не удалось подтвердить актуальные назначения и подключения проверяющих'
            assert run.steps[-1]['role'] == 'style_reviewer'
        else:
            assert run.steps[-1]['role'] == 'final_validate', (run.status, run.error)
            assert checkpoint and checkpoint.record['result']['id'] == run.steps[-1]['output']['id']
    assert calls == ['selected', 'reviewer', 'reviewer2']
