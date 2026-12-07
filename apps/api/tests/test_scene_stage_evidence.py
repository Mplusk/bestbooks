"""Experimental ledger tests use only synthetic payloads and no providers."""
import copy
import hashlib
import io
import json
from types import SimpleNamespace
import zipfile
import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from bookfactory import jobs, literature, scene_pipeline_intent, scene_stage_evidence as proof
from bookfactory.adapters import Result
from test_private_workspace import site  # noqa:F401
from test_private_workspace import P
from test_job_model_trace import trace_job  # noqa:F401
from test_restore_original_ids import client_for, post_archive


def test_evidence_kinds_fit_the_database_column():
    limit=proof.SceneStageEvidence.__table__.c.kind.type.length
    assert all(len(kind)<=limit for kind in proof.KINDS)


def test_same_actual_model_across_providers_is_not_independent():
    plan={'role':'regression_previous','source':{'scene_revision_id':'rev','text':'Текст'},'routing':{},
          'binding':{'provider':'deepseek','model':'same-model'}}
    raw={'role':'regression_previous','provider':'deepseek','model':'same-model','actual_model':'same-model'}
    edit={'record':{'role':'editor','provider':'ollama','model':'same-model','actual_model':'same-model',
                    'candidate':'Правка','labels':{'regression_previous':'A'},
                    'regression':{'status':'PENDING','baseline_revision_id':'rev','previous_revision_id':'rev'}}}
    with pytest.raises(ValueError,match='independent'):
        proof.verify_first_regression(plan,raw,edit,{'role':'regression_previous'})


def seed(trace_job,with_issue=False,create_start=True,scene_id=None,real_config=False,independent=False):
    _,factory,project,_,old_id,_=trace_job
    with factory.begin() as s:
        old=s.get(jobs.Run,old_id)
        selected_scene=scene_id or old.scene_id
        source=jobs.scene_context(s,project,selected_scene)
        binding={'provider':'ollama','model':'synthetic','family':'test','fallbacks':[]}
        reviewer=({'provider':'deepseek','model':'synthetic-critic','family':'test','fallbacks':[]}
                  if with_issue else binding)
        role_bindings={'editor':binding,'regression_previous':reviewer}
        if real_config:
            role_bindings.update({role:reviewer for role in ('extractor','continuity_reviewer','style_reviewer','quality','quality_verifier')})
        if independent:
            role_bindings['quality_verifier']=(binding if independent=='same_editor' else
                {'provider':'deepseek','model':'synthetic-verifier','family':'test','fallbacks':[]})
        from bookfactory import settings
        configuration=(settings.snapshot(s) if real_config else
                       {'policies':{'values':{'lqe_step_percent':100,'lqe_total_percent':100}}} if with_issue else {})
        routing={'scene_pipeline':'local-preflight-v1','sequence':['editor'],
                 'bindings':role_bindings,
                 'configuration':configuration}
        if independent:
            from bookfactory.lqe_independent import BLIND_REVIEW_METHOD
            routing['quality_verifier_method']=BLIND_REVIEW_METHOD
        steps=([{'role':'style_reviewer','status':'succeeded','revision_id':source['scene_revision_id'],
                 'output':{'findings':[{'quote':'свет','message':'Проверить слово',
                                        'suggestion':'Исправить слово','severity':'major','category':'STYLE'}]}}] if with_issue else [])
        run=jobs.Run(id=literature.uid(),project_id=project,scene_id=selected_scene,kind='review',
                     body_hash='1'*64,status='running',fence=1,stage=0,source=source,routing=routing,steps=steps)
        s.add(run); s.flush(); scene_pipeline_intent.attach(s,run)
        if create_start: proof.start_attempt(s,run,1,'editor',binding)
        return run.id,binding


def test_plan_dispatch_and_response_are_separate_append_only_entries(trace_job,monkeypatch):
    _,factory,_,_,_,_=trace_job
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    run_id,binding=seed(trace_job)
    assert proof.ENABLED is False
    proof.prepare(run_id,1,'editor',binding,'payload','prompt',None)
    with pytest.raises(ValueError):
        proof.dispatch(run_id,1,'changed','prompt',None)
    proof.dispatch(run_id,1,'payload','prompt',None)
    hashes=proof._hashes('payload','prompt',None)
    raw={'role':'editor','provider':'ollama','model':'synthetic','transport':'test',
         'actual_model':'synthetic','response_id':'fixture','raw_response':'{}',
         'source_hash':hashes['request_hash'],'prompt_sha256':hashes['prompt_hash'],'schema_sha256':None}
    bad=copy.deepcopy(raw); bad['model']='different'
    with pytest.raises(ValueError): proof.receipt(run_id,1,bad)
    assert proof.receipt(run_id,1,raw)
    with factory() as s:
        rows=s.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id)).all()
        assert {row.kind for row in rows}=={'start','plan','dispatch','receipt'}
        assert all(row.data_hash==literature.manifest_hash(row.data) for row in rows)
        row=next(row for row in rows if row.kind=='receipt')
        row.data_hash='bad'
        with pytest.raises(ValueError,match='immutable'): s.flush()
    with pytest.raises(IntegrityError): proof.receipt(run_id,1,raw)


def test_changed_source_refuses_plan_before_delivery(trace_job,monkeypatch):
    _,factory,_,_,_,_=trace_job
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    run_id,binding=seed(trace_job)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id); run.source={**run.source,'text':'Подмена.'}
    with pytest.raises(ValueError): proof.prepare(run_id,1,'editor',binding,'payload','prompt',None)
    with factory() as s:
        assert {row.kind for row in s.scalars(select(proof.SceneStageEvidence))}=={'start'}


def test_start_rejects_mismatched_accepted_heads_before_any_event(trace_job):
    from bookfactory.branches import BranchHead, main_branch
    _,factory,project,_,_,_=trace_job
    run_id,binding=seed(trace_job,create_start=False)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id); branch=main_branch(s,project)
        s.get(BranchHead,(branch.id,run.scene_id)).accepted_revision_id='wrong-scene'
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        with pytest.raises(ValueError,match='Accepted scene head'):
            proof.start_attempt(s,run,1,'editor',binding)
        assert not list(s.scalars(select(proof.SceneStageEvidence)))


def test_portable_start_rejects_other_run_even_with_recomputed_hash(trace_job):
    from bookfactory.portable_scene_pipeline_intent import capture as capture_intent
    from bookfactory.portable_scene_stage import capture,verify
    _,factory,_,_,_,_=trace_job
    run_id,_=seed(trace_job)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        intent=s.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run_id))
        revision=s.get(literature.Revision,run.source['scene_revision_id'])
        start=s.scalar(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id))
        intent_bundle=capture_intent(s,intent,run,revision)
        bundle=capture([start],intent_bundle,revision)
        forged=copy.deepcopy(bundle)
        forged['run_id']='another-run'
        forged['entries'][0]['run_id']='another-run'
        forged['entries'][0]['data']['run_id']='another-run'
        forged['entries'][0]['data_hash']=literature.manifest_hash(forged['entries'][0]['data'])
        with pytest.raises(ValueError): verify(forged,intent_bundle,revision)


def test_synthetic_receipt_requires_matching_wire_record(trace_job,monkeypatch,tmp_path):
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    run_id,binding=seed(trace_job)
    proof.prepare(run_id,1,'editor',binding,'payload','prompt',None)
    proof.dispatch(run_id,1,'payload','prompt',None)
    hashes=proof._hashes('payload','prompt',None)
    raw={'role':'editor','provider':'ollama','model':'synthetic','transport':'test',
         'actual_model':'synthetic','response_id':'fixture','raw_response':'{}',
         'source_hash':hashes['request_hash'],'prompt_sha256':hashes['prompt_hash'],'schema_sha256':None}
    negative=copy.deepcopy(raw); negative['transport']='provider'
    # This value never persists; it tests the real-transport guard only.
    with pytest.raises(ValueError): proof.receipt(run_id,1,negative)
    with factory() as s:
        plan=s.scalar(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.kind=='plan'))
        builder=plan.data['request_builder_sha256']
    wire={'method':'semantic-provider-input-v1','adapter':'chat_completions','provider':'ollama',
          'requested_model':'synthetic','family':'test','system_sha256':'a'*64,
          'payload_sha256':hashes['request_hash'],'schema_sha256':None,'options_sha256':'b'*64,
          'internal_prompt_sha256':hashes['prompt_hash'],'request_builder_sha256':builder,
          'input_bound_bytes':100,'reserved_output_tokens':10,'effective_input_cap':1000,
          'within_limit':True,'shared_window_state':'unknown'}
    wrong=copy.deepcopy(wire); wrong['requested_model']='different'
    with pytest.raises(ValueError): proof.wire(run_id,1,wrong)
    assert proof.wire(run_id,1,wire)
    assert proof.receipt(run_id,1,raw)
    with factory() as s:
        receipt=s.scalar(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.kind=='receipt'))
        assert receipt.data['response']['transport']=='test'
    response=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert response.status_code==200,response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as z:
        files={name:z.read(name) for name in z.namelist()}
    data=json.loads(files['project.json'])
    package=next(h['data']['archived_scene_stage_evidence'] for h in data['history'] if h['kind']=='scene_stage_evidence')
    wire_row=next(row for row in package['entries'] if row['kind']=='wire')
    assert wire_row['data']['verification']=='unverified_adapter_metadata'
    wire_row['data']['wire']['options_sha256']='c'*64
    wire_row['data_hash']=literature.manifest_hash(wire_row['data'])
    from bookfactory.archive_full import Archive, content_hash
    payload=Archive.model_validate(data).model_dump_json().encode()
    manifest=json.loads(files['manifest.json']); manifest['sha256']=hashlib.sha256(payload).hexdigest()
    manifest['content_sha256']=content_hash(Archive.model_validate(data))
    archive=io.BytesIO()
    with zipfile.ZipFile(archive,'w',zipfile.ZIP_DEFLATED) as z:
        for name,value in files.items(): z.writestr(name,payload if name=='project.json' else json.dumps(manifest).encode() if name=='manifest.json' else value)
    restored,engine=client_for(tmp_path/'bad-wire.db')
    try: assert post_archive(restored,archive.getvalue()).status_code in {400,409,422}
    finally: restored.close(); engine.dispose()


@pytest.mark.parametrize('damage',['unknown_run','foreign_project','same_run_future_fence'])
def test_forged_hash_consistent_plan_cannot_create_wire_or_receipt(trace_job,monkeypatch,damage):
    _,factory,project,_,_,_=trace_job
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    run_id,binding=seed(trace_job)
    proof.prepare(run_id,1,'editor',binding,'payload','prompt',None)
    with factory.begin() as s:
        original=s.scalar(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,proof.SceneStageEvidence.kind=='plan'))
        p=copy.deepcopy(original.data); fake_run='missing-run' if damage=='unknown_run' else run_id
        fake_project='foreign-project' if damage=='foreign_project' else project
        p.update(run_id=fake_run,project_id=fake_project,fence=9)
        forged=proof._append(s,fake_project,fake_run,9,'plan',p)
        proof._append(s,fake_project,fake_run,9,'dispatch',{'method':'scene-stage-dispatch-v1',
            'plan_id':forged.id,'plan_hash':forged.data_hash,'request_hash':p['request_hash'],
            'prompt_hash':p['prompt_hash'],'schema_hash':p['schema_hash']})
    with pytest.raises(ValueError): proof.wire(fake_run,9,{})
    with pytest.raises(ValueError): proof.receipt(fake_run,9,{})
    with factory() as s:
        assert {r.kind for r in s.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==fake_run,
                proof.SceneStageEvidence.fence==9))}=={'plan','dispatch'}


def test_late_valid_response_is_kept_inert_after_fence_advances(trace_job,monkeypatch):
    _,factory,_,_,_,_=trace_job
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    run_id,binding=seed(trace_job)
    proof.prepare(run_id,1,'editor',binding,'payload','prompt',None)
    proof.dispatch(run_id,1,'payload','prompt',None)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id); run.status='unknown_remote_outcome'; run.fence=2
    hashes=proof._hashes('payload','prompt',None)
    raw={'role':'editor','provider':'ollama','model':'synthetic','transport':'test',
         'actual_model':'synthetic','response_id':'fixture','raw_response':'{}',
         'source_hash':hashes['request_hash'],'prompt_sha256':hashes['prompt_hash'],'schema_sha256':None}
    assert proof.receipt(run_id,1,raw)
    with factory() as s:
        assert s.get(jobs.Run,run_id).status=='unknown_remote_outcome'
        assert s.get(jobs.Run,run_id).fence==2


@pytest.mark.parametrize('damage',['project_archived','fence_changed','source_changed'])
def test_wire_rechecks_live_state_after_dispatch(trace_job,monkeypatch,damage):
    _,factory,project,_,_,_=trace_job
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    run_id,binding=seed(trace_job)
    proof.prepare(run_id,1,'editor',binding,'payload','prompt',None)
    proof.dispatch(run_id,1,'payload','prompt',None)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id)
        if damage=='project_archived': s.get(literature.Project,project).status='archived'
        elif damage=='fence_changed': run.fence=2
        else: run.source={**run.source,'text':'Изменено.'}
    with pytest.raises(ValueError,match='source changed before transport'):
        proof.wire(run_id,1,{})
    with factory() as s:
        assert {r.kind for r in s.scalars(select(proof.SceneStageEvidence).where(
            proof.SceneStageEvidence.run_id==run_id))}=={'start','plan','dispatch'}


def test_experimental_scope_records_before_and_after_synthetic_delivery(trace_job,monkeypatch):
    _,factory,_,_,_,_=trace_job
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    monkeypatch.setattr(proof,'ENABLED',True)
    run_id,binding=seed(trace_job)
    with factory() as s: run=s.get(jobs.Run,run_id)
    observations=[]
    class Transport:
        attempt_log=[]
        def generate(self,model,family,*args,**kwargs):
            with factory() as s:
                observations.append({row.kind for row in s.scalars(select(proof.SceneStageEvidence))})
            return Result('{"edits":[]}',model,'fixture')
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _c:Transport())
    with jobs._review_checkpoint_scope(run,1,'editor',binding):
        result=jobs.call(binding,SimpleNamespace(provider='ollama'),'editor',run.source,'',[])
    assert result['output']=={'edits':[]}
    assert observations==[{'start','plan','dispatch'}]
    with factory() as s:
        rows=s.scalars(select(proof.SceneStageEvidence)).all()
        assert {row.kind for row in rows}=={'start','plan','dispatch','receipt'}
        assert next(row for row in rows if row.kind=='receipt').data['response']['transport']=='test'


@pytest.mark.parametrize('fail_receipt',[False,True])
def test_experimental_editor_worker_records_and_keeps_source_guard(trace_job,monkeypatch,fail_receipt):
    from contextlib import nullcontext
    from bookfactory import capabilities, lqe_edits, permits, providers
    _,factory,_,_,_,_=trace_job
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    monkeypatch.setattr(proof,'ENABLED',True)
    run_id,binding=seed(trace_job,create_start=False)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id); run.status='queued'; run.fence=0
    monkeypatch.setattr(jobs,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda *_:nullcontext())
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(capabilities,'observe',lambda *_a,**_k:None)
    monkeypatch.setattr(jobs,'get_binding',lambda *_:(SimpleNamespace(id='synthetic',provider='ollama',generation=1),None,'test'))
    monkeypatch.setattr(lqe_edits,'targets',lambda *_:[])
    monkeypatch.setattr(lqe_edits,'cross_run_repair_reason',lambda *_:None)
    monkeypatch.setattr(lqe_edits,'stage',lambda *_:{'status':'REVIEW','reasons':['synthetic']})
    if fail_receipt:
        def broken_receipt(*_): raise RuntimeError('synthetic persistence failure')
        monkeypatch.setattr(proof,'receipt',broken_receipt)
    class Transport:
        attempt_log=[]
        def generate(self,model,family,*args,**kwargs): return Result('{"edits":[]}',model,'fixture')
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _c:Transport())
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status==('unknown_remote_outcome' if fail_receipt else 'paused_review')
        assert {row.kind for row in s.scalars(select(proof.SceneStageEvidence))}==({'start','plan','dispatch'} if fail_receipt else {'start','plan','dispatch','receipt'}),run.error


@pytest.mark.parametrize('enable_style',[False,True])
@pytest.mark.parametrize('accept_during_call',[False,True])
@pytest.mark.parametrize('mismatch_model',[False,True])
def test_synthetic_writer_transition_is_inert_and_preserves_canon(trace_job,monkeypatch,tmp_path,accept_during_call,mismatch_model,enable_style):
    from contextlib import nullcontext
    from bookfactory import capabilities, permits, providers
    from bookfactory.branches import BranchHead, main_branch
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    monkeypatch.setattr(proof,'ENABLED',True)
    with factory() as s:
        book=s.get(literature.Scene,s.get(jobs.Run,old_id).scene_id).book_id
    created=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Новая','text':''})
    assert created.status_code==201,created.text
    scene_id=created.json()['id']
    with factory.begin() as s:
        source=jobs.scene_context(s,project,scene_id)
        accepted=s.get(literature.Scene,scene_id).accepted_revision_id
        main=main_branch(s,project); head=s.get(BranchHead,(main.id,scene_id))
        before_head_accepted=head.accepted_revision_id
        accepted_facts=set(s.scalars(select(literature.Fact.id).where(literature.Fact.project_id==project,
                                    literature.Fact.status=='accepted')))
        binding={'provider':'ollama','model':'synthetic','family':'test','fallbacks':[]}
        reviewer={'provider':'ollama','model':'synthetic-reviewer','family':'test','fallbacks':[]}
        routing={'scene_pipeline':'local-preflight-v1','sequence':['writer','scene_local_preflight','extractor','continuity_reviewer'],
                 'bindings':{'writer':binding,'extractor':binding,'continuity_reviewer':reviewer,'style_reviewer':reviewer},'configuration':{}}
        if enable_style: routing['sequence'].append('style_reviewer')
        run=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene_id,kind='write',
                     body_hash='2'*64,status='queued',fence=0,stage=0,source=source,routing=routing,steps=[])
        s.add(run); s.flush(); scene_pipeline_intent.attach(s,run); run_id=run.id
    monkeypatch.setattr(jobs,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda *_:nullcontext())
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(capabilities,'observe',lambda *_a,**_k:None)
    monkeypatch.setattr(jobs,'get_binding',lambda *_:(SimpleNamespace(id='synthetic',provider='ollama',generation=1),None,'test'))
    calls=[]
    class Transport:
        attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,family,*args,**kwargs):
            calls.append(model)
            if accept_during_call:
                # Synthetic concurrent author acceptance; never performed on live data.
                with factory.begin() as s:
                    s.get(literature.Scene,scene_id).accepted_revision_id=source['scene_revision_id']
                    s.get(BranchHead,(main.id,scene_id)).accepted_revision_id=source['scene_revision_id']
            output=(json.dumps({'findings':[],'summary':'Тестовая проверка',
                'extraction_coverage':{'status':'PASS','reason':'Тест'},
                'plan_compliance':{'status':'PASS','reason':'Тест','quote':'Тим увидел рассвет.'}},ensure_ascii=False)
                if model=='synthetic-reviewer' and not enable_style or model=='synthetic-reviewer' and len(calls)==3 else json.dumps({'findings':[],'summary':'Проверка стиля'},ensure_ascii=False) if model=='synthetic-reviewer' else json.dumps({'facts':[{'subject':'Тим','predicate':'sees','value':'рассвет',
                'quote':'Тим увидел рассвет.','modality':'narrated_observation'}]},ensure_ascii=False)
                if len(args)>3 and args[3] else 'Тим увидел рассвет.')
            return Result(output,'unexpected-model' if mismatch_model else model,'fixture')
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _c:Transport())
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        if accept_during_call or mismatch_model:
            assert run.status in {'paused_review','paused_stale'}
            assert s.get(literature.Scene,scene_id).revision_id==source['scene_revision_id']
            expected_accepted=source['scene_revision_id'] if accept_during_call else accepted
            assert s.get(literature.Scene,scene_id).accepted_revision_id==expected_accepted
            assert s.get(BranchHead,(main.id,scene_id)).accepted_revision_id==expected_accepted
            assert not any(row.kind=='transition' for row in s.scalars(select(proof.SceneStageEvidence).where(
                proof.SceneStageEvidence.run_id==run_id)))
            return
        assert run.status=='queued' and run.stage==1,(run.status,run.error)
        evidence=s.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id)).all()
        assert {row.kind for row in evidence}=={'start','plan','dispatch','receipt','transition'}
        candidate=next(row.data for row in evidence if row.kind=='transition')
        assert candidate['status']=='unverified_candidate'
        assert candidate['before_revision_id']==source['scene_revision_id']
        assert candidate['after_revision_id']==run.source['scene_revision_id']
        from bookfactory import scene_writer_provenance
        # A fake transport never grants production authority. The isolated test
        # identity shim exercises the verifier without pretending it was a provider.
        assert not scene_writer_provenance.valid_single_writer_transition(s,run)
        with monkeypatch.context() as guards:
            guards.setattr(scene_writer_provenance,'provider_receipt',lambda receipt: receipt.get('transport')=='test')
            assert scene_writer_provenance.valid_single_writer_transition(s,run)
            original_source=run.source
            run.source={**run.source,'text':'Подменённый черновик.'}
            assert not scene_writer_provenance.valid_single_writer_transition(s,run)
            run.source=original_source
        assert s.get(literature.Scene,scene_id).accepted_revision_id==accepted
        assert s.get(BranchHead,(main.id,scene_id)).accepted_revision_id==before_head_accepted
        assert set(s.scalars(select(literature.Fact.id).where(literature.Fact.project_id==project,
                              literature.Fact.status=='accepted')))==accepted_facts
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='paused_stale' and run.stage==1
    # Opt in only within this test. The next local node runs on the proven
    # draft. The next extractor uses only test transport and keeps its receipt.
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id); run.status='queued'; run.error=None
    monkeypatch.setattr(scene_writer_provenance,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda receipt: receipt.get('transport')=='test')
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='queued' and run.stage==2,(run.status,run.error)
        assert run.steps[-1]['role']=='scene_local_preflight' and run.steps[-1]['transport']=='local'
        draft=copy.deepcopy(run.source)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id); run.source={**run.source,'text':'Подменённый текст.'}
    jobs.execute.run(run_id)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='paused_stale' and len(calls)==1
        run.source=draft; run.status='queued'; run.error=None
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.stage==3,(run.status,run.error,run.steps)
        assert run.steps[-1]['role']=='extractor' and run.steps[-1]['transport']=='test'
        extract=s.scalar(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                        proof.SceneStageEvidence.kind=='extract_result'))
        assert extract and len(extract.data['facts'])==1
        assert extract.data['facts'][0]['quote']=='Тим увидел рассвет.'
        from bookfactory import scene_review_provenance
        assert scene_review_provenance.valid_extractor_predecessor(s,run,run.source,3,3,require_current=True)
        assert not scene_review_provenance.valid_extractor_predecessor(s,run,run.source,3,2,require_current=True)
        assert not scene_review_provenance.different_writer_model(s,run,{'model':'synthetic'})
        assert scene_review_provenance.different_writer_model(s,run,{'model':'synthetic-reviewer'})
        fact=s.get(literature.Fact,extract.data['facts'][0]['id']); old_value=fact.value
        fact.value='подмена'
        with s.no_autoflush:
            assert not scene_review_provenance.valid_extractor_predecessor(s,run,run.source,3,3,require_current=True)
            assert scene_review_provenance.valid_extractor_predecessor(s,run,run.source,3,3,require_current=False)
        fact.value=old_value
        with monkeypatch.context() as guards:
            guards.setattr(scene_writer_provenance,'provider_receipt',lambda receipt: receipt.get('transport')=='provider')
            assert not scene_review_provenance.valid_extractor_predecessor(s,run,run.source,3,3,require_current=True)
        plan=s.scalar(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                      proof.SceneStageEvidence.fence==extract.fence,proof.SceneStageEvidence.kind=='plan'))
        receipt=s.scalar(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                         proof.SceneStageEvidence.fence==extract.fence,proof.SceneStageEvidence.kind=='receipt'))
        partial=copy.deepcopy(extract.data['record']); raw=copy.deepcopy(receipt.data['response'])
        raw_output=json.loads(raw['raw_response']); raw_output['facts'][0]['quote']='Не существующая цитата.'
        raw['raw_response']=json.dumps(raw_output,ensure_ascii=False)
        from bookfactory.extraction_quotes import resolve
        parsed=jobs.Extraction.model_validate_json(raw['raw_response']).model_dump()
        partial['output']=resolve(draft['text'],parsed)
        if 'provider_output' in partial: partial['provider_output']=parsed
        partial['extraction']={'ids':[],'rejected':[{'index':0,'reason':'INVALID_OR_AMBIGUOUS_EVIDENCE'}],
                               'status':'INCONCLUSIVE'}
        revision=s.get(literature.Revision,draft['scene_revision_id'])
        assert proof.verify_extractor_result(plan.data,raw,partial,[],revision)
        partial['extraction']['rejected'][0]['index']=9
        with pytest.raises(ValueError): proof.verify_extractor_result(plan.data,raw,partial,[],revision)
        steps=copy.deepcopy(run.steps)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id); poisoned=copy.deepcopy(run.steps)
        poisoned[-1]['output']['facts'][0]['value']='подмена'; run.steps=poisoned
    jobs.execute.run(run_id)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='paused_stale' and len(calls)==2
        run.steps=steps; run.status='queued'; run.error=None
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.stage==4,(run.status,run.error,run.steps)
        result=s.scalar(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                        proof.SceneStageEvidence.kind=='review_result'))
        assert result and result.data['record']['transport']=='test'
        assert result.data['validation']['status']=='INCONCLUSIVE'
        assert s.get(literature.Scene,scene_id).accepted_revision_id==accepted
        assert not any(v.status=='PASS' for v in s.scalars(select(literature.Validation).where(
            literature.Validation.project_id==project,literature.Validation.scene_id==scene_id)))
    if enable_style:
        from bookfactory import scene_review_provenance
        with factory.begin() as s:
            run=s.get(jobs.Run,run_id)
            assert scene_review_provenance.valid_continuity_predecessor(s,run,run.source,4,run.fence+1,require_current=True)
            result=s.scalar(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,proof.SceneStageEvidence.kind=='review_result'))
            validation=s.get(literature.Validation,result.data['validation']['id'])
            validation.status='PASS'
            with s.no_autoflush:
                assert not scene_review_provenance.valid_continuity_predecessor(s,run,run.source,4,run.fence+1,require_current=True)
            validation.status='INCONCLUSIVE'
        with factory.begin() as s:
            run=s.get(jobs.Run,run_id)
            result=s.scalar(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,proof.SceneStageEvidence.kind=='review_result'))
            s.get(literature.Validation,result.data['validation']['id']).status='FAIL'
        jobs.execute.run(run_id)
        with factory.begin() as s:
            run=s.get(jobs.Run,run_id)
            assert run.status=='paused_stale' and len(calls)==3
            result=s.scalar(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,proof.SceneStageEvidence.kind=='review_result'))
            s.get(literature.Validation,result.data['validation']['id']).status='INCONCLUSIVE'
            run.status='queued'; run.error=None
        paused=client.post(P+f'/jobs/{run_id}/pause')
        assert paused.status_code==200,paused.text
        resumed=client.post(P+f'/jobs/{run_id}/resume')
        assert resumed.status_code==200,resumed.text
        assert len(calls)==3
        jobs.execute.run(run_id)
        with factory() as s:
            run=s.get(jobs.Run,run_id)
            assert run.stage==5,(run.status,run.error,run.steps)
            results=s.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,proof.SceneStageEvidence.kind=='review_result')).all()
            assert {x.data['method'] for x in results}=={'scene-continuity-result-v1','scene-style-result-v1'}
            assert all(x.data['record']['transport']=='test' and x.data['validation']['status']=='INCONCLUSIVE' for x in results)
            assert calls==['synthetic','synthetic','synthetic-reviewer','synthetic-reviewer']
    exported=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert exported.status_code==200,exported.text
    with zipfile.ZipFile(io.BytesIO(exported.content)) as z:
        files={name:z.read(name) for name in z.namelist()}
    altered=json.loads(files['project.json'])
    item=next(h['data']['archived_scene_stage_evidence'] for h in altered['history'] if h['kind']=='scene_stage_evidence')
    transition=next(row for row in item['entries'] if row['kind']=='transition')
    transition['data']['after_source']['text']='Подменённый черновик.'
    transition['data_hash']=literature.manifest_hash(transition['data'])
    from bookfactory.archive_full import Archive, content_hash
    payload=Archive.model_validate(altered).model_dump_json().encode()
    manifest=json.loads(files['manifest.json']); manifest['sha256']=hashlib.sha256(payload).hexdigest()
    manifest['content_sha256']=content_hash(Archive.model_validate(altered))
    corrupt=io.BytesIO()
    with zipfile.ZipFile(corrupt,'w',zipfile.ZIP_DEFLATED) as z:
        for name,value in files.items(): z.writestr(name,payload if name=='project.json' else json.dumps(manifest).encode() if name=='manifest.json' else value)
    altered_head=json.loads(files['project.json'])
    head_bundle=next(h['data']['archived_scene_stage_evidence'] for h in altered_head['history'] if h['kind']=='scene_stage_evidence')
    head_transition=next(row for row in head_bundle['entries'] if row['kind']=='transition')
    head_transition['data']['accepted_revision_id']=source['scene_revision_id']
    head_transition['data_hash']=literature.manifest_hash(head_transition['data'])
    head_payload=Archive.model_validate(altered_head).model_dump_json().encode()
    head_manifest=json.loads(files['manifest.json']); head_manifest['sha256']=hashlib.sha256(head_payload).hexdigest()
    head_manifest['content_sha256']=content_hash(Archive.model_validate(altered_head))
    bad_head=io.BytesIO()
    with zipfile.ZipFile(bad_head,'w',zipfile.ZIP_DEFLATED) as z:
        for name,value in files.items(): z.writestr(name,head_payload if name=='project.json' else json.dumps(head_manifest).encode() if name=='manifest.json' else value)
    altered_epoch=json.loads(files['project.json'])
    epoch_bundle=next(h['data']['archived_scene_stage_evidence'] for h in altered_epoch['history'] if h['kind']=='scene_stage_evidence')
    epoch_transition=next(row for row in epoch_bundle['entries'] if row['kind']=='transition')
    epoch_transition['data']['after_source']['editorial_epoch']=987654
    epoch_transition['data_hash']=literature.manifest_hash(epoch_transition['data'])
    epoch_payload=Archive.model_validate(altered_epoch).model_dump_json().encode()
    epoch_manifest=json.loads(files['manifest.json']); epoch_manifest['sha256']=hashlib.sha256(epoch_payload).hexdigest()
    epoch_manifest['content_sha256']=content_hash(Archive.model_validate(altered_epoch))
    bad_epoch=io.BytesIO()
    with zipfile.ZipFile(bad_epoch,'w',zipfile.ZIP_DEFLATED) as z:
        for name,value in files.items(): z.writestr(name,epoch_payload if name=='project.json' else json.dumps(epoch_manifest).encode() if name=='manifest.json' else value)
    no_transition=json.loads(files['project.json'])
    no_transition['history']=[h for h in no_transition['history'] if h['kind']!='scene_stage_evidence'
        or not any(e.get('kind')=='transition' for e in h['data']['archived_scene_stage_evidence']['entries'])]
    missing_payload=Archive.model_validate(no_transition).model_dump_json().encode()
    missing_manifest=json.loads(files['manifest.json']); missing_manifest['sha256']=hashlib.sha256(missing_payload).hexdigest()
    missing_manifest['content_sha256']=content_hash(Archive.model_validate(no_transition))
    missing=io.BytesIO()
    with zipfile.ZipFile(missing,'w',zipfile.ZIP_DEFLATED) as z:
        for name,value in files.items(): z.writestr(name,missing_payload if name=='project.json' else json.dumps(missing_manifest).encode() if name=='manifest.json' else value)
    altered_fact=json.loads(files['project.json'])
    extracted_bundle=next(h['data']['archived_scene_stage_evidence'] for h in altered_fact['history']
        if h['kind']=='scene_stage_evidence' and any(e['kind']=='extract_result' for e in h['data']['archived_scene_stage_evidence']['entries']))
    saved_fact=next(e for e in extracted_bundle['entries'] if e['kind']=='extract_result')['data']['facts'][0]
    next(f for f in altered_fact['facts'] if f['id']==saved_fact['id'])['value']='подмена'
    fact_payload=Archive.model_validate(altered_fact).model_dump_json().encode()
    fact_manifest=json.loads(files['manifest.json']); fact_manifest['sha256']=hashlib.sha256(fact_payload).hexdigest()
    fact_manifest['content_sha256']=content_hash(Archive.model_validate(altered_fact))
    bad_fact=io.BytesIO()
    with zipfile.ZipFile(bad_fact,'w',zipfile.ZIP_DEFLATED) as z:
        for name,value in files.items(): z.writestr(name,fact_payload if name=='project.json' else json.dumps(fact_manifest).encode() if name=='manifest.json' else value)
    omitted=json.loads(files['project.json'])
    omitted_bundle=next(h['data']['archived_scene_stage_evidence'] for h in omitted['history']
        if h['kind']=='scene_stage_evidence' and any(e['kind']=='extract_result' for e in h['data']['archived_scene_stage_evidence']['entries']))
    omitted_bundle['entries']=[e for e in omitted_bundle['entries'] if e['kind']!='extract_result']
    omitted_payload=Archive.model_validate(omitted).model_dump_json().encode()
    omitted_manifest=json.loads(files['manifest.json']); omitted_manifest['sha256']=hashlib.sha256(omitted_payload).hexdigest()
    omitted_manifest['content_sha256']=content_hash(Archive.model_validate(omitted))
    omitted_zip=io.BytesIO()
    with zipfile.ZipFile(omitted_zip,'w',zipfile.ZIP_DEFLATED) as z:
        for name,value in files.items(): z.writestr(name,omitted_payload if name=='project.json' else json.dumps(omitted_manifest).encode() if name=='manifest.json' else value)
    altered_review=json.loads(files['project.json'])
    review_bundle=next(h['data']['archived_scene_stage_evidence'] for h in altered_review['history']
        if h['kind']=='scene_stage_evidence' and any(e['kind']=='review_result' for e in h['data']['archived_scene_stage_evidence']['entries']))
    review_entry=next(e for e in review_bundle['entries'] if e['kind']=='review_result')
    review_entry['data']['validation']['coverage']['summary']='Подмена проверки'
    review_entry['data_hash']=literature.manifest_hash(review_entry['data'])
    review_payload=Archive.model_validate(altered_review).model_dump_json().encode()
    review_manifest=json.loads(files['manifest.json']); review_manifest['sha256']=hashlib.sha256(review_payload).hexdigest()
    review_manifest['content_sha256']=content_hash(Archive.model_validate(altered_review))
    bad_review=io.BytesIO()
    with zipfile.ZipFile(bad_review,'w',zipfile.ZIP_DEFLATED) as z:
        for name,value in files.items(): z.writestr(name,review_payload if name=='project.json' else json.dumps(review_manifest).encode() if name=='manifest.json' else value)
    no_review=json.loads(files['project.json'])
    review_bundle=next(h['data']['archived_scene_stage_evidence'] for h in no_review['history']
        if h['kind']=='scene_stage_evidence' and any(e['kind']=='review_result' for e in h['data']['archived_scene_stage_evidence']['entries']))
    review_bundle['entries']=[e for e in review_bundle['entries'] if e['kind']!='review_result']
    no_review_payload=Archive.model_validate(no_review).model_dump_json().encode()
    no_review_manifest=json.loads(files['manifest.json']); no_review_manifest['sha256']=hashlib.sha256(no_review_payload).hexdigest()
    no_review_manifest['content_sha256']=content_hash(Archive.model_validate(no_review))
    no_review_zip=io.BytesIO()
    with zipfile.ZipFile(no_review_zip,'w',zipfile.ZIP_DEFLATED) as z:
        for name,value in files.items(): z.writestr(name,no_review_payload if name=='project.json' else json.dumps(no_review_manifest).encode() if name=='manifest.json' else value)
    restored,engine=client_for(tmp_path/'writer-transition.db')
    second,engine2=client_for(tmp_path/'writer-transition-second.db')
    try:
        assert post_archive(restored,corrupt.getvalue()).status_code in {400,409,422}
        assert post_archive(restored,bad_head.getvalue()).status_code in {400,409,422}
        assert post_archive(restored,bad_epoch.getvalue()).status_code in {400,409,422}
        assert post_archive(restored,missing.getvalue()).status_code in {400,409,422}
        assert post_archive(restored,bad_fact.getvalue()).status_code in {400,409,422}
        assert post_archive(restored,omitted_zip.getvalue()).status_code in {400,409,422}
        assert post_archive(restored,bad_review.getvalue()).status_code in {400,409,422}
        assert post_archive(restored,no_review_zip.getvalue()).status_code in {400,409,422}
        result=post_archive(restored,exported.content)
        assert result.status_code==201,result.text
        repeat=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert repeat.status_code==200,repeat.text
        assert post_archive(second,repeat.content).status_code==201
        again=second.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert again.status_code==200,again.text
        with zipfile.ZipFile(io.BytesIO(again.content)) as z:
            data=json.loads(z.read('project.json'))
        bundle=next(h['data']['archived_scene_stage_evidence'] for h in data['history'] if h['kind']=='scene_stage_evidence')
        assert next(row for row in bundle['entries'] if row['kind']=='transition')['data']['status']=='unverified_candidate'
        from sqlalchemy.orm import Session
        with Session(engine) as s:
            assert s.scalar(select(jobs.Run.id)) is None
            assert s.scalar(select(proof.SceneStageEvidence.id)) is None
    finally:
        restored.close(); second.close(); engine.dispose(); engine2.dispose()


def test_synthetic_editor_candidate_is_bound_to_reply_and_archived(trace_job,monkeypatch,tmp_path):
    from contextlib import nullcontext
    from bookfactory import capabilities, permits, providers
    client,factory,project,_,_,_=trace_job
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    monkeypatch.setattr(proof,'ENABLED',True)
    run_id,binding=seed(trace_job,with_issue=True,create_start=False)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id); run.status='queued'; run.fence=0
    monkeypatch.setattr(jobs,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda *_:nullcontext())
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(capabilities,'observe',lambda *_a,**_k:None)
    monkeypatch.setattr(jobs,'get_binding',lambda *_:(SimpleNamespace(id='synthetic',provider='ollama',generation=1),None,'test'))
    class Transport:
        attempt_log=[]
        def generate(self,model,family,*args,**kwargs):
            return Result('{"edits":[{"original":"свет","replacement":"цвет"}]}',model,'fixture')
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _c:Transport())
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='queued' and run.stage==1,(run.status,run.error)
        evidence=s.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id)).all()
        assert {row.kind for row in evidence}=={'start','plan','dispatch','receipt','edit_candidate'}
        candidate=next(row.data for row in evidence if row.kind=='edit_candidate')
        assert candidate['status']=='unverified_candidate' and candidate['record']['candidate']=='Расцвет.'
        assert s.get(literature.Scene,run.scene_id).revision_id==run.source['scene_revision_id']
    exported=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert exported.status_code==200,exported.text
    with zipfile.ZipFile(io.BytesIO(exported.content)) as z:
        files={name:z.read(name) for name in z.namelist()}
    data=json.loads(files['project.json'])
    bundle=next(h['data']['archived_scene_stage_evidence'] for h in data['history'] if h['kind']=='scene_stage_evidence')
    item=next(row for row in bundle['entries'] if row['kind']=='edit_candidate')
    item['data']['record']['candidate']='Подменённая версия.'
    item['data_hash']=literature.manifest_hash(item['data'])
    from bookfactory.archive_full import Archive, content_hash
    payload=Archive.model_validate(data).model_dump_json().encode()
    manifest=json.loads(files['manifest.json']); manifest['sha256']=hashlib.sha256(payload).hexdigest()
    manifest['content_sha256']=content_hash(Archive.model_validate(data))
    altered=io.BytesIO()
    with zipfile.ZipFile(altered,'w',zipfile.ZIP_DEFLATED) as z:
        for name,value in files.items(): z.writestr(name,payload if name=='project.json' else json.dumps(manifest).encode() if name=='manifest.json' else value)
    restored,engine=client_for(tmp_path/'editor-candidate.db')
    try:
        assert post_archive(restored,altered.getvalue()).status_code in {400,409,422}
        result=post_archive(restored,exported.content)
        assert result.status_code==201,result.text
        repeat=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert repeat.status_code==200,repeat.text
        with zipfile.ZipFile(io.BytesIO(repeat.content)) as z: final=json.loads(z.read('project.json'))
        proof_bundle=next(h['data']['archived_scene_stage_evidence'] for h in final['history'] if h['kind']=='scene_stage_evidence')
        assert next(row for row in proof_bundle['entries'] if row['kind']=='edit_candidate')['data']['status']=='unverified_candidate'
    finally:
        restored.close(); engine.dispose()


@pytest.mark.parametrize('regression_status',['pass','uncertain','wrong_editor','wrong_regression'])
@pytest.mark.parametrize('same_verifier_as_editor',[False,True])
def test_synthetic_first_regression_transition_stays_inert_and_preserves_canon(trace_job,monkeypatch,tmp_path,regression_status,same_verifier_as_editor):
    from contextlib import nullcontext
    from bookfactory import capabilities, permits, providers
    from bookfactory.branches import BranchHead, main_branch
    from test_lqe_regression import passing_review
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    monkeypatch.setattr(proof,'ENABLED',True)
    with factory() as s:
        book=s.get(literature.Scene,s.get(jobs.Run,old_id).scene_id).book_id
    original='Рассвет. На полке лежало письмо и рядом стоял маленький фонарь.'
    created=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Правка','text':original})
    assert created.status_code==201,created.text
    run_id,_=seed(trace_job,with_issue=True,create_start=False,scene_id=created.json()['id'],real_config=True,
                  independent='same_editor' if same_verifier_as_editor else True)
    edited=original.replace('свет','цвет')
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id); run.status='queued'; run.fence=0
        scene_id=run.scene_id; before=run.source['scene_revision_id']
        accepted=s.get(literature.Scene,scene_id).accepted_revision_id
        branch=main_branch(s,project); head=s.get(BranchHead,(branch.id,scene_id))
        head_accepted=head.accepted_revision_id
        facts=set(s.scalars(select(literature.Fact.id).where(literature.Fact.project_id==project,
                            literature.Fact.status=='accepted')))
    monkeypatch.setattr(jobs,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda *_:nullcontext())
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(capabilities,'observe',lambda *_a,**_k:None)
    monkeypatch.setattr(jobs,'get_binding',lambda _db,b:(SimpleNamespace(id='synthetic',provider=b['provider'],generation=1),None,'test'))
    calls=[]; fail_regression_once=[False]; failed=[]
    class Transport:
        attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,family,instruction,payload,*args,**kwargs):
            if model!='synthetic' and fail_regression_once[0]:
                from bookfactory.adapters import ProviderError
                fail_regression_once[0]=False; failed.append(model)
                raise ProviderError('auth')
            calls.append(model)
            if model=='synthetic':
                result='{"edits":[{"original":"свет","replacement":"цвет"}]}'
            else:
                pair=json.loads(payload)
                if 'versions' in pair:
                    label='A' if pair['versions']['A']==edited else 'B'
                    review=passing_review(pair,label)
                    if regression_status=='uncertain': review['preferred']='uncertain'
                    result=json.dumps(review,ensure_ascii=False)
                elif len(calls)==3:
                    result=json.dumps({'facts':[{'subject':'письмо','predicate':'location','value':'полка',
                        'quote':'На полке лежало письмо','modality':'narrated_observation'}]},ensure_ascii=False)
                elif len(calls) in {6,7}:
                    from bookfactory.lqe_metrics import KEYS
                    result=json.dumps({'coverage':[{'criterion':key,'status':'CHECKED','quote':'На полке лежало письмо','reason':'Тест'} for key in KEYS],
                        'findings':[],'spelling':'CLEAR','punctuation':'CLEAR','contradictions':'CLEAR'},ensure_ascii=False)
                else:
                    result=json.dumps({'findings':[],'summary':'Проверка',
                        'extraction_coverage':{'status':'PASS','reason':'Тест'},
                        'plan_compliance':{'status':'PASS','reason':'Тест','quote':'На полке лежало письмо'}},ensure_ascii=False)
            wrong=(regression_status=='wrong_editor' and model=='synthetic') or (regression_status=='wrong_regression' and model!='synthetic')
            return Result(result,'unexpected-model' if wrong else model,'fixture')
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _c:Transport())
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        if regression_status=='wrong_editor':
            assert run.status=='paused_review' and run.source['scene_revision_id']==before
            assert not any(row.kind=='edit_candidate' for row in s.scalars(select(proof.SceneStageEvidence).where(
                proof.SceneStageEvidence.run_id==run_id)))
            return
        assert run.status=='queued' and run.stage==1,(run.status,run.error)
    if regression_status=='pass' and not same_verifier_as_editor:
        # A pause after editor must not invoke editor a second time. Resume
        # first replays the immutable editor evidence and current scene heads.
        from bookfactory import scene_edit_provenance, scene_writer_provenance
        assert client.post(P+f'/jobs/{run_id}/pause').status_code==200
        with monkeypatch.context() as guards:
            guards.setattr(scene_edit_provenance,'ENABLED',True)
            guards.setattr(scene_writer_provenance,'ENABLED',True)
            guards.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:receipt.get('transport')=='test')
            with factory() as s:
                from sqlalchemy.orm.attributes import set_committed_value
                row=s.get(jobs.Run,run_id)
                candidate=s.scalar(select(proof.SceneStageEvidence).where(
                    proof.SceneStageEvidence.run_id==run_id,proof.SceneStageEvidence.kind=='edit_candidate'))
                assert scene_edit_provenance.valid_editor_before_regression(s,row)
                changed=copy.deepcopy(candidate.data)
                changed['record']['candidate']='Подменённый фрагмент.'
                set_committed_value(candidate,'data',changed)
                set_committed_value(candidate,'data_hash',literature.manifest_hash(changed))
                with s.no_autoflush: assert not scene_edit_provenance.valid_editor_before_regression(s,row)
            with factory.begin() as s:
                row=s.get(literature.Scene,scene_id); row.accepted_revision_id=before
            assert client.post(P+f'/jobs/{run_id}/resume').status_code==409
            with factory.begin() as s: s.get(literature.Scene,scene_id).accepted_revision_id=accepted
            import os
            if os.getenv('BOOKFACTORY_TEST_POSTGRES'):
                from concurrent.futures import ThreadPoolExecutor
                with ThreadPoolExecutor(1) as pool:
                    with factory.begin() as holder:
                        literature.project(holder,project,writable=True)
                        pending=pool.submit(client.post,P+f'/jobs/{run_id}/resume')
                        assert pending.result(timeout=5).status_code==409
            with factory.begin() as s:
                row=s.get(jobs.Run,run_id); saved=copy.deepcopy(row.routing)
                row.routing={**row.routing,'bindings':{**row.routing['bindings'],
                    'regression_previous':{**row.routing['bindings']['regression_previous'],
                        'fallbacks':[{'provider':'gemini','model':'synthetic'}]}}}
            assert client.post(P+f'/jobs/{run_id}/resume').status_code==409
            with factory.begin() as s: s.get(jobs.Run,run_id).routing=saved
            resumed=client.post(P+f'/jobs/{run_id}/resume')
            assert resumed.status_code==200,resumed.text
            assert calls==['synthetic']
            # Even after a successful resume, executor must recheck the
            # editor dependency before any regression network dispatch.
            with monkeypatch.context() as broken:
                broken.setattr(scene_edit_provenance,'valid_editor_before_regression',lambda *_:False)
                jobs.execute.run(run_id)
            with factory.begin() as s:
                run=s.get(jobs.Run,run_id)
                assert run.status=='paused_stale' and run.stage==1 and calls==['synthetic']
                run.status='queued'; run.error=None
            fail_regression_once[0]=True
            jobs.execute.run(run_id)
            with factory() as s:
                run=s.get(jobs.Run,run_id)
                assert run.stage==1 and run.status=='paused_provider' and run.error=='auth'
            resumed=client.post(P+f'/jobs/{run_id}/resume')
            assert resumed.status_code==200,resumed.text
            assert calls==['synthetic'] and len(failed)==1
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        if regression_status in {'uncertain','wrong_regression'}:
            assert run.status=='paused_review' and run.source['scene_revision_id']==before
            assert s.get(literature.Scene,scene_id).revision_id==before
            assert s.get(literature.Scene,scene_id).accepted_revision_id==accepted
            assert not any(row.kind in {'regression','transition'} for row in
                           s.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id)))
            return
        assert run.status=='queued' and run.stage==2,(run.status,run.error)
        rows=s.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id)).all()
        assert {r.kind for r in rows if r.fence==1}=={'start','plan','dispatch','receipt','edit_candidate'}
        successful_fence=3 if regression_status=='pass' and not same_verifier_as_editor else 2
        if successful_fence==3:
            assert {r.kind for r in rows if r.fence==2}=={'start','plan','dispatch'}
        assert {r.kind for r in rows if r.fence==successful_fence}=={'start','plan','dispatch','receipt','regression','transition'}
        transition=next(r.data for r in rows if r.kind=='transition')
        assert transition['status']=='unverified_candidate' and transition['before_revision_id']==before
        assert s.get(literature.Revision,transition['after_revision_id']).text==edited
        assert s.get(literature.Scene,scene_id).revision_id==before
        assert s.get(BranchHead,(branch.id,scene_id)).draft_revision_id==before
        assert s.get(literature.Scene,scene_id).accepted_revision_id==accepted
        assert s.get(BranchHead,(branch.id,scene_id)).accepted_revision_id==head_accepted
        assert set(s.scalars(select(literature.Fact.id).where(literature.Fact.project_id==project,
                              literature.Fact.status=='accepted')))==facts
    jobs.execute.run(run_id)
    with factory() as s:
        assert s.get(jobs.Run,run_id).status=='paused_stale'
    # Opt in to a local preflight and test-labelled extraction only.
    from bookfactory import scene_edit_provenance, scene_writer_provenance
    monkeypatch.setattr(scene_edit_provenance,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda receipt: receipt.get('transport')=='test')
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id); run.status='queued'; run.error=None
        assert scene_edit_provenance.valid_single_edit_transition(s,run)
        candidate=s.scalar(select(proof.SceneStageEvidence).where(
            proof.SceneStageEvidence.run_id==run_id,proof.SceneStageEvidence.kind=='edit_candidate'))
        from sqlalchemy.orm.attributes import set_committed_value
        set_committed_value(candidate,'data',{**candidate.data,'plan_hash':'0'*64})
        with s.no_autoflush:
            assert not scene_edit_provenance.valid_single_edit_transition(s,run)
        s.expire(candidate,['data'])
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.stage==3 and run.status=='queued',(run.stage,run.status,run.error)
        assert run.steps[-1]['role']=='scene_local_preflight' and run.steps[-1]['transport']=='local'
        draft=copy.deepcopy(run.source)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id); run.source={**run.source,'text':'Подменённый черновик.'}
    jobs.execute.run(run_id)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id)
        assert run.stage==3 and run.status=='paused_stale'
        assert not any(step.get('extraction') for step in run.steps)
        run.source=draft; run.status='queued'; run.error=None
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.stage==4 and run.status=='queued',(run.stage,run.status,run.error)
        extraction=s.scalar(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                            proof.SceneStageEvidence.kind=='extract_result'))
        assert extraction and extraction.data['record']['transport']=='test'
        fact_id=extraction.data['facts'][0]['id']
        assert scene_edit_provenance.valid_extraction_predecessor(s,run,run.source,4,run.fence+1,require_current=True)
        assert not scene_edit_provenance.different_editor_model(s,run,{'model':'synthetic'})
    with factory.begin() as s:
        fact=s.get(literature.Fact,fact_id); old_value=fact.value; fact.value='подмена'
    jobs.execute.run(run_id)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id)
        assert run.stage==4 and run.status=='paused_stale' and len(calls)==3
        s.get(literature.Fact,fact_id).value=old_value; run.status='queued'; run.error=None
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.stage==5 and run.status=='queued',(run.stage,run.status,run.error)
        review=s.scalar(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                        proof.SceneStageEvidence.kind=='review_result'))
        assert review and review.data['record']['transport']=='test' and review.data['validation']['status']=='INCONCLUSIVE'
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.stage==6 and run.status=='queued',(run.stage,run.status,run.error)
        results=s.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                        proof.SceneStageEvidence.kind=='review_result')).all()
        assert {r.data['method'] for r in results}=={'scene-continuity-result-v1','scene-style-result-v1'}
        assert all(r.data['record']['transport']=='test' and r.data['validation']['status']=='INCONCLUSIVE' for r in results)
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.stage==7 and run.status=='queued',(run.stage,run.status,run.error)
        result=s.scalar(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                        proof.SceneStageEvidence.kind=='quality_result'))
        assert result and result.data['record']['transport']=='test'
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        if same_verifier_as_editor:
            assert run.stage==7 and run.status=='paused_review' and len(calls)==6
            assert s.get(literature.Scene,scene_id).revision_id==before
            return
        assert run.stage==8 and run.status=='paused_review',(run.stage,run.status,run.error)
        results=s.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                        proof.SceneStageEvidence.kind=='quality_result')).all()
        assert {x.data['method'] for x in results}=={'scene-quality-result-v1','scene-quality-verifier-result-v1'}
        assert all(x.data['record']['transport']=='test' for x in results)
        assert s.get(literature.Scene,scene_id).revision_id==before
        assert s.get(literature.Scene,scene_id).accepted_revision_id==accepted
        assert s.get(BranchHead,(branch.id,scene_id)).accepted_revision_id==head_accepted
        assert set(s.scalars(select(literature.Fact.id).where(literature.Fact.project_id==project,
                              literature.Fact.status=='accepted')))==facts
    exported=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert exported.status_code==200,exported.text
    with zipfile.ZipFile(io.BytesIO(exported.content)) as z:
        files={name:z.read(name) for name in z.namelist()}
    altered=json.loads(files['project.json'])
    all_bundles=[h['data']['archived_scene_stage_evidence'] for h in altered['history'] if h['kind']=='scene_stage_evidence']
    altered_fact=copy.deepcopy(altered)
    altered_quality=copy.deepcopy(altered)
    quality_bundle=next(h['data']['archived_scene_stage_evidence'] for h in altered_quality['history']
                        if h['kind']=='scene_stage_evidence' and any(e['kind']=='quality_result' for e in h['data']['archived_scene_stage_evidence']['entries']))
    quality_entry=next(e for e in quality_bundle['entries'] if e['kind']=='quality_result')
    quality_entry['data']['record']['quality']['score']=101
    quality_entry['data_hash']=literature.manifest_hash(quality_entry['data'])
    from bookfactory.archive_full import Archive, validate_archive
    with pytest.raises(ValueError):
        validate_archive(Archive.model_validate(altered_quality),allow_original_canon=True)
    altered_verifier=copy.deepcopy(altered)
    verifier_bundle=next(h['data']['archived_scene_stage_evidence'] for h in altered_verifier['history']
        if h['kind']=='scene_stage_evidence' and any(e['kind']=='quality_result' and e['data'].get('method')=='scene-quality-verifier-result-v1'
                                                     for e in h['data']['archived_scene_stage_evidence']['entries']))
    verifier_entry=next(e for e in verifier_bundle['entries'] if e['kind']=='quality_result')
    verifier_entry['data']['record']['verification_quality']['score']=101
    verifier_entry['data_hash']=literature.manifest_hash(verifier_entry['data'])
    with pytest.raises(ValueError):
        validate_archive(Archive.model_validate(altered_verifier),allow_original_canon=True)
    fact_bundle=next(h['data']['archived_scene_stage_evidence'] for h in altered_fact['history']
                     if h['kind']=='scene_stage_evidence' and any(e['kind']=='extract_result' for e in h['data']['archived_scene_stage_evidence']['entries']))
    fact_entry=next(e for e in fact_bundle['entries'] if e['kind']=='extract_result')
    fact_entry['data']['facts'][0]['value']='подмена'
    fact_entry['data_hash']=literature.manifest_hash(fact_entry['data'])
    from bookfactory.archive_full import Archive, validate_archive
    with pytest.raises(ValueError):
        validate_archive(Archive.model_validate(altered_fact),allow_original_canon=True)
    group=next(b for b in all_bundles if any(e['kind']=='regression' for e in b['entries']))
    receipt=next(e for e in group['entries'] if e['kind']=='receipt')
    outcome=next(e for e in group['entries'] if e['kind']=='regression')
    transition=next(e for e in group['entries'] if e['kind']=='transition')
    changed=json.loads(receipt['data']['response']['raw_response']); changed['preferred']='uncertain'
    receipt['data']['response']['raw_response']=json.dumps(changed,ensure_ascii=False)
    receipt['data_hash']=literature.manifest_hash(receipt['data'])
    outcome['data']['receipt_hash']=receipt['data_hash']; outcome['data']['record']['output']=changed
    outcome['data_hash']=literature.manifest_hash(outcome['data'])
    transition['data']['regression_hash']=outcome['data_hash']; transition['data_hash']=literature.manifest_hash(transition['data'])
    from bookfactory.archive_full import Archive, content_hash
    payload=Archive.model_validate(altered).model_dump_json().encode()
    manifest=json.loads(files['manifest.json']); manifest['sha256']=hashlib.sha256(payload).hexdigest()
    manifest['content_sha256']=content_hash(Archive.model_validate(altered))
    corrupt=io.BytesIO()
    with zipfile.ZipFile(corrupt,'w',zipfile.ZIP_DEFLATED) as z:
        for name,value in files.items(): z.writestr(name,payload if name=='project.json' else json.dumps(manifest).encode() if name=='manifest.json' else value)
    restored,engine=client_for(tmp_path/'editor-regression.db')
    second,engine2=client_for(tmp_path/'editor-regression-second.db')
    try:
        assert post_archive(restored,corrupt.getvalue()).status_code in {400,409,422}
        result=post_archive(restored,exported.content)
        assert result.status_code==201,result.text
        repeat=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert repeat.status_code==200,repeat.text
        assert post_archive(second,repeat.content).status_code==201
        again=second.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert again.status_code==200,again.text
        with zipfile.ZipFile(io.BytesIO(again.content)) as z: data=json.loads(z.read('project.json'))
        bundles=[h['data']['archived_scene_stage_evidence'] for h in data['history'] if h['kind']=='scene_stage_evidence']
        assert len(bundles)==(8 if regression_status=='pass' and not same_verifier_as_editor else 7)
        if regression_status=='pass' and not same_verifier_as_editor:
            failed_bundle=next(b for b in bundles if b['fence']==2)
            assert {entry['kind'] for entry in failed_bundle['entries']}=={'start','plan','dispatch'}
            successful_bundle=next(b for b in bundles if b['fence']==3)
            assert {entry['kind'] for entry in successful_bundle['entries']}=={
                'start','plan','dispatch','receipt','regression','transition'}
        assert any(row['kind']=='regression' for b in bundles for row in b['entries'])
        assert any(row['kind']=='extract_result' for b in bundles for row in b['entries'])
        assert any(row['kind']=='quality_result' for b in bundles for row in b['entries'])
        from sqlalchemy.orm import Session
        with Session(engine) as s:
            assert s.scalar(select(jobs.Run.id)) is None
            assert s.scalar(select(proof.SceneStageEvidence.id)) is None
    finally:
        restored.close(); second.close(); engine.dispose(); engine2.dispose()


def test_experimental_evidence_roundtrips_inert_and_rejects_tampering(trace_job,monkeypatch,tmp_path):
    client,factory,project,_,_,_=trace_job
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    run_id,binding=seed(trace_job)
    proof.prepare(run_id,1,'editor',binding,'payload','prompt',None)
    proof.dispatch(run_id,1,'payload','prompt',None)
    hashes=proof._hashes('payload','prompt',None)
    proof.receipt(run_id,1,{'role':'editor','provider':'ollama','model':'synthetic','transport':'test',
         'actual_model':'synthetic','response_id':'fixture','raw_response':'{}',
         'source_hash':hashes['request_hash'],'prompt_sha256':hashes['prompt_hash'],'schema_sha256':None})
    assert client.get(P+f'/projects/{project}/archive-export').status_code==409
    response=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert response.status_code==200,response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as z:
        entries={name:z.read(name) for name in z.namelist()}
    data=json.loads(entries['project.json'])
    evidence=[h for h in data['history'] if h['kind']=='scene_stage_evidence']
    assert len(evidence)==1
    bad=copy.deepcopy(data)
    bundle=next(h['data']['archived_scene_stage_evidence'] for h in bad['history'] if h['kind']=='scene_stage_evidence')
    receipt=next(e for e in bundle['entries'] if e['kind']=='receipt')
    receipt['data']['response']['model']='tampered'
    receipt['data_hash']=literature.manifest_hash(receipt['data'])
    from bookfactory.archive_full import Archive
    payload=Archive.model_validate(bad).model_dump_json().encode()
    manifest=json.loads(entries['manifest.json']); manifest['sha256']=hashlib.sha256(payload).hexdigest()
    damaged=io.BytesIO()
    with zipfile.ZipFile(damaged,'w',zipfile.ZIP_DEFLATED) as z:
        for name,value in entries.items(): z.writestr(name,payload if name=='project.json' else json.dumps(manifest).encode() if name=='manifest.json' else value)
    duplicated=copy.deepcopy(data)
    duplicated['history'].append(copy.deepcopy(next(h for h in duplicated['history'] if h['kind']=='scene_stage_evidence')))
    duplicate_payload=Archive.model_validate(duplicated).model_dump_json().encode()
    duplicate_manifest=json.loads(entries['manifest.json']); duplicate_manifest['sha256']=hashlib.sha256(duplicate_payload).hexdigest()
    duplicate_zip=io.BytesIO()
    with zipfile.ZipFile(duplicate_zip,'w',zipfile.ZIP_DEFLATED) as z:
        for name,value in entries.items(): z.writestr(name,duplicate_payload if name=='project.json' else json.dumps(duplicate_manifest).encode() if name=='manifest.json' else value)
    first,engine1=client_for(tmp_path/'proof-first.db'); second,engine2=client_for(tmp_path/'proof-second.db')
    try:
        assert post_archive(first,damaged.getvalue()).status_code in {400,409,422}
        assert post_archive(first,duplicate_zip.getvalue()).status_code in {400,409,422}
        restored=post_archive(first,response.content)
        assert restored.status_code==201,restored.text
        from sqlalchemy.orm import Session
        with Session(engine1) as s:
            assert s.scalar(select(jobs.Run.id)) is None
            assert s.scalar(select(proof.SceneStageEvidence.id)) is None
        repeat=first.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert repeat.status_code==200,repeat.text
        restored2=post_archive(second,repeat.content)
        assert restored2.status_code==201,restored2.text
        repeat2=second.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert repeat2.status_code==200,repeat2.text
        with zipfile.ZipFile(io.BytesIO(repeat2.content)) as z: final=json.loads(z.read('project.json'))
        assert [h for h in final['history'] if h['kind']=='scene_stage_evidence']==evidence
    finally:
        first.close(); second.close(); engine1.dispose(); engine2.dispose()


@pytest.mark.parametrize('phase',['start','plan','dispatch'])
def test_unfinished_delivery_history_is_inert_after_restore(trace_job,monkeypatch,tmp_path,phase):
    client,factory,project,_,_,_=trace_job
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    run_id,binding=seed(trace_job)
    if phase!='start': proof.prepare(run_id,1,'editor',binding,'payload','prompt',None)
    if phase=='dispatch': proof.dispatch(run_id,1,'payload','prompt',None)
    response=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert response.status_code==200,response.text
    restored,engine=client_for(tmp_path/(phase+'.db'))
    try:
        imported=post_archive(restored,response.content)
        assert imported.status_code==201,imported.text
        repeat=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert repeat.status_code==200,repeat.text
        with zipfile.ZipFile(io.BytesIO(repeat.content)) as z:
            data=json.loads(z.read('project.json'))
        bundle=next(h['data']['archived_scene_stage_evidence'] for h in data['history'] if h['kind']=='scene_stage_evidence')
        assert {e['kind'] for e in bundle['entries']}==({'start'} if phase=='start' else {'start','plan'} if phase=='plan' else {'start','plan','dispatch'})
        from sqlalchemy.orm import Session
        with Session(engine) as s:
            assert s.scalar(select(jobs.Run.id)) is None
            assert s.scalar(select(proof.SceneStageEvidence.id)) is None
    finally:
        restored.close(); engine.dispose()


def test_cross_project_evidence_cannot_be_silently_discarded(trace_job):
    client,factory,project,_,_,_=trace_job
    run_id,_=seed(trace_job)
    other=client.post(P+'/projects',json={'title':'Другой проект'}).json()['id']
    with factory.begin() as s:
        proof._append(s,other,run_id,7,'plan',{'invalid':'cross-project'})
    for candidate in (project,other):
        assert client.get(P+f'/projects/{candidate}/archive-export?include_evidence=true').status_code==409


def test_sqlite_migration_blocks_mutation_and_nonempty_downgrade(trace_job,monkeypatch):
    import importlib.util
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    _,factory,_,_,_,_=trace_job
    engine=factory.kw['bind']
    if engine.dialect.name!='sqlite': pytest.skip('SQLite-specific')
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0062_scene_stage_evidence.py'
    spec=importlib.util.spec_from_file_location('scene_stage_evidence_migration_test',path)
    migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    with engine.begin() as connection:
        proof.SceneStageEvidence.__table__.drop(connection)
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(connection)))
        migration.upgrade()
    with factory.begin() as s:
        proof._append(s,'project','run',1,'plan',{'example':'test'})
    for sql in ("UPDATE scene_stage_evidence SET data_hash='tampered'",'DELETE FROM scene_stage_evidence'):
        with pytest.raises(DBAPIError):
            with engine.begin() as connection: connection.execute(text(sql))
    with engine.begin() as connection:
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(connection)))
        with pytest.raises(RuntimeError,match='Cannot discard'):
            migration.downgrade()
