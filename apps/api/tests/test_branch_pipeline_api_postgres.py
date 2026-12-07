"""Exercise the user's frozen role assignments through the real private API.

No provider request is made; any transport evidence in other tests is marked test.
"""
import os
import json
import io
import zipfile
import copy
import pytest
from sqlalchemy import select
from bookfactory import jobs, literature, providers, scene_branch_contract
from bookfactory import scene_stage_evidence, scene_writer_provenance, specialist_source_guard
from bookfactory import style_confirmation_journal, style_confirmation_runner, scene_pipeline_intent
from test_private_workspace import P, site  # noqa: F401
from test_job_model_trace import trace_job  # noqa: F401
from test_style_confirmation_journal_postgres import install


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'), reason='PostgreSQL required')
@pytest.mark.parametrize('scenario', ['complete', 'extra', 'cancel', 'guided', 'semi_auto', 'batch_draft', 'portable_synthetic'])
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
        return (SimpleNamespace(id=connection_id, provider='ollama', generation=1),
                SimpleNamespace(model=model, input_limit=64000, output_limit=32000,
                                probes={'resolved/chatCompletions': model}), 'chatCompletions')
    monkeypatch.setattr(jobs, 'get_binding', binding)
    monkeypatch.setattr(providers, 'get_binding', binding)
    if scenario in ('guided', 'semi_auto', 'batch_draft', 'portable_synthetic'):
        from bookfactory import campaigns
        if scenario in ('batch_draft', 'portable_synthetic'):
            from bookfactory import batch_disclosure, qualification, settings
            monkeypatch.setattr(campaigns, 'BATCH_DRAFT_AVAILABLE', True)
            monkeypatch.setattr(batch_disclosure, 'WORKER_AVAILABLE', True)
            monkeypatch.setattr(batch_disclosure, 'CONTEXT_TRANSFER_AVAILABLE', True)
            monkeypatch.setattr(qualification, 'current', lambda *_: {
                'status': 'qualified', 'configuration_hash': 'synthetic-qualification'})
            original_snapshot = settings.snapshot
            def synthetic_autopilot(db):
                value = copy.deepcopy(original_snapshot(db))
                value['policies']['values']['mode'] = 'autopilot'
                return value
            monkeypatch.setattr(settings, 'snapshot', synthetic_autopilot)
        response = client.post(P + '/campaigns', headers={'Idempotency-Key': 'synthetic-campaign'},
            json={'project_id': project, 'chapter_id': chapter, 'scene_ids': [scene], 'kind': 'write',
                  'branch_id': branch_id, 'workflow_mode': 'batch_draft' if scenario == 'portable_synthetic' else scenario})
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
    assert response.status_code == (200 if scenario in ('guided', 'semi_auto', 'batch_draft', 'portable_synthetic') else 202), response.text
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
        assert intent.intent['self_style_candidate_method'] == 'style-self-candidate-v1'
        from bookfactory.batch_draft_guard import validate_routes
        validate_routes(run, db=db)
        run_id = run.id

    # Follow the same frozen profile through the actual dispatcher and workers.
    # The adapter is synthetic, and its receipt must remain marked transport=test.
    from bookfactory import dispatcher, inplace_resume, style_confirmation_worker as worker
    from bookfactory.adapters import Result
    monkeypatch.setattr(dispatcher, 'SessionLocal', factory)
    monkeypatch.setattr(worker, 'SessionLocal', factory)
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
            if stream:
                output = 'Кот у окна.'
            elif 'input_hash' in json.loads(payload):
                body = json.loads(payload)
                output = json.dumps({'method': style_confirmation_runner.contract.PROVISIONAL_METHOD,
                    'input_hash': body['input_hash'], 'coverage': 'COMPLETE', 'findings': [], 'omissions': []})
            elif model == 'glm-5.3-flash':
                output = json.dumps({'facts': []})
            elif schema and 'coverage' in schema.get('properties', {}):
                from bookfactory.lqe_metrics import KEYS
                output = json.dumps({'spelling': 'CLEAR', 'punctuation': 'CLEAR', 'contradictions': 'CLEAR',
                    'coverage': [{'criterion': k, 'status': 'CHECKED', 'quote': 'Кот у окна.', 'reason': 'Тест'}
                                 for k in KEYS], 'findings': []}, ensure_ascii=False)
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
    if scenario in ('batch_draft', 'portable_synthetic'):
        # Test-only identity shim: the actual synthetic records stay test.
        def batch_synthetic_identity(run, role, step):
            route = run.routing.get('bindings', {}).get(role, {})
            return step if (step.get('transport') == 'test' and step.get('provider') == route.get('provider')
                            and step.get('model') == route.get('model')
                            and step.get('actual_model') == route.get('resolved_model')) else None
        monkeypatch.setattr(literature, 'scene_step_identity', batch_synthetic_identity)
    scheduled, confirmations = [], []
    monkeypatch.setattr(jobs.execute, 'apply_async', lambda args, retry: scheduled.append(args[0]))
    monkeypatch.setattr(worker.execute, 'apply_async', lambda args, retry: confirmations.append(args[0]))
    with factory.begin() as db:
        db.get(jobs.Run, old_id).status = 'cancelled'
    for _ in range(5):
        dispatcher.dispatch()
        with factory() as db:
            state = db.get(jobs.Run, run_id)
            diagnostic = (state.status, state.stage, state.error, state.due, calls, state.steps)
        assert scheduled == [run_id], diagnostic
        jobs.execute.run(scheduled.pop())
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
    if scenario == 'portable_synthetic':
        # Even if the first application gate is replaced in the test, the
        # portable chain must reject a synthetic confirmation as authority.
        from bookfactory import style_confirmation_apply
        from bookfactory.portable_style_confirmation import capture as capture_confirmation
        def synthetic_bundle(db, task, revision):
            rows = db.scalars(select(style_confirmation_journal.StyleConfirmationEvidence).where(
                style_confirmation_journal.StyleConfirmationEvidence.task_id == task.id)).all()
            return capture_confirmation(task, rows, None, revision)
        monkeypatch.setattr(style_confirmation_apply, '_bundle', synthetic_bundle)
        with pytest.raises(ValueError):
            with factory.begin() as db:
                style_confirmation_apply.apply(db, confirmations[0])
        with factory() as db:
            current = db.get(jobs.Run, run_id)
            assert current.status == 'paused_review' and current.stage == 4
            assert all(step.get('transport') in (None, 'local', 'test') for step in current.steps)
        # Test-only identity bypass: continue exercising serialization while
        # all stored receipts remain transport=test. This is not qualification.
        from bookfactory import portable_scene_stage
        monkeypatch.setattr(portable_scene_stage, 'verify_style_after_writer', lambda *_a, **_kw: True)
        with factory.begin() as db:
            style_confirmation_apply.apply(db, confirmations[0])
        def synthetic_final(db, project_id, scene_id, revision_id, source, steps, run):
            coverage = {'kind': 'final_validation', 'not_run': [], 'branch_id': branch_id,
                        'source_manifest_hash': literature.manifest_hash(source)}
            obj = literature.Validation(id=literature.uid(), project_id=project_id, scene_id=scene_id,
                                        revision_id=revision_id, status='PASS', coverage=coverage, issues=[])
            db.add(obj); db.flush()
            return literature.validation_json(obj)
        monkeypatch.setattr(literature, 'final_validate', synthetic_final)
        for expected_stage in (6, 7):
            jobs.execute.run(run_id)
            with factory() as db:
                current = db.get(jobs.Run, run_id)
                assert current.stage == expected_stage, (current.status, current.error, current.stage, calls)
                if expected_stage == 6:
                    result = next(s for s in current.steps if s.get('role') == 'quality')
                    assert result['reviewer_role'] == 'literary_critic'
                    assert result['actual_model'] == 'kimi-k3.1-pro' and result['transport'] == 'test'
        # Snapshot this fixture as a stopped, unqualified campaign; never
        # export the test run as a completed provider-backed campaign.
        from bookfactory import campaigns
        with factory.begin() as db:
            campaign = db.get(campaigns.Campaign, campaign_id)
            campaign.status, campaign.job_id = 'cancelled', None
        archive = client.get(P + f'/projects/{project}/archive-export?include_evidence=true')
        assert archive.status_code == 200, archive.text
        from bookfactory.archive_full import Archive
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
            archived = Archive.model_validate_json(zipped.read('project.json'))
        revisions = {rev.id: rev for rev in archived.revisions}
        with factory() as db:
            current = db.get(jobs.Run, run_id)
            frozen = {key: copy.deepcopy(getattr(current, key)) for key in ('id', 'project_id', 'scene_id', 'kind',
                      'source', 'routing', 'steps')}
        assert frozen['steps'][-1]['role'] == 'final_validate' and frozen['steps'][-1]['status'] == 'PASS'
        intents = [h.data['archived_scene_pipeline_intent'] for h in archived.history
                   if h.kind == 'scene_pipeline_intent' and h.data['archived_scene_pipeline_intent']['run_id'] == run_id]
        assert len(intents) == 1
        # A completed status is only a local fixture for replay of the saved
        # stage graph; it is never persisted or exported as provider evidence.
        intents[0]['run_status'], intents[0]['run_error'] = 'succeeded', None
        from bookfactory import portable_batch_pipeline
        with pytest.raises(ValueError, match='транспорта'):
            portable_batch_pipeline.verify(frozen, project, revisions, archived.history)
        monkeypatch.setattr(portable_batch_pipeline, '_provider_transport',
                            lambda raw: isinstance(raw, dict) and raw.get('transport') == 'test')
        def synthetic_identity(run, role, step):
            route = run.routing.get('bindings', {}).get(role, {})
            return step if (step.get('transport') == 'test' and step.get('provider') == route.get('provider')
                            and step.get('model') == route.get('model')
                            and step.get('actual_model') == route.get('resolved_model')) else None
        monkeypatch.setattr(literature, 'scene_step_identity', synthetic_identity)
        monkeypatch.setattr(literature, 'distinct_scene_reviewers',
                            lambda a, b: a.get('transport') == b.get('transport') == 'test'
                            and a.get('actual_model') != b.get('actual_model'))
        assert portable_batch_pipeline.verify(frozen, project, revisions, archived.history)
        # Use the test-only final report for the v3 envelope; no real model
        # response or publication approval is asserted by this fixture.
        from types import SimpleNamespace
        from bookfactory import batch_draft_guard, portable_batch_warnings
        revision = revisions[frozen['source']['scene_revision_id']]
        final = frozen['steps'][-1]['output']; coverage = final['coverage']
        report = SimpleNamespace(id=final['id'], project_id=project, scene_id=scene,
            revision_id=revision.id, status=final['status'], coverage=coverage, issues=final['issues'])
        head = SimpleNamespace(branch_id=branch_id, scene_id=scene, draft_revision_id=revision.id,
                               accepted_revision_id=None)
        frozen['status'], frozen['error'] = 'succeeded', None
        row = SimpleNamespace(**frozen)
        pin = batch_draft_guard.capture(project, branch_id, scene, head, revision, row, report,
                                        frozen['source'], method='batch-draft-pin-v2')
        value = {'method': portable_batch_warnings.PIPELINE_METHOD, 'campaign_id': campaign_id,
            'project_id': project, 'chapter_id': chapter, 'branch_id': branch_id, 'scene_ids': [scene],
            'cursor': 1, 'status': 'needs_audit', 'warnings': [], 'entries': [{'pin': pin,
                'head': vars(head), 'run': frozen, 'report': vars(report)}]}
        bundle = {'value': value, 'sha256': literature.manifest_hash(value)}
        assert portable_batch_warnings.verify(bundle, project, revisions, archived.history)
        altered_marker = copy.deepcopy(bundle)
        altered_marker['value']['entries'][0]['run']['routing']['batch_draft']['cursor'] = 1
        altered_marker['sha256'] = literature.manifest_hash(altered_marker['value'])
        with pytest.raises(ValueError, match='позицией'):
            portable_batch_warnings.verify(altered_marker, project, revisions, archived.history)
        without_confirmation = [h for h in archived.history if h.kind != 'style_confirmation']
        with pytest.raises(ValueError):
            portable_batch_pipeline.verify(frozen, project, revisions, without_confirmation)
        with pytest.raises(ValueError):
            portable_batch_warnings.verify(bundle, project, revisions, without_confirmation)
        damaged = copy.deepcopy(archived.history)
        confirmation = next(h.data['archived_style_confirmation'] for h in damaged if h.kind == 'style_confirmation')
        next(e for e in confirmation['entries'] if e['kind'] == 'raw')['data']['actual_model'] = 'tampered'
        with pytest.raises(ValueError):
            portable_batch_pipeline.verify(frozen, project, revisions, damaged)
        # Round-trip an explicitly synthetic archive entirely within isolated
        # test databases. Its receipts remain test and no task is recreated.
        import hashlib
        from bookfactory import archive_full
        campaign_history = next(h for h in archived.history if h.kind == 'campaign'
                                and h.data.get('origin_ref') == campaign_id)
        campaign_history.data.update(status='needs_audit', cursor=1, run_ref=None)
        run_history = next(h for h in archived.history if h.kind == 'run' and h.data.get('origin_ref') == run_id)
        run_history.data['status'] = 'succeeded'
        archived.history.append(archive_full.HistoryRecord(id=campaign_id, kind='batch_warning',
            data={'archived_batch_warning': bundle}))
        archive_full.validate_archive(archived, allow_original_canon=True)
        with zipfile.ZipFile(io.BytesIO(archive.content)) as original_zip:
            manifest = json.loads(original_zip.read('manifest.json'))
            evidence_bytes = original_zip.read('evidence.json')
        payload = archived.model_dump_json().encode()
        manifest['sha256'] = hashlib.sha256(payload).hexdigest()
        manifest['content_sha256'] = archive_full.content_hash(archived)
        payload_zip = io.BytesIO()
        with zipfile.ZipFile(payload_zip, 'w') as zipped:
            zipped.writestr('manifest.json', json.dumps(manifest))
            zipped.writestr('project.json', payload)
            zipped.writestr('evidence.json', evidence_bytes)
        from test_restore_original_ids import client_for, post_archive
        restored, engine = client_for(tmp_path / 'completed-batch-synthetic.db')
        try:
            result = post_archive(restored, payload_zip.getvalue())
            assert result.status_code == 201, result.text
            again = restored.get(P + f'/projects/{project}/archive-export?include_evidence=true')
            assert again.status_code == 200, again.text
            with zipfile.ZipFile(io.BytesIO(again.content)) as zipped:
                result_data = json.loads(zipped.read('project.json'))
            saved = next(h['data']['archived_batch_warning'] for h in result_data['history']
                         if h['kind'] == 'batch_warning' and h['id'] == campaign_id)
            assert saved['value']['method'] == portable_batch_warnings.PIPELINE_METHOD
            assert saved['value']['entries'][0]['run']['steps'][0]['transport'] == 'test'
        finally:
            restored.close(); engine.dispose()
        return
    if scenario in ('guided', 'semi_auto', 'batch_draft'):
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
