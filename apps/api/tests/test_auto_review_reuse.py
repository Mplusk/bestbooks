"""Opt-in before extraction, synthetic transport; no provider delivery."""
import json
import copy
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from sqlalchemy import select
import pytest
from bookfactory import jobs, literature, providers, review_reuse, stage_checkpoints
from bookfactory.adapters import Result
from semantic_test_identity import permit_test_identities
from test_job_model_trace import trace_job  # noqa:F401
from test_private_workspace import P, site  # noqa:F401


@pytest.mark.parametrize('case',['match','test_transport','reuse_only_empty','fresh','hidden_unknown','changed_revision','key_conflict','rotated_after_enqueue','builder_mismatch','candidate_mismatch_fresh','google_fallback','match_hidden_unknown','orphan_fresh','orphan_reuse','wire_fresh','match_hidden_unknown_write',pytest.param('concurrent',marks=pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='PostgreSQL required'))])
def test_auto_review_before_extraction_is_explicit_and_idempotent(trace_job,monkeypatch,case):
    client,factory,project,connection_id,old_id,bindings=trace_job
    monkeypatch.setattr(stage_checkpoints,'REVIEW_CHECKPOINTS_AVAILABLE',True)
    monkeypatch.setattr(review_reuse,'REVIEW_REUSE_ENABLED',True)
    permit_test_identities(monkeypatch)
    monkeypatch.setattr(jobs,'reusable_extractor_identity',lambda *_:True)
    deliveries=[]
    class Transport:
        attempt_log=[]
        def count_tokens(self,*_): deliveries.append('count');return 1
        def generate(self,model,family,*args,**kwargs):
            deliveries.append('generate')
            output=({'facts':[]} if model in {'selected','new-setting'} else {'findings':[], 'summary':'ok',
                'extraction_coverage':{'status':'PASS','reason':'ok'},
                'plan_compliance':{'status':'PASS','reason':'ok','quote':'Рассвет.'},
                'extraction_span_assessments':[]})
            return Result(json.dumps(output,ensure_ascii=False),'version-'+model,'fixture',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:Transport())
    if case in {'match','test_transport','key_conflict','rotated_after_enqueue','builder_mismatch','candidate_mismatch_fresh','match_hidden_unknown','orphan_fresh','orphan_reuse','wire_fresh','match_hidden_unknown_write','concurrent'}:
        jobs.execute.run(old_id);jobs.execute.run(old_id)
        with factory.begin() as db:
            old=db.get(jobs.Run,old_id)
            assert old.stage==2 and old.steps[-1]['transport']=='test', (old.status,old.error)
            old.status='succeeded';old.error=None
        if case!='test_transport':
            # Test-only identity simulation; stored response remains transport=test.
            monkeypatch.setattr(stage_checkpoints,'_searchable_transport',lambda value:value=='test')
    else:
        with factory.begin() as db:
            old=db.get(jobs.Run,old_id)
            old.status='failed' if case=='hidden_unknown' else 'cancelled'
            old.error='later-unrelated-error' if case=='hidden_unknown' else None
            if case=='hidden_unknown':
                old.steps=[{'role':'continuity_reviewer','status':'unknown_remote_outcome'}]
    if case in {'orphan_fresh','orphan_reuse','wire_fresh'}:
        from bookfactory import scene_stage_evidence
        with factory.begin() as db:
            old=db.get(jobs.Run,old_id)
            if case=='wire_fresh':
                value={'synthetic':'wire-without-receipt'}
                db.add(scene_stage_evidence.SceneStageEvidence(project_id=project,run_id=old_id,
                    fence=99,kind='wire',data=value,data_hash=literature.manifest_hash(value)))
            else:
                origin=db.scalar(select(stage_checkpoints.StageAttemptPlan).where(
                    stage_checkpoints.StageAttemptPlan.run_id==old_id))
                cloned=copy.deepcopy(origin.plan);cloned['fence']=99
                plan=stage_checkpoints.StageAttemptPlan(id=literature.uid(),project_id=project,
                    run_id=old_id,fence=99,stage_index=1,plan=cloned,plan_hash=literature.manifest_hash(cloned))
                db.add(plan);db.flush()
                dispatch={'method':'review-stage-dispatch-v1','plan_id':plan.id,'plan_hash':plan.plan_hash,
                    'request_hash':cloned['request_hash'],'prompt_hash':cloned['prompt_hash'],'schema_hash':cloned['schema_hash']}
                db.add(stage_checkpoints.StageAttemptDispatch(project_id=project,run_id=old_id,fence=99,
                    plan_id=plan.id,dispatch=dispatch,dispatch_hash=literature.manifest_hash(dispatch)))
    if case in {'match_hidden_unknown','match_hidden_unknown_write'}:
        with factory.begin() as db:
            old=db.get(jobs.Run,old_id)
            db.add(jobs.Run(id=literature.uid(),project_id=project,scene_id=old.scene_id,
                kind='write' if case=='match_hidden_unknown_write' else 'review',
                body_hash='f'*64,status='failed',error='other',stage=2,source=old.source,routing=old.routing,
                steps=[{'role':'style_reviewer','status':'unknown_remote_outcome'}]))
    if case=='candidate_mismatch_fresh':
        with factory.begin() as db:
            db.add(providers.Profile(scope=project,preset='custom',bindings={
                **bindings,'extractor':{'connection_id':connection_id,'model':'new-setting'}}))
    if case=='google_fallback':
        with factory.begin() as db:
            google_id=providers.uid()
            db.add(providers.Connection(id=google_id,provider='gemini',name='synthetic',generation=1))
            db.flush()
            db.add(providers.Catalog(connection_id=google_id,model='google-test',name='test',raw={},methods=[],
                probes={'generateContent/structured':{'result':'supported','generation':1},
                        'resolved/generateContent':'google-test'}))
            db.add(providers.Profile(scope=project,preset='custom',bindings={
                **bindings,'extractor':{'connection_id':google_id,'model':'google-test'}}))
    deliveries.clear()
    with factory() as db:
        old=db.get(jobs.Run,old_id)
        scene=db.get(literature.Scene,old.scene_id)
        body={'project_id':project,'scene_id':scene.id,'kind':'review',
              'expected_book_id':scene.book_id,'expected_revision_id':scene.revision_id,
              'review_cache':'reuse_only' if case in {'match','test_transport','reuse_only_empty','key_conflict','rotated_after_enqueue','builder_mismatch','match_hidden_unknown','match_hidden_unknown_write','orphan_reuse','concurrent'} else 'reuse_or_fresh'}
        before=set(db.scalars(select(jobs.Run.id)))
        origin_validation=old.steps[-1].get('validation_id') if old.steps else None
    if case=='changed_revision': body['expected_revision_id']='not-the-current-version'
    if case=='concurrent':
        barrier=Barrier(2,timeout=10)
        def submit():
            barrier.wait()
            return client.post(P+'/jobs',json=body,headers={'Idempotency-Key':'auto-review'})
        with ThreadPoolExecutor(2) as pool:
            responses=[future.result(timeout=30) for future in [pool.submit(submit),pool.submit(submit)]]
        assert all(response.status_code==202 for response in responses),[response.text for response in responses]
        assert responses[0].json()['id']==responses[1].json()['id']
        result=responses[0]
    else:
        result=client.post(P+'/jobs',json=body,headers={'Idempotency-Key':'auto-review'})
    if case in {'test_transport','reuse_only_empty','hidden_unknown','changed_revision','google_fallback','match_hidden_unknown','orphan_fresh','orphan_reuse','wire_fresh','match_hidden_unknown_write'}:
        assert result.status_code==409,result.text
        with factory() as db: assert set(db.scalars(select(jobs.Run.id)))==before
        assert deliveries==[]
        return
    assert result.status_code==202,result.text
    new_id=result.json()['id']
    repeated=client.post(P+'/jobs',json=body,headers={'Idempotency-Key':'auto-review'})
    assert repeated.status_code==202 and repeated.json()['id']==new_id
    assert deliveries==[]
    with factory() as db:
        run=db.get(jobs.Run,new_id)
        if case in {'fresh','candidate_mismatch_fresh'}:
            assert run.retry_of is None and not run.routing.get('review_reuse')
            assert run.stage==0 and run.steps==[]
        else:
            assert run.retry_of==old_id and run.stage==1 and run.steps[0]['status']=='reused'
            assert run.routing['review_reuse']['origin_run_id']==old_id
            assert db.scalar(select(stage_checkpoints.StageReuseIntent).where(stage_checkpoints.StageReuseIntent.run_id==new_id))
    if case in {'fresh','candidate_mismatch_fresh'}:
        with factory() as db:
            assert not db.scalars(select(stage_checkpoints.StageReuseIntent).where(stage_checkpoints.StageReuseIntent.run_id==new_id)).all()
            assert set(db.scalars(select(jobs.Run.id)))==before | {new_id}
        jobs.execute.run(new_id)
        assert deliveries.count('generate') == 1
        with factory() as db: assert db.get(jobs.Run,new_id).stage == 1
        assert client.post(P+'/jobs',json=body,headers={'Idempotency-Key':'auto-review'}).json()['id']==new_id
        assert deliveries.count('generate') == 1
        return
    if case=='key_conflict':
        assert client.post(P+'/jobs',json={**body,'review_cache':'reuse_or_fresh'},
                           headers={'Idempotency-Key':'auto-review'}).status_code==409
        assert client.post(P+f'/jobs/{old_id}/resume-review-from/1',
                           headers={'Idempotency-Key':'auto-review'}).status_code==409
    if case=='builder_mismatch':
        monkeypatch.setattr(stage_checkpoints,'review_request_contract_hash',lambda:'f'*64)
        jobs.execute.run(new_id)
        with factory() as db:
            run=db.get(jobs.Run,new_id)
            assert run.stage==1 and run.status in {'paused_review','failed','paused_provider'}, (run.status,run.error)
        assert deliveries==[]
        return
    if case=='rotated_after_enqueue':
        with factory.begin() as db:
            run=db.get(jobs.Run,new_id)
            conn_id=run.routing['bindings']['continuity_reviewer']['connection_id']
            db.get(providers.Connection,conn_id).generation+=1
        jobs.execute.run(new_id)
        with factory() as db:
            run=db.get(jobs.Run,new_id)
            assert run.status in {'paused_review','paused_stale'} and run.stage==1,(run.status,run.error)
        assert deliveries==[]
        return
    jobs.execute.run(new_id)
    with factory() as db:
        run=db.get(jobs.Run,new_id)
        assert run.stage==2,(run.status,run.error,run.steps)
        assert run.steps[1]['status']=='reused' and run.steps[1]['transport']=='test'
        assert run.steps[1]['validation_id']!=origin_validation
        assert db.get(literature.Validation,run.steps[1]['validation_id'])
    assert deliveries==[]


def test_scene_wire_requires_matching_receipt_result_and_materialized_step(site,monkeypatch):
    from bookfactory import auto_review_reuse, scene_stage_evidence as evidence
    from test_stage_checkpoints import setup_run
    factory,old_id,_=setup_run(site,monkeypatch)
    results={}
    for variant in ('complete','no_receipt','no_result','not_in_history'):
        with factory.begin() as db:
            old=db.get(jobs.Run,old_id)
            record={'role':'extractor','status':'succeeded','output':{'facts':[]}}
            run=jobs.Run(id=literature.uid(),project_id=old.project_id,scene_id=old.scene_id,kind='review',
                body_hash='e'*64,status='succeeded',stage=1,source=copy.deepcopy(old.source),
                routing=copy.deepcopy(old.routing),steps=[] if variant=='not_in_history' else [record])
            db.add(run);db.flush()
            def add(kind,data):
                row=evidence.SceneStageEvidence(id=literature.uid(),project_id=run.project_id,run_id=run.id,
                    fence=1,kind=kind,data=data,data_hash=literature.manifest_hash(data))
                db.add(row);db.flush();return row
            plan=add('plan',{'role':'extractor'})
            dispatch=add('dispatch',{'plan_id':plan.id,'plan_hash':plan.data_hash})
            wire=add('wire',{'plan_id':plan.id,'plan_hash':plan.data_hash,
                             'dispatch_id':dispatch.id,'dispatch_hash':dispatch.data_hash})
            if variant!='no_receipt':
                receipt=add('receipt',{'plan_id':plan.id,'plan_hash':plan.data_hash,
                    'dispatch_id':dispatch.id,'dispatch_hash':dispatch.data_hash,
                    'wire_id':wire.id,'wire_hash':wire.data_hash})
                if variant!='no_result':
                    add('extract_result',{'plan_id':plan.id,'plan_hash':plan.data_hash,
                        'receipt_id':receipt.id,'receipt_hash':receipt.data_hash,'record':record})
            run_id=run.id
        with factory() as db:
            results[variant]=auto_review_reuse._unresolved_delivery(db,[db.get(jobs.Run,run_id)])
    assert results=={'complete':False,'no_receipt':True,'no_result':True,'not_in_history':True}


def test_completed_writer_wire_is_not_mistaken_for_unknown(site,monkeypatch):
    from bookfactory import auto_review_reuse, scene_stage_evidence as evidence
    from test_stage_checkpoints import setup_run
    factory,old_id,_=setup_run(site,monkeypatch)
    with factory.begin() as db:
        old=db.get(jobs.Run,old_id)
        record={'role':'writer','status':'succeeded','output':'Черновик','result_revision_id':'draft'}
        run=jobs.Run(id=literature.uid(),project_id=old.project_id,scene_id=old.scene_id,kind='write',
            body_hash='c'*64,status='succeeded',stage=1,source=copy.deepcopy(old.source),
            routing=copy.deepcopy(old.routing),steps=[record])
        db.add(run);db.flush()
        def add(kind,data):
            row=evidence.SceneStageEvidence(id=literature.uid(),project_id=run.project_id,run_id=run.id,
                fence=1,kind=kind,data=data,data_hash=literature.manifest_hash(data))
            db.add(row);db.flush();return row
        plan=add('plan',{'role':'writer'})
        dispatch=add('dispatch',{'plan_id':plan.id,'plan_hash':plan.data_hash})
        wire=add('wire',{'plan_id':plan.id,'plan_hash':plan.data_hash,
                         'dispatch_id':dispatch.id,'dispatch_hash':dispatch.data_hash})
        receipt=add('receipt',{'plan_id':plan.id,'plan_hash':plan.data_hash,
            'dispatch_id':dispatch.id,'dispatch_hash':dispatch.data_hash,
            'wire_id':wire.id,'wire_hash':wire.data_hash,'response':{'raw_response':'Черновик'}})
        add('transition',{'plan_id':plan.id,'plan_hash':plan.data_hash,
            'receipt_id':receipt.id,'receipt_hash':receipt.data_hash,'after_revision_id':'draft'})
        run_id=run.id
    with factory() as db:
        assert not auto_review_reuse._unresolved_delivery(db,[db.get(jobs.Run,run_id)])
