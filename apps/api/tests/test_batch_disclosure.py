"""Synthetic history only; this contract does not authorize disclosure."""

import copy
import hashlib

import pytest

from bookfactory import batch_disclosure, literature, scene_disclosure
from test_private_workspace import P, login, site  # noqa:F401


def test_finish_configuration_lock_ignores_only_its_own_task():
    import sqlalchemy as sa
    from sqlalchemy.orm import Session
    from fastapi import HTTPException
    from bookfactory import providers
    engine=sa.create_engine('sqlite://')
    batch_disclosure.BatchDisclosureTask.__table__.create(engine)
    batch_disclosure.BatchDisclosureRelease.__table__.create(engine)
    from bookfactory.specialist_source_guard import SpecialistSourceFence, SpecialistSourceFenceRelease
    SpecialistSourceFence.__table__.create(engine)
    SpecialistSourceFenceRelease.__table__.create(engine)
    try:
        with Session(engine) as db:
            for task_id in ('own','other'):
                db.add(batch_disclosure.BatchDisclosureTask(id=task_id,project_id='p',intent_id=task_id,
                    status='running',ordinal=1,fence=1,lease=100))
            db.flush()
            with pytest.raises(HTTPException):
                providers.ensure_configuration_idle(db, completing_batch_task='own')
            db.get(batch_disclosure.BatchDisclosureTask,'other').status='checked'; db.flush()
            providers.ensure_configuration_idle(db, completing_batch_task='own')
            with pytest.raises(HTTPException): providers.ensure_configuration_idle(db)
    finally:
        engine.dispose()


def sample():
    text = 'Письмо лежало у окна.'
    previous = {'project_id':'p','branch_id':'b','scene_id':'s1','scene_revision_id':'r1','text':text,
                'world':{'frame':{'pov_id':'tim','at':1,'reading_order':1,'layer':'reality'}}}
    target = {'project_id':'p','branch_id':'b','scene_id':'s2','scene_revision_id':'r2','text':'','canon':[],
              'world':{'frame':{'pov_id':'tim','at':2,'reading_order':2,'layer':'reality'}}}
    steps = [{'role':'writer','status':'succeeded','result_revision_id':'r1','output':text,
              'provider':'openai','model':'writer','actual_model':'writer','transport':'test'}]
    pin = {'method':'batch-draft-pin-v2','project_id':'p','branch_id':'b','scene_id':'s1','revision_id':'r1',
           'revision_sha256':literature.digest(text),'raw_text_sha256':hashlib.sha256(text.encode()).hexdigest(),
           'source_sha256':literature.manifest_hash(previous),'steps_sha256':literature.manifest_hash(steps)}
    bindings = [{'provider':'ollama','model':'a','connection_id':'c1','family':'chat','credential_generation':1},
                {'provider':'deepseek','model':'b','connection_id':'c2','family':'chat','credential_generation':1}]
    snapshot = {'method':batch_disclosure.METHOD,'project_id':'p','campaign_id':'c','branch_id':'b','cursor':1,
                'previous_pin':pin,'previous_source':previous,'previous_steps':steps,'target_source':target,'previous_text':text,
                'sections':scene_disclosure.sections(text),'bindings':bindings,'contract':scene_disclosure.contract()}
    results = [{'provider':b['provider'],'model':b['model'],'actual_model':b['model'],'transport':'test',
                'response_id':'synthetic','snapshot_hash':literature.manifest_hash(snapshot),
                'output':{'status':'PASS','sections':[{'id':'S1','status':'PASS','reason':'synthetic'}]}}
               for b in bindings]
    return snapshot, results


def test_limited_sections_respect_exact_hashes_and_size():
    text='С' * 1801
    snapshot={'previous_text':text,'sections':scene_disclosure.sections(text)}
    parts=batch_disclosure._limited_sections(snapshot)
    assert len(parts)==2 and sum(len(part['text']) for part in parts)==1200
    assert ''.join(part['text'] for part in parts)==text[:1200]
    snapshot['sections'][0]['sha256']='0'*64
    with pytest.raises(ValueError): batch_disclosure._limited_sections(snapshot)


@pytest.mark.parametrize('length', [1, 600, 601, 1200, 1201, 1801, 12000])
def test_v2_selects_bounded_start_and_end_without_forging_continuity(length):
    text=''.join(chr(0x410+i%32) for i in range(length))
    sections=scene_disclosure.sections(text)
    v1={'method':batch_disclosure.METHOD,'previous_text':text,'sections':sections}
    v2={**v1,'method':batch_disclosure.METHOD_V2}
    old=batch_disclosure._limited_sections(v1)
    parts=batch_disclosure._limited_sections(v2)
    assert [part['id'] for part in old] == [part['id'] for part in sections[:2]]
    assert [parts[0]['id'],parts[-1]['id']] == [sections[0]['id'],sections[-1]['id']]
    assert sum(len(part['text']) for part in parts) <= 1200
    assert parts[0]['start'] == 0 and parts[-1]['end'] == len(text)
    context={'method':'batch-limited-context-v2','sections':parts,'complete':len(parts)==len(sections)}
    rendered=batch_disclosure.context_text(context)
    if len(sections)>2:
        assert rendered == parts[0]['text']+'\n[Между фрагментами пропущен текст предыдущей сцены.]\n'+parts[-1]['text']
    else:
        assert rendered == text
    old_context={'method':'batch-limited-context-v1','sections':old,'complete':len(old)==len(sections)}
    assert batch_disclosure.context_text(old_context)==text[:1200]
    corrupt=copy.deepcopy(v2); corrupt['sections'][-1]['sha256']='0'*64
    with pytest.raises(ValueError): batch_disclosure._limited_sections(corrupt)


@pytest.mark.parametrize('method',[batch_disclosure.METHOD,batch_disclosure.METHOD_V2])
def test_portable_dispatch_replays_inputs_and_receipts_only_as_inert_history(method):
    import json
    from types import SimpleNamespace
    from bookfactory import portable_batch_dispatch
    snapshot, results = sample()
    snapshot['method']=method
    for result in results: result['snapshot_hash']=literature.manifest_hash(snapshot)
    intent = {'id':'intent','project_id':'p','snapshot':snapshot,
              'snapshot_sha256':literature.manifest_hash(snapshot)}
    task = SimpleNamespace(id='task',project_id='p',intent_id='intent',status='checked',
                           ordinal=2,fence=2,lease=0,error=None)
    wires=[]; result_rows=[]
    for ordinal in (1,2):
        data,_ = batch_disclosure.dispatch_input(SimpleNamespace(**intent),ordinal,ordinal)
        dispatch = SimpleNamespace(id=f'd{ordinal}',project_id='p',task_id='task',ordinal=ordinal,
                                   fence=ordinal,kind='dispatch',data=data,data_sha256=literature.manifest_hash(data))
        receipt_data = {'dispatch_id':dispatch.id,'dispatch_sha256':dispatch.data_sha256,
                        'raw_response':json.dumps(results[ordinal-1]['output']), 'result':results[ordinal-1]}
        receipt = SimpleNamespace(id=f'r{ordinal}',project_id='p',task_id='task',ordinal=ordinal,
                                  fence=ordinal,kind='receipt',data=receipt_data,
                                  data_sha256=literature.manifest_hash(receipt_data))
        wires += [dispatch,receipt]
        result_rows.append({'ordinal':ordinal,'result':results[ordinal-1]})
    bundle=portable_batch_dispatch.capture(task,wires)
    assert portable_batch_dispatch.verify(bundle,intent,result_rows) == {
        'status':'historical_unverified','can_disclose':False}
    for change in ('payload','raw','missing','intent','fence'):
        bad=copy.deepcopy(bundle)
        rows=bad['value']['wires']
        if change=='payload': rows[0]['data']['payload_sha256']='0'*64
        if change=='raw': rows[1]['data']['raw_response']='{}'
        if change=='missing': rows.pop(0)
        if change=='intent': bad['value']['task']['intent_id']='other'
        if change=='fence': rows[1]['fence']=42
        for row in rows: row['data_sha256']=literature.manifest_hash(row['data'])
        bad['sha256']=literature.manifest_hash(bad['value'])
        with pytest.raises(ValueError): portable_batch_dispatch.verify(bad,intent,result_rows)
    # Unknown stays unknown even if a late raw response and an operator's
    # external-stop attestation are present: neither authorizes a model call.
    task.status='unknown_remote_outcome'; task.ordinal=1; task.fence=2
    release=SimpleNamespace(id='release',project_id='p',task_id='task',fence=2,
                            attestation='Исполнители остановлены и проверены оператором.',created_at=1)
    unknown=portable_batch_dispatch.capture(task,wires[:2],release)
    assert portable_batch_dispatch.verify(unknown,intent,[])['can_disclose'] is False
    bad=copy.deepcopy(unknown); bad['value']['release']['fence']=1
    bad['sha256']=literature.manifest_hash(bad['value'])
    with pytest.raises(ValueError): portable_batch_dispatch.verify(bad,intent,[])


def test_disabled_batch_disclosure_worker_never_contacts_model(monkeypatch):
    from bookfactory import batch_disclosure_worker, jobs, providers
    assert jobs.celery.tasks['bookfactory.batch_disclosure'].name == batch_disclosure_worker.run.name
    assert 'bookfactory.batch_disclosure_worker' in jobs.celery.conf.include
    monkeypatch.setattr(batch_disclosure,'WORKER_AVAILABLE',False)
    monkeypatch.setattr(providers,'adapter',lambda *_: pytest.fail('Доступ к модели запрещён'))
    assert batch_disclosure_worker.run('task') is None


@pytest.mark.parametrize('remote_error',[False,True])
def test_batch_disclosure_worker_dispatches_after_commit_and_preserves_receipt(monkeypatch, remote_error):
    import json
    from contextlib import contextmanager, nullcontext
    from types import SimpleNamespace
    from bookfactory import batch_disclosure_worker, capabilities, db as db_module, jobs, permits, providers
    snapshot, results = sample()
    events=[]; captured=[]
    work={'fence':1,'binding':snapshot['bindings'][0], 'snapshot':snapshot,'payload':'synthetic payload'}
    task=SimpleNamespace(status='running',fence=1,intent_id='intent')
    intent=SimpleNamespace(run_id='run')
    class FakeDB:
        def get(self,model,_):
            return {batch_disclosure.BatchDisclosureTask:task,batch_disclosure.BatchDisclosureIntent:intent,
                    jobs.Run:object()}[model]
    class FakeSession:
        @staticmethod
        @contextmanager
        def begin():
            events.append('begin')
            yield FakeDB()
            events.append('commit')
    class FakeAdapter:
        def generate(self,*args):
            assert events.count('commit') == 2
            events.append('generate')
            if remote_error: raise ConnectionError('synthetic')
            return SimpleNamespace(text=json.dumps(results[0]['output']),model='a',response_id='synthetic')
        def close(self): events.append('close')
    monkeypatch.setattr(batch_disclosure,'WORKER_AVAILABLE',True)
    monkeypatch.setattr(batch_disclosure,'claim',lambda *_: work)
    monkeypatch.setattr(batch_disclosure,'assert_current',lambda *_: True)
    monkeypatch.setattr(batch_disclosure,'finish',lambda *args,**kwargs: captured.append(kwargs))
    monkeypatch.setattr(db_module,'SessionLocal',FakeSession)
    monkeypatch.setattr(providers,'get_binding',lambda *_: (SimpleNamespace(provider='ollama',generation=1,managed=False),
                                                            SimpleNamespace(model='a'),'chat'))
    monkeypatch.setattr(providers,'adapter',lambda *_: FakeAdapter())
    monkeypatch.setattr(capabilities,'generation_limits',lambda *args,**kwargs: (64000,8000))
    monkeypatch.setattr(permits,'permit',lambda: nullcontext())
    monkeypatch.setattr(jobs,'heartbeat',lambda *_: nullcontext())
    batch_disclosure_worker.run('task')
    assert captured[0]['error'] is remote_error
    if not remote_error:
        assert captured[0]['raw_response'] == json.dumps(results[0]['output'])
        assert captured[0]['result']['transport'] == 'test'
    assert 'close' in events


def test_history_replays_two_answers_but_never_grants_live_disclosure(monkeypatch):
    snapshot, results = sample()
    with pytest.raises(ValueError):
        batch_disclosure.verify_history(snapshot, *results)  # test transport is not a real provider
    validate = scene_disclosure.validate_result
    def test_identity(s, binding, result):
        assert result['transport'] == 'test'
        return validate(s, binding, {**result, 'transport':'provider'})
    monkeypatch.setattr(scene_disclosure, 'validate_result', test_identity)
    monkeypatch.setattr(literature, 'distinct_scene_reviewers', lambda a, b: a['actual_model'] != b['actual_model'])
    assert batch_disclosure.verify_history(snapshot, *results) == {'status':'historical_unverified','can_disclose':False}
    bad = copy.deepcopy(results)
    bad[1]['output']['sections'][0]['status'] = 'FAIL'
    with pytest.raises(ValueError): batch_disclosure.verify_history(snapshot, *bad)
    bad = copy.deepcopy(results)
    bad[1]['actual_model'] = bad[0]['actual_model']
    with pytest.raises(ValueError): batch_disclosure.verify_history(snapshot, *bad)


@pytest.mark.parametrize('field', ['text','pin','author','target','point_of_view','chronology','google','sections'])
def test_snapshot_rejects_changed_inputs(field):
    snapshot, _ = sample()
    if field == 'text': snapshot['previous_text'] += '!'
    if field == 'pin': snapshot['previous_pin']['raw_text_sha256'] = '0'*64
    if field == 'author': snapshot['previous_steps'][0]['actual_model'] = 'other'
    if field == 'target': snapshot['target_source']['project_id'] = 'other'
    if field == 'point_of_view': snapshot['target_source']['world']['frame']['pov_id'] = 'other'
    if field == 'chronology': snapshot['target_source']['world']['frame']['reading_order'] = 1
    if field == 'google': snapshot['bindings'][0]['provider'] = 'gemini'
    if field == 'sections': snapshot['sections'][0]['end'] -= 1
    with pytest.raises(ValueError): batch_disclosure.verify_snapshot(snapshot)


def test_inert_intent_is_idempotent_and_blocks_incomplete_archive(site, monkeypatch):
    from sqlalchemy import select
    from bookfactory import batch_draft_guard, batch_source_guard, campaigns, jobs, providers
    # This fixture is SQLite and tests only the synthetic protocol. The real
    # PostgreSQL lock and triggers are verified separately, never implied here.
    monkeypatch.setattr(batch_source_guard, 'lock', lambda *_,**__: True)
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P+'/projects', json={'title':'Тест'}).json()['id']
    book = client.post(P+f'/projects/{project}/books', json={'title':'Книга'}).json()['id']
    prior = client.post(P+f'/projects/{project}/books/{book}/scenes', json={'title':'Один','text':'Письмо лежало у окна.'}).json()
    target = client.post(P+f'/projects/{project}/books/{book}/scenes', json={'title':'Два','text':''}).json()
    branch = client.post(P+f'/projects/{project}/branches', json={'title':'Работа'}).json()['id']
    snapshot, _ = sample()
    snapshot.update(project_id=project, branch_id=branch)
    previous, current, pin, steps = (snapshot[k] for k in ('previous_source','target_source','previous_pin','previous_steps'))
    previous.update(project_id=project,branch_id=branch,scene_id=prior['id'],scene_revision_id=prior['revision_id'])
    current.update(project_id=project,branch_id=branch,scene_id=target['id'],scene_revision_id=target['revision_id'])
    steps[0]['result_revision_id'] = prior['revision_id']
    pin.update(project_id=project,branch_id=branch,scene_id=prior['id'],revision_id=prior['revision_id'],
               source_sha256=literature.manifest_hash(previous),steps_sha256=literature.manifest_hash(steps),run_id='prior-run')
    with factory.begin() as db:
        old = jobs.Run(id='prior-run',project_id=project,scene_id=prior['id'],kind='write',body_hash='a'*64,
                       status='succeeded',source=copy.deepcopy(previous),routing={},steps=copy.deepcopy(steps))
        run = jobs.Run(id='target-run',project_id=project,scene_id=target['id'],kind='write',body_hash='b'*64,
                       status='queued',stage=0,source=copy.deepcopy(current),steps=[],routing={'batch_draft':{
                           'cursor':1,'campaign_id':'c','pins':[copy.deepcopy(pin)]}})
        db.add_all([old,run]); db.flush()
        db.add(campaigns.Chapter(id='chapter',project_id=project,book_id=book,title='Глава',order=0))
        db.flush()
        db.add(campaigns.Campaign(id='c',project_id=project,chapter_id='chapter',branch_id=branch,
            request_key='test',body_hash='c'*64,scene_ids=[prior['id'],target['id']],kind='write',
            instructions='',config_snapshot={'campaign_workflow_mode':'batch_draft'},cursor=1,job_id=run.id,status='running'))
        db.flush()
        # Isolate intent binding/idempotency; campaign pin verification is not
        # simulated as a successful real review or a provider response.
        monkeypatch.setattr(batch_draft_guard, 'validate_campaign_pins', lambda *_: None)
        intent = batch_disclosure.record_intent(db,run,snapshot)
        assert batch_disclosure.record_intent(db,run,copy.deepcopy(snapshot)).id == intent.id
        monkeypatch.setattr(jobs,'current_run_source',lambda _db, current_run: current_run.source)
        monkeypatch.setattr(scene_disclosure,'freeze_routes',lambda *_: snapshot['bindings'])
        # This unit fixture deliberately has no real catalog rows. PostgreSQL
        # locking and rotated connections are exercised in the dedicated test.
        monkeypatch.setattr(providers,'lock_model_catalogs',lambda *_: None)
        # Preserve test-labelled responses; this only tests the guard plumbing.
        monkeypatch.setattr(literature,'scene_step_identity',lambda _run,_role,step: step if step.get('transport') == 'test' else None)
        assert batch_disclosure.assert_current(db,run,intent)
        _, results = sample()
        for result in results: result['snapshot_hash'] = literature.manifest_hash(snapshot)
        with pytest.raises(ValueError): batch_disclosure.record_result(db,intent,1,results[0])
        validate = scene_disclosure.validate_result
        def test_identity(s, binding, result):
            assert result['transport'] == 'test'
            return validate(s,binding,{**result,'transport':'provider'})
        monkeypatch.setattr(scene_disclosure, 'validate_result', test_identity)
        monkeypatch.setattr(literature, 'distinct_scene_reviewers', lambda a,b: a['actual_model'] != b['actual_model'])
        monkeypatch.setattr(batch_disclosure,'WORKER_AVAILABLE',True)
        prepared,task = batch_disclosure.prepare_review(db,run)
        assert prepared.id == intent.id and prepared.snapshot == snapshot
        assert batch_disclosure.create_task(db,intent).id == task.id
        first_call = batch_disclosure.claim(db,task.id,100)
        assert first_call and first_call['ordinal'] == 1
        from fastapi import HTTPException
        from bookfactory import capabilities, ollama_literary
        with pytest.raises(HTTPException): providers.disable('c1',db)
        with pytest.raises(HTTPException): providers.rotate('c1',providers.Rotate(api_key='synthetic-key-123'),db)
        with pytest.raises(HTTPException): ollama_literary.activate(
            ollama_literary.Activation(project_id=project,connection_id='c1'),db)
        assert capabilities.observe(db,'c1','a','chat','new-version') is False
        import json
        batch_disclosure.finish(db,task.id,first_call['fence'],result=results[0],
                                raw_response=json.dumps(results[0]['output']))
        assert task.status == 'queued' and task.ordinal == 2
        db.flush()
        second_call = batch_disclosure.claim(db,task.id,101)
        assert second_call and second_call['ordinal'] == 2
        batch_disclosure.finish(db,task.id,second_call['fence'],result=results[1],
                                raw_response=json.dumps(results[1]['output']))
        assert task.status == 'checked'  # historical evidence, not a disclosure permit
        assert len(db.scalars(select(batch_disclosure.BatchDisclosureWire)).all()) == 4
        db.flush()
        assert batch_disclosure.inspect_live_evidence(db,run)['can_disclose'] is False
        # This is only a gated candidate, never an installed writer context.
        # Identity/transport checks above are explicitly substituted for test.
        with pytest.raises(ValueError,match='пока недоступна'):
            batch_disclosure.prepare_limited_context(db,run)
        monkeypatch.setattr(batch_disclosure,'CONTEXT_TRANSFER_AVAILABLE',True)
        candidate=batch_disclosure.prepare_limited_context(db,run)
        assert candidate['target_scene_id']==target['id'] and candidate['complete'] is True
        assert ''.join(section['text'] for section in candidate['sections'])==snapshot['previous_text']
        campaign=db.get(campaigns.Campaign,'c'); campaign.status='cancel_requested'; db.flush()
        with pytest.raises(ValueError,match='приостановлена или отменена'):
            batch_disclosure.prepare_limited_context(db,run)
        # A writer whose request already completed under the original fence
        # may save that response even after cancellation was requested.
        run.status='running';run.fence=1
        db.add(batch_disclosure.BatchWriterFence(id='completed-fence',project_id=project,run_id=run.id,fence=1,status='completed'))
        db.flush()
        assert batch_disclosure.prepare_limited_context(db,run)==candidate
        campaign.status='running';run.status='queued';db.flush()
        assert 'previous_scene' not in run.routing.get('writer_context',{}) or not run.routing['writer_context']['previous_scene']
        monkeypatch.setattr(batch_disclosure,'CONTEXT_TRANSFER_AVAILABLE',False)
        # Without the explicit test-only identity replacement, test-labelled
        # responses must never be treated as real model evidence.
        with monkeypatch.context() as check:
            check.setattr(scene_disclosure,'validate_result',validate)
            with pytest.raises(ValueError): batch_disclosure.inspect_live_evidence(db,run)
        from bookfactory import semantic
        secret=semantic.Entity(id=literature.uid(),project_id=project,kind='secret',name='Письмо',aliases=[])
        db.add(secret); db.flush()
        with pytest.raises(ValueError,match='недоступные сведения'):
            batch_disclosure.assert_current(db,run,intent)
        changed = copy.deepcopy(snapshot); changed['target_source']['text'] = 'изменено'
        with pytest.raises(ValueError): batch_disclosure.record_intent(db,run,changed)
        assert len(db.scalars(select(batch_disclosure.BatchDisclosureIntent)).all()) == 1
        first = batch_disclosure.record_result(db,intent,1,results[0])
        assert batch_disclosure.record_result(db,intent,1,results[0]).id == first.id
        assert batch_disclosure.record_result(db,intent,2,results[1]).ordinal == 2
        assert len(db.scalars(select(batch_disclosure.BatchDisclosureResult)).all()) == 2
        other = jobs.Run(id='target-run-2',project_id=project,scene_id=target['id'],kind='write',body_hash='c'*64,
                         status='queued',stage=0,source=copy.deepcopy(current),steps=[],routing={})
        db.add(other); db.flush()
        failed_intent = batch_disclosure.BatchDisclosureIntent(id='failed-intent',project_id=project,
            run_id=other.id,source_run_id=old.id,snapshot=copy.deepcopy(snapshot),
            snapshot_sha256=literature.manifest_hash(snapshot))
        db.add(failed_intent); db.flush()
        failed = copy.deepcopy(results[0]); failed['output']['status']='FAIL'
        failed['output']['sections'][0]['status']='FAIL'
        assert batch_disclosure.record_result(db,failed_intent,1,failed).result['output']['status'] == 'FAIL'
        with pytest.raises(ValueError): batch_disclosure.record_result(db,failed_intent,2,results[1])
        # A previously recorded dispatch is ambiguous, not an invitation to
        # duplicate a possibly paid request after restart.
        task = batch_disclosure.BatchDisclosureTask(id='duplicate-task',project_id=project,intent_id=failed_intent.id,
            status='queued',ordinal=1,fence=1,lease=0)
        db.add(task); db.flush()
        db.add(batch_disclosure.BatchDisclosureWire(id='wire',project_id=project,task_id=task.id,
            ordinal=1,fence=1,kind='dispatch',data={'synthetic':True},
            data_sha256=literature.manifest_hash({'synthetic':True})))
        db.flush()
        monkeypatch.setattr(batch_disclosure,'WORKER_AVAILABLE',True)
        assert batch_disclosure.claim(db,task.id,100) is None
        assert task.status == 'unknown_remote_outcome'
        late_run = jobs.Run(id='target-run-3',project_id=project,scene_id=target['id'],kind='write',body_hash='d'*64,
                            status='queued',stage=0,source=copy.deepcopy(current),steps=[],routing={})
        db.add(late_run); db.flush()
        late_intent = batch_disclosure.BatchDisclosureIntent(id='late-intent',project_id=project,run_id=late_run.id,
            source_run_id=old.id,snapshot=copy.deepcopy(snapshot),snapshot_sha256=literature.manifest_hash(snapshot))
        db.add(late_intent); db.flush()
        late_task = batch_disclosure.BatchDisclosureTask(id='late-task',project_id=project,intent_id=late_intent.id,
            status='running',ordinal=1,fence=1,lease=10)
        db.add(late_task); db.flush()
        dispatch,_ = batch_disclosure.dispatch_input(late_intent,1,1)
        db.add(batch_disclosure.BatchDisclosureWire(id='late-wire',project_id=project,task_id=late_task.id,
            ordinal=1,fence=1,kind='dispatch',data=dispatch,data_sha256=literature.manifest_hash(dispatch)))
        db.flush()
        assert batch_disclosure.expire(late_task,10); db.flush()
        batch_disclosure.finish(db,late_task.id,1,result=results[0],raw_response=json.dumps(results[0]['output']))
        assert late_task.status == 'unknown_remote_outcome'
        assert db.scalar(select(batch_disclosure.BatchDisclosureWire).where(
            batch_disclosure.BatchDisclosureWire.task_id==late_task.id,
            batch_disclosure.BatchDisclosureWire.kind=='receipt')) is not None
        assert db.scalar(select(batch_disclosure.BatchDisclosureResult).where(
            batch_disclosure.BatchDisclosureResult.intent_id==late_intent.id)) is None
        with pytest.raises(HTTPException,match='Настройки заняты'):
            providers.lock_model_configuration(db)
        note='Все старые процессы исполнителя остановлены и проверены в панели управления.'
        with pytest.raises(ValueError):
            batch_disclosure.attest_stopped_worker(db,late_task.id,note,False)
        batch_disclosure.attest_stopped_worker(db,late_task.id,note,True)
        with pytest.raises(HTTPException,match='Настройки заняты'):
            providers.lock_model_configuration(db)  # second unknown outcome still blocks
        batch_disclosure.attest_stopped_worker(db,task.id,note,True)
        providers.lock_model_configuration(db)
        assert late_task.status == task.status == 'unknown_remote_outcome'
        assert batch_disclosure.claim(db,late_task.id,100) is None
    assert client.get(P+f'/projects/{project}/archive-export?include_evidence=true').status_code == 409


def test_intent_migration_refuses_mutation_and_nonempty_downgrade(monkeypatch):
    import importlib.util
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import DBAPIError
    path = Path(__file__).parents[1]/'alembic'/'versions'/'0067_batch_disclosure_intents.py'
    spec = importlib.util.spec_from_file_location('batch_disclosure_migration_test', path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE literature_projects (id VARCHAR(36) PRIMARY KEY)'))
        conn.execute(text('CREATE TABLE editorial_runs (id VARCHAR(36) PRIMARY KEY)'))
        monkeypatch.setattr(module, 'op', Operations(MigrationContext.configure(conn)))
        module.upgrade()
        conn.execute(text("INSERT INTO batch_disclosure_intents VALUES ('i','p','r','s','{}','hash')"))
    for sql in ("UPDATE batch_disclosure_intents SET snapshot_sha256='changed'", 'DELETE FROM batch_disclosure_intents'):
        with pytest.raises(DBAPIError):
            with engine.begin() as conn: conn.execute(text(sql))
    with engine.begin() as conn:
        monkeypatch.setattr(module, 'op', Operations(MigrationContext.configure(conn)))
        with pytest.raises(RuntimeError, match='Cannot discard'):
            module.downgrade()
    engine.dispose()


def test_result_migration_refuses_mutation_and_nonempty_downgrade(monkeypatch):
    import importlib.util
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import DBAPIError
    path = Path(__file__).parents[1]/'alembic'/'versions'/'0069_batch_disclosure_results.py'
    spec = importlib.util.spec_from_file_location('batch_disclosure_result_migration_test', path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE literature_projects (id VARCHAR(36) PRIMARY KEY)'))
        conn.execute(text('CREATE TABLE batch_disclosure_intents (id VARCHAR(36) PRIMARY KEY)'))
        monkeypatch.setattr(module, 'op', Operations(MigrationContext.configure(conn)))
        module.upgrade()
        conn.execute(text("INSERT INTO batch_disclosure_results VALUES ('i','p','intent',1,'{}','hash')"))
    for sql in ("UPDATE batch_disclosure_results SET result_sha256='changed'", 'DELETE FROM batch_disclosure_results'):
        with pytest.raises(DBAPIError):
            with engine.begin() as conn: conn.execute(text(sql))
    with engine.begin() as conn:
        monkeypatch.setattr(module, 'op', Operations(MigrationContext.configure(conn)))
        with pytest.raises(RuntimeError, match='Cannot discard'):
            module.downgrade()
    engine.dispose()


def test_dispatch_migration_is_immutable_and_timeout_does_not_retry(monkeypatch):
    import importlib.util
    from pathlib import Path
    from types import SimpleNamespace
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, text
    from sqlalchemy.exc import DBAPIError
    path = Path(__file__).parents[1]/'alembic'/'versions'/'0070_batch_disclosure_dispatch.py'
    spec = importlib.util.spec_from_file_location('batch_dispatch_migration_test', path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    engine = create_engine('sqlite://')
    with engine.begin() as conn:
        conn.execute(text('CREATE TABLE literature_projects (id VARCHAR(36) PRIMARY KEY)'))
        conn.execute(text('CREATE TABLE batch_disclosure_intents (id VARCHAR(36) PRIMARY KEY)'))
        monkeypatch.setattr(module, 'op', Operations(MigrationContext.configure(conn)))
        module.upgrade()
        conn.execute(text("INSERT INTO batch_disclosure_tasks VALUES ('t','p','i','running',1,1,10,NULL)"))
        conn.execute(text("INSERT INTO batch_disclosure_wires VALUES ('w','p','t',1,1,'dispatch','{}','hash')"))
    for sql in ("UPDATE batch_disclosure_wires SET data_sha256='changed'", 'DELETE FROM batch_disclosure_wires'):
        with pytest.raises(DBAPIError):
            with engine.begin() as conn: conn.execute(text(sql))
    with engine.begin() as conn:
        monkeypatch.setattr(module, 'op', Operations(MigrationContext.configure(conn)))
        with pytest.raises(RuntimeError, match='Cannot discard'):
            module.downgrade()
    task = SimpleNamespace(status='running',lease=10,fence=1,error=None)
    assert batch_disclosure.expire(task,10)
    assert task.status == 'unknown_remote_outcome' and task.fence == 2
    assert not batch_disclosure.expire(task,11)
    engine.dispose()


def test_portable_batch_disclosure_is_inert_and_tamper_evident(monkeypatch):
    from types import SimpleNamespace
    from bookfactory import portable_batch_disclosure
    snapshot, results = sample()
    snapshot['previous_pin']['run_id'] = 'old-run'
    for result in results: result['snapshot_hash'] = literature.manifest_hash(snapshot)
    intent = SimpleNamespace(id='intent',project_id='p',run_id='new-run',source_run_id='old-run',
        snapshot=snapshot,snapshot_sha256=literature.manifest_hash(snapshot))
    rows = [SimpleNamespace(id=f'result-{i}',project_id='p',intent_id=intent.id,ordinal=i,
                            result=result,result_sha256=literature.manifest_hash(result))
            for i,result in enumerate(results,1)]
    revisions={'r1':SimpleNamespace(id='r1',scene_id='s1',text=snapshot['previous_text'],
                                    sha256=literature.digest(snapshot['previous_text'])),
               'r2':SimpleNamespace(id='r2',scene_id='s2',text='',sha256=literature.digest(''))}
    bundle=portable_batch_disclosure.capture(intent,rows)
    with pytest.raises(ValueError): portable_batch_disclosure.verify(bundle,'p',revisions)
    validate=scene_disclosure.validate_result
    def test_identity(s, binding, result):
        assert result['transport'] == 'test'
        return validate(s,binding,{**result,'transport':'provider'})
    monkeypatch.setattr(scene_disclosure, 'validate_result', test_identity)
    monkeypatch.setattr(literature, 'distinct_scene_reviewers', lambda a,b: a['actual_model'] != b['actual_model'])
    assert portable_batch_disclosure.verify(bundle,'p',revisions)['can_disclose'] is False
    forged=copy.deepcopy(bundle)
    forged['value']['snapshot']['previous_text'] += '!'
    forged['value']['snapshot_sha256']=literature.manifest_hash(forged['value']['snapshot'])
    forged['sha256']=literature.manifest_hash(forged['value'])
    with pytest.raises(ValueError): portable_batch_disclosure.verify(forged,'p',revisions)
    forged=copy.deepcopy(bundle); forged['value']['results'][0]['ordinal']=2
    forged['sha256']=literature.manifest_hash(forged['value'])
    with pytest.raises(ValueError): portable_batch_disclosure.verify(forged,'p',revisions)
