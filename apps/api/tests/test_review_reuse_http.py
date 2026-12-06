"""Synthetic end-to-end reuse through owner HTTP and worker; no model API."""
import json
import io
import zipfile
import hashlib
import copy
import os
import subprocess
import sys
import pytest
from sqlalchemy import select, update
from bookfactory import jobs, literature, review_reuse, stage_checkpoints
from bookfactory.adapters import Result
from semantic_test_identity import permit_test_identities
from test_job_model_trace import trace_job  # noqa:F401
from test_private_workspace import P, site, login  # noqa:F401
from test_restore_original_ids import client_for, post_archive


def test_postgres_lock_fixture_can_schedule_on_sqlite(site, monkeypatch):
    # This checks fixture contract only; SQLite does not validate row locking.
    from test_review_reuse_postgres import build
    _, _, factory = site
    client, _, _, old_id, _ = build(factory, monkeypatch)
    try:
        response = client.post(P + f'/jobs/{old_id}/resume-review-from/1', headers={'Idempotency-Key':'fixture'})
        assert response.status_code == 202, response.text
    finally:
        client.close()


@pytest.mark.parametrize(('value','expected'), [(None, 'False False'), ('true', 'True True'), ('yes', 'False False')])
def test_review_checkpoint_and_resume_share_explicit_opt_in(value, expected):
    environment = os.environ.copy()
    environment['DATABASE_URL'] = 'sqlite://'
    if value is None:
        environment.pop('BOOKFACTORY_REVIEW_REUSE_ENABLED', None)
    else:
        environment['BOOKFACTORY_REVIEW_REUSE_ENABLED'] = value
    code = ('from bookfactory import stage_checkpoints, review_reuse; '
            'print(stage_checkpoints.REVIEW_CHECKPOINTS_AVAILABLE, review_reuse.REVIEW_REUSE_ENABLED)')
    result = subprocess.run([sys.executable, '-c', code], env=environment, capture_output=True, text=True, check=True)
    assert result.stdout.strip() == expected


@pytest.mark.parametrize(('base','chain','expected'), [
    ('false','false','False'), ('false','true','False'), ('true','false','False'), ('true','true','True')])
def test_style_reuse_requires_both_explicit_opt_ins(base,chain,expected):
    environment = os.environ.copy()
    environment.update(DATABASE_URL='sqlite://',BOOKFACTORY_REVIEW_REUSE_ENABLED=base,
                       BOOKFACTORY_REVIEW_REUSE_CHAIN_ENABLED=chain)
    code = 'from bookfactory import review_reuse_chain; print(review_reuse_chain.ENABLED)'
    result = subprocess.run([sys.executable,'-c',code],env=environment,capture_output=True,text=True,check=True)
    assert result.stdout.strip() == expected


def test_resume_route_requires_owner_and_csrf_without_side_effects(site, monkeypatch):
    client,mailbox,factory=site
    monkeypatch.setattr(review_reuse,'REVIEW_REUSE_ENABLED',True)
    calls=[]
    monkeypatch.setattr(jobs,'start',lambda *a,**k:calls.append('start'))
    monkeypatch.setattr(jobs,'call',lambda *a,**k:calls.append('network'))
    path=P+'/jobs/nonexistent/resume-review-from/1'
    with factory() as s:
        before=(len(s.scalars(select(jobs.Run)).all()),len(s.scalars(select(stage_checkpoints.StageReuseIntent)).all()),
                len(s.scalars(select(stage_checkpoints.StageReuseDecision)).all()),len(s.scalars(select(jobs.Event)).all()),
                len(s.scalars(select(literature.Validation)).all()))
    assert client.post(path,headers={'Idempotency-Key':'key'}).status_code == 401
    assert client.get(P + '/jobs/nonexistent/stage-checkpoints').status_code == 401
    login(client,mailbox)
    assert client.post(path,headers={'Idempotency-Key':'key','X-CSRF-Token':'wrong'}).status_code == 403
    assert client.post(path,headers={'Idempotency-Key':'key','Origin':'https://other.example'}).status_code == 403
    with factory() as s:
        after=(len(s.scalars(select(jobs.Run)).all()),len(s.scalars(select(stage_checkpoints.StageReuseIntent)).all()),
               len(s.scalars(select(stage_checkpoints.StageReuseDecision)).all()),len(s.scalars(select(jobs.Event)).all()),
               len(s.scalars(select(literature.Validation)).all()))
    assert before == after and not calls


def test_test_transport_is_rejected_before_reuse_intent(trace_job, monkeypatch):
    client, factory, _, _, old_id, _ = trace_job
    monkeypatch.setattr(stage_checkpoints, 'REVIEW_CHECKPOINTS_AVAILABLE', True)
    monkeypatch.setattr(review_reuse, 'REVIEW_REUSE_ENABLED', True)
    deliveries = []
    class TestAdapter:
        attempt_log = []
        def count_tokens(self,*_): deliveries.append('count'); return 1
        def generate(self, model, family, *args, **kwargs):
            deliveries.append('generate')
            output = {'facts':[]} if model == 'selected' else {
                'findings':[], 'summary':'ok', 'extraction_coverage':{'status':'PASS','reason':'ok'},
                'plan_compliance':{'status':'PASS','reason':'ok','quote':'Рассвет.'},
                'extraction_span_assessments':[]}
            return Result(json.dumps(output), 'version-' + model, 'test-response', {})
        def close(self): pass
    monkeypatch.setattr(jobs, 'adapter', lambda _connection: TestAdapter())
    jobs.execute.run(old_id); jobs.execute.run(old_id)
    with factory.begin() as s:
        old = s.get(jobs.Run,old_id)
        assert old.stage == 2 and old.steps[-1]['transport'] == 'test'
        old.status = 'succeeded'; old.error = None
        before = set(s.scalars(select(jobs.Run.id)))
    deliveries.clear()
    info = client.get(P + f'/jobs/{old_id}/stage-checkpoints').json()
    assert info['resume_enabled'] is True and info['checkpoints'][0]['resume_candidate'] is False
    response = client.post(P + f'/jobs/{old_id}/resume-review-from/1', headers={'Idempotency-Key':'no-test-origin'})
    assert response.status_code == 409 and not deliveries
    with factory() as s:
        assert set(s.scalars(select(jobs.Run.id))) == before
        assert not s.scalar(select(stage_checkpoints.StageReuseIntent.id))


def test_http_resume_reuses_review_without_provider_delivery(trace_job, monkeypatch, tmp_path):
    client, factory, project, _, old_id, _ = trace_job
    monkeypatch.setattr(stage_checkpoints, 'REVIEW_CHECKPOINTS_AVAILABLE', True)
    monkeypatch.setattr(review_reuse, 'REVIEW_REUSE_ENABLED', True)
    permit_test_identities(monkeypatch)
    monkeypatch.setattr(jobs, 'reusable_extractor_identity', lambda *_: True)
    deliveries = []
    class TestAdapter:
        attempt_log = []
        def count_tokens(self,*_): deliveries.append('count'); return 1
        def generate(self, model, family, *args, **kwargs):
            deliveries.append('generate')
            output = {'facts':[]} if model == 'selected' else {
                'findings':[], 'summary':'ok', 'extraction_coverage':{'status':'PASS','reason':'ok'},
                'plan_compliance':{'status':'PASS','reason':'ok','quote':'Рассвет.'},
                'extraction_span_assessments':[]}
            if model == 'reviewer':
                output['findings'] = [{'severity':'major', 'category':'continuity', 'quote':'Рассвет.',
                                       'message':'Тестовое существенное замечание', 'suggestion':'Проверить переход'}]
            return Result(json.dumps(output), 'version-' + model, 'test-response', {})
        def close(self): pass
    monkeypatch.setattr(jobs, 'adapter', lambda _connection: TestAdapter())
    jobs.execute.run(old_id)
    jobs.execute.run(old_id)
    with factory.begin() as s:
        old = s.get(jobs.Run,old_id)
        assert old.stage == 2, (old.status, old.error, old.steps)
        assert old.steps[-1]['transport'] == 'test'
        old.status = 'succeeded'; old.error = None
        validation_id = old.steps[-1]['validation_id']
        validation = s.get(literature.Validation,validation_id)
        original_coverage = validation.coverage
        validation.coverage = {**validation.coverage,'summary':'tampered'}
    info = client.get(P + f'/jobs/{old_id}/stage-checkpoints').json()
    assert info['resume_enabled'] is True
    assert info['checkpoints'][0]['resume_candidate'] is False
    deliveries.clear()
    invalid = client.post(P + f'/jobs/{old_id}/resume-review-from/1', headers={'Idempotency-Key':'invalid'})
    assert invalid.status_code == 409 and not deliveries
    with factory.begin() as s:
        assert not s.scalar(select(stage_checkpoints.StageReuseIntent.id))
        s.get(literature.Validation,validation_id).coverage = original_coverage
    info = client.get(P + f'/jobs/{old_id}/stage-checkpoints').json()
    checkpoint = info['checkpoints'][0]
    assert info['resume_enabled'] is True and checkpoint['resume_candidate'] is True
    assert checkpoint['reusable'] is None and checkpoint['reuse_requires_preflight'] is True
    assert 'проверены перед запуском' in checkpoint['reuse_reason']
    diagnostics = {}
    original_start = jobs.start
    def instrument(session, *args, **kwargs):
        value = original_start(session,*args,**kwargs)
        from sqlalchemy import select
        plan = session.scalar(select(stage_checkpoints.StageAttemptPlan).where(stage_checkpoints.StageAttemptPlan.run_id == old_id))
        diagnostics['source_equal'] = value.source == plan.plan['source_snapshot']
        diagnostics['routing_difference'] = [key for key in set(value.routing) | set(plan.plan['routing_snapshot']) if value.routing.get(key) != plan.plan['routing_snapshot'].get(key)]
        diagnostics['retry_of'] = value.retry_of
        return value
    monkeypatch.setattr(jobs,'start',instrument)
    response = client.post(P + f'/jobs/{old_id}/resume-review-from/1', headers={'Idempotency-Key':'review-resume'})
    assert response.status_code == 202, (response.text, diagnostics)
    new_id = response.json()['id']
    repeated = client.post(P + f'/jobs/{old_id}/resume-review-from/1', headers={'Idempotency-Key':'review-resume'})
    assert repeated.status_code == 202 and repeated.json()['id'] == new_id
    # A lost response can be recovered without creating a job even if reuse is
    # later switched off or the original Validation becomes unavailable.
    monkeypatch.setattr(review_reuse, 'REVIEW_REUSE_ENABLED', False)
    with factory.begin() as s:
        s.get(literature.Validation,validation_id).coverage = {**original_coverage,'summary':'changed'}
        checkpoint = s.scalar(select(stage_checkpoints.StageCheckpoint).where(stage_checkpoints.StageCheckpoint.run_id == old_id))
        saved_checkpoint_hash = checkpoint.commitment_hash
        # Test fixture only: model-level append-only guards remain untouched.
        s.execute(update(stage_checkpoints.StageCheckpoint).where(stage_checkpoints.StageCheckpoint.id == checkpoint.id)
                  .values(commitment_hash='0'*64))
    repeated = client.post(P + f'/jobs/{old_id}/resume-review-from/1', headers={'Idempotency-Key':'review-resume'})
    assert repeated.status_code == 202 and repeated.json()['id'] == new_id and not deliveries
    monkeypatch.setattr(review_reuse, 'REVIEW_REUSE_ENABLED', True)
    repeated = client.post(P + f'/jobs/{old_id}/resume-review-from/1', headers={'Idempotency-Key':'review-resume'})
    assert repeated.status_code == 202 and repeated.json()['id'] == new_id and not deliveries
    monkeypatch.setattr(review_reuse, 'REVIEW_REUSE_ENABLED', False)
    jobs.execute.run(new_id)
    with factory() as s:
        assert s.get(jobs.Run,new_id).status == 'paused_review' and s.get(jobs.Run,new_id).fence == 0
    assert client.post(P + f'/jobs/{new_id}/resume').status_code == 409
    with factory.begin() as s:
        s.get(literature.Validation,validation_id).coverage = original_coverage
        s.execute(update(stage_checkpoints.StageCheckpoint).where(stage_checkpoints.StageCheckpoint.run_id == old_id)
                  .values(commitment_hash=saved_checkpoint_hash))
    monkeypatch.setattr(review_reuse, 'REVIEW_REUSE_ENABLED', True)
    with factory.begin() as s:
        s.get(jobs.Run,new_id).fence = 1
    assert client.post(P + f'/jobs/{new_id}/resume').status_code == 409
    with factory.begin() as s:
        s.get(jobs.Run,new_id).fence = 0
        run = s.get(jobs.Run,new_id)
        original_source = run.source
        run.source = {**original_source, 'text':'Подменённый исходный текст'}
    assert client.post(P + f'/jobs/{new_id}/resume').status_code == 409
    with factory.begin() as s:
        s.get(jobs.Run,new_id).source = original_source
    continued = client.post(P + f'/jobs/{new_id}/resume')
    assert continued.status_code == 200 and continued.json()['status'] == 'queued' and not deliveries
    duplicate = client.post(P + f'/jobs/{old_id}/resume-review-from/1', headers={'Idempotency-Key':'another-key'})
    assert duplicate.status_code == 409 and not deliveries
    path=P+f'/projects/{project}/archive-export'
    queued_archive=client.get(path+'?include_evidence=true')
    assert queued_archive.status_code == 200, queued_archive.text
    with zipfile.ZipFile(io.BytesIO(queued_archive.content)) as z: queued_data=json.loads(z.read('project.json'))
    queued_intent=next(h['data']['archived_review_reuse_intent'] for h in queued_data['history'] if h['kind']=='review_reuse_intent')
    assert queued_intent['run_status'] == 'queued'
    assert not any(h['kind']=='review_reuse' for h in queued_data['history'])
    with factory.begin() as s:
        run=s.get(jobs.Run,new_id); saved_routing=run.routing
        run.routing={k:v for k,v in run.routing.items() if k != 'review_reuse'}
    assert client.get(path+'?include_evidence=true').status_code == 409
    with factory.begin() as s:
        s.get(jobs.Run,new_id).routing=saved_routing
    with factory.begin() as s:
        run=s.get(jobs.Run,new_id); run.status='unknown_remote_outcome'; run.error='unknown'
    unknown_archive=client.get(path+'?include_evidence=true')
    assert unknown_archive.status_code == 200, unknown_archive.text
    with zipfile.ZipFile(io.BytesIO(unknown_archive.content)) as z: unknown_data=json.loads(z.read('project.json'))
    unknown_intent=next(h['data']['archived_review_reuse_intent'] for h in unknown_data['history'] if h['kind']=='review_reuse_intent')
    assert unknown_intent['run_status'] == 'unknown_remote_outcome'
    for label, saved_archive in [('queued',queued_archive),('unknown',unknown_archive)]:
        test_target,test_engine=client_for(tmp_path/('reuse-'+label+'.db'))
        try:
            imported=post_archive(test_target,saved_archive.content)
            assert imported.status_code == 201, imported.text
            from sqlalchemy.orm import Session
            from bookfactory.history import ArchiveHistory
            with Session(test_engine) as s:
                assert s.scalar(select(jobs.Run.id)) is None
                assert s.scalar(select(stage_checkpoints.StageReuseIntent.id)) is None
                history=s.scalar(select(ArchiveHistory).where(ArchiveHistory.kind=='review_reuse_intent'))
                assert history.data['archived_review_reuse_intent']['run_status'] == ('queued' if label=='queued' else 'unknown_remote_outcome')
        finally:
            test_target.close(); test_engine.dispose()
    with factory.begin() as s:
        run=s.get(jobs.Run,new_id); run.status='queued'; run.error=None
    jobs.execute.run(new_id)
    assert not deliveries
    repeated = client.post(P + f'/jobs/{old_id}/resume-review-from/1', headers={'Idempotency-Key':'review-resume'})
    assert repeated.status_code == 202 and repeated.json()['id'] == new_id
    with factory() as s:
        current = s.get(jobs.Run,new_id)
        assert current.stage == 2, (current.status,current.error,current.steps)
        reused = current.steps[-1]
        assert reused['status'] == 'reused' and reused['transport'] == 'test'
        assert reused['origin_run_id'] == old_id
        assert review_reuse.valid_materialized(s,current,'continuity_reviewer',reused)
        assert s.get(literature.Validation,reused['validation_id'])
    assert client.get(path).status_code == 409
    archive = client.get(path+'?include_evidence=true')
    assert archive.status_code == 200, archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
        entries = {name:z.read(name) for name in z.namelist()}
    before=json.loads(entries['project.json'])
    reuse_history = [h for h in before['history'] if h['kind']=='review_reuse']
    assert len(reuse_history)==1 and reuse_history[0]['data']['archived_review_reuse']['record']['transport']=='test'
    intent_history = [h for h in before['history'] if h['kind']=='review_reuse_intent']
    assert len(intent_history)==1
    # Isolate the archive's cross-record guard: even a self-consistent-looking
    # origin package cannot be linked to an intent for a different stage.
    inconsistent=copy.deepcopy(before)
    origin_history=next(h for h in inconsistent['history'] if h['kind']=='stage_attempt')
    origin_history['data']['archived_stage_attempt']['plan']['stage_index']=2
    reuse_entry=next(h for h in inconsistent['history'] if h['kind']=='review_reuse')
    reuse_entry['data']['archived_review_reuse']['origin']=copy.deepcopy(origin_history['data']['archived_stage_attempt'])
    from bookfactory import archive_full, portable_stage_checkpoint, portable_review_reuse
    with monkeypatch.context() as guards:
        guards.setattr(portable_stage_checkpoint,'verify_attempt',lambda *a,**k:True)
        guards.setattr(portable_review_reuse,'verify',lambda *a,**k:True)
        with pytest.raises(ValueError,match='исходная история намерения'):
            archive_full.validate_archive(archive_full.Archive.model_validate(inconsistent),allow_original_canon=True)
    # Recomputing the outer checksum cannot hide tampering with the origin.
    bad=json.loads(entries['project.json'])
    item=next(h for h in bad['history'] if h['kind']=='review_reuse')
    item['data']['archived_review_reuse']['origin']['plan']['run_id']='tampered'
    from bookfactory.archive_full import Archive
    payload=Archive.model_validate(bad).model_dump_json().encode()
    manifest=json.loads(entries['manifest.json']); manifest['sha256']=hashlib.sha256(payload).hexdigest()
    corrupted=io.BytesIO()
    with zipfile.ZipFile(corrupted,'w',zipfile.ZIP_DEFLATED) as z:
        for name,value in entries.items(): z.writestr(name,payload if name=='project.json' else json.dumps(manifest).encode() if name=='manifest.json' else value)
    target,engine=client_for(tmp_path/'reuse-target.db')
    try:
        rejected=post_archive(target,corrupted.getvalue())
        assert rejected.status_code in {400,409,422}, rejected.text
        restored=post_archive(target,archive.content)
        assert restored.status_code == 201, restored.text
        from sqlalchemy.orm import Session
        with Session(engine) as s:
            assert s.scalar(select(jobs.Run.id)) is None
            assert s.scalar(select(stage_checkpoints.StageReuseDecision.id)) is None
            assert s.scalar(select(stage_checkpoints.StageReuseIntent.id)) is None
        repeated=target.get(path+'?include_evidence=true')
        assert repeated.status_code == 200, repeated.text
        with zipfile.ZipFile(io.BytesIO(repeated.content)) as z: after=json.loads(z.read('project.json'))
        assert [h for h in after['history'] if h['kind']=='review_reuse'] == reuse_history
        assert [h for h in after['history'] if h['kind']=='review_reuse_intent'] == intent_history
        target2,engine2=client_for(tmp_path/'reuse-target-2.db')
        try:
            restored2=post_archive(target2,repeated.content)
            assert restored2.status_code == 201, restored2.text
            again=target2.get(path+'?include_evidence=true')
            assert again.status_code == 200, again.text
            with zipfile.ZipFile(io.BytesIO(again.content)) as z: after2=json.loads(z.read('project.json'))
            assert [h for h in after2['history'] if h['kind']=='review_reuse'] == reuse_history
            assert [h for h in after2['history'] if h['kind']=='review_reuse_intent'] == intent_history
        finally:
            target2.close(); engine2.dispose()
    finally:
        target.close(); engine.dispose()
    # Continue with the remaining reviewer and run the actual server-side
    # validation; the reused continuity review must not be sent again.
    deliveries.clear()
    jobs.execute.run(new_id)
    with factory() as s:
        current = s.get(jobs.Run, new_id)
        assert current.stage == 3, (current.status, current.error, current.steps)
        assert [x.get('role') for x in current.steps].count('continuity_reviewer') == 1
        assert next(x for x in current.steps if x.get('role') == 'continuity_reviewer')['status'] == 'reused'
        assert next(x for x in current.steps if x.get('role') == 'style_reviewer')['transport'] == 'test'
        final = next(x for x in current.steps if x.get('role') == 'final_validate')
        assert current.status == 'paused_review' and final['status'] != 'PASS'
        assert any(issue.get('message') == 'Тестовое существенное замечание' for issue in final['output']['issues'])
    assert deliveries == ['count', 'generate']
