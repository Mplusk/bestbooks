"""Disposable PostgreSQL evidence replay; no real providers are contacted."""
import json
import os
from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4
import pytest
from bookfactory import (jobs, literature, capabilities, permits, providers, lqe_specialists,
    scene_branch_contract, scene_branch_specialist_provenance as branch_proof,
    scene_pipeline_intent, scene_specialist_provenance, scene_stage_evidence as evidence,
    scene_writer_provenance, specialist_source_guard)
from bookfactory.adapters import Result
from bookfactory.branches import Branch, BranchHead
from test_private_workspace import P, site  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401
from test_style_confirmation_journal_postgres import install


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='PostgreSQL required')
@pytest.mark.parametrize('mode',['complete','failure','cancel','race'])
def test_read_only_specialist_replay_against_real_stage_rows(trace_job,monkeypatch,tmp_path,mode):
    client,factory,project,_,old_id,_=trace_job
    install(factory,monkeypatch)
    for module in (specialist_source_guard,evidence,scene_writer_provenance,scene_specialist_provenance,branch_proof):
        monkeypatch.setattr(module,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda raw:isinstance(raw,dict) and raw.get('transport')=='test')
    monkeypatch.setattr(specialist_source_guard,'current_binding',lambda *_:True)
    monkeypatch.setattr(jobs,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda *_:nullcontext())
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(capabilities,'observe',lambda *_a,**_k:True)
    monkeypatch.setattr(jobs,'get_binding',lambda _db,binding:(
        SimpleNamespace(id='synthetic',provider=binding['provider'],generation=1),None,'test'))
    with factory() as db:
        book=db.get(literature.Scene,db.get(jobs.Run,old_id).scene_id).book_id
    scene_id=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Тест','text':''}).json()['id']
    with factory.begin() as db:
        parent=db.query(Branch).filter_by(project_id=project,is_main=True).one()
        heads=db.query(BranchHead).filter_by(branch_id=parent.id).all()
        snapshot={h.scene_id:{'draft_revision_id':h.draft_revision_id,'accepted_revision_id':h.accepted_revision_id} for h in heads}
        branch=Branch(id=str(uuid4()),project_id=project,title='synthetic',is_main=False,parent_id=parent.id,
                      parent_snapshot=snapshot,canon_head_id=parent.canon_head_id)
        db.add(branch); db.flush()
        scene=db.get(literature.Scene,scene_id)
        db.add(BranchHead(branch_id=branch.id,scene_id=scene_id,draft_revision_id=scene.revision_id,
                          accepted_revision_id=scene.accepted_revision_id)); db.flush()
        source=jobs.scene_context(db,project,scene_id,branch.id)
        def binding(model,provider='ollama'):
            return {'provider':provider,'model':model,'resolved_model':model,'family':'test',
                    'fallbacks':[],'input_limit':64000}
        bindings={'writer':binding('author'),'extractor':binding('extractor'),
                  'continuity_reviewer':binding('continuity'),'style_reviewer':binding('style'),
                  'plot_expert':binding('plot','deepseek'),'linguist':binding('linguist','deepseek'),
                  'literary_critic':binding('critic','deepseek'),'quality':binding('critic','deepseek'),
                  'quality_verifier':binding('continuity')}
        from bookfactory.lqe_independent import BLIND_REVIEW_METHOD
        routing={'scene_pipeline':scene_pipeline_intent.METHOD,'scene_branch_pipeline':scene_branch_contract.METHOD,
                 'branch_writer_guard_method':scene_branch_contract.WRITER_FENCE_METHOD,
                 'sequence':['writer','scene_local_preflight','extractor','continuity_reviewer','style_reviewer',
                             'plot_expert','linguist','quality','quality_verifier'],
                 'bindings':bindings,'configuration':{},'preset':'custom','quality_verifier_method':BLIND_REVIEW_METHOD,
                 'specialists':lqe_specialists.contract(bindings,jobs.strict_schema)}
        run=jobs.Run(id=str(uuid4()),project_id=project,scene_id=scene_id,kind='write',body_hash='a'*64,
                     status='queued',fence=0,stage=0,source=source,routing=routing,steps=[])
        db.add(run); db.flush(); scene_pipeline_intent.attach(db,run); run_id=run.id
    calls=[]; denied=[]
    class Transport:
        attempt_log=[]
        def generate(self,model,family,prompt,payload,limit,schema,stream=False):
            calls.append(model)
            self.on_semantic_wire('chat_completions',prompt,payload,schema,{'test':True})
            if model=='plot' and mode=='cancel':
                with factory.begin() as db: db.get(jobs.Run,run_id).status='cancel_requested'
            if model=='plot' and mode=='race':
                from sqlalchemy import text
                from sqlalchemy.exc import DBAPIError
                with factory.begin() as db:
                    for statement in ('UPDATE literature_projects SET title=title WHERE id=:id',
                                      'UPDATE provider_connections SET generation=generation+1 WHERE id=(SELECT id FROM provider_connections LIMIT 1)'):
                        try:
                            with db.begin_nested(): db.execute(text(statement),{'id':project})
                        except DBAPIError: denied.append(statement)
            if stream: output='Кот у окна.'
            elif model=='extractor': output=json.dumps({'facts':[]})
            elif model in ('plot','linguist'):
                output=json.dumps({'coverage':{'criterion':'plot' if model=='plot' else 'vocabulary',
                    'status':'CHECKED','quote':'Кот у окна.','reason':'Тест'},
                    'checks':[{'name':'contradictions','status':'CLEAR'}] if model=='plot' else [
                        {'name':'spelling','status':'CLEAR'},{'name':'punctuation','status':'CLEAR'}],
                    'findings':[]},ensure_ascii=False)
            elif model=='critic' or (model=='continuity' and schema and 'coverage' in schema.get('properties',{})):
                from bookfactory.lqe_metrics import KEYS
                output=json.dumps({'coverage':[{'criterion':k,'status':'CHECKED','quote':'Кот у окна.','reason':'Тест'}
                    for k in KEYS], 'findings':[], 'spelling':'CLEAR','punctuation':'CLEAR','contradictions':'CLEAR'},ensure_ascii=False)
            else:
                output=json.dumps({'findings':[],'summary':'Тест',
                    'plan_compliance':{'status':'PASS','reason':'Тест','quote':'Кот у окна.'},
                    'extraction_coverage':{'status':'PASS','reason':'Тест'}},ensure_ascii=False)
            return Result(output,model,'fixture')
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:Transport())
    # Public entry remains fail-closed and all response transports remain test.
    import sys
    phases=[]
    def run_with_trace():
        previous=sys.gettrace()
        def trace(frame,event,arg):
            if event=='exception' and frame.f_code.co_filename.endswith(
                    ('jobs.py','scene_branch_specialist_provenance.py','portable_scene_stage.py')):
                kind,exc,_=arg
                if isinstance(exc,Exception): phases.append((frame.f_code.co_name,frame.f_lineno,kind.__name__,str(exc)))
            return trace
        sys.settrace(trace)
        try: jobs.execute.run(run_id)
        finally: sys.settrace(previous)
    for _ in range(5): jobs.execute.run(run_id)
    with factory() as db:
        run=db.get(jobs.Run,run_id)
        assert run.stage==5 and run.status=='queued',(run.status,run.error,run.stage)
        assert branch_proof.valid_predecessors(db,run,run.fence+1,require_current=True)
    if mode=='failure':
        monkeypatch.setattr(evidence,'capture_specialist_result',lambda *_a,**_k:(_ for _ in ()).throw(ValueError('synthetic rollback')))
    run_with_trace()
    if mode in ('failure','cancel'):
        from sqlalchemy import select
        with factory() as db:
            run=db.get(jobs.Run,run_id)
            assert run.status=='unknown_remote_outcome' and run.stage==5,(run.status,run.error,phases[-12:])
            assert not db.scalar(select(evidence.SceneStageEvidence.id).where(evidence.SceneStageEvidence.run_id==run_id,
                evidence.SceneStageEvidence.fence==run.fence,evidence.SceneStageEvidence.kind=='receipt'))
        jobs.execute.run(run_id)
        assert calls.count('plot')==1
        # Unknown remote outcomes must survive export and restore as inert history.
        unknown_archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert unknown_archive.status_code==200,unknown_archive.text
        from test_restore_original_ids import client_for,post_archive
        restored,engine=client_for(tmp_path/f'unknown-{mode}.db')
        try:
            response=post_archive(restored,unknown_archive.content)
            assert response.status_code==201,response.text
            replay=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
            assert replay.status_code==200,replay.text
            assert calls.count('plot')==1
        finally:
            restored.close(); engine.dispose()
        return
    if mode=='race': assert len(denied)==2,denied
    with factory() as db:
        run=db.get(jobs.Run,run_id)
        assert run.stage==6 and run.status=='queued',(run.status,run.error,run.stage,phases[-12:])
        assert branch_proof.valid_predecessors(db,run,run.fence+1,require_current=True)
        assert run.steps[-1]['role']=='plot_expert' and run.steps[-1]['transport']=='test'
    run_with_trace()
    with factory() as db:
        run=db.get(jobs.Run,run_id)
        assert run.stage==7 and run.status=='queued',(run.status,run.error,run.stage,phases[-12:])
        assert branch_proof.valid_predecessors(db,run,run.fence+1,require_current=True)
        assert run.steps[-1]['role']=='linguist' and run.steps[-1]['transport']=='test'
    for expected in (8,9):
        run_with_trace()
        with factory() as db:
            run=db.get(jobs.Run,run_id)
            assert run.stage==expected,(run.status,run.error,run.stage,phases[-12:])
    import threading
    archive_exceptions=[]
    def archive_trace(frame,event,arg):
        if event=='exception' and frame.f_code.co_filename.endswith(('archive_full.py','portable_scene_stage.py')):
            kind,exc,_=arg
            if isinstance(exc,Exception): archive_exceptions.append((frame.f_code.co_name,frame.f_lineno,kind.__name__,str(exc)))
        return archive_trace
    previous_thread_trace=threading.gettrace()
    threading.settrace(archive_trace)
    try:
        archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    finally:
        threading.settrace(previous_thread_trace)
    assert archive.status_code==200,(archive.text,archive_exceptions[-30:])
    from bookfactory.archive_full import Archive,validate_archive
    import io,zipfile
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        saved=Archive.model_validate_json(zipped.read('project.json'))
    missing=saved.model_copy(deep=True)
    missing.history=[h for h in missing.history if not (h.kind=='scene_stage_evidence' and
        any(e.get('kind')=='special_result' for e in h.data['archived_scene_stage_evidence']['entries']))]
    with pytest.raises(ValueError): validate_archive(missing,allow_original_canon=True)
    from test_restore_original_ids import client_for,post_archive
    restored,engine=client_for(tmp_path/'branch-specialists.db')
    try:
        response=post_archive(restored,archive.content)
        assert response.status_code==201,response.text
        assert restored.get(P+f'/projects/{project}/archive-export?include_evidence=true').status_code==200
    finally:
        restored.close(); engine.dispose()
