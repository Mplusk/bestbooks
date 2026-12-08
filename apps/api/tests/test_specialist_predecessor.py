"""Synthetic transport; tests do not attest real model execution."""
import copy
import io
import json
import os
import zipfile
import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError
from bookfactory import jobs, literature, providers, scene_specialist_provenance as specialist
from bookfactory import scene_stage_evidence as proof, scene_writer_provenance
from bookfactory.adapters import Result
from test_private_workspace import P, site  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401
from test_restore_original_ids import client_for, post_archive
from test_scene_resume import v2_real_migrations  # noqa:F401


@pytest.mark.parametrize('change_in_flight',['none','report','source','resume'])
def test_specialist_requires_current_core_evidence(trace_job,monkeypatch,tmp_path,change_in_flight,request):
    client,factory,project,connection_id,old_id,bindings=trace_job
    resume=change_in_flight=='resume'
    if resume:
        if not os.getenv('BOOKFACTORY_TEST_POSTGRES'):
            pytest.skip('Продолжение специалиста требует PostgreSQL')
        from bookfactory import inplace_resume, scene_resume
        monkeypatch.setattr(scene_resume,'ENABLED',True)
    with factory.begin() as db:
        old=db.get(jobs.Run,old_id); scene=old.scene_id
        db.add(providers.Catalog(connection_id=connection_id,model='ling',name='ling',raw={},methods=[],probes={
            'responses/structured':{'result':'supported','generation':1},'resolved/responses':'version-ling'}))
        db.add(providers.Catalog(connection_id=connection_id,model='aud',name='aud',raw={},methods=[],probes={
            'responses/structured':{'result':'supported','generation':1},'resolved/responses':'version-aud'}))
        db.add(providers.Catalog(connection_id=connection_id,model='writer',name='writer',raw={},methods=[],probes={
            'responses/stream':{'result':'supported','generation':1},'resolved/responses':'version-writer'}))
        # The synthetic models represent a 64k input window. The production
        # conservative 16k fallback is too small for this full test prompt.
        db.flush()
        for item in db.scalars(select(providers.Catalog).where(providers.Catalog.connection_id==connection_id)):
            item.input_limit=64000
        routed=copy.deepcopy(bindings); routed['linguist']={'connection_id':connection_id,'model':'ling'}
        routed['audience_expert']={'connection_id':connection_id,'model':'aud'}
        routed['writer']={'connection_id':connection_id,'model':'writer'}
        db.add(providers.Profile(scope=project,preset='custom',bindings=routed))
    docs=P+f'/projects/{project}/documents'
    for kind in ('style','plan'):
        document=client.post(docs,json={'kind':kind,'title':kind,'content':'Тест'}).json()
        assert client.post(docs+'/'+document['id']+'/approve').status_code==200
    assert client.put(P+f'/projects/{project}/scenes/{scene}/scope',json={'plan_id':document['id']}).status_code==200
    monkeypatch.setattr(proof,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:isinstance(receipt,dict) and receipt.get('transport')=='test')
    monkeypatch.setattr(specialist,'ENABLED',True)
    from bookfactory import specialist_source_guard
    guarded_pg=resume or os.getenv('BOOKFACTORY_TEST_SPECIALIST_GUARD')=='true'
    transport_errors=[]
    if guarded_pg:
        from test_specialist_source_guard_postgres import install
        if resume:
            request.getfixturevalue('v2_real_migrations')
        else:
            install(factory,monkeypatch)
        for name in ('wire','receipt'):
            original=getattr(proof,name)
            def observe(*args,_original=original,_name=name,**kwargs):
                try: return _original(*args,**kwargs)
                except Exception as exc:
                    transport_errors.append((_name,type(exc).__name__,str(exc)))
                    raise
            monkeypatch.setattr(proof,name,observe)
    else:
        # Legacy fixture does not invoke adapter wire hooks.
        monkeypatch.setattr(specialist_source_guard,'required',lambda *_:False)
    class Transport:
        attempt_log=[]
        calls=0
        change_error=None
        def count_tokens(self,*args): return 1
        def generate(self,model,family,*args,**kwargs):
            Transport.calls+=1
            if guarded_pg:
                # Exercise the actual pre-network hook with synthetic data.
                self.on_semantic_wire('openai_responses',args[0],args[1],args[3],{})
            if change_in_flight in {'report','source'} and Transport.calls==6:
                try:
                    with factory() as db:
                        run=db.get(jobs.Run,run_id)
                        if change_in_flight=='report':
                            db.get(literature.Validation,run.steps[2]['validation_id']).coverage={'tampered':True}
                            db.commit()
                        else:
                            literature.update_scene(project,scene,literature.SceneUpdate(text='Другая версия.',
                                expected_revision_id=run.source['scene_revision_id']),db)
                except Exception as exc:
                    Transport.change_error=exc
                    raise
            if Transport.calls>5:
                from bookfactory.lqe_metrics import KEYS
                output={'coverage':[{'criterion':key,'status':'CHECKED','quote':'Рассвет.','reason':'Тест'} for key in KEYS],
                        'findings':[],'spelling':'CLEAR','punctuation':'CLEAR','contradictions':'CLEAR'}
            elif model=='selected': output={'facts':[]}
            elif model=='ling': output={'coverage':{'criterion':'vocabulary','status':'CHECKED','quote':'Рассвет.','reason':'Тест'},
                'checks':[{'name':'spelling','status':'CLEAR'},{'name':'punctuation','status':'CLEAR'}], 'findings':[]}
            elif model=='aud': output={'coverage':{'criterion':'audience','status':'CHECKED','quote':'Рассвет.','reason':'Тест'},
                'checks':[], 'findings':[]}
            else:
                output={'findings':[],'summary':'Тест','extraction_span_assessments':[{'span_id':'S1',
                    'status':'NO_SIGNIFICANT_FACTS','reason':'Тест','extracted_quotes':[],'omissions':[]}]}
                if model=='reviewer': output.update(extraction_coverage={'status':'PASS','reason':'Тест'},
                    plan_compliance={'status':'PASS','reason':'Тест','quote':'Рассвет.'})
            return Result(json.dumps(output,ensure_ascii=False),'version-'+model,'fixture',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:Transport())
    created=client.post(P+'/jobs',json={'project_id':project,'scene_id':scene,'kind':'write',
                        'scene_pipeline':'local-preflight-v1'},headers={'Idempotency-Key':'specialist-core'})
    assert created.status_code==202,created.text
    run_id=created.json()['id']

    def execute(stage):
        if resume and stage:
            path=P+f'/jobs/{run_id}'
            calls=Transport.calls
            assert client.post(path+'/pause').status_code==200
            preview=client.get(path+'/resume-here').json()
            assert preview['available'] and preview['stage_index']==stage,preview
            if stage==4:
                # A start already recorded at this boundary forbids replay.
                with factory() as db:
                    saved=db.get(jobs.Run,run_id)
                    saved.fence+=1
                    proof._append(db,project,run_id,saved.fence,'start',{'stage_index':stage,'role':'linguist'})
                    assert not inplace_resume.current_evidence(db,saved)
                    db.rollback()
            key={'Idempotency-Key':f'specialist-resume-{stage}'}
            resumed=client.post(path+f'/resume-here/{stage}',headers=key)
            assert resumed.status_code==202 and resumed.json()['id']==run_id,resumed.text[:800]
            assert resumed.json()['completed_steps']==stage and Transport.calls==calls
            assert client.post(path+f'/resume-here/{stage}',headers=key).status_code==202
        jobs.execute.run(run_id)

    for stage in range(4): execute(stage)
    with factory() as db:
        run=db.get(jobs.Run,run_id)
        assert run.stage==4 and run.routing['sequence'][4]=='linguist', (run.status,run.error,transport_errors)
        assert specialist.valid_predecessors(db,run,run.fence+1,require_current=True)
    # Execute through the ordinary worker with a synthetic transport. A later
    # specialist or quality node must verify the whole persisted receipt.
    execute(4)
    with factory() as db:
        run=db.get(jobs.Run,run_id)
        assert run.stage==5 and run.status=='queued', (run.status,run.error)
        row=db.scalar(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                            proof.SceneStageEvidence.kind=='special_result'))
        assert row and row.data['record']['transport']=='test'
        assert specialist.valid_predecessors(db,run,run.fence+1,require_current=True)
    execute(5)
    with factory() as db:
        run=db.get(jobs.Run,run_id)
        assert run.stage==6 and run.status=='queued', (run.status,run.error)
        rows=db.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                        proof.SceneStageEvidence.kind=='special_result')).all()
        assert len(rows)==2 and all(row.data['record']['transport']=='test' for row in rows)
        assert specialist.valid_predecessors(db,run,run.fence+1,require_current=True)
    execute(6)
    with factory() as db:
        run=db.get(jobs.Run,run_id)
        if change_in_flight in {'report','source'}:
            expected_status='unknown_remote_outcome' if guarded_pg else 'paused_stale'
            assert run.status==expected_status and run.stage==6, (run.status,run.error,Transport.change_error)
            if guarded_pg:
                assert isinstance(Transport.change_error,DBAPIError) and Transport.change_error.orig.sqlstate=='55000'
                assert jobs.current_run_source(db,run)==run.source
                assert 'tampered' not in db.get(literature.Validation,run.steps[2]['validation_id']).coverage
            assert not any(step.get('role')=='quality' and step.get('status')=='succeeded' for step in run.steps)
            return
        assert run.stage==7 and run.status=='queued', (run.status,run.error,run.steps)
        assert specialist.valid_predecessors(db,run,run.fence+1,require_current=True)
    execute(7)
    with factory() as db:
        run=db.get(jobs.Run,run_id)
        assert any(step.get('role')=='quality_verifier' and step.get('status')=='succeeded' for step in run.steps), (run.status,run.error,run.steps)
    exported=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert exported.status_code==200,exported.text
    from bookfactory.archive_full import Archive, validate_archive
    with zipfile.ZipFile(io.BytesIO(exported.content)) as zipped:
        altered=Archive.model_validate_json(zipped.read('project.json'))
    if resume:
        assert Transport.calls==7
        with factory() as db:
            decisions=db.scalars(select(inplace_resume.InplaceResumeDecision).where(
                inplace_resume.InplaceResumeDecision.run_id==run_id)).all()
            assert sorted(row.stage for row in decisions)==list(range(1,8))
            assert len({row.run_id for row in decisions})==1
        validate_archive(altered,allow_original_canon=True)
        archived=[h.data['archived_scene_inplace_resume'] for h in altered.history if h.kind=='scene_inplace_resume']
        assert sorted(row['stage'] for row in archived)==list(range(1,8))
        crossed=altered.model_copy(deep=True)
        boundary=next(h.data['archived_scene_inplace_resume'] for h in crossed.history
                      if h.kind=='scene_inplace_resume' and h.data['archived_scene_inplace_resume']['stage']==5)
        boundary['fence']+=1
        boundary['snapshot']['fence']=boundary['fence']
        boundary['snapshot_hash']=literature.manifest_hash(boundary['snapshot'])
        with pytest.raises(ValueError, match='границей продолжения'):
            validate_archive(crossed,allow_original_canon=True)
    without_specialist=altered.model_copy(deep=True)
    without_specialist.history=[h for h in without_specialist.history if not (h.kind=='scene_stage_evidence'
        and any(e['kind']=='special_result' for e in h.data['archived_scene_stage_evidence']['entries']))]
    with pytest.raises(ValueError): validate_archive(without_specialist,allow_original_canon=True)
    bundle=next(h.data['archived_scene_stage_evidence'] for h in altered.history if h.kind=='scene_stage_evidence'
                and any(e['kind']=='special_result' for e in h.data['archived_scene_stage_evidence']['entries']))
    bundle['entries']=[entry for entry in bundle['entries'] if entry['kind']!='special_result']
    with pytest.raises(ValueError): validate_archive(altered,allow_original_canon=True)
    restored,engine=client_for(tmp_path/'specialist-full.db')
    try:
        response=post_archive(restored,exported.content)
        assert response.status_code==201,response.text
        assert restored.get(P+f'/projects/{project}/archive-export?include_evidence=true').status_code==200
    finally:
        restored.close(); engine.dispose()
    # Test-only direct SQL simulates missing evidence in a disposable SQLite
    # database. The predicate must fail closed even if history is tampered.
    from sqlalchemy import delete
    if guarded_pg:
        # Migration forbids direct tampering; the exported archive is tested
        # separately above without disabling this production protection.
        with factory() as db:
            with pytest.raises(DBAPIError):
                db.execute(delete(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                           proof.SceneStageEvidence.kind=='special_result'))
            db.rollback()
    else:
        with factory() as db:
            run=db.get(jobs.Run,run_id)
            db.execute(delete(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                       proof.SceneStageEvidence.kind=='special_result'))
            assert not specialist.valid_predecessors(db,run,run.fence+1,require_current=True)
            db.rollback()
    with factory.begin() as db:
        run=db.get(jobs.Run,run_id); report_id=run.steps[2]['validation_id']
        db.get(literature.Validation,report_id).coverage={'tampered':True}
    with factory() as db:
        run=db.get(jobs.Run,run_id)
        assert not specialist.valid_predecessors(db,run,run.fence+1,require_current=True)
