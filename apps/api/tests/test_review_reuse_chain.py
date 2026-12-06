"""Synthetic review chain archive; no external model or Google API."""
import copy
import hashlib
import io
import json
import zipfile
import pytest
from sqlalchemy import select, update
from bookfactory import jobs, literature, review_reuse, review_reuse_chain, stage_checkpoints
from bookfactory.adapters import Result
from semantic_test_identity import permit_test_identities
from test_job_model_trace import trace_job  # noqa:F401
from test_private_workspace import P, site  # noqa:F401
from test_restore_original_ids import client_for, post_archive


def test_chain_migration_prevents_mutation_and_nonempty_downgrade(trace_job,monkeypatch):
    import importlib.util
    from pathlib import Path
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    _,factory,project,_,old_id,_=trace_job
    engine=factory.kw['bind']
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0064_review_reuse_chain.py'
    spec=importlib.util.spec_from_file_location('reuse_chain_migration_test',path)
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    with engine.begin() as connection:
        stage_checkpoints.StageReuseChainIntent.__table__.drop(connection)
        monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(connection)))
        module.upgrade()
    plan_id, parent_id, chain_id=(literature.uid() for _ in range(3))
    with factory.begin() as s:
        s.add(stage_checkpoints.StageAttemptPlan(id=plan_id,project_id=project,run_id=old_id,
              stage_index=1,fence=1,plan={},plan_hash='0'*64)); s.flush()
        s.add(stage_checkpoints.StageReuseIntent(id=parent_id,project_id=project,run_id=old_id,
              origin_run_id=old_id,plan_id=plan_id,stage_index=1,intent={},intent_hash='0'*64)); s.flush()
        s.add(stage_checkpoints.StageReuseChainIntent(id=chain_id,project_id=project,run_id=old_id,
              parent_intent_id=parent_id,plan_id=plan_id,stage_index=2,intent={},intent_hash='0'*64))
    for sql in ("UPDATE stage_reuse_chain_intents SET intent_hash='broken'",'DELETE FROM stage_reuse_chain_intents'):
        with pytest.raises(DBAPIError):
            with engine.begin() as connection: connection.execute(text(sql))
    with engine.begin() as connection:
        monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(connection)))
        with pytest.raises(RuntimeError,match='Cannot discard'):
            module.downgrade()


def test_chain_intent_archive_is_inert_and_tamper_evident(trace_job,monkeypatch,tmp_path):
    client,factory,project,_,old_id,_ = trace_job
    monkeypatch.setattr(stage_checkpoints,'REVIEW_CHECKPOINTS_AVAILABLE',True)
    monkeypatch.setattr(review_reuse,'REVIEW_REUSE_ENABLED',True)
    monkeypatch.setattr(review_reuse_chain,'ENABLED',True)
    monkeypatch.setattr(jobs,'reusable_extractor_identity',lambda *_:True)
    permit_test_identities(monkeypatch)
    deliveries=[]
    class TestAdapter:
        attempt_log=[]
        def count_tokens(self,*_): deliveries.append('count'); return 1
        def generate(self,model,family,*args,**kwargs):
            deliveries.append('generate')
            data={'facts':[]} if model=='selected' else {
                'findings':[],'summary':'test','extraction_coverage':{'status':'PASS','reason':'test'},
                'plan_compliance':{'status':'PASS','reason':'test','quote':'Рассвет.'},'extraction_span_assessments':[]}
            return Result(json.dumps(data),'version-'+model,'synthetic',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:TestAdapter())
    for _ in range(3): jobs.execute.run(old_id)
    with factory.begin() as s:
        old=s.get(jobs.Run,old_id)
        assert old.stage==3 and old.steps[1]['transport']=='test' and old.steps[2]['transport']=='test'
        old.status='succeeded'; old.error=None
        plan=s.scalar(select(stage_checkpoints.StageAttemptPlan).where(
            stage_checkpoints.StageAttemptPlan.run_id==old_id,stage_checkpoints.StageAttemptPlan.stage_index==2))
        plan_id=plan.id
    deliveries.clear()
    with monkeypatch.context() as guards:
        guards.setattr(review_reuse_chain,'ENABLED',False)
        disabled=client.post(P+f'/jobs/{old_id}/resume-review-from/2',headers={'Idempotency-Key':'disabled-chain'})
        assert disabled.status_code==409
    assert not deliveries
    info=client.get(P+f'/jobs/{old_id}/stage-checkpoints').json()
    assert info['resume_enabled'] is True and info['style_resume_enabled'] is True
    style_candidate=next(item for item in info['checkpoints'] if item['stage_index']==2)
    assert style_candidate['resume_candidate'] is True and style_candidate['reusable'] is None
    with factory() as s:
        before_runs=set(s.scalars(select(jobs.Run.id)))
        before_events=set(s.scalars(select(jobs.Event.id)))
        before_intents=set(s.scalars(select(stage_checkpoints.StageReuseIntent.id)))
    with monkeypatch.context() as guards:
        def reject_after_run(*_args,**_kwargs): raise ValueError('synthetic attach failure')
        guards.setattr(review_reuse_chain,'attach',reject_after_run)
        failed=client.post(P+f'/jobs/{old_id}/resume-review-from/2',headers={'Idempotency-Key':'abort-chain'})
        assert failed.status_code==409
    with factory() as s:
        assert set(s.scalars(select(jobs.Run.id)))==before_runs
        assert set(s.scalars(select(jobs.Event.id)))==before_events
        assert set(s.scalars(select(stage_checkpoints.StageReuseIntent.id)))==before_intents
        assert not s.scalar(select(stage_checkpoints.StageReuseChainIntent.id))
    assert not deliveries
    diagnostics=[]
    original_attach=review_reuse_chain.attach
    def traced_attach(*args,**kwargs):
        try: return original_attach(*args,**kwargs)
        except Exception as exc:
            diagnostics.append(repr(exc))
            db,run,plan=args
            parent=db.scalar(select(stage_checkpoints.StageReuseIntent).where(stage_checkpoints.StageReuseIntent.run_id==run.id))
            origin=db.get(jobs.Run,parent.origin_run_id) if parent else None
            cp=db.scalar(select(stage_checkpoints.StageCheckpoint).where(stage_checkpoints.StageCheckpoint.run_id==origin.id,
                stage_checkpoints.StageCheckpoint.stage_index==1)) if origin else None
            diagnostics.append({'parent':bool(parent),'intent':review_reuse.valid_intent(db,run),
                'source':plan.plan.get('source_snapshot')==run.source,
                'routing':plan.plan.get('routing_snapshot')=={k:v for k,v in run.routing.items() if k!='review_reuse'},
                'predecessors':bool(origin and plan.plan.get('predecessor_snapshot')==origin.steps[:2]),
                'parent_record':bool(cp and cp.commitment.get('record_hash')==literature.manifest_hash(origin.steps[1]))})
            raise
    monkeypatch.setattr(review_reuse_chain,'attach',traced_attach)
    if factory.kw['bind'].dialect.name == 'postgresql':
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        barrier=Barrier(2,timeout=10)
        def submit():
            barrier.wait()
            return client.post(P+f'/jobs/{old_id}/resume-review-from/2',headers={'Idempotency-Key':'chain'})
        with ThreadPoolExecutor(2) as pool:
            futures=[pool.submit(submit) for _ in range(2)]
            results=[future.result(timeout=15) for future in futures]
        assert [x.status_code for x in results]==[202,202]
        assert results[0].json()['id']==results[1].json()['id']
        response=results[0]
    else:
        response=client.post(P+f'/jobs/{old_id}/resume-review-from/2',headers={'Idempotency-Key':'chain'})
    assert response.status_code==202,(response.text,diagnostics)
    new_id=response.json()['id']
    repeated=client.post(P+f'/jobs/{old_id}/resume-review-from/2',headers={'Idempotency-Key':'chain'})
    assert repeated.status_code==202 and repeated.json()['id']==new_id
    assert client.post(P+f'/jobs/{old_id}/resume-review-from/1',headers={'Idempotency-Key':'chain'}).status_code==409
    assert client.post(P+f'/jobs/{old_id}/resume-review-from/2',headers={'Idempotency-Key':'second-chain'}).status_code==409
    assert not deliveries
    with factory.begin() as s:
        run=s.get(jobs.Run,new_id)
        chain=s.scalar(select(stage_checkpoints.StageReuseChainIntent).where(stage_checkpoints.StageReuseChainIntent.run_id==new_id))
        assert chain and chain.plan_id == plan_id
        assert review_reuse_chain.valid(s,run)
        chain_id=chain.id
    with monkeypatch.context() as guards:
        guards.setattr(review_reuse_chain,'ENABLED',False)
        jobs.execute.run(new_id)
    with factory() as s:
        run=s.get(jobs.Run,new_id)
        assert run.status=='paused_review' and run.stage==1 and run.fence==0
    continued=client.post(P+f'/jobs/{new_id}/resume')
    assert continued.status_code==200 and continued.json()['status']=='queued'
    assert not deliveries
    if factory.kw['bind'].dialect.name == 'postgresql':
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(1) as pool:
            with factory.begin() as holder:
                holder.scalar(select(literature.Project).where(literature.Project.id==project).with_for_update())
                pool.submit(jobs.execute.run,new_id).result(timeout=5)
        with factory() as s:
            run=s.get(jobs.Run,new_id)
            assert run.status=='queued' and run.stage==1 and run.fence==0
        assert not deliveries
    path=P+f'/projects/{project}/archive-export'
    assert client.get(path).status_code==409
    other=client.post(P+'/projects',json={'title':'Другой проект'}).json()['id']
    with factory.begin() as s:
        s.execute(update(stage_checkpoints.StageReuseChainIntent).where(stage_checkpoints.StageReuseChainIntent.id==chain_id)
                  .values(project_id=other))
    assert client.get(path+'?include_evidence=true').status_code==409
    assert client.get(P+f'/projects/{other}/archive-export?include_evidence=true').status_code==409
    with factory.begin() as s:
        s.execute(update(stage_checkpoints.StageReuseChainIntent).where(stage_checkpoints.StageReuseChainIntent.id==chain_id)
                  .values(project_id=project))
    exported=client.get(path+'?include_evidence=true')
    assert exported.status_code==200,exported.text
    with zipfile.ZipFile(io.BytesIO(exported.content)) as z:
        entries={name:z.read(name) for name in z.namelist()}
    data=json.loads(entries['project.json'])
    chain_history=[h for h in data['history'] if h['kind']=='review_reuse_chain_intent']
    assert len(chain_history)==1 and chain_history[0]['id']==chain_id
    damaged=copy.deepcopy(data)
    node=next(h['data']['archived_review_reuse_chain_intent'] for h in damaged['history']
              if h['kind']=='review_reuse_chain_intent')
    node['intent']['parent_intent_hash']='0'*64
    node['intent_hash']=literature.manifest_hash(node['intent'])
    from bookfactory.archive_full import Archive
    payload=Archive.model_validate(damaged).model_dump_json().encode()
    manifest=json.loads(entries['manifest.json']); manifest['sha256']=hashlib.sha256(payload).hexdigest()
    bad=io.BytesIO()
    with zipfile.ZipFile(bad,'w',zipfile.ZIP_DEFLATED) as z:
        for name,value in entries.items(): z.writestr(name,payload if name=='project.json' else json.dumps(manifest).encode() if name=='manifest.json' else value)
    target,engine=client_for(tmp_path/'chain-target.db')
    try:
        assert post_archive(target,bad.getvalue()).status_code in {400,409,422}
        result=post_archive(target,exported.content)
        assert result.status_code==201,result.text
        automatic=target.get(path)
        assert automatic.status_code==200,automatic.text
        with zipfile.ZipFile(io.BytesIO(automatic.content)) as z: automatic_data=json.loads(z.read('project.json'))
        assert [h for h in automatic_data['history'] if h['kind']=='review_reuse_chain_intent']==chain_history
        from sqlalchemy.orm import Session
        with Session(engine) as s:
            assert s.scalar(select(jobs.Run.id)) is None
            assert s.scalar(select(stage_checkpoints.StageReuseChainIntent.id)) is None
        repeat=target.get(path+'?include_evidence=true')
        assert repeat.status_code==200,repeat.text
        with zipfile.ZipFile(io.BytesIO(repeat.content)) as z: final=json.loads(z.read('project.json'))
        assert [h for h in final['history'] if h['kind']=='review_reuse_chain_intent']==chain_history
    finally:
        target.close(); engine.dispose()
    # Even if the separate chain row is absent/corrupt, the immutable target
    # marker prevents fallback to a paid style call.
    with factory.begin() as s:
        s.execute(update(stage_checkpoints.StageReuseChainIntent).where(stage_checkpoints.StageReuseChainIntent.id==chain_id)
                  .values(run_id=old_id))
    from types import SimpleNamespace
    from bookfactory.adapters import ProviderError
    with factory() as s:
        run=s.get(jobs.Run,new_id)
        late=SimpleNamespace(id=new_id,kind='review',stage=2,routing=run.routing)
        with pytest.raises(ProviderError,match='review_reuse_stale'):
            with jobs._review_checkpoint_scope(late,1,'style_reviewer',run.routing['bindings']['style_reviewer']):
                pytest.fail('A lost chain must not fall through to a model request')
    jobs.execute.run(new_id)
    with factory.begin() as s:
        run=s.get(jobs.Run,new_id)
        assert run.status=='paused_review' and run.stage==1
        s.execute(update(stage_checkpoints.StageReuseChainIntent).where(stage_checkpoints.StageReuseChainIntent.id==chain_id)
                  .values(run_id=new_id))
        run.status='queued'; run.error=None
    assert not deliveries
    with factory.begin() as s:
        chain=s.get(stage_checkpoints.StageReuseChainIntent,chain_id); original_hash=chain.intent_hash
        s.execute(update(stage_checkpoints.StageReuseChainIntent).where(stage_checkpoints.StageReuseChainIntent.id==chain_id)
                  .values(intent_hash='0'*64))
    jobs.execute.run(new_id)
    with factory.begin() as s:
        run=s.get(jobs.Run,new_id)
        assert run.status=='paused_review' and run.stage==1
        assert not s.scalar(select(stage_checkpoints.StageReuseDecision.id).where(stage_checkpoints.StageReuseDecision.run_id==new_id))
        s.execute(update(stage_checkpoints.StageReuseChainIntent).where(stage_checkpoints.StageReuseChainIntent.id==chain_id)
                  .values(intent_hash=original_hash))
        run.status='queued'; run.error=None
    assert not deliveries
    jobs.execute.run(new_id)
    with factory.begin() as s:
        run=s.get(jobs.Run,new_id)
        assert run.stage==2
        cp=s.scalar(select(stage_checkpoints.StageCheckpoint).where(stage_checkpoints.StageCheckpoint.run_id==old_id,
            stage_checkpoints.StageCheckpoint.stage_index==2))
        cp_hash=cp.commitment_hash
        s.execute(update(stage_checkpoints.StageCheckpoint).where(stage_checkpoints.StageCheckpoint.id==cp.id)
                  .values(commitment_hash='0'*64))
    jobs.execute.run(new_id)
    with factory.begin() as s:
        run=s.get(jobs.Run,new_id)
        assert run.status=='paused_review' and run.stage==2
        assert len(s.scalars(select(stage_checkpoints.StageReuseDecision).where(stage_checkpoints.StageReuseDecision.run_id==new_id)).all())==1
        s.execute(update(stage_checkpoints.StageCheckpoint).where(stage_checkpoints.StageCheckpoint.run_id==old_id,
            stage_checkpoints.StageCheckpoint.stage_index==2).values(commitment_hash=cp_hash))
        run.status='queued'; run.error=None
    assert not deliveries
    jobs.execute.run(new_id)
    assert not deliveries
    with factory() as s:
        run=s.get(jobs.Run,new_id)
        assert run.stage == 3, (run.status,run.error,run.steps)
        for role in ('continuity_reviewer','style_reviewer'):
            step=next(x for x in run.steps if x.get('role')==role)
            assert step['status']=='reused' and step['transport']=='test'
            assert review_reuse.valid_materialized(s,run,role,step)
        assert any(x.get('role')=='final_validate' for x in run.steps)
    completed=client.get(path+'?include_evidence=true')
    assert completed.status_code==200,completed.text
    with zipfile.ZipFile(io.BytesIO(completed.content)) as z:
        completed_entries={name:z.read(name) for name in z.namelist()}
    completed_data=json.loads(completed_entries['project.json'])
    histories=[h for h in completed_data['history'] if h['kind']=='review_reuse']
    style=next(h['data']['archived_review_reuse'] for h in histories
               if h['data']['archived_review_reuse']['format']=='review-reuse-history-v2')
    assert style['prior_reuse']['record']['role']=='continuity_reviewer'
    assert style['record']['role']=='style_reviewer' and style['record']['transport']=='test'
    altered=copy.deepcopy(completed_data)
    changed=next(h['data']['archived_review_reuse'] for h in altered['history'] if h['kind']=='review_reuse'
                 and h['data']['archived_review_reuse']['format']=='review-reuse-history-v2')
    changed['prior_reuse']['origin']['plan']['run_id']='tampered'
    altered_payload=Archive.model_validate(altered).model_dump_json().encode()
    completed_manifest=json.loads(completed_entries['manifest.json']); completed_manifest['sha256']=hashlib.sha256(altered_payload).hexdigest()
    altered_zip=io.BytesIO()
    with zipfile.ZipFile(altered_zip,'w',zipfile.ZIP_DEFLATED) as z:
        for name,value in completed_entries.items(): z.writestr(name,altered_payload if name=='project.json' else json.dumps(completed_manifest).encode() if name=='manifest.json' else value)
    # Even internally consistent rewrites of the nested predecessor must
    # match the separately archived continuity decision exactly.
    rehashed=copy.deepcopy(completed_data)
    changed=next(h['data']['archived_review_reuse'] for h in rehashed['history'] if h['kind']=='review_reuse'
                 and h['data']['archived_review_reuse']['format']=='review-reuse-history-v2')
    previous=changed['prior_reuse']
    previous['decision']['fence'] += 1
    previous['record']['reuse_fence'] = previous['decision']['fence']
    previous['decision']['record_hash'] = literature.manifest_hash(previous['record'])
    previous['decision_hash'] = literature.manifest_hash(previous['decision'])
    changed['predecessors'][1] = copy.deepcopy(previous['record'])
    changed['decision']['predecessor_hashes'] = [literature.manifest_hash(x) for x in changed['predecessors']]
    changed['decision_hash'] = literature.manifest_hash(changed['decision'])
    rehashed_payload=Archive.model_validate(rehashed).model_dump_json().encode()
    completed_manifest['sha256']=hashlib.sha256(rehashed_payload).hexdigest()
    rehashed_zip=io.BytesIO()
    with zipfile.ZipFile(rehashed_zip,'w',zipfile.ZIP_DEFLATED) as z:
        for name,value in completed_entries.items(): z.writestr(name,rehashed_payload if name=='project.json' else json.dumps(completed_manifest).encode() if name=='manifest.json' else value)
    complete_target,complete_engine=client_for(tmp_path/'chain-complete.db')
    try:
        assert post_archive(complete_target,altered_zip.getvalue()).status_code in {400,409,422}
        assert post_archive(complete_target,rehashed_zip.getvalue()).status_code in {400,409,422}
        result=post_archive(complete_target,completed.content)
        assert result.status_code==201,result.text
        from sqlalchemy.orm import Session
        with Session(complete_engine) as s:
            assert s.scalar(select(jobs.Run.id)) is None
            assert s.scalar(select(stage_checkpoints.StageReuseChainIntent.id)) is None
            assert s.scalar(select(stage_checkpoints.StageReuseDecision.id)) is None
        reexport=complete_target.get(path+'?include_evidence=true')
        assert reexport.status_code==200,reexport.text
        with zipfile.ZipFile(io.BytesIO(reexport.content)) as z: final=json.loads(z.read('project.json'))
        assert [h for h in final['history'] if h['kind']=='review_reuse']==histories
    finally:
        complete_target.close(); complete_engine.dispose()
