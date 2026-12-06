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


def seed(trace_job):
    _,factory,project,_,old_id,_=trace_job
    with factory.begin() as s:
        old=s.get(jobs.Run,old_id)
        source=jobs.scene_context(s,project,old.scene_id)
        binding={'provider':'ollama','model':'synthetic','family':'test','fallbacks':[]}
        routing={'scene_pipeline':'local-preflight-v1','sequence':['editor'],
                 'bindings':{'editor':binding,'regression_previous':binding},'configuration':{}}
        run=jobs.Run(id=literature.uid(),project_id=project,scene_id=old.scene_id,kind='review',
                     body_hash='1'*64,status='running',fence=1,stage=0,source=source,routing=routing,steps=[])
        s.add(run); s.flush(); scene_pipeline_intent.attach(s,run)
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
        assert {row.kind for row in rows}=={'plan','dispatch','receipt'}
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
        assert not list(s.scalars(select(proof.SceneStageEvidence)))


def test_synthetic_receipt_requires_matching_wire_record(trace_job,monkeypatch,tmp_path):
    client,factory,project,_,_,_=trace_job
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


@pytest.mark.parametrize('damage',['unknown_run','foreign_project'])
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
            proof.SceneStageEvidence.run_id==run_id))}=={'plan','dispatch'}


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
    assert observations==[{'plan','dispatch'}]
    with factory() as s:
        rows=s.scalars(select(proof.SceneStageEvidence)).all()
        assert {row.kind for row in rows}=={'plan','dispatch','receipt'}
        assert next(row for row in rows if row.kind=='receipt').data['response']['transport']=='test'


@pytest.mark.parametrize('fail_receipt',[False,True])
def test_experimental_editor_worker_records_and_keeps_source_guard(trace_job,monkeypatch,fail_receipt):
    from contextlib import nullcontext
    from bookfactory import capabilities, lqe_edits, permits, providers
    _,factory,_,_,_,_=trace_job
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    monkeypatch.setattr(proof,'ENABLED',True)
    run_id,binding=seed(trace_job)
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
        assert {row.kind for row in s.scalars(select(proof.SceneStageEvidence))}==({'plan','dispatch'} if fail_receipt else {'plan','dispatch','receipt'}),run.error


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


@pytest.mark.parametrize('phase',['plan','dispatch'])
def test_unfinished_delivery_history_is_inert_after_restore(trace_job,monkeypatch,tmp_path,phase):
    client,factory,project,_,_,_=trace_job
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    run_id,binding=seed(trace_job)
    proof.prepare(run_id,1,'editor',binding,'payload','prompt',None)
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
        assert {e['kind'] for e in bundle['entries']}==({'plan'} if phase=='plan' else {'plan','dispatch'})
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
