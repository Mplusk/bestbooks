"""Synthetic end-to-end attempt: never treats the fake adapter as a provider."""

import copy
import json
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from bookfactory import literature, branches, campaigns, capabilities, jobs, permits, providers, qualification, semantic, settings, writer_context
from bookfactory.adapters import Result
from bookfactory.lqe_metrics import KEYS
from test_campaigns import client  # noqa: F401


@pytest.mark.parametrize('scenario', ['clean', 'many', 'continuity_many', 'continuity_disabled_between', 'continuity_guard_missing', 'soft', 'hard', 'stale', 'tampered', 'quality_soft',
                                     'quality_unsafe', 'resume_review', 'resume_user', 'resume_process', 'resume_provider',
                                     'archive_cancel', 'archive_cancel_pending', 'archive_stale',
                                     'archive_cancel_inflight', 'archive_cancel_unknown', 'archive_cancel_lease',
                                         'archive_disclosure', 'continuity', 'continuity_soft', 'continuity_hard'])
def test_two_scene_executor_with_explicit_test_only_identity_gate(client, monkeypatch, tmp_path, scenario, real_pg_guard=False):
    monkeypatch.setattr(campaigns, 'BATCH_DRAFT_AVAILABLE', True)
    if scenario in {'continuity','continuity_many','continuity_soft','continuity_hard','continuity_disabled_between','continuity_guard_missing'}:
        from bookfactory import batch_disclosure
        monkeypatch.setattr(batch_disclosure,'WORKER_AVAILABLE',True)
        monkeypatch.setattr(batch_disclosure,'CONTEXT_TRANSFER_AVAILABLE',True)
    monkeypatch.setattr(jobs, 'SessionLocal', client.factory)
    monkeypatch.setattr(jobs, 'heartbeat', lambda *_: nullcontext())
    monkeypatch.setattr(permits, 'permit', lambda *_: nullcontext())
    monkeypatch.setattr(capabilities, 'observe', lambda *_: None)
    monkeypatch.setattr(providers, 'require_operation', lambda *args, **kwargs: None)
    monkeypatch.setattr(qualification, 'current', lambda *args: {'status': 'qualified', 'configuration_hash': 'synthetic'})
    monkeypatch.setattr(qualification, 'qualifies_for_automatic_acceptance', lambda *_: True)

    # Test-only identity gate: all saved responses remain transport=test. This
    # substitution cannot establish real provider provenance or qualification.
    def test_identity(run, role, step):
        binding = run.routing.get('bindings', {}).get(role, {})
        if (step.get('transport') != 'test' or step.get('provider') != binding.get('provider')
            or step.get('model') != binding.get('model') or not step.get('actual_model')):
            return None
        return step
    def test_distinct(a, b):
        return bool(a and b and a.get('transport') == b.get('transport') == 'test'
                    and a.get('actual_model') != b.get('actual_model'))
    actual_identity, actual_distinct = literature.scene_step_identity, literature.distinct_scene_reviewers
    monkeypatch.setattr(literature, 'scene_step_identity', test_identity)
    monkeypatch.setattr(literature, 'distinct_scene_reviewers', test_distinct)

    original_snapshot = settings.snapshot
    def autopilot_snapshot(db):
        value = original_snapshot(db)
        value['policies']['values']['mode'] = 'autopilot'
        return value
    monkeypatch.setattr(settings, 'snapshot', autopilot_snapshot)
    text = 'Кот нашёл письмо.'
    calls = []
    from threading import Event
    started, release = Event(), Event()
    class Transport:
        def count_tokens(self, *_): return 100
        def close(self): pass
        def generate(self, model, family, instructions, payload, limit, schema, stream=False):
            calls.append(model)
            if not schema:
                if scenario in {'archive_cancel_inflight', 'archive_cancel_unknown', 'archive_cancel_lease'}:
                    started.set()
                    if not release.wait(20):
                        raise RuntimeError('Тест не освободил ответ')
                    if scenario == 'archive_cancel_unknown':
                        from bookfactory.adapters import ProviderError
                        raise ProviderError('unknown_remote_outcome')
                result = text
            elif 'facts' in schema['properties']:
                result = json.dumps({'facts': []})
            elif 'coverage' in schema['properties']:
                findings = []
                if scenario in {'quality_soft', 'quality_unsafe'}:
                    findings = [{'criterion': 'plot' if scenario == 'quality_unsafe' else 'style',
                                 'severity': 'LOW', 'quote': text, 'explanation': 'Проверить нюанс',
                                 'recommendation': 'Рассмотреть формулировку'}]
                result = json.dumps({'spelling': 'CLEAR', 'punctuation': 'CLEAR', 'contradictions': 'CLEAR',
                    'coverage': [{'criterion': k, 'status': 'CHECKED', 'quote': text, 'reason': 'Тест'} for k in KEYS],
                    'findings': findings}, ensure_ascii=False)
            elif 'sections' in schema['properties']:
                sections=json.loads(payload)['sections']
                result=json.dumps({'status':'PASS','sections':[{'id':item['id'],'status':'PASS','reason':'Тест'}
                                                              for item in sections]},ensure_ascii=False)
            else:
                value = {'findings': [], 'summary': 'Тест'}
                if model == 'synthetic-style_reviewer' and (scenario in {'soft', 'hard', 'stale', 'tampered','continuity_soft'}
                    or (scenario=='continuity_hard' and index==1)):
                    value['findings'] = [{'severity': 'minor', 'category': 'CONTINUITY' if scenario in {'hard','continuity_hard'} else 'STYLE',
                                          'quote': text, 'message': 'Проверить ритм', 'suggestion': 'Рассмотреть формулировку'}]
                if 'plan_compliance' in schema['properties']:
                    value.update(plan_compliance={'status': 'PASS', 'reason': 'Тест', 'quote': text},
                                 extraction_coverage={'status': 'PASS', 'reason': 'Тест'})
                result = json.dumps(value, ensure_ascii=False)
            return Result(result, model, 'synthetic-response', {})
    monkeypatch.setattr(jobs, 'adapter', lambda _connection: Transport())
    monkeypatch.setattr(jobs, 'get_binding', lambda _db, binding: (
        SimpleNamespace(id='synthetic', provider=binding['provider'], generation=None), SimpleNamespace(), 'test'))

    roles = ['writer', 'extractor', 'continuity_reviewer', 'style_reviewer', 'quality', 'quality_verifier']
    bindings = {role: {'connection_id': 'synthetic-' + ('openai' if i % 2 == 0 else 'ollama'),
                       'provider': 'openai' if i % 2 == 0 else 'ollama', 'model': 'synthetic-' + role,
                       'family': 'test', 'fallbacks': []} for i, role in enumerate(roles)}
    project = client.post('/api/v1/projects', json={'title': 'Мир'}).json()
    base = '/api/v1/projects/' + project['id']
    book = client.post(base + '/books', json={'title': 'Книга'}).json()
    scene_count = 8 if scenario in {'many', 'continuity_many'} else 2
    scenes = [client.post(base + '/books/' + book['id'] + '/scenes', json={'title': str(i), 'text': ''}).json() for i in range(scene_count)]
    chapter = client.post(base + '/books/' + book['id'] + '/chapters', json={'title': 'Глава'}).json()
    for i, scene in enumerate(scenes):
        client.post(base + '/chapters/' + chapter['id'] + '/scenes', json={'scene_id': scene['id'], 'order': i})
    docs = {}
    for kind in ('style', 'plan'):
        doc = client.post(base + '/documents', json={'kind': kind, 'title': kind, 'content': 'Синтетический тест'}).json()
        assert client.post(base + '/documents/' + doc['id'] + '/approve').status_code == 200
        docs[kind] = doc['id']
    with client.factory.begin() as db:
        for provider in ('openai', 'ollama'):
            db.add(providers.Connection(id='synthetic-'+provider, provider=provider, name='test',
                                        generation=1, enabled=True, managed=False, secret=''))
        db.add(providers.Profile(scope='workspace', preset='custom', bindings={
            role: {k: v for k, v in binding.items() if k != 'provider'} for role, binding in bindings.items()}))
        pov = None
        if scenario in {'archive_disclosure','continuity','continuity_many','continuity_soft','continuity_hard','continuity_disabled_between','continuity_guard_missing'}:
            pov = semantic.Entity(id=literature.uid(),project_id=project['id'],kind='character',name='Кот',aliases=[])
            db.add(pov); db.flush()
        for i, scene in enumerate(scenes):
            db.add(semantic.SceneScope(scene_id=scene['id'], project_id=project['id'], at=i, reading_order=i,
                                       layer='reality', plan_id=docs['plan'],pov_id=pov.id if pov else None))
    branch = client.post(base + '/branches', json={'title': 'Черновики'}).json()
    response = client.post('/api/v1/campaigns', headers={'Idempotency-Key': 'batch'}, json={
        'project_id': project['id'], 'chapter_id': chapter['id'], 'branch_id': branch['id'],
        'scene_ids': [s['id'] for s in scenes], 'kind': 'write', 'workflow_mode': 'batch_draft'})
    assert response.status_code == 202, response.text
    with client.factory() as db:
        before_commits = db.scalar(select(func.count()).select_from(branches.CanonCommit))
        before_accepted = [db.get(branches.BranchHead, (branch['id'], s['id'])).accepted_revision_id for s in scenes]

    def start_fixture(db, data, key, commit):
        from bookfactory.lqe_independent import BLIND_REVIEW_METHOD
        source = jobs.scene_context(db, data.project_id, data.scene_id, data.branch_id)
        context = writer_context.build(db, data.project_id, data.scene_id, data.branch_id, source)
        run = jobs.Run(id=literature.uid(), project_id=data.project_id, scene_id=data.scene_id, kind='write',
            request_key=key, body_hash='synthetic', status='queued', source=source, instructions='', steps=[],
            routing={**providers.effective(db, data.project_id, book['id']), 'qualification_hash': 'synthetic', 'sequence': roles[:], 'bindings': copy.deepcopy(bindings),
                     'writer_context': context, 'writer_context_sha256': literature.manifest_hash(context),
                     'triage_method': 'triage-v1',
                     'quality_verifier_method': BLIND_REVIEW_METHOD, 'quality_verifier_role': 'quality_verifier',
                     'configuration': {'policies': {'values': {}}, 'limits': {'values': {}}}, 'preset': 'custom'})
        db.add(run)
        db.flush()
        return run
    monkeypatch.setattr(jobs, 'start', start_fixture)

    def restore_historical(expected_status, expected_cursor, has_pending):
        import io, zipfile
        from test_restore_original_ids import client_for, post_archive
        from bookfactory.history import ArchiveHistory
        archive = client.get(base + '/archive-export?include_evidence=true')
        assert archive.status_code == 200, archive.text
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
            data = json.loads(z.read('project.json'))
        history = next(h for h in data['history'] if h['kind'] == 'batch_warning')
        if scenario == 'archive_disclosure':
            disclosure = next(h for h in data['history'] if h['kind'] == 'batch_disclosure')
            assert len(disclosure['data']['archived_batch_disclosure']['value']['results']) == 2
            assert len(disclosure['data']['archived_batch_disclosure']['value']['dispatch_history']['value']['wires']) == 4
            from bookfactory.archive_full import Archive, validate_archive
            broken = copy.deepcopy(data)
            broken['history'] = [h for h in broken['history'] if h['kind'] != 'batch_warning']
            with pytest.raises(ValueError,match='история пакетной кампании'):
                validate_archive(Archive.model_validate(broken),allow_original_canon=True)
            broken = copy.deepcopy(data)
            proof = next(h for h in broken['history'] if h['kind'] == 'batch_disclosure')['data']['archived_batch_disclosure']
            proof['value']['snapshot']['target_source']['scene_id'] = 'other'
            proof['value']['snapshot_sha256'] = literature.manifest_hash(proof['value']['snapshot'])
            proof['sha256'] = literature.manifest_hash(proof['value'])
            with pytest.raises(ValueError):
                validate_archive(Archive.model_validate(broken),allow_original_canon=True)
            for alteration in ('payload','raw'):
                broken=copy.deepcopy(data)
                proof=next(h for h in broken['history'] if h['kind']=='batch_disclosure')['data']['archived_batch_disclosure']
                dispatch=proof['value']['dispatch_history']
                wires=dispatch['value']['wires']
                if alteration=='payload':
                    wire=next(row for row in wires if row['kind']=='dispatch')
                    wire['data']['payload_sha256']='0'*64
                else:
                    wire=next(row for row in wires if row['kind']=='receipt')
                    wire['data']['raw_response']='{}'
                wire['data_sha256']=literature.manifest_hash(wire['data'])
                dispatch['sha256']=literature.manifest_hash(dispatch['value'])
                proof['sha256']=literature.manifest_hash(proof['value'])
                with pytest.raises(ValueError):
                    validate_archive(Archive.model_validate(broken),allow_original_canon=True)
        archived = history['data']['archived_batch_warning']
        bundle = archived['value']
        assert bundle['method'] == 'batch-warning-history-v2'
        assert bundle['status'] == expected_status and bundle['cursor'] == expected_cursor
        assert bool(bundle['unfinished_run']) == has_pending
        if has_pending:
            assert bundle['unfinished_run']['status'] == ('unknown_remote_outcome' if scenario in {'archive_cancel_unknown','archive_cancel_lease'} else 'cancelled')
            assert bundle['unfinished_run']['evidence_status'] == 'not_verified'
            assert all(step.get('transport') in (None, 'test') for step in bundle['unfinished_run']['steps'])
            if scenario == 'archive_cancel_inflight':
                assert bundle['unfinished_run']['steps'][0]['output'] == text
            if scenario in {'archive_cancel_unknown','archive_cancel_lease'}:
                assert bundle['unfinished_run']['error'] == ('unknown_remote_outcome' if scenario == 'archive_cancel_unknown' else 'Прервана связь с исполнителем')
        from bookfactory.portable_batch_warnings import verify
        revisions = {r['id']: SimpleNamespace(**r) for r in data['revisions']}
        if expected_cursor:
            forged = copy.deepcopy(archived)
            forged['value']['entries'][0]['run']['source']['text'] = 'Подмена'
            forged['sha256'] = literature.manifest_hash(forged['value'])
            with pytest.raises(ValueError):
                verify(forged, project['id'], revisions)
        if has_pending:
            forged = copy.deepcopy(archived)
            forged['value']['unfinished_run']['routing']['batch_draft']['cursor'] = 999
            forged['sha256'] = literature.manifest_hash(forged['value'])
            with pytest.raises(ValueError):
                verify(forged, project['id'], revisions)
            from bookfactory.archive_full import Archive, validate_archive
            altered = copy.deepcopy(data)
            altered_history = next(h for h in altered['history'] if h['kind'] == 'batch_warning')
            altered_bundle = altered_history['data']['archived_batch_warning']
            altered_bundle['value']['unfinished_run']['status'] = 'succeeded'
            altered_bundle['sha256'] = literature.manifest_hash(altered_bundle['value'])
            with pytest.raises(ValueError):
                validate_archive(Archive.model_validate(altered), allow_original_canon=True)
        restored, engine = client_for(tmp_path / ('historical-' + scenario + '.db'))
        try:
            result = post_archive(restored, archive.content)
            assert result.status_code == 201, result.text
            from sqlalchemy.orm import Session
            with Session(engine) as db:
                assert db.scalar(select(ArchiveHistory.id).where(ArchiveHistory.kind == 'batch_warning'))
                assert db.scalar(select(campaigns.Campaign.id)) is None
                if scenario == 'archive_disclosure':
                    from bookfactory.batch_disclosure import (BatchDisclosureIntent, BatchDisclosureResult,
                        BatchDisclosureTask, BatchDisclosureWire, BatchDisclosureRelease)
                    assert db.scalar(select(BatchDisclosureIntent.id)) is None
                    assert db.scalar(select(BatchDisclosureResult.id)) is None
                    assert db.scalar(select(BatchDisclosureTask.id)) is None
                    assert db.scalar(select(BatchDisclosureWire.id)) is None
                    assert db.scalar(select(BatchDisclosureRelease.id)) is None
                assert db.scalar(select(jobs.Run.id)) is None
                assert db.scalar(select(func.count()).select_from(branches.CanonCommit)) == before_commits
            repeated = restored.get(base + '/archive-export?include_evidence=true')
            assert repeated.status_code == 200, repeated.text
            with zipfile.ZipFile(io.BytesIO(repeated.content)) as z:
                repeated_data = json.loads(z.read('project.json'))
            assert next(h for h in repeated_data['history'] if h['kind'] == 'batch_warning') == history
            if scenario == 'archive_disclosure':
                assert next(h for h in repeated_data['history'] if h['kind'] == 'batch_disclosure') == disclosure
        finally:
            restored.close()
            engine.dispose()

    actual_call=jobs.call
    from bookfactory import scene_disclosure
    real_scene_validate=scene_disclosure.validate_result
    for index in range(scene_count):
        if scenario == 'continuity_many':
            text=f'Кот нашёл письмо номер {index}.'
        if scenario == 'continuity_disabled_between' and index == 1:
            monkeypatch.setattr(batch_disclosure,'WORKER_AVAILABLE',False)
            monkeypatch.setattr(batch_disclosure,'CONTEXT_TRANSFER_AVAILABLE',False)
        with client.factory() as db:
            campaigns.tick_campaigns(db)
        campaign = client.get('/api/v1/campaigns/' + response.json()['id']).json()
        assert campaign['status'] == 'running', campaign
        if scenario == 'continuity_disabled_between' and index == 1:
            before_calls=len(calls)
            jobs.execute.run(campaign['job_id'])
            with client.factory() as db:
                run=db.get(jobs.Run,campaign['job_id'])
                assert run.status=='paused_review' and 'отключена' in run.error
            assert len(calls)==before_calls
            return
        if scenario in {'continuity','continuity_many','continuity_soft','continuity_hard','continuity_guard_missing'} and index > 0:
            from bookfactory import batch_disclosure, batch_disclosure_worker, scene_disclosure, dispatcher, db as db_module
            from bookfactory import batch_source_guard
            monkeypatch.setattr(batch_disclosure,'WORKER_AVAILABLE',True)
            monkeypatch.setattr(batch_disclosure,'CONTEXT_TRANSFER_AVAILABLE',True)
            # SQLite has no database triggers; positive test only, never provider evidence.
            if not real_pg_guard:
                monkeypatch.setattr(batch_source_guard,'lock',lambda *_,**__: True)
                monkeypatch.setattr(batch_source_guard,'installed',lambda *_: True)
            route=[{'connection_id':bindings[role]['connection_id'],'provider':bindings[role]['provider'],
                    'model':bindings[role]['model'],'family':'test','credential_generation':1}
                   for role in ('continuity_reviewer','style_reviewer')]
            monkeypatch.setattr(scene_disclosure,'freeze_routes',lambda *_: route)
            monkeypatch.setattr(providers,'lock_model_catalogs',lambda *_: None)
            monkeypatch.setattr(providers,'get_binding',lambda _db,b: (
                SimpleNamespace(id=b['connection_id'],provider=b['provider'],generation=1,managed=False),
                SimpleNamespace(model=b['model']), 'test'))
            monkeypatch.setattr(providers,'adapter',lambda _connection: Transport())
            monkeypatch.setattr(capabilities,'generation_limits',lambda *args,**kwargs:(64000,8000))
            real_validate=real_scene_validate
            def validate_test_transport(s,b,r):
                assert r['transport']=='test'
                return real_validate(s,b,{**r,'transport':'provider'})
            monkeypatch.setattr(scene_disclosure,'validate_result',validate_test_transport)
            monkeypatch.setattr(dispatcher,'SessionLocal',client.factory)
            monkeypatch.setattr(db_module,'SessionLocal',client.factory)
            monkeypatch.setattr(jobs.execute,'apply_async',lambda **_kwargs: None)
            monkeypatch.setattr(batch_disclosure_worker.run,'apply_async',lambda **_kwargs: None)
            observed=[]
            def observe(binding,connection,role,source,*args,**kwargs):
                if role=='writer':
                    observed.append(copy.deepcopy(source.get('writer_context')))
                    if real_pg_guard:
                        from sqlalchemy import text as sql_text
                        from sqlalchemy.exc import DBAPIError
                        with client.factory.begin() as probe:
                            # The marker is committed before the fake network
                            # call. Both competing writes must be rejected.
                            with pytest.raises(DBAPIError):
                                with probe.begin_nested():
                                    probe.execute(sql_text('UPDATE literature_projects SET title=:x WHERE id=:id'),
                                                  {'x':'forbidden-in-flight','id':project['id']})
                            with pytest.raises(DBAPIError):
                                with probe.begin_nested():
                                    probe.execute(sql_text('UPDATE provider_connections SET generation=generation+1 WHERE id=:id'),
                                                  {'id':binding['connection_id']})
                return actual_call(binding,connection,role,source,*args,**kwargs)
            monkeypatch.setattr(jobs,'call',observe)
            if scenario=='continuity_guard_missing':
                monkeypatch.setattr(batch_source_guard,'installed',lambda *_:False)
                before_calls=len(calls)
                jobs.execute.run(campaign['job_id'])
                with client.factory() as db:
                    run=db.get(jobs.Run,campaign['job_id'])
                    assert run.status=='paused_review' and 'PostgreSQL' in run.error
                assert len(calls)==before_calls
                return
            jobs.execute.run(campaign['job_id'])
            with client.factory() as db:
                run=db.get(jobs.Run,campaign['job_id'])
                assert run.status=='waiting_disclosure',run.error
                task=db.scalar(select(batch_disclosure.BatchDisclosureTask).join(batch_disclosure.BatchDisclosureIntent,
                    batch_disclosure.BatchDisclosureTask.intent_id==batch_disclosure.BatchDisclosureIntent.id).where(
                    batch_disclosure.BatchDisclosureIntent.run_id==campaign['job_id']))
                assert task and task.status=='queued'
                intent=db.get(batch_disclosure.BatchDisclosureIntent,task.intent_id)
                assert intent.snapshot['method']==batch_disclosure.METHOD_V2
                task_id=task.id
            batch_disclosure_worker.run(task_id)
            batch_disclosure_worker.run(task_id)
            with client.factory() as db:
                assert db.get(batch_disclosure.BatchDisclosureTask,task_id).status=='checked'
                assert len(db.scalars(select(batch_disclosure.BatchDisclosureWire).where(
                    batch_disclosure.BatchDisclosureWire.task_id==task_id)).all())==4
            dispatcher.dispatch()
            with client.factory() as db: assert db.get(jobs.Run,campaign['job_id']).status=='queued'
        if scenario == 'archive_disclosure' and index == 1:
            from bookfactory import batch_disclosure, scene_disclosure
            with client.factory.begin() as db:
                obj=db.get(campaigns.Campaign,response.json()['id']); run=db.get(jobs.Run,campaign['job_id'])
                pin=copy.deepcopy(obj.config_snapshot['batch_pins'][-1]); prior=db.get(jobs.Run,pin['run_id'])
                route=[{'connection_id':'x1','provider':'openai','model':'review-a','family':'test','credential_generation':1},
                       {'connection_id':'x2','provider':'ollama','model':'review-b','family':'test','credential_generation':1}]
                snapshot={'method':batch_disclosure.METHOD,'project_id':project['id'],'campaign_id':obj.id,'branch_id':branch['id'],
                    'cursor':1,'previous_pin':pin,'previous_source':copy.deepcopy(prior.source),'previous_steps':copy.deepcopy(prior.steps),
                    'target_source':copy.deepcopy(run.source),'previous_text':prior.source['text'],
                    'sections':scene_disclosure.sections(prior.source['text']),'bindings':route,'contract':scene_disclosure.contract()}
                intent=batch_disclosure.record_intent(db,run,snapshot)
                real_validate=scene_disclosure.validate_result
                def test_validate(s,b,r):
                    assert r['transport']=='test'
                    return real_validate(s,b,{**r,'transport':'provider'})
                monkeypatch.setattr(scene_disclosure,'validate_result',test_validate)
                for ordinal,b in enumerate(route,1):
                    result={'provider':b['provider'],'model':b['model'],'actual_model':b['model'],'transport':'test',
                        'response_id':'synthetic','snapshot_hash':literature.manifest_hash(snapshot),
                        'output':{'status':'PASS','sections':[{'id':section['id'],'status':'PASS','reason':'Тест'}
                                                             for section in snapshot['sections']]}}
                    batch_disclosure.record_result(db,intent,ordinal,result)
                task=batch_disclosure.BatchDisclosureTask(id=literature.uid(),project_id=project['id'],intent_id=intent.id,
                    status='checked',ordinal=2,fence=2,lease=0)
                db.add(task); db.flush()
                results=list(db.scalars(select(batch_disclosure.BatchDisclosureResult).where(
                    batch_disclosure.BatchDisclosureResult.intent_id==intent.id).order_by(batch_disclosure.BatchDisclosureResult.ordinal)))
                for row in results:
                    dispatch,_=batch_disclosure.dispatch_input(intent,row.ordinal,row.ordinal)
                    wire=batch_disclosure.BatchDisclosureWire(id=literature.uid(),project_id=project['id'],task_id=task.id,
                        ordinal=row.ordinal,fence=row.ordinal,kind='dispatch',data=dispatch,
                        data_sha256=literature.manifest_hash(dispatch))
                    db.add(wire); db.flush()
                    receipt={'dispatch_id':wire.id,'dispatch_sha256':wire.data_sha256,
                             'raw_response':json.dumps(row.result['output']),'result':copy.deepcopy(row.result)}
                    db.add(batch_disclosure.BatchDisclosureWire(id=literature.uid(),project_id=project['id'],task_id=task.id,
                        ordinal=row.ordinal,fence=row.ordinal,kind='receipt',data=receipt,
                        data_sha256=literature.manifest_hash(receipt)))
            assert client.post('/api/v1/campaigns/' + response.json()['id'] + '/cancel').status_code == 200
            with client.factory() as db: campaigns.tick_campaigns(db)
            assert client.get(base + '/archive-export?include_evidence=true').status_code == 200
            with client.factory.begin() as db:
                db.get(batch_disclosure.BatchDisclosureTask,task.id).status='running'
            assert client.get(base + '/archive-export?include_evidence=true').status_code == 409
            with client.factory.begin() as db:
                db.get(batch_disclosure.BatchDisclosureTask,task.id).status='checked'
            restore_historical('cancelled',1,True)
            return
        if scenario in {'archive_cancel_inflight', 'archive_cancel_unknown', 'archive_cancel_lease'}:
            from concurrent.futures import ThreadPoolExecutor
            try:
                with ThreadPoolExecutor(max_workers=1) as pool:
                    worker = pool.submit(jobs.execute.run, campaign['job_id'])
                    assert started.wait(20)
                    if scenario == 'archive_cancel_lease':
                        from bookfactory import dispatcher
                        monkeypatch.setattr(dispatcher, 'SessionLocal', client.factory)
                        with client.factory.begin() as db:
                            db.get(jobs.Run, campaign['job_id']).lease = 0
                        dispatcher.dispatch()
                        from fastapi import FastAPI
                        from fastapi.testclient import TestClient
                        from bookfactory.db import get_db
                        app = FastAPI()
                        app.include_router(jobs.router, prefix='/api/v1')
                        def override():
                            with client.factory() as db:
                                yield db
                        app.dependency_overrides[get_db] = override
                        with TestClient(app) as job_client:
                            denied = job_client.post('/api/v1/jobs/' + campaign['job_id'] + '/cancel')
                            assert denied.status_code == 409 and 'неизвестен' in denied.text
                        with client.factory() as db:
                            assert db.get(jobs.Run, campaign['job_id']).status == 'unknown_remote_outcome'
                    assert client.post('/api/v1/campaigns/' + response.json()['id'] + '/cancel').status_code == 200
                    if scenario != 'archive_cancel_lease':
                        for _ in range(2):
                            with client.factory() as db:
                                campaigns.tick_campaigns(db)
                            with client.factory() as db:
                                current = db.get(campaigns.Campaign, response.json()['id'])
                                assert current.status == 'cancel_requested'
                                assert db.get(jobs.Run, current.job_id).status == 'cancel_requested'
                        from fastapi import FastAPI
                        from fastapi.testclient import TestClient
                        from bookfactory.db import get_db
                        app = FastAPI()
                        app.include_router(jobs.router, prefix='/api/v1')
                        def override():
                            with client.factory() as db:
                                yield db
                        app.dependency_overrides[get_db] = override
                        with TestClient(app) as job_client:
                            for _ in range(2):
                                repeated = job_client.post('/api/v1/jobs/' + campaign['job_id'] + '/cancel')
                                assert repeated.status_code == 200 and repeated.json()['status'] == 'cancel_requested'
                        assert client.get(base + '/archive-export?include_evidence=true').status_code == 409
                    release.set()
                    worker.result(timeout=20)
            finally:
                release.set()
            with client.factory() as db:
                campaigns.tick_campaigns(db)
            assert client.get('/api/v1/campaigns/' + response.json()['id']).json()['status'] == 'cancelled'
            restore_historical('cancelled', 0, True)
            return
        for _ in range(20):
            jobs.execute.run(campaign['job_id'])
            with client.factory() as db:
                run = db.get(jobs.Run, campaign['job_id'])
                if run.status != 'queued':
                    break
        with client.factory() as db:
            run = db.get(jobs.Run, campaign['job_id'])
            if scenario == 'hard' or (scenario=='continuity_hard' and index==1):
                assert run.status == 'paused_review', (run.status, run.error)
                assert all(s.get('transport') in (None, 'test') for s in run.steps)
                break
            assert run.status == 'succeeded', (run.status, run.error, [(s.get('role'), s.get('status')) for s in run.steps])
            assert all(s.get('transport') in (None, 'test') for s in run.steps)
            if scenario in {'continuity','continuity_many','continuity_soft'} and index>0:
                assert len(observed)==1
                expected_previous = f'Кот нашёл письмо номер {index-1}.' if scenario=='continuity_many' else text
                assert observed[0]['previous_scene']['text']==expected_previous
                assert observed[0]['previous_scene']['disclosure_proof']['task_id']==task_id
                assert observed[0]['previous_scene']['disclosure_proof']['method']=='batch-limited-context-v2'
                fences = db.scalars(select(batch_disclosure.BatchWriterFence).where(
                    batch_disclosure.BatchWriterFence.run_id==run.id)).all()
                assert len(fences)==1 and fences[0].status=='completed' and fences[0].fence==1
            from bookfactory.batch_draft_guard import completed_draft_pin
            with monkeypatch.context() as original_gate:
                original_gate.setattr(literature, 'scene_step_identity', actual_identity)
                original_gate.setattr(literature, 'distinct_scene_reviewers', actual_distinct)
                assert not campaigns.provider_steps_verified(run)
                with pytest.raises(ValueError):
                    completed_draft_pin(db, db.get(campaigns.Campaign, response.json()['id']), run)
            if scenario == 'quality_unsafe':
                with pytest.raises(ValueError, match='отдельного рассмотрения'):
                    completed_draft_pin(db, db.get(campaigns.Campaign, response.json()['id']), run)
            else:
                completed_draft_pin(db, db.get(campaigns.Campaign, response.json()['id']), run)
            if index == 0:
                original_steps = copy.deepcopy(run.steps)
                previous = copy.deepcopy(next(s for s in original_steps if s.get('role') == 'quality_verifier'))
                verifier_index = next(i for i, s in enumerate(original_steps) if s.get('role') == 'quality_verifier')
                for tampered in (False, True):
                    earlier = copy.deepcopy(previous)
                    if tampered:
                        earlier['actual_model'] = 'tampered-previous-verifier'
                    run.steps = [*copy.deepcopy(original_steps[:verifier_index]), earlier,
                                 *copy.deepcopy(original_steps[verifier_index:])]
                    with pytest.raises(ValueError):
                        completed_draft_pin(db, db.get(campaigns.Campaign, response.json()['id']), run)
                db.rollback()
        if index == 0 and scenario in {'resume_review', 'resume_user', 'resume_process', 'resume_provider'}:
            with client.factory.begin() as db:
                obj = db.get(campaigns.Campaign, response.json()['id'])
                obj.status = ('paused_user' if scenario == 'resume_user' else
                              'paused_provider' if scenario == 'resume_provider' else 'paused_review')
                obj.reason = 'Тест остановки после завершения проверки'
                original = copy.deepcopy(db.get(jobs.Run, obj.job_id).steps)
                modified = copy.deepcopy(original)
                next(step for step in modified if step.get('role') == 'quality_verifier')['verified_quality_hash'] = '0' * 64
                db.get(jobs.Run, obj.job_id).steps = modified
            before_calls = len(calls)
            rejected = client.post('/api/v1/campaigns/' + response.json()['id'] + '/resume')
            assert rejected.status_code == 409 and len(calls) == before_calls
            with client.factory.begin() as db:
                obj = db.get(campaigns.Campaign, response.json()['id'])
                assert obj.cursor == 0 and obj.job_id
                db.get(jobs.Run, obj.job_id).steps = original
            if scenario == 'resume_process':
                # Restart into a different process and reconstruct the result
                # from persistent DB evidence. This explicitly uses test gates,
                # never a real or network provider.
                import os, subprocess, sys
                script = '''
import json, sys
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from bookfactory import campaigns, literature, qualification
qualification.qualifies_for_automatic_acceptance = lambda *_: True
def identity(run, role, step):
    binding = run.routing.get("bindings", {}).get(role, {})
    if (step.get("transport") == "test" and step.get("provider") == binding.get("provider")
        and step.get("model") == binding.get("model") and step.get("actual_model")):
        return step
def distinct(a, b):
    return bool(a and b and a.get("transport") == b.get("transport") == "test"
                and a.get("actual_model") != b.get("actual_model"))
literature.scene_step_identity, literature.distinct_scene_reviewers = identity, distinct
with Session(create_engine("sqlite:///" + sys.argv[1])) as db:
    result = campaigns.campaign_action(sys.argv[2], "resume", db)
    print(json.dumps({k: result[k] for k in ("cursor", "job_id", "status")}))
'''
                database = client.factory.kw['bind'].url.database
                proc = subprocess.run([sys.executable, '-c', script, database, response.json()['id']],
                                      check=True, capture_output=True, text=True, encoding='utf-8', env=os.environ.copy())
                result = json.loads(proc.stdout)
            else:
                resumed = client.post('/api/v1/campaigns/' + response.json()['id'] + '/resume')
                assert resumed.status_code == 200, resumed.text
                result = resumed.json()
            assert result['cursor'] == 1 and result['job_id'] is None
            assert result['status'] == 'queued' and len(calls) == before_calls
            assert client.post('/api/v1/campaigns/' + response.json()['id'] + '/resume').status_code == 409
            assert len(calls) == before_calls
        else:
            with client.factory() as db:
                campaigns.tick_campaigns(db)
        campaign = client.get('/api/v1/campaigns/' + response.json()['id']).json()
        if scenario == 'quality_unsafe':
            assert campaign['status'] == 'paused_review' and campaign['cursor'] == 0
            assert not campaign['soft_warnings']
            with client.factory() as db:
                assert db.scalar(select(func.count()).select_from(branches.CanonCommit)) == before_commits
                assert [db.get(branches.BranchHead, (branch['id'], s['id'])).accepted_revision_id for s in scenes] == before_accepted
            return
        assert campaign['cursor'] == index + 1, campaign
        assert campaign['soft_warnings_state'] == 'recorded'
        if index == 0 and scenario in {'archive_cancel', 'archive_cancel_pending'}:
            if scenario == 'archive_cancel_pending':
                with client.factory() as db:
                    campaigns.tick_campaigns(db)
                assert client.get('/api/v1/campaigns/' + response.json()['id']).json()['job_id']
            assert client.post('/api/v1/campaigns/' + response.json()['id'] + '/cancel').status_code == 200
            with client.factory() as db:
                campaigns.tick_campaigns(db)
            cancelled = client.get('/api/v1/campaigns/' + response.json()['id']).json()
            assert cancelled['status'] == 'cancelled'
            restore_historical('cancelled', 1, scenario == 'archive_cancel_pending')
            return
        if index == 0 and scenario in {'stale', 'tampered'}:
            assert len(campaign['soft_warnings']) == 1
            old_warnings = campaign['soft_warnings']
            if scenario == 'stale':
                with client.factory() as db:
                    head = db.get(branches.BranchHead, (branch['id'], scenes[0]['id']))
                    previous_revision = head.draft_revision_id
                changed = client.put(base + '/branches/' + branch['id'] + '/scenes/' + scenes[0]['id'],
                                     json={'text': 'Изменённый черновик.', 'expected_revision_id': previous_revision})
                assert changed.status_code == 200, changed.text
            else:
                with client.factory.begin() as db:
                    obj = db.get(campaigns.Campaign, response.json()['id'])
                    config = copy.deepcopy(obj.config_snapshot)
                    config['batch_pins'][0]['soft_warnings'][0]['message'] = 'Подмена'
                    obj.config_snapshot = config
            changed_view = client.get('/api/v1/campaigns/' + response.json()['id']).json()
            assert changed_view['soft_warnings_state'] == 'unavailable' and changed_view['soft_warnings'] == []
            assert client.get(base + '/archive-export?include_evidence=true').status_code == 409
            before_calls = len(calls)
            with client.factory() as db:
                campaigns.tick_campaigns(db)
            blocked = client.get('/api/v1/campaigns/' + response.json()['id']).json()
            assert blocked['status'] in {'paused_provider', 'paused_review'} and blocked['cursor'] == 1
            assert len(calls) == before_calls and old_warnings[0]['message'] == 'Проверить ритм'
            with client.factory() as db:
                assert db.scalar(select(func.count()).select_from(branches.CanonCommit)) == before_commits
                assert [db.get(branches.BranchHead, (branch['id'], s['id'])).accepted_revision_id for s in scenes] == before_accepted
            return
    if scenario in {'hard','continuity_hard'}:
        with client.factory() as db:
            campaigns.tick_campaigns(db)
        campaign = client.get('/api/v1/campaigns/' + response.json()['id']).json()
        assert campaign['status'] == 'paused_review' and campaign['cursor'] == (1 if scenario=='continuity_hard' else 0)
        assert not campaign['soft_warnings']
        before_calls = len(calls)
        assert client.post('/api/v1/campaigns/' + response.json()['id'] + '/resume').status_code == 409
        assert len(calls) == before_calls
    else:
        assert campaign['status'] == 'needs_audit'
        warnings = campaign['soft_warnings']
        assert len(warnings) == (2 if scenario in {'soft','continuity_soft'} else 4 if scenario == 'quality_soft' else 0)
        if warnings:
            if scenario == 'quality_soft':
                assert [w['scene_id'] for w in warnings] == [s['id'] for s in scenes for _ in range(2)]
                assert [w['reviewer_role'] for w in warnings] == ['quality', 'quality_verifier'] * 2
                assert all(w['quote'] == text and w['message'] == 'Проверить нюанс' for w in warnings)
            else:
                assert [w['scene_id'] for w in warnings] == [s['id'] for s in scenes]
                assert all(w['quote'] == text and w['message'] == 'Проверить ритм' for w in warnings)
    assert calls
    if scenario == 'many':
        # Eight independent drafts reach the audit boundary without accepting
        # canon. This case deliberately does not enable context transfer.
        assert len(calls) == 6 * scene_count
        assert campaign['cursor'] == scene_count
    if scenario == 'continuity_many':
        # Six scene roles per scene and two independent disclosure reviewers
        # for each subsequent scene; every response remains test transport.
        assert len(calls) == 6 * scene_count + 2 * (scene_count - 1)
    if scenario in {'continuity', 'continuity_many'}:
        import io, zipfile
        from test_restore_original_ids import client_for, post_archive
        from bookfactory.archive_full import Archive, validate_archive
        archive=client.get(base + '/archive-export?include_evidence=true')
        assert archive.status_code==200,archive.text
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
            data=json.loads(zipped.read('project.json'))
        if scenario == 'continuity_many':
            assert len([h for h in data['history'] if h['kind']=='batch_disclosure']) == scene_count - 1
        row=next(h for h in data['history'] if h['kind']=='batch_disclosure')
        bundle=row['data']['archived_batch_disclosure']
        assert bundle['value']['snapshot']['method']==batch_disclosure.METHOD_V2
        writer=bundle['value']['writer_history']
        assert writer['value']['fences'][0]['status']=='completed'
        broken=copy.deepcopy(data)
        bad=next(h for h in broken['history'] if h['kind']=='batch_disclosure')['data']['archived_batch_disclosure']
        bad_writer=bad['value']['writer_history']
        bad_writer['value']['fences'][0]['run_id']='another-run'
        bad_writer['sha256']=literature.manifest_hash(bad_writer['value'])
        bad['sha256']=literature.manifest_hash(bad['value'])
        with pytest.raises(ValueError):
            validate_archive(Archive.model_validate(broken),allow_original_canon=True)
        broken=copy.deepcopy(data)
        bad=next(h for h in broken['history'] if h['kind']=='batch_disclosure')['data']['archived_batch_disclosure']
        bad_writer=bad['value']['writer_history']; value=bad_writer['value']
        value['run_status']='unknown_remote_outcome'; value['fences'][0]['status']='unknown_remote_outcome'
        value['releases']=[{'id':'synthetic-release','fence_id':value['fences'][0]['id'],
                            'attestation':'Operator verified the external worker is permanently stopped.'}]
        bad_writer['sha256']=literature.manifest_hash(value); bad['sha256']=literature.manifest_hash(bad['value'])
        target=next(h for h in broken['history'] if h['kind']=='run' and h['data'].get('origin_ref')==value['run_id'])
        target['data']['status']='unknown_remote_outcome'
        with pytest.raises(ValueError):
            validate_archive(Archive.model_validate(broken),allow_original_canon=True)
        restored,engine=client_for(tmp_path/'batch-writer-inert.db')
        try:
            response=post_archive(restored,archive.content)
            assert response.status_code==201,response.text
            from sqlalchemy.orm import Session
            with Session(engine) as db:
                assert db.scalar(select(batch_disclosure.BatchWriterFence.id)) is None
                assert db.scalar(select(batch_disclosure.BatchDisclosureTask.id)) is None
            again=restored.get(base+'/archive-export?include_evidence=true')
            assert again.status_code==200,again.text
            with zipfile.ZipFile(io.BytesIO(again.content)) as zipped:
                again_data=json.loads(zipped.read('project.json'))
            same=next(h['data']['archived_batch_disclosure'] for h in again_data['history']
                      if h['kind']=='batch_disclosure'
                      and h['data']['archived_batch_disclosure']['value']['writer_history']['value']['run_id']
                      == writer['value']['run_id'])
            assert same['value']['writer_history']==writer
        finally:
            restored.close(); engine.dispose()
    with client.factory() as db:
        assert db.scalar(select(func.count()).select_from(branches.CanonCommit)) == before_commits
        assert [db.get(branches.BranchHead, (branch['id'], s['id'])).accepted_revision_id for s in scenes] == before_accepted
    if scenario == 'archive_stale':
        with client.factory() as db:
            head = db.get(branches.BranchHead, (branch['id'], scenes[0]['id']))
            previous_revision = head.draft_revision_id
        changed = client.put(base + '/branches/' + branch['id'] + '/scenes/' + scenes[0]['id'],
                             json={'text': 'Изменённый черновик.', 'expected_revision_id': previous_revision})
        assert changed.status_code == 200, changed.text
        restore_historical('needs_audit', 2, False)
    if scenario == 'quality_soft':
        # Preserve both independent literary findings across archival restore.
        import io, zipfile
        from test_restore_original_ids import client_for, post_archive
        from bookfactory.history import ArchiveHistory
        archive = client.get(base + '/archive-export?include_evidence=true')
        assert archive.status_code == 200, archive.text
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
            data = json.loads(z.read('project.json'))
        historical = next(h for h in data['history'] if h['kind'] == 'batch_warning')
        bundle = historical['data']['archived_batch_warning']
        assert bundle['value']['warnings'] == warnings
        from bookfactory.portable_batch_warnings import verify
        revisions = {r['id']: SimpleNamespace(**r) for r in data['revisions']}
        forged = copy.deepcopy(bundle)
        forged['value']['entries'][0]['pin']['soft_warnings'][0]['reviewer_role'] = 'quality_verifier'
        forged['value']['warnings'][0]['reviewer_role'] = 'quality_verifier'
        forged['sha256'] = literature.manifest_hash(forged['value'])
        with pytest.raises(ValueError):
            verify(forged, project['id'], revisions)
        restored, engine = client_for(tmp_path / 'quality-warnings.db')
        try:
            response = post_archive(restored, archive.content)
            assert response.status_code == 201, response.text
            from sqlalchemy.orm import Session
            with Session(engine) as db:
                assert db.scalar(select(ArchiveHistory.id).where(ArchiveHistory.kind == 'batch_warning'))
                assert db.scalar(select(jobs.Run.id)) is None
        finally:
            restored.close()
            engine.dispose()
    if scenario == 'soft':
        # Two restores preserve inert evidence; fake identities remain marked test.
        import io, zipfile
        from test_restore_original_ids import client_for, post_archive
        from bookfactory.history import ArchiveHistory
        from bookfactory.portable_batch_warnings import verify
        assert client.get(base + '/archive-export').status_code == 409
        original = client.get(base + '/archive-export?include_evidence=true')
        assert original.status_code == 200, original.text
        # A detached extra attempt is not silently discarded by export.
        with client.factory.begin() as db:
            template = db.get(jobs.Run, campaign['soft_warnings'][0]['run_id'])
            orphan = jobs.Run(id=literature.uid(), project_id=project['id'], scene_id=template.scene_id,
                kind='write', request_key='campaign:' + response.json()['id'] + ':99', body_hash='orphan',
                status='unknown_remote_outcome', source=copy.deepcopy(template.source),
                routing=copy.deepcopy(template.routing), steps=[])
            db.add(orphan); db.flush(); orphan_id = orphan.id
        assert client.get(base + '/archive-export?include_evidence=true').status_code == 409
        with client.factory.begin() as db:
            db.delete(db.get(jobs.Run, orphan_id))
        other = client.post('/api/v1/projects', json={'title': 'Другой проект'}).json()['id']
        with client.factory.begin() as db:
            template = db.get(jobs.Run, campaign['soft_warnings'][0]['run_id'])
            orphan = jobs.Run(id=literature.uid(), project_id=other, scene_id=template.scene_id,
                kind='write', request_key='campaign:' + response.json()['id'] + ':cross', body_hash='orphan',
                status='unknown_remote_outcome', source=copy.deepcopy(template.source),
                routing=copy.deepcopy(template.routing), steps=[])
            db.add(orphan); db.flush(); orphan_id = orphan.id
        assert client.get(base + '/archive-export?include_evidence=true').status_code == 409
        with client.factory.begin() as db:
            db.delete(db.get(jobs.Run, orphan_id))
        with zipfile.ZipFile(io.BytesIO(original.content)) as z:
            data = json.loads(z.read('project.json'))
        history = next(h for h in data['history'] if h['kind'] == 'batch_warning')
        bundle = history['data']['archived_batch_warning']
        assert bundle['value']['warnings'] == warnings
        for entry in bundle['value']['entries']:
            assert all(s.get('transport') in (None, 'test') for s in entry['run']['steps'])
        revs = {r['id']: SimpleNamespace(**r) for r in data['revisions']}
        for invalid in ({'unexpected': 'object'}, ['unexpected'], None, 42):
            broken = copy.deepcopy(bundle)
            broken['value']['scene_ids'][0] = invalid
            broken['sha256'] = literature.manifest_hash(broken['value'])
            with pytest.raises(ValueError): verify(broken, project['id'], revs)
        broken = copy.deepcopy(bundle)
        broken['value']['entries'][0]['pin']['revision_id'] = {'bad': 'id'}
        broken['sha256'] = literature.manifest_hash(broken['value'])
        with pytest.raises(ValueError): verify(broken, project['id'], revs)
        broken = copy.deepcopy(bundle)
        broken['value']['entries'][0]['run']['routing']['sequence'][0] = []
        broken['sha256'] = literature.manifest_hash(broken['value'])
        with pytest.raises(ValueError): verify(broken, project['id'], revs)
        broken = copy.deepcopy(bundle)
        broken['value']['entries'][0]['run']['steps'][0]['role'] = {}
        broken['sha256'] = literature.manifest_hash(broken['value'])
        with pytest.raises(ValueError): verify(broken, project['id'], revs)
        broken = copy.deepcopy(bundle)
        broken['value']['entries'][0]['run']['routing']['bindings']['writer']['resolved_model'] = []
        broken['sha256'] = literature.manifest_hash(broken['value'])
        with pytest.raises(ValueError): verify(broken, project['id'], revs)
        broken = copy.deepcopy(bundle)
        broken['value']['warnings'][0]['message'] = 'Подмена'
        with pytest.raises(ValueError): verify(broken, project['id'], revs)
        broken = copy.deepcopy(bundle)
        broken['value']['entries'][0]['pin']['revision_id'] = 'wrong-version'
        broken['sha256'] = literature.manifest_hash(broken['value'])
        with pytest.raises(ValueError): verify(broken, project['id'], revs)
        broken = copy.deepcopy(bundle)
        broken['value']['project_id'] = 'other-project'
        broken['sha256'] = literature.manifest_hash(broken['value'])
        with pytest.raises(ValueError): verify(broken, project['id'], revs)
        broken = copy.deepcopy(bundle)
        broken['value']['entries'][0]['run']['source']['text'] = 'Подменённая версия'
        broken['sha256'] = literature.manifest_hash(broken['value'])
        with pytest.raises(ValueError): verify(broken, project['id'], revs)
        broken = copy.deepcopy(bundle)
        broken['value']['entries'][0]['report']['issues'][0]['quote'] = 'Несуществующая цитата'
        broken['sha256'] = literature.manifest_hash(broken['value'])
        with pytest.raises(ValueError): verify(broken, project['id'], revs)
        from bookfactory.batch_draft_guard import _hash
        broken = copy.deepcopy(bundle)
        entry = broken['value']['entries'][0]
        next(step for step in entry['run']['steps'] if step.get('role') == 'style_reviewer')['actual_model'] = 'different-model'
        entry['pin']['steps_sha256'] = _hash(entry['run']['steps'])
        broken['sha256'] = literature.manifest_hash(broken['value'])
        with pytest.raises(ValueError, match='Фактическая модель'): verify(broken, project['id'], revs)
        broken = copy.deepcopy(bundle)
        entry = broken['value']['entries'][0]
        next(step for step in entry['run']['steps'] if step.get('role') == 'quality_verifier')['output'] = {'forged': True}
        entry['pin']['steps_sha256'] = _hash(entry['run']['steps'])
        broken['sha256'] = literature.manifest_hash(broken['value'])
        with pytest.raises(ValueError): verify(broken, project['id'], revs)
        for field, value in (('target_revision_id', 'wrong-version'),
                             ('source_manifest_hash', '0' * 64),
                             ('verified_quality_hash', '0' * 64),
                             ('verification_quality', {'blockers': []})):
            broken = copy.deepcopy(bundle)
            entry = broken['value']['entries'][0]
            next(step for step in entry['run']['steps'] if step.get('role') == 'quality_verifier')[field] = value
            entry['pin']['steps_sha256'] = _hash(entry['run']['steps'])
            broken['sha256'] = literature.manifest_hash(broken['value'])
            with pytest.raises(ValueError): verify(broken, project['id'], revs)
        # With the production identity gate, synthetic transport is rejected.
        with monkeypatch.context() as original_gate:
            original_gate.setattr(literature, 'scene_step_identity', actual_identity)
            original_gate.setattr(literature, 'distinct_scene_reviewers', actual_distinct)
            with pytest.raises(ValueError): verify(bundle, project['id'], revs)
        first, engine1 = client_for(tmp_path / 'batch-first.db')
        second, engine2 = client_for(tmp_path / 'batch-second.db')
        try:
            import hashlib
            from bookfactory.archive_full import Archive, content_hash
            tampered = copy.deepcopy(data)
            node = next(h for h in tampered['history'] if h['kind'] == 'batch_warning')
            stored = node['data']['archived_batch_warning']
            stored['value']['entries'][0]['report']['issues'][0]['quote'] = 'Подмена'
            stored['sha256'] = literature.manifest_hash(stored['value'])
            payload = Archive.model_validate(tampered).model_dump_json().encode()
            with zipfile.ZipFile(io.BytesIO(original.content)) as z:
                files = {name:z.read(name) for name in z.namelist()}
            manifest = json.loads(files['manifest.json'])
            manifest['sha256'] = hashlib.sha256(payload).hexdigest()
            manifest['content_sha256'] = content_hash(Archive.model_validate(tampered))
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as z:
                for name, value in files.items():
                    z.writestr(name, payload if name == 'project.json' else json.dumps(manifest).encode() if name == 'manifest.json' else value)
            assert post_archive(first, stream.getvalue()).status_code in {400,409,422}
            forged_quality = copy.deepcopy(data)
            node = next(h for h in forged_quality['history'] if h['kind'] == 'batch_warning')
            stored = node['data']['archived_batch_warning']
            entry = stored['value']['entries'][0]
            next(step for step in entry['run']['steps'] if step.get('role') == 'quality_verifier')['output'] = {'forged': True}
            entry['pin']['steps_sha256'] = _hash(entry['run']['steps'])
            stored['sha256'] = literature.manifest_hash(stored['value'])
            payload = Archive.model_validate(forged_quality).model_dump_json().encode()
            manifest = json.loads(files['manifest.json'])
            manifest['sha256'] = hashlib.sha256(payload).hexdigest()
            manifest['content_sha256'] = content_hash(Archive.model_validate(forged_quality))
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as z:
                for name, value in files.items():
                    z.writestr(name, payload if name == 'project.json' else json.dumps(manifest).encode() if name == 'manifest.json' else value)
            assert post_archive(first, stream.getvalue()).status_code in {400,409,422}
            # Recompute every outer checksum; malformed nested scene IDs must
            # still return an ordinary validation error, never a server 500.
            malformed = copy.deepcopy(data)
            node = next(h for h in malformed['history'] if h['kind'] == 'batch_warning')
            stored = node['data']['archived_batch_warning']
            stored['value']['scene_ids'][0] = {'bad': 'id'}
            stored['sha256'] = literature.manifest_hash(stored['value'])
            payload = Archive.model_validate(malformed).model_dump_json().encode()
            manifest = json.loads(files['manifest.json'])
            manifest['sha256'] = hashlib.sha256(payload).hexdigest()
            manifest['content_sha256'] = content_hash(Archive.model_validate(malformed))
            stream = io.BytesIO()
            with zipfile.ZipFile(stream, 'w', zipfile.ZIP_DEFLATED) as z:
                for name, value in files.items():
                    z.writestr(name, payload if name == 'project.json' else json.dumps(manifest).encode() if name == 'manifest.json' else value)
            assert post_archive(first, stream.getvalue()).status_code in {400,409,422}
            restored1 = post_archive(first, original.content)
            assert restored1.status_code == 201, restored1.text
            from sqlalchemy.orm import Session
            with Session(engine1) as db:
                assert db.scalar(select(campaigns.Campaign.id)) is None
                assert db.scalar(select(jobs.Run.id)) is None
                assert db.scalar(select(ArchiveHistory.id).where(ArchiveHistory.kind == 'batch_warning'))
                from bookfactory.history import list_history
                visible = next(item for item in list_history(project['id'], db) if item['kind'] == 'batch_warning')
                assert visible['read_only'] and visible['data']['archived_batch_warning']['value']['warnings'] == warnings
                assert [db.get(branches.BranchHead, (branch['id'], s['id'])).accepted_revision_id for s in scenes] == before_accepted
                assert db.scalar(select(func.count()).select_from(branches.CanonCommit)) == before_commits
            again = first.get(base + '/archive-export?include_evidence=true')
            assert again.status_code == 200, again.text
            restored2 = post_archive(second, again.content)
            assert restored2.status_code == 201, restored2.text
            repeated = second.get(base + '/archive-export?include_evidence=true')
            assert repeated.status_code == 200, repeated.text
            with zipfile.ZipFile(io.BytesIO(repeated.content)) as z:
                final = json.loads(z.read('project.json'))
            assert next(h for h in final['history'] if h['kind'] == 'batch_warning') == history
        finally:
            first.close(); second.close(); engine1.dispose(); engine2.dispose()
        import os, subprocess, sys
        database = client.factory.kw['bind'].url.database
        script = ('import json,sys; from sqlalchemy import create_engine; from sqlalchemy.orm import Session; '
                  'from bookfactory.campaigns import Campaign,show; '
                  's=Session(create_engine("sqlite:///"+sys.argv[1])); '
                  'print(json.dumps(show(s.get(Campaign,sys.argv[2])),ensure_ascii=True,default=str))')
        result = subprocess.run([sys.executable, '-c', script, database, response.json()['id']],
                                check=True, capture_output=True, text=True, encoding='utf-8', env=os.environ.copy())
        restored = json.loads(result.stdout)
        assert restored['soft_warnings_state'] == 'recorded'
        assert restored['soft_warnings'] == campaign['soft_warnings']
