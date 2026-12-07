"""Exercise the user's frozen role assignments through the real private API.

No provider request is made; any transport evidence in other tests is marked test.
"""
import os
import json
import io
import zipfile
import pytest
from sqlalchemy import select
from bookfactory import jobs, literature, providers, scene_branch_contract
from bookfactory import scene_stage_evidence, scene_writer_provenance, specialist_source_guard
from bookfactory import style_confirmation_journal, style_confirmation_runner, scene_pipeline_intent
from test_private_workspace import P, site  # noqa: F401
from test_job_model_trace import trace_job  # noqa: F401
from test_style_confirmation_journal_postgres import install


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'), reason='PostgreSQL required')
@pytest.mark.parametrize('scenario', ['complete', 'extra', 'cancel', 'guided', 'semi_auto', 'writer_resume', 'writer_resume_stale', 'writer_resume_unknown', 'guided_pause', 'semi_auto_pause', 'guided_unknown', 'semi_auto_unknown', 'inplace_1', 'inplace_2', 'inplace_3', 'inplace_4', 'inplace_5', 'inplace_6', 'inplace_stale', 'inplace_unknown', 'inplace_rotated', 'inplace_campaign'])
def test_branch_api_freezes_terminal_critic_or_refuses_extra_pass(trace_job, monkeypatch, tmp_path, scenario):
    client, factory, project, _, old_id, _ = trace_job
    install(factory, monkeypatch)
    for module in (scene_branch_contract, scene_stage_evidence, scene_writer_provenance,
                   specialist_source_guard, style_confirmation_journal, style_confirmation_runner):
        monkeypatch.setattr(module, 'ENABLED', True)
    with factory() as db:
        book = db.get(literature.Scene, db.get(jobs.Run, old_id).scene_id).book_id
    scene = client.post(P + f'/projects/{project}/books/{book}/scenes',
                        json={'title': 'Тестовая сцена', 'text': ''}).json()['id']
    chapter = client.post(P + f'/projects/{project}/books/{book}/chapters',
                          json={'title': 'Тестовая глава'}).json()['id']
    assert client.post(P + f'/projects/{project}/chapters/{chapter}/scenes',
                       json={'scene_id': scene, 'order': 0}).status_code == 201
    path = P + f'/projects/{project}/documents'
    for kind in ('style', 'plan'):
        response = client.post(path, json={'kind': kind, 'title': kind, 'content': 'Тестовые указания'})
        assert response.status_code == 201, response.text
        document = response.json()['id']
        assert client.post(path + '/' + document + '/approve').status_code == 200
    assert client.put(P + f'/projects/{project}/scenes/{scene}/scope',
                      json={'plan_id': document, 'at': 0, 'reading_order': 0}).status_code == 200
    with factory.begin() as db:
        from bookfactory.branches import Branch, BranchHead
        parent = db.query(Branch).filter_by(project_id=project, is_main=True).one()
        heads = db.query(BranchHead).filter_by(branch_id=parent.id).all()
        snapshot = {h.scene_id: {'draft_revision_id': h.draft_revision_id,
                                'accepted_revision_id': h.accepted_revision_id} for h in heads}
        branch = Branch(id=literature.uid(), project_id=project, title='Тест', is_main=False,
                        parent_id=parent.id, parent_snapshot=snapshot, canon_head_id=parent.canon_head_id)
        db.add(branch); db.flush()
        for head in heads:
            db.add(BranchHead(branch_id=branch.id, scene_id=head.scene_id, draft_revision_id=head.draft_revision_id,
                              accepted_revision_id=head.accepted_revision_id))
        connection_id = providers.uid()
        db.add(providers.Connection(id=connection_id, provider='ollama', name='Synthetic', generation=1))
        db.flush()
        models = ('glm-5.3', 'glm-5.3-flash', 'deepseek-v4-pro', 'kimi-k3.1-pro', 'extra-expert')
        for model in models:
            db.add(providers.Catalog(connection_id=connection_id, model=model, name=model,
                raw={}, methods=[], probes={'resolved/chatCompletions': model,
                                             'chatCompletions/structured': {'result': 'supported', 'generation': 1}}))
        roles = {'writer': 'glm-5.3', 'extractor': 'glm-5.3-flash',
                 'continuity_reviewer': 'deepseek-v4-pro', 'style_reviewer': 'glm-5.3',
                 'literary_critic': 'kimi-k3.1-pro'}
        if scenario.startswith(('writer_resume', 'inplace_')):
            roles['style_reviewer'] = 'extra-expert'
        if scenario == 'extra':
            roles['plot_expert'] = 'extra-expert'
        db.add(providers.Profile(scope='book:' + book, preset='custom',
            bindings={role: {'connection_id': connection_id, 'model': model} for role, model in roles.items()}))
        branch_id = branch.id
    # Capability metadata is synthetic; the profile and all routing selection are real.
    from bookfactory import capabilities
    monkeypatch.setattr(providers, 'require_operation', lambda *_a, **_kw: None)
    monkeypatch.setattr(capabilities, 'manual', lambda *_a, **_kw: None)
    from types import SimpleNamespace
    def binding(_db, selected):
        model = selected['model']
        return (SimpleNamespace(id=connection_id, provider='ollama', generation=_db.get(providers.Connection, connection_id).generation),
                SimpleNamespace(model=model, input_limit=64000, output_limit=32000,
                                probes={'resolved/chatCompletions': model}), 'chatCompletions')
    monkeypatch.setattr(jobs, 'get_binding', binding)
    monkeypatch.setattr(providers, 'get_binding', binding)
    if scenario in ('guided', 'semi_auto', 'guided_pause', 'semi_auto_pause', 'guided_unknown', 'semi_auto_unknown'):
        from bookfactory import campaigns
        response = client.post(P + '/campaigns', headers={'Idempotency-Key': 'synthetic-campaign'},
            json={'project_id': project, 'chapter_id': chapter, 'scene_ids': [scene], 'kind': 'write',
                  'branch_id': branch_id, 'workflow_mode': scenario.removesuffix('_pause').removesuffix('_unknown')})
        assert response.status_code == 202, response.text
        campaign_id = response.json()['id']
        with factory() as db:
            campaigns.tick_campaigns(db)
        response = client.get(P + f'/campaigns/{campaign_id}')
        assert response.json()['status'] == 'running', response.text
        campaign_run_id = response.json()['job_id']
        response = client.get(P + f'/jobs/{campaign_run_id}')
    else:
        response = client.post(P + '/jobs', json={'project_id': project, 'scene_id': scene,
            'kind': 'write', 'branch_id': branch_id, 'scene_pipeline': 'local-preflight-v1'})
    if scenario == 'extra':
        assert response.status_code == 409 and 'Экспертные проходы' in response.text, response.text
        return
    assert response.status_code == (200 if scenario.startswith(('guided', 'semi_auto')) else 202), response.text
    if scenario == 'cancel':
        run_id = response.json()['id']
        assert client.post(P + f'/jobs/{run_id}/cancel').json()['status'] == 'cancelled'
        monkeypatch.setattr(jobs, 'adapter', lambda *_: pytest.fail('A cancelled task called a provider'))
        jobs.execute.run(run_id)
        with factory() as db:
            assert db.get(jobs.Run, run_id).status == 'cancelled'
        return
    with factory() as db:
        run = db.get(jobs.Run, response.json()['id'])
        assert run.routing['bindings']['quality']['model'] == 'kimi-k3.1-pro'
        assert run.routing['bindings']['literary_critic']['model'] == 'kimi-k3.1-pro'
        assert 'specialists' not in run.routing
        assert scene_pipeline_intent.valid(db, run)
        intent = db.query(scene_pipeline_intent.ScenePipelineIntent).filter_by(run_id=run.id).one()
        if not scenario.startswith(('writer_resume', 'inplace_')):
            assert intent.intent['self_style_candidate_method'] == 'style-self-candidate-v1'
        run_id = run.id

    # Follow the same frozen profile through the actual dispatcher and workers.
    # The adapter is synthetic, and its receipt must remain marked transport=test.
    from bookfactory import dispatcher, inplace_resume, style_confirmation_worker as worker
    from bookfactory.adapters import Result
    monkeypatch.setattr(dispatcher, 'SessionLocal', factory)
    monkeypatch.setattr(worker, 'SessionLocal', factory)
    if not scenario.startswith('inplace_'):
        monkeypatch.setattr(inplace_resume, '_routing_current', lambda *_: True)
    monkeypatch.setattr(specialist_source_guard, 'current_binding', lambda *_: True)
    monkeypatch.setattr(scene_writer_provenance, 'provider_receipt',
                        lambda receipt: isinstance(receipt, dict) and receipt.get('transport') == 'test')
    monkeypatch.setattr(capabilities, 'observe', lambda *_a, **_kw: None)
    calls = []
    class Transport:
        attempt_log = []
        def generate(self, model, family, prompt, payload, limit, schema, stream=False):
            calls.append(model)
            if hasattr(self, 'on_semantic_wire'):
                self.on_semantic_wire('chat_completions', prompt, payload, schema, {'test': True})
            if scenario == 'writer_resume' and model in {'glm-5.3-flash', 'deepseek-v4-pro', 'extra-expert', 'kimi-k3.1-pro'}:
                # Probe actual PostgreSQL fences while the synthetic model call is
                # in flight, with a bounded wait to avoid hiding deadlocks.
                from sqlalchemy import text
                from sqlalchemy.exc import DBAPIError
                with factory.begin() as probe:
                    probe.execute(text("SET LOCAL lock_timeout = '500ms'"))
                    for statement, values in (
                        ('UPDATE literature_projects SET title=:title WHERE id=:id', {'title':'forbidden', 'id':project}),
                        ('UPDATE provider_connections SET generation=generation+1 WHERE id=:id', {'id':connection_id}),
                    ):
                        with pytest.raises(DBAPIError):
                            with probe.begin_nested():
                                probe.execute(text(statement), values)
            if stream:
                output = 'Кот у окна.'
            elif scenario.startswith(('writer_resume', 'inplace_')) and schema and 'coverage' in schema.get('properties', {}):
                from bookfactory.lqe_metrics import KEYS
                output = json.dumps({'coverage': [{'criterion': key, 'status': 'CHECKED',
                    'quote': 'Кот у окна.', 'reason': 'Тест'} for key in KEYS],
                    'findings': [], 'spelling': 'CLEAR', 'punctuation': 'CLEAR', 'contradictions': 'CLEAR'}, ensure_ascii=False)
            elif 'input_hash' in json.loads(payload):
                body = json.loads(payload)
                output = json.dumps({'method': style_confirmation_runner.contract.PROVISIONAL_METHOD,
                    'input_hash': body['input_hash'], 'coverage': 'COMPLETE', 'findings': [], 'omissions': []})
            elif model == 'glm-5.3-flash':
                output = json.dumps({'facts': []})
            elif model == 'deepseek-v4-pro':
                output = json.dumps({'findings': [], 'summary': 'Тест',
                    'extraction_coverage': {'status': 'PASS', 'reason': 'Тест'},
                    'plan_compliance': {'status': 'PASS', 'reason': 'Тест', 'quote': 'Кот у окна.'},
                    'extraction_span_assessments': []}, ensure_ascii=False)
            else:
                output = json.dumps({'findings': [], 'summary': 'Тест', 'extraction_span_assessments': []}, ensure_ascii=False)
            return Result(output, model, 'fixture')
        def close(self): pass
    monkeypatch.setattr(jobs, 'adapter', lambda _: Transport())
    if scenario.startswith('inplace_'):
        import copy
        from bookfactory import scene_resume
        monkeypatch.setattr(scene_resume, 'ENABLED', True)
        stage = int(scenario[-1]) if scenario[-1].isdigit() else 2
        for _ in range(stage):
            jobs.execute.run(run_id)
        with factory() as db:
            state = db.get(jobs.Run, run_id)
            assert state.stage == stage, (state.status, state.error, state.steps)
            prefix = copy.deepcopy(state.steps)
        assert client.post(P + f'/jobs/{run_id}/pause').status_code == 200
        if scenario == 'inplace_stale':
            with factory.begin() as db:
                db.get(literature.Project, project).title = 'Изменённый источник'
        if scenario == 'inplace_unknown':
            with factory.begin() as db:
                state = db.get(jobs.Run, run_id)
                state.steps = [*state.steps, {'role':'extractor', 'stage_index':stage,
                                              'status':'unknown_remote_outcome'}]
        if scenario == 'inplace_campaign':
            from bookfactory.campaigns import Campaign
            with factory.begin() as db:
                db.add(Campaign(project_id=project, chapter_id=chapter, branch_id=branch_id,
                    request_key='linked-campaign', body_hash='c'*64, scene_ids=[scene],
                    kind='write', job_id=run_id, status='paused_user'))
        preview = client.get(P + f'/jobs/{run_id}/resume-here')
        assert preview.status_code == 200, preview.text
        if scenario in ('inplace_stale', 'inplace_unknown', 'inplace_campaign'):
            assert preview.json()['available'] is False
            assert client.post(P + f'/jobs/{run_id}/resume-here/{stage}',
                headers={'Idempotency-Key':'branch-inplace'}).status_code == 409
            return
        assert preview.json()['available'] is True, preview.text
        result = client.post(P + f'/jobs/{run_id}/resume-here/{stage}',
                             headers={'Idempotency-Key':'branch-inplace'})
        assert result.status_code == 202, result.text
        assert result.json()['id'] == run_id and result.json()['branch_id'] == branch_id
        assert client.post(P + f'/jobs/{run_id}/resume-here/{stage}',
                           headers={'Idempotency-Key':'branch-inplace'}).json()['id'] == run_id
        before = list(calls)
        if scenario == 'inplace_rotated':
            with factory.begin() as db:
                db.get(providers.Connection, connection_id).generation += 1
            jobs.execute.run(run_id)
            with factory() as db:
                state = db.get(jobs.Run, run_id)
                assert state.status == 'paused_stale' and state.steps == prefix
            assert calls == before
            return
        jobs.execute.run(run_id)
        with factory() as db:
            state = db.get(jobs.Run, run_id)
            assert state.stage == stage + 1 and state.steps[:stage] == prefix, (state.status, state.error, state.steps)
            assert state.source['branch_id'] == branch_id
            if stage == 6:
                assert state.steps[-1]['role'] == 'final_validate' and state.steps[-1]['status'] != 'PASS'
        assert calls.count('glm-5.3') == 1
        archive = client.get(P + f'/projects/{project}/archive-export?include_evidence=true')
        assert archive.status_code == 200, archive.text
        from bookfactory.archive_full import Archive, validate_archive
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
            altered = Archive.model_validate_json(zipped.read('project.json'))
        decision = next(item.data['archived_scene_inplace_resume'] for item in altered.history
                        if item.kind == 'scene_inplace_resume')
        decision['snapshot']['source']['branch_id'] = 'forged'
        decision['snapshot']['source_hash'] = literature.manifest_hash(decision['snapshot']['source'])
        decision['snapshot_hash'] = literature.manifest_hash(decision['snapshot'])
        with pytest.raises(ValueError):
            validate_archive(altered, allow_original_canon=True)
        from test_restore_original_ids import client_for, post_archive
        restored, engine = client_for(tmp_path / f'{scenario}.db')
        try:
            result = post_archive(restored, archive.content)
            assert result.status_code == 201, result.text
            assert restored.get(P + f'/projects/{project}/archive-export?include_evidence=true').status_code == 200
        finally:
            restored.close(); engine.dispose()
        return
    if scenario.startswith('writer_resume'):
        from bookfactory import scene_resume
        monkeypatch.setattr(scene_resume, 'ENABLED', True)
        jobs.execute.run(run_id)
        assert calls == ['glm-5.3']
        assert client.post(P + f'/jobs/{run_id}/pause').status_code == 200
        advisory = client.get(P + f'/jobs/{run_id}/resume-options')
        assert advisory.status_code == 200, advisory.text
        option = advisory.json()['options'][0]
        assert advisory.json()['method'] == 'writer-resume-options-v1'
        assert option['stage_index'] == 1 and option['target_kind'] == 'write'
        assert option['branch_id'] == branch_id and option['candidate'] is True
        response = client.post(P + f'/jobs/{run_id}/resume-from/1',
                               headers={'Idempotency-Key': 'branch-resume'})
        assert response.status_code == 202, response.text
        resumed = response.json()['id']
        assert client.post(P + f'/jobs/{run_id}/resume-from/1',
                           headers={'Idempotency-Key': 'branch-resume'}).json()['id'] == resumed
        with factory() as db:
            assert db.get(jobs.Run, run_id).status == 'cancelled'
            new = db.get(jobs.Run, resumed)
            assert new.source['branch_id'] == branch_id
            assert new.routing['sequence'][0] == 'scene_local_preflight'
            assert scene_pipeline_intent.valid(db, new)
        if scenario == 'writer_resume_stale':
            with factory.begin() as db:
                db.get(literature.Project, project).title = 'Изменённый источник'
            jobs.execute.run(resumed)
            with factory() as db:
                state = db.get(jobs.Run, resumed)
                assert state.status in {'paused_stale', 'paused_review'}, (state.status, state.error)
            assert calls == ['glm-5.3']
            return
        jobs.execute.run(resumed)
        assert calls == ['glm-5.3']
        if scenario == 'writer_resume_unknown':
            from fastapi import HTTPException
            monkeypatch.setattr(literature, 'save_ai_extractions',
                lambda *_a, **_kw: (_ for _ in ()).throw(HTTPException(409, 'synthetic rollback')))
            jobs.execute.run(resumed)
            with factory() as db:
                state = db.get(jobs.Run, resumed)
                assert state.status == 'unknown_remote_outcome', (state.status, state.error)
            assert calls == ['glm-5.3', 'glm-5.3-flash']
            jobs.execute.run(resumed)
            assert calls == ['glm-5.3', 'glm-5.3-flash']
            return
        import sys
        failures = []
        previous_trace = sys.gettrace()
        def trace_exception(frame, event, arg):
            if event == 'exception' and frame.f_code.co_filename.endswith(('jobs.py', 'writer_resume.py', 'scene_resume.py', 'scene_branch_contract.py')):
                kind, error, _ = arg
                if isinstance(error, Exception): failures.append((frame.f_code.co_name, frame.f_lineno, kind.__name__, str(error)))
            return trace_exception
        sys.settrace(trace_exception)
        try:
            jobs.execute.run(resumed)
        finally:
            sys.settrace(previous_trace)
        assert calls == ['glm-5.3', 'glm-5.3-flash']
        with factory() as db:
            state = db.get(jobs.Run, resumed)
            assert state.stage == 2, (state.status, state.error, failures)
        jobs.execute.run(resumed)
        with factory() as db:
            state = db.get(jobs.Run, resumed)
            assert state.stage == 3, (state.status, state.error, state.steps)
        assert calls == ['glm-5.3', 'glm-5.3-flash', 'deepseek-v4-pro']
        jobs.execute.run(resumed)
        with factory() as db:
            state = db.get(jobs.Run, resumed)
            assert state.stage == 4, (state.status, state.error, state.steps)
        assert calls == ['glm-5.3', 'glm-5.3-flash', 'deepseek-v4-pro', 'extra-expert']
        jobs.execute.run(resumed)
        with factory() as db:
            state = db.get(jobs.Run, resumed)
            assert state.stage == 5, (state.status, state.error, state.steps)
            verifier = state.routing['bindings']['quality_verifier']['model']
        assert calls[-1] == 'kimi-k3.1-pro'
        jobs.execute.run(resumed)
        with factory() as db:
            state = db.get(jobs.Run, resumed)
            assert state.stage == 6, (state.status, state.error, state.steps)
            assert state.steps[-1]['role'] == 'final_validate'
            assert state.steps[-1]['status'] != 'PASS'
        assert calls[-1] == verifier and calls.count('glm-5.3') == 1
        archive = client.get(P + f'/projects/{project}/archive-export?include_evidence=true')
        assert archive.status_code == 200, archive.text
        from bookfactory.archive_full import Archive, validate_archive
        for tamper in ('writer', 'branch'):
            with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
                altered = Archive.model_validate_json(zipped.read('project.json'))
            if tamper == 'writer':
                evidence = next(item for item in altered.history if item.kind == 'scene_stage_evidence'
                    and item.data.get('archived_scene_stage_evidence', {}).get('run_id') == run_id
                    and any(entry.get('kind') == 'transition' for entry in item.data['archived_scene_stage_evidence'].get('entries', [])))
                receipt = next(entry for entry in evidence.data['archived_scene_stage_evidence']['entries'] if entry.get('kind') == 'receipt')
                receipt['data']['response']['actual_model'] = 'forged'
            else:
                original = next(item for item in altered.history if item.kind == 'scene_pipeline_intent'
                    and item.data['archived_scene_pipeline_intent']['run_id'] == run_id)
                original.data['archived_scene_pipeline_intent']['intent']['branch_ancestry']['branch_id'] = 'forged'
            with pytest.raises(ValueError):
                validate_archive(altered, allow_original_canon=True)
        from test_restore_original_ids import client_for, post_archive
        restored, engine = client_for(tmp_path / 'branch-writer-resume.db')
        try:
            result = post_archive(restored, archive.content)
            assert result.status_code == 201, result.text
            assert restored.get(P + f'/projects/{project}/archive-export?include_evidence=true').status_code == 200
        finally:
            restored.close(); engine.dispose()
        return
    scheduled, confirmations = [], []
    monkeypatch.setattr(jobs.execute, 'apply_async', lambda args, retry: scheduled.append(args[0]))
    monkeypatch.setattr(worker.execute, 'apply_async', lambda args, retry: confirmations.append(args[0]))
    with factory.begin() as db:
        db.get(jobs.Run, old_id).status = 'cancelled'
    for position in range(5):
        dispatcher.dispatch()
        with factory() as db:
            state = db.get(jobs.Run, run_id)
            diagnostic = (state.status, state.stage, state.error, state.due, calls, state.steps)
        assert scheduled == [run_id], diagnostic
        jobs.execute.run(scheduled.pop())
        if position == 0 and scenario.endswith(('_pause', '_unknown')):
            assert calls == ['glm-5.3']
            pause = client.post(P + f'/campaigns/{campaign_id}/pause')
            assert pause.status_code == 200, pause.text
            with factory() as db:
                campaigns.tick_campaigns(db)
            with factory() as db:
                campaign = db.get(campaigns.Campaign, campaign_id)
                state = db.get(jobs.Run, run_id)
                assert campaign.status == 'paused_user' and campaign.job_id == run_id
                assert state.status == 'paused_user' and state.stage == 1
            from bookfactory import scene_resume
            monkeypatch.setattr(scene_resume, 'ENABLED', True)
            cross_run = client.post(P + f'/jobs/{run_id}/resume-from/1',
                                    headers={'Idempotency-Key': 'must-not-detach-campaign'})
            assert cross_run.status_code == 409, cross_run.text
            if scenario.endswith('_unknown'):
                with factory.begin() as db:
                    state = db.get(jobs.Run, run_id)
                    state.steps = [*state.steps, {'role':'extractor', 'stage_index':2,
                                                  'status':'unknown_remote_outcome'}]
                denied = client.post(P + f'/campaigns/{campaign_id}/resume')
                assert denied.status_code == 409, denied.text
                assert calls == ['glm-5.3']
                with factory() as db:
                    assert db.get(campaigns.Campaign, campaign_id).job_id == run_id
                    assert db.get(jobs.Run, run_id).status == 'paused_user'
                return
            resumed = client.post(P + f'/campaigns/{campaign_id}/resume')
            assert resumed.status_code == 200, resumed.text
            with factory() as db:
                campaign = db.get(campaigns.Campaign, campaign_id)
                state = db.get(jobs.Run, run_id)
                assert campaign.job_id == run_id and campaign.status == 'running'
                assert state.status == 'queued' and state.stage == 1
                assert not db.scalars(select(jobs.Run).where(jobs.Run.retry_of == run_id)).all()
    with factory() as db:
        run = db.get(jobs.Run, run_id)
        assert run.status == 'paused_review' and run.stage == 4, (run.status, run.error, run.stage, calls)
        assert not db.scalars(select(literature.Validation).where(literature.Validation.scene_id == scene,
            literature.Validation.coverage['role'].as_string() == 'style_reviewer')).all()
    dispatcher.dispatch()
    assert len(confirmations) == 1
    worker.execute.run(confirmations[0])
    with factory() as db:
        task = db.get(style_confirmation_journal.StyleConfirmationTask, confirmations[0])
        assert task.status == 'succeeded' and task.input['binding']['model'] == 'kimi-k3.1-pro'
        rows = db.scalars(select(style_confirmation_journal.StyleConfirmationEvidence).where(
            style_confirmation_journal.StyleConfirmationEvidence.task_id == task.id)).all()
        assert next(row for row in rows if row.kind == 'raw').data['transport'] == 'test'
        assert db.get(jobs.Run, run_id).status == 'paused_review'
    assert calls.count('kimi-k3.1-pro') == 1
    if scenario in ('guided', 'semi_auto', 'guided_pause', 'semi_auto_pause', 'guided_unknown', 'semi_auto_unknown'):
        return  # The intentionally paused campaign has no completed warning archive yet.
    archive = client.get(P + f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code == 200, archive.text
    from test_restore_original_ids import client_for, post_archive
    restored, engine = client_for(tmp_path / 'branch-api-archive.db')
    try:
        result = post_archive(restored, archive.content)
        assert result.status_code == 201, result.text
        exported = restored.get(P + f'/projects/{project}/archive-export?include_evidence=true')
        assert exported.status_code == 200, exported.text
        with zipfile.ZipFile(io.BytesIO(exported.content)) as zipped:
            payload = json.loads(zipped.read('project.json'))
        assert any(row['kind'] == 'style_confirmation' for row in payload['history'])
        with factory() as db:
            assert db.get(literature.Scene, scene).accepted_revision_id is None
    finally:
        restored.close(); engine.dispose()
