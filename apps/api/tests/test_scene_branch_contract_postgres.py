"""Disposable PostgreSQL branch ancestry checks; no provider requests."""
from uuid import uuid4
import io
import json
import zipfile
import pytest
from bookfactory import jobs, literature, scene_branch_contract, scene_pipeline_intent, specialist_source_guard
from bookfactory.branches import Branch, BranchHead
from test_postgres_integration import postgres  # noqa:F401
from test_semantic_source_guard_postgres import seed
from test_style_confirmation_journal_postgres import install
from test_private_workspace import P, site  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401
from test_restore_original_ids import client_for, post_archive


def test_branch_snapshot_tracks_ancestry_parent_and_current_head(postgres,monkeypatch):
    install(postgres,monkeypatch); ids,run_id=seed(postgres)
    monkeypatch.setattr(specialist_source_guard,'ENABLED',True)
    project,_,scene_id=ids[0]
    with postgres.begin() as db:
        root=literature.Revision(id=str(uuid4()),scene_id=scene_id,text='Старая сцена',
                                  sha256=literature.digest('Старая сцена'))
        db.add(root); db.flush()
        draft=literature.Revision(id=str(uuid4()),scene_id=scene_id,parent_id=root.id,text='Черновик',
                                   sha256=literature.digest('Черновик'))
        db.add(draft); db.flush()
        parent=Branch(id=str(uuid4()),project_id=project,title='main',is_main=True,parent_snapshot={})
        db.add(parent); db.flush()
        snapshot={scene_id:{'draft_revision_id':root.id,'accepted_revision_id':root.id}}
        branch=Branch(id=str(uuid4()),project_id=project,title='child',is_main=False,parent_id=parent.id,
                      parent_snapshot=snapshot)
        db.add(branch); db.flush()
        db.add_all([BranchHead(branch_id=parent.id,scene_id=scene_id,draft_revision_id=root.id,accepted_revision_id=root.id),
                    BranchHead(branch_id=branch.id,scene_id=scene_id,draft_revision_id=draft.id,accepted_revision_id=root.id)])
        run=db.get(jobs.Run,run_id); run.source={'branch_id':branch.id,'scene_revision_id':draft.id,
            'project_id':project,'scene_id':scene_id,'text':draft.text}
        run.routing={'scene_pipeline':scene_pipeline_intent.METHOD,'scene_branch_pipeline':scene_branch_contract.METHOD,
                     'sequence':[],'bindings':{}}
        db.flush(); branch_id=branch.id; parent_id=parent.id; draft_id=draft.id; root_id=root.id
    with postgres.begin() as db:
        run=db.get(jobs.Run,run_id); saved=scene_branch_contract.capture(db,run)
        assert scene_branch_contract.current(db,run,saved)
        scene_pipeline_intent.attach(db,run)
        assert scene_pipeline_intent.valid(db,run)
        from bookfactory.portable_scene_pipeline_intent import capture as capture_intent
        intent=db.query(scene_pipeline_intent.ScenePipelineIntent).filter_by(run_id=run_id).one()
        portable=capture_intent(db,intent,run,db.get(literature.Revision,draft_id))
        assert portable['intent']['branch_ancestry']==saved
        revisions={x.id:x for x in db.query(literature.Revision).all()}
        assert scene_branch_contract.verify_archive(saved,revisions)
        with pytest.raises(ValueError):
            scene_branch_contract.verify_archive(saved,{draft_id:revisions[draft_id]})
        damaged={**saved,'initial_ancestry':[dict(x) for x in saved['initial_ancestry']]}
        damaged['initial_ancestry'][0]['sha256']='0'*64
        with pytest.raises(ValueError): scene_branch_contract.verify_archive(damaged,revisions)
    with postgres.begin() as db:
        next_rev=literature.Revision(id=str(uuid4()),scene_id=scene_id,parent_id=draft_id,text='Новый текст',
                                      sha256=literature.digest('Новый текст'))
        db.add(next_rev); db.flush()
        head=db.get(BranchHead,(branch_id,scene_id)); head.draft_revision_id=next_rev.id
        run=db.get(jobs.Run,run_id); run.source={**run.source,'scene_revision_id':next_rev.id,'text':next_rev.text}; db.flush()
        assert scene_branch_contract.current(db,run,saved)
    with postgres.begin() as db:
        head=db.get(BranchHead,(parent_id,scene_id)); head.draft_revision_id=draft_id; db.flush()
        assert not scene_branch_contract.current(db,db.get(jobs.Run,run_id),saved)
        head.draft_revision_id=root_id; db.flush()
        head=db.get(BranchHead,(branch_id,scene_id)); head.accepted_revision_id=draft_id; db.flush()
        assert not scene_branch_contract.current(db,db.get(jobs.Run,run_id),saved)


@pytest.mark.skipif(not __import__('os').getenv('BOOKFACTORY_TEST_POSTGRES'),reason='PostgreSQL required')
def test_branch_intent_http_archive_is_inert_and_preserves_ancestry(trace_job,monkeypatch,tmp_path):
    client,factory,project,_,old_id,_=trace_job
    install(factory,monkeypatch)
    monkeypatch.setattr(specialist_source_guard,'ENABLED',True)
    with factory.begin() as db:
        old=db.get(jobs.Run,old_id); scene=db.get(literature.Scene,old.scene_id)
        parent=db.query(Branch).filter_by(project_id=project,is_main=True).one()
        heads=db.query(BranchHead).filter_by(branch_id=parent.id).all()
        snapshot={h.scene_id:{'draft_revision_id':h.draft_revision_id,'accepted_revision_id':h.accepted_revision_id}
                  for h in heads}
        branch=Branch(id=str(uuid4()),project_id=project,title='synthetic',is_main=False,parent_id=parent.id,
                      parent_snapshot=snapshot,canon_head_id=parent.canon_head_id)
        db.add(branch); db.flush()
        db.add(BranchHead(branch_id=branch.id,scene_id=scene.id,draft_revision_id=scene.revision_id,
                          accepted_revision_id=scene.accepted_revision_id)); db.flush()
        source=jobs.scene_context(db,project,scene.id,branch.id)
        routing={'scene_pipeline':scene_pipeline_intent.METHOD,'scene_branch_pipeline':scene_branch_contract.METHOD,
                 'sequence':[],'bindings':{},'configuration':{}}
        run=jobs.Run(id=str(uuid4()),project_id=project,scene_id=scene.id,kind='review',body_hash='a'*64,
                     status='paused_user',fence=0,stage=0,source=source,routing=routing,steps=[])
        db.add(run); db.flush(); scene_pipeline_intent.attach(db,run); run_id=run.id; branch_id=branch.id
    response=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert response.status_code==200,response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as zipped:
        payload=json.loads(zipped.read('project.json'))
    history=next(h['data']['archived_scene_pipeline_intent'] for h in payload['history']
                 if h['kind']=='scene_pipeline_intent' and h['data']['archived_scene_pipeline_intent']['run_id']==run_id)
    assert history['intent']['branch_ancestry']['branch_id']==branch_id
    restored,engine=client_for(tmp_path/'branch-intent.db')
    try:
        result=post_archive(restored,response.content)
        assert result.status_code==201,result.text
        again=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert again.status_code==200,again.text
        from sqlalchemy.orm import Session
        with Session(engine) as db:
            assert db.get(jobs.Run,run_id) is None
    finally:
        restored.close(); engine.dispose()


@pytest.mark.skipif(not __import__('os').getenv('BOOKFACTORY_TEST_POSTGRES'),reason='PostgreSQL required')
@pytest.mark.parametrize(('fail_after_receipt','followthrough','fail_extract','follow_continuity','fail_continuity','follow_quality'),[(False,False,False,False,False,False),(True,False,False,False,False,False),(False,True,False,False,False,False),(False,True,True,False,False,False),(False,True,False,True,False,False),(False,True,False,True,True,False),(False,True,False,True,False,True)])
def test_branch_writer_receipt_and_draft_are_atomic(trace_job,monkeypatch,tmp_path,fail_after_receipt,followthrough,fail_extract,follow_continuity,fail_continuity,follow_quality):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from fastapi import HTTPException
    from sqlalchemy import select
    from bookfactory import capabilities, permits, providers, scene_stage_evidence as evidence, scene_writer_provenance
    from bookfactory.adapters import Result
    client,factory,project,_,old_id,_=trace_job
    install(factory,monkeypatch)
    monkeypatch.setattr(specialist_source_guard,'ENABLED',True)
    monkeypatch.setattr(evidence,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'ENABLED',True)
    if followthrough:
        # Scoped to this synthetic integration test; never promote fake receipts in production.
        monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:receipt.get('transport')=='test')
    monkeypatch.setattr(jobs,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda *_:nullcontext())
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(specialist_source_guard,'current_binding',lambda *_:True)
    monkeypatch.setattr(capabilities,'observe',lambda *_a,**_k:True)
    connection=SimpleNamespace(id='synthetic',provider='ollama',generation=1)
    monkeypatch.setattr(jobs,'get_binding',lambda *_:(connection,None,'test'))
    with factory() as db:
        book=db.get(literature.Scene,db.get(jobs.Run,old_id).scene_id).book_id
    scene_id=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Новая','text':''}).json()['id']
    with factory.begin() as db:
        scene=db.get(literature.Scene,scene_id)
        parent=db.query(Branch).filter_by(project_id=project,is_main=True).one()
        heads=db.query(BranchHead).filter_by(branch_id=parent.id).all()
        snapshot={h.scene_id:{'draft_revision_id':h.draft_revision_id,'accepted_revision_id':h.accepted_revision_id}
                  for h in heads}
        branch=Branch(id=str(uuid4()),project_id=project,title='synthetic',is_main=False,parent_id=parent.id,
                      parent_snapshot=snapshot,canon_head_id=parent.canon_head_id)
        db.add(branch); db.flush()
        db.add(BranchHead(branch_id=branch.id,scene_id=scene_id,draft_revision_id=scene.revision_id,
                          accepted_revision_id=scene.accepted_revision_id)); db.flush()
        source=jobs.scene_context(db,project,scene_id,branch.id)
        def binding(model):
            return {'provider':'ollama','model':model,'resolved_model':model,'family':'test','fallbacks':[],
                    'input_limit':64000}
        bindings={'writer':binding('glm-5.3'),'extractor':binding('glm-5.3-flash'),
                  'continuity_reviewer':binding('deepseek-v4-pro'),'style_reviewer':binding('kimi-k3.1-pro'),
                  'quality':binding('kimi-k3.1-pro'),'quality_verifier':binding('deepseek-v4-pro')}
        routing={'scene_pipeline':scene_pipeline_intent.METHOD,'scene_branch_pipeline':scene_branch_contract.METHOD,
                 'branch_writer_guard_method':scene_branch_contract.WRITER_FENCE_METHOD,
                 'sequence':['writer','scene_local_preflight','extractor','continuity_reviewer','style_reviewer',
                             'quality','quality_verifier'],'bindings':bindings,'configuration':{},'preset':'custom'}
        if follow_quality:
            from bookfactory.lqe_independent import BLIND_REVIEW_METHOD
            routing['quality_verifier_method']=BLIND_REVIEW_METHOD
        run=jobs.Run(id=str(uuid4()),project_id=project,scene_id=scene_id,kind='write',body_hash='a'*64,
                     status='queued',fence=0,stage=0,source=source,routing=routing,steps=[])
        db.add(run); db.flush(); scene_pipeline_intent.attach(db,run)
        assert scene_pipeline_intent.valid(db,run)
        assert scene_pipeline_intent.valid_stage_cursor(run,run.routing)
        run_id=run.id; branch_id=branch.id; original=scene.revision_id
    calls=[]; phases=[]
    def trace_call(module,name):
        original=getattr(module,name)
        def traced(*args,**kwargs):
            try:
                result=original(*args,**kwargs)
            except Exception as exc:
                phases.append((name,type(exc).__name__,str(exc)))
                raise
            phases.append((name,'ok'))
            return result
        monkeypatch.setattr(module,name,traced)
    for module,name in ((jobs,'call'),(specialist_source_guard,'complete'),(evidence,'receipt_in_transaction'),
                        (literature,'save_ai_draft'),(evidence,'capture_writer_transition')):
        trace_call(module,name)
    original_current=scene_branch_contract.current
    def checked_current(db,run,frozen,*,completing_fence_id=None):
        if completing_fence_id is not None:
            assert not original_current(db,run,frozen,completing_fence_id=str(uuid4()))
        return original_current(db,run,frozen,completing_fence_id=completing_fence_id)
    monkeypatch.setattr(scene_branch_contract,'current',checked_current)
    class Transport:
        attempt_log=[]
        def generate(self,model,family,prompt,payload,limit,schema,stream=False):
            calls.append(model); self.on_semantic_wire('chat_completions',prompt,payload,schema,{'test':True})
            if followthrough and (model in {'glm-5.3-flash','deepseek-v4-pro'} or follow_quality and model=='kimi-k3.1-pro'):
                from sqlalchemy import text
                from sqlalchemy.exc import DBAPIError
                with factory.begin() as probe:
                    with pytest.raises(DBAPIError):
                        with probe.begin_nested():
                            probe.execute(text('UPDATE literature_projects SET title=:v WHERE id=:p'),{'v':'forbidden','p':project})
                    with pytest.raises(DBAPIError):
                        with probe.begin_nested():
                            probe.execute(text('UPDATE provider_connections SET generation=generation+1 WHERE id=(SELECT id FROM provider_connections LIMIT 1)'))
            output=({'facts': []} if model=='glm-5.3-flash' else
                    {'findings': [], 'summary': 'Тест',
                     'plan_compliance': {'status':'PASS','reason':'Тест','quote':'Кот у окна.'},
                     'extraction_coverage': {'status':'PASS','reason':'Тест'}})
            if schema and 'coverage' in schema.get('properties',{}):
                from bookfactory.lqe_metrics import KEYS
                output={'spelling':'CLEAR','punctuation':'CLEAR','contradictions':'CLEAR',
                        'coverage':[{'criterion':k,'status':'CHECKED','quote':'Кот у окна.','reason':'Тест'} for k in KEYS],
                        'findings':[]}
            return Result(json.dumps(output,ensure_ascii=False) if schema else 'Кот у окна.',model,'fixture')
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:Transport())
    if fail_after_receipt:
        def fail_after_saved_receipt(*_a,**_k):
            phases.append(('save_ai_draft','injected'))
            raise HTTPException(409,'synthetic failure')
        monkeypatch.setattr(literature,'save_ai_draft',fail_after_saved_receipt)
    import sys
    previous_trace=sys.gettrace()
    def trace_exception(frame,event,arg):
        if event=='exception' and frame.f_code.co_filename.endswith('jobs.py'):
            kind,exc,_=arg
            if isinstance(exc,Exception):
                phases.append(('jobs-exception',frame.f_lineno,kind.__name__,str(exc)))
        return trace_exception
    sys.settrace(trace_exception)
    try:
        jobs.execute.run(run_id)
    finally:
        sys.settrace(previous_trace)
    with factory() as db:
        run=db.get(jobs.Run,run_id); head=db.get(BranchHead,(branch_id,scene_id))
        guard=db.scalar(select(specialist_source_guard.SpecialistSourceFence).where(
            specialist_source_guard.SpecialistSourceFence.run_id==run_id))
        rows=db.scalars(select(evidence.SceneStageEvidence).where(evidence.SceneStageEvidence.run_id==run_id)).all()
        kinds={row.kind for row in rows}
        from bookfactory.auto_review_reuse import _unresolved_delivery
        assert _unresolved_delivery(db, [run]) is fail_after_receipt
        assert run.status!='paused_stale',(run.error,calls,sorted(kinds),run.steps,phases)
        assert db.get(literature.Scene,scene_id).revision_id==original
        if fail_after_receipt:
            assert run.status=='unknown_remote_outcome' and guard.status=='unknown_remote_outcome',phases
            assert ('receipt_in_transaction','ok') in phases and ('save_ai_draft','injected') in phases,phases
            assert head.draft_revision_id==original and 'receipt' not in kinds and 'transition' not in kinds
        else:
            assert run.status=='queued' and run.stage==1 and guard.status=='completed',(run.error,calls,sorted(kinds),phases)
            assert head.draft_revision_id!=original and {'wire','receipt','transition'}<=kinds
            assert next(row for row in rows if row.kind=='receipt').data['response']['transport']=='test'
    assert calls==['glm-5.3']
    jobs.execute.run(run_id) if fail_after_receipt else None
    assert calls==['glm-5.3']
    from bookfactory import portable_scene_pipeline_intent,portable_scene_stage,portable_scene_preflight
    for module,name in ((portable_scene_pipeline_intent,'capture'),(portable_scene_stage,'capture'),
                        (portable_scene_preflight,'capture')):
        trace_call(module,name)
    import copy
    original_capture=portable_scene_stage.capture
    def capture_with_branch_tamper(rows,intent,revision,after_revision=None,editor_entry=None,
                                   accepted_revision=None,*,verified_author=None):
        bundle=original_capture(rows,intent,revision,after_revision,editor_entry,accepted_revision,
                                verified_author=verified_author)
        if any(e.get('kind')=='transition' for e in bundle['entries']):
            damaged=copy.deepcopy(intent)
            damaged['intent']['branch_ancestry']['branch_id']=str(uuid4())
            with pytest.raises(ValueError):
                portable_scene_stage.verify(bundle,damaged,revision,after_revision,editor_entry,
                                            accepted_revision,verified_author=verified_author)
        return bundle
    monkeypatch.setattr(portable_scene_stage,'capture',capture_with_branch_tamper)
    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code==200,(archive.text,phases)
    restored,engine=client_for(tmp_path/('failed.db' if fail_after_receipt else 'success.db'))
    try:
        response=post_archive(restored,archive.content)
        assert response.status_code==201,response.text
        assert restored.get(P+f'/projects/{project}/archive-export?include_evidence=true').status_code==200
    finally:
        restored.close(); engine.dispose()
    if followthrough:
        jobs.execute.run(run_id)
        with factory() as db:
            local=db.get(jobs.Run,run_id)
            assert local.stage==2 and local.status=='queued',(local.stage,local.status,local.error)
        if fail_extract:
            monkeypatch.setattr(literature,'save_ai_extractions',lambda *_a,**_k:(_ for _ in ()).throw(HTTPException(409,'synthetic extraction failure')))
        jobs.execute.run(run_id)
        with factory() as db:
            extracted=db.get(jobs.Run,run_id)
            guard=db.scalar(select(specialist_source_guard.SpecialistSourceFence).where(
                specialist_source_guard.SpecialistSourceFence.run_id==run_id,
                specialist_source_guard.SpecialistSourceFence.fence==extracted.fence))
            assert guard and guard.status==('unknown_remote_outcome' if fail_extract else 'completed')
            if fail_extract:
                assert extracted.status=='unknown_remote_outcome'
                assert not db.scalar(select(evidence.SceneStageEvidence.id).where(
                    evidence.SceneStageEvidence.run_id==run_id,evidence.SceneStageEvidence.fence==extracted.fence,
                    evidence.SceneStageEvidence.kind=='receipt'))
            else:
                assert extracted.stage==3 and extracted.status=='queued',(extracted.stage,extracted.status,extracted.error)
        assert calls==['glm-5.3','glm-5.3-flash']
        if fail_extract:
            jobs.execute.run(run_id)
            assert calls==['glm-5.3','glm-5.3-flash']
        if follow_continuity:
            if fail_continuity:
                monkeypatch.setattr(literature,'save_ai_review',lambda *_a,**_k:(_ for _ in ()).throw(HTTPException(409,'synthetic review failure')))
            jobs.execute.run(run_id)
            with factory() as db:
                reviewed=db.get(jobs.Run,run_id)
                guard=db.scalar(select(specialist_source_guard.SpecialistSourceFence).where(
                    specialist_source_guard.SpecialistSourceFence.run_id==run_id,
                    specialist_source_guard.SpecialistSourceFence.fence==reviewed.fence))
                assert guard and guard.status==('unknown_remote_outcome' if fail_continuity else 'completed'),(reviewed.status,reviewed.error)
                if fail_continuity:
                    assert reviewed.status=='unknown_remote_outcome'
                    assert not db.scalar(select(evidence.SceneStageEvidence.id).where(
                        evidence.SceneStageEvidence.run_id==run_id,evidence.SceneStageEvidence.fence==reviewed.fence,
                        evidence.SceneStageEvidence.kind=='receipt'))
                else:
                    assert reviewed.stage==4 and reviewed.status=='queued',(reviewed.stage,reviewed.status,reviewed.error)
            assert calls==['glm-5.3','glm-5.3-flash','deepseek-v4-pro']
            if fail_continuity:
                jobs.execute.run(run_id)
                assert len(calls)==3
            if follow_quality:
                for expected_stage in (5,6,7):
                    jobs.execute.run(run_id)
                    with factory() as db:
                        updated=db.get(jobs.Run,run_id)
                        assert updated.stage==expected_stage,(updated.stage,updated.status,updated.error)
                assert calls==['glm-5.3','glm-5.3-flash','deepseek-v4-pro','kimi-k3.1-pro','kimi-k3.1-pro','deepseek-v4-pro']
