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


def test_two_scene_executor_with_explicit_test_only_identity_gate(client, monkeypatch):
    monkeypatch.setattr(campaigns, 'BATCH_DRAFT_AVAILABLE', True)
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
    class Transport:
        def count_tokens(self, *_): return 100
        def close(self): pass
        def generate(self, model, family, instructions, payload, limit, schema, stream=False):
            calls.append(model)
            if not schema:
                result = text
            elif 'facts' in schema['properties']:
                result = json.dumps({'facts': []})
            elif 'coverage' in schema['properties']:
                result = json.dumps({'spelling': 'CLEAR', 'punctuation': 'CLEAR', 'contradictions': 'CLEAR',
                    'coverage': [{'criterion': k, 'status': 'CHECKED', 'quote': text, 'reason': 'Тест'} for k in KEYS],
                    'findings': []}, ensure_ascii=False)
            else:
                value = {'findings': [], 'summary': 'Тест'}
                if 'plan_compliance' in schema['properties']:
                    value.update(plan_compliance={'status': 'PASS', 'reason': 'Тест', 'quote': text},
                                 extraction_coverage={'status': 'PASS', 'reason': 'Тест'})
                result = json.dumps(value, ensure_ascii=False)
            return Result(result, model, 'synthetic-response', {})
    monkeypatch.setattr(jobs, 'adapter', lambda _connection: Transport())
    monkeypatch.setattr(jobs, 'get_binding', lambda _db, binding: (
        SimpleNamespace(id='synthetic', provider=binding['provider'], generation=None), SimpleNamespace(), 'test'))

    project = client.post('/api/v1/projects', json={'title': 'Мир'}).json()
    base = '/api/v1/projects/' + project['id']
    book = client.post(base + '/books', json={'title': 'Книга'}).json()
    scenes = [client.post(base + '/books/' + book['id'] + '/scenes', json={'title': str(i), 'text': ''}).json() for i in range(2)]
    chapter = client.post(base + '/books/' + book['id'] + '/chapters', json={'title': 'Глава'}).json()
    for i, scene in enumerate(scenes):
        client.post(base + '/chapters/' + chapter['id'] + '/scenes', json={'scene_id': scene['id'], 'order': i})
    docs = {}
    for kind in ('style', 'plan'):
        doc = client.post(base + '/documents', json={'kind': kind, 'title': kind, 'content': 'Синтетический тест'}).json()
        assert client.post(base + '/documents/' + doc['id'] + '/approve').status_code == 200
        docs[kind] = doc['id']
    with client.factory.begin() as db:
        for i, scene in enumerate(scenes):
            db.add(semantic.SceneScope(scene_id=scene['id'], project_id=project['id'], at=i, reading_order=i,
                                       layer='reality', plan_id=docs['plan']))
    branch = client.post(base + '/branches', json={'title': 'Черновики'}).json()
    response = client.post('/api/v1/campaigns', headers={'Idempotency-Key': 'batch'}, json={
        'project_id': project['id'], 'chapter_id': chapter['id'], 'branch_id': branch['id'],
        'scene_ids': [s['id'] for s in scenes], 'kind': 'write', 'workflow_mode': 'batch_draft'})
    assert response.status_code == 202, response.text
    with client.factory() as db:
        before_commits = db.scalar(select(func.count()).select_from(branches.CanonCommit))
        before_accepted = [db.get(branches.BranchHead, (branch['id'], s['id'])).accepted_revision_id for s in scenes]

    roles = ['writer', 'extractor', 'continuity_reviewer', 'style_reviewer', 'quality', 'quality_verifier']
    bindings = {role: {'provider': 'openai' if i % 2 == 0 else 'ollama', 'model': 'synthetic-' + role,
                       'family': 'test', 'fallbacks': []} for i, role in enumerate(roles)}
    def start_fixture(db, data, key, commit):
        from bookfactory.lqe_independent import BLIND_REVIEW_METHOD
        source = jobs.scene_context(db, data.project_id, data.scene_id, data.branch_id)
        context = writer_context.build(db, data.project_id, data.scene_id, data.branch_id, source)
        run = jobs.Run(id=literature.uid(), project_id=data.project_id, scene_id=data.scene_id, kind='write',
            request_key=key, body_hash='synthetic', status='queued', source=source, instructions='', steps=[],
            routing={'qualification_hash': 'synthetic', 'sequence': roles[:], 'bindings': copy.deepcopy(bindings),
                     'writer_context': context, 'writer_context_sha256': literature.manifest_hash(context),
                     'quality_verifier_method': BLIND_REVIEW_METHOD, 'quality_verifier_role': 'quality_verifier',
                     'configuration': {'policies': {'values': {}}, 'limits': {'values': {}}}, 'preset': 'custom'})
        db.add(run)
        db.flush()
        return run
    monkeypatch.setattr(jobs, 'start', start_fixture)

    for index in range(2):
        with client.factory() as db:
            campaigns.tick_campaigns(db)
        campaign = client.get('/api/v1/campaigns/' + response.json()['id']).json()
        assert campaign['status'] == 'running', campaign
        for _ in range(20):
            jobs.execute.run(campaign['job_id'])
            with client.factory() as db:
                run = db.get(jobs.Run, campaign['job_id'])
                if run.status != 'queued':
                    break
        with client.factory() as db:
            run = db.get(jobs.Run, campaign['job_id'])
            assert run.status == 'succeeded', (run.status, run.error, [(s.get('role'), s.get('status')) for s in run.steps])
            assert all(s.get('transport') in (None, 'test') for s in run.steps)
            from bookfactory.batch_draft_guard import completed_draft_pin
            with monkeypatch.context() as original_gate:
                original_gate.setattr(literature, 'scene_step_identity', actual_identity)
                original_gate.setattr(literature, 'distinct_scene_reviewers', actual_distinct)
                assert not campaigns.provider_steps_verified(run)
                with pytest.raises(ValueError):
                    completed_draft_pin(db, db.get(campaigns.Campaign, response.json()['id']), run)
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
        with client.factory() as db:
            campaigns.tick_campaigns(db)
        campaign = client.get('/api/v1/campaigns/' + response.json()['id']).json()
        assert campaign['cursor'] == index + 1, campaign
    assert campaign['status'] == 'needs_audit'
    assert calls
    with client.factory() as db:
        assert db.scalar(select(func.count()).select_from(branches.CanonCommit)) == before_commits
        assert [db.get(branches.BranchHead, (branch['id'], s['id'])).accepted_revision_id for s in scenes] == before_accepted
