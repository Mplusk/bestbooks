"""Synthetic provider records only: no external calls or manuscripts."""
import copy
import hashlib

import pytest

from bookfactory import scene_disclosure as disclosure
from bookfactory.literature import manifest_hash
from test_writer_context import prepared  # noqa: F401
from test_private_workspace import P, login, site  # noqa: F401


def example():
    text = 'Тестовое предложение. ' * 45
    target_frame = {'pov_id': 'actor', 'at': 2, 'reading_order': 2, 'layer': 'reality', 'calendar_id': 'story'}
    previous_frame = {**target_frame, 'at': 1, 'reading_order': 1}
    source = {'project_id': 'p', 'scene_id': 'target', 'scene_revision_id': 'rev-target', 'world': {'frame': target_frame}}
    entry = {'old': {'accepted_revision_id': 'rev-old'}}
    commit = {'id': 'commit', 'project_id': 'p', 'branch_id': 'branch', 'parent_id': None,
              'scene_id': 'old', 'revision_id': 'rev-old', 'validation_id': 'report', 'snapshot': entry, 'fact_ids': []}
    snapshot = {'contract': disclosure.contract(), 'project_id': 'p', 'book_id': 'book', 'target_scene_id': 'target',
                'scene_order_snapshot': [{'scene_id': 'old', 'order': 1}, {'scene_id': 'target', 'order': 2}],
                'target_revision_id': 'rev-target', 'previous_scene_id': 'old', 'previous_revision_id': 'rev-old',
                'main_branch_id': 'branch', 'canon_head_id': 'commit', 'source_commit_id': 'commit',
                'source_commit': commit, 'source_commit_hash': manifest_hash(commit), 'head_commit': commit,
                'head_commit_hash': manifest_hash(commit), 'target_source': source, 'target_source_hash': manifest_hash(source),
                'target_frame': target_frame, 'previous_frame': previous_frame, 'previous_text': text,
                'previous_sha256': hashlib.sha256(text.encode()).hexdigest(), 'sections': disclosure.sections(text),
                'bindings': [{'provider': 'ollama', 'model': 'first', 'connection_id': 'conn', 'family': 'chatCompletions', 'credential_generation': 1},
                             {'provider': 'ollama', 'model': 'second', 'connection_id': 'conn', 'family': 'chatCompletions', 'credential_generation': 1}]}
    old_source = {'project_id': 'p', 'scene_id': 'old', 'scene_revision_id': 'rev-old',
                  'text': text, 'world': {'frame': previous_frame}}
    old_coverage = {'kind': 'final_validation', 'not_run': [], 'base_canon_head_id': None,
                    'source_manifest_hash': manifest_hash(old_source)}
    old_output = {'id': 'report', 'scene_id': 'old', 'revision_id': 'rev-old', 'status': 'PASS',
                  'coverage': old_coverage, 'issues': []}
    snapshot['previous_frame_provenance'] = {'run_id': 'old-run', 'run_kind': 'review', 'source': old_source,
                                             'final_step': {'role': 'final_validate', 'status': 'PASS', 'output': old_output}}
    def result(model):
        return {'provider': 'ollama', 'model': model, 'actual_model': model, 'transport': 'provider', 'response_id': 'id',
                'snapshot_hash': manifest_hash(snapshot), 'output': {'status': 'PASS', 'sections': [
                    {'id': part['id'], 'status': 'PASS', 'reason': 'Проверено'} for part in snapshot['sections']]}}
    return snapshot, result('first'), result('second')


def seed_previous_frame(prepared):
    """Synthetic immutable validation/run provenance; no model is called."""
    from bookfactory import jobs, literature
    from bookfactory.branches import CanonCommit, main_branch
    db, project, old, _, _, _, _ = prepared
    commit = db.get(CanonCommit, main_branch(db, project).canon_head_id)
    report = db.get(literature.Validation, commit.validation_id)
    source = jobs.scene_context(db, project, old['id'])
    report.coverage = {'kind': 'final_validation', 'not_run': [], 'base_canon_head_id': commit.parent_id,
                       'source_manifest_hash': manifest_hash(source)}
    output = {'id': report.id, 'scene_id': old['id'], 'revision_id': old['revision_id'],
              'status': 'PASS', 'coverage': report.coverage, 'issues': report.issues}
    run = jobs.Run(id=literature.uid(), project_id=project, scene_id=old['id'], kind='review',
                   body_hash='synthetic', status='succeeded', source=source, routing={}, instructions='',
                   steps=[{'role': 'final_validate', 'status': 'PASS', 'output': output}])
    db.add(run)
    db.flush()
    return run


def test_synthetic_two_model_proof_replays():
    snapshot, first, second = example()
    assert disclosure.verify_snapshot(snapshot)
    assert disclosure.verify_portable(snapshot, first, second)


@pytest.mark.parametrize('text', ['е\u0308ж нашёл письмо.', 'Письмо упало.\r\nТим поднял его.'])
def test_normalized_and_raw_hashes_replay_and_detect_byte_changes(text):
    from bookfactory.literature import digest
    snapshot, first, second = example()
    snapshot['previous_text'] = text
    snapshot['previous_sha256'] = digest(text)
    snapshot['previous_hash_method'] = disclosure.PREVIOUS_HASH_METHOD
    snapshot['previous_raw_sha256'] = hashlib.sha256(text.encode('utf-8')).hexdigest()
    snapshot['sections'] = disclosure.sections(text)
    provenance = snapshot['previous_frame_provenance']
    provenance['source']['text'] = text
    provenance['final_step']['output']['coverage']['source_manifest_hash'] = manifest_hash(provenance['source'])
    for result in (first, second):
        result['snapshot_hash'] = manifest_hash(snapshot)
        result['output']['sections'] = [
            {'id': section['id'], 'status': 'PASS', 'reason': 'Проверено'} for section in snapshot['sections']]
    assert disclosure.verify_snapshot(snapshot)
    assert disclosure.verify_portable(snapshot, first, second)
    # Rehashing the outer snapshot and fabricated model metadata must not let
    # a dual-hash proof masquerade as an older single-hash snapshot.
    downgraded = copy.deepcopy(snapshot)
    del downgraded['previous_hash_method']
    del downgraded['previous_raw_sha256']
    downgraded['previous_sha256'] = hashlib.sha256(text.encode('utf-8')).hexdigest()
    forged_first, forged_second = copy.deepcopy(first), copy.deepcopy(second)
    for result in (forged_first, forged_second):
        result['snapshot_hash'] = manifest_hash(downgraded)
    with pytest.raises(ValueError):
        disclosure.verify_portable(downgraded, forged_first, forged_second)
    for field in ('previous_sha256', 'previous_raw_sha256', 'previous_hash_method'):
        changed = copy.deepcopy(snapshot)
        changed[field] = '0' * 64
        with pytest.raises(ValueError):
            disclosure.verify_snapshot(changed)
    # Canonically equivalent changes have the same normalized digest but must
    # not pass a proof pinned to the original bytes or section offsets.
    equivalent = text.replace('е\u0308', 'ё').replace('\r\n', '\n')
    assert digest(equivalent) == digest(text) and equivalent != text
    changed = copy.deepcopy(snapshot)
    changed['previous_text'] = equivalent
    changed['sections'] = disclosure.sections(equivalent)
    with pytest.raises(ValueError, match='хеш'):
        disclosure.verify_snapshot(changed)


def test_legacy_snapshot_rejects_unversioned_raw_hash_field():
    snapshot, _, _ = example()
    snapshot['previous_raw_sha256'] = snapshot['previous_sha256']
    with pytest.raises(ValueError):
        disclosure.verify_snapshot(snapshot)


def test_frozen_schema_matches_live_validator():
    from bookfactory.jobs import strict_schema
    assert disclosure.SCHEMA_V1 == strict_schema(disclosure.Review)


def test_http_release_gate_blocks_scheduling_even_if_environment_enabled(site, monkeypatch):
    client, mailbox, _ = site
    login(client, mailbox)
    monkeypatch.setattr(disclosure, 'PORTABLE_DISCLOSURE_AVAILABLE', False)
    monkeypatch.setenv('BOOKFACTORY_SCENE_DISCLOSURE_ENABLED', 'true')
    project = client.post(P + '/projects', json={'title': 'Книга'}).json()['id']
    book = client.post(P + f'/projects/{project}/books', json={'title': 'Книга'}).json()['id']
    scene = client.post(P + f'/projects/{project}/books/{book}/scenes', json={'title': 'Сцена', 'text': 'Текст.'}).json()['id']
    base = P + f'/projects/{project}/scenes/{scene}/previous-disclosures'
    result = client.post(base, headers={'Idempotency-Key': 'key-test-unique'}, json={
        'expected_target_revision_id': 'rev', 'expected_previous_revision_id': 'old', 'expected_canon_head_id': 'head'})
    assert result.status_code == 409
    assert client.get(base).json() == {'enabled': False, 'items': []}


@pytest.mark.parametrize('mutation', ['same_model', 'mock_transport', 'missing_section', 'duplicate_section',
                                      'uncertain', 'changed_source', 'changed_text', 'changed_pov', 'changed_head'])
def test_unsupported_or_tampered_proof_fails_closed(mutation):
    snapshot, first, second = example()
    if mutation == 'same_model': second['actual_model'] = first['actual_model']
    elif mutation == 'mock_transport': second['transport'] = 'test'
    elif mutation == 'missing_section': second['output']['sections'].pop()
    elif mutation == 'duplicate_section': second['output']['sections'][-1] = copy.deepcopy(second['output']['sections'][0])
    elif mutation == 'uncertain': second['output']['sections'][0]['status'] = 'INCONCLUSIVE'
    elif mutation == 'changed_source': snapshot['target_source']['scene_revision_id'] = 'changed'
    elif mutation == 'changed_text': snapshot['previous_text'] += ' подмена'
    elif mutation == 'changed_pov': snapshot['previous_frame']['pov_id'] = 'other'
    elif mutation == 'changed_head': snapshot['head_commit'] = {**snapshot['head_commit'], 'id': 'other'}
    with pytest.raises(ValueError):
        disclosure.verify_portable(snapshot, first, second)


def test_bounded_sections_cover_every_character_once():
    text = 'я' * 1201
    items = disclosure.sections(text)
    assert ''.join(text[item['start']:item['end']] for item in items) == text
    with pytest.raises(ValueError): disclosure.sections('я' * (disclosure.MAX_TEXT + 1))


@pytest.mark.parametrize('previous_text', [None, 'е\u0308ж нашёл письмо.', 'Письмо упало.\r\nТим поднял его.'], ids=['legacy', 'nfd', 'crlf'])
def test_current_proof_rechecks_previous_acceptance_and_pov(prepared, monkeypatch, previous_text):
    from types import SimpleNamespace
    from bookfactory import semantic
    db, project, old, target, _, _, source = prepared
    if previous_text is not None:
        from bookfactory import literature
        revision = db.get(literature.Revision, old['revision_id'])
        revision.text = previous_text
        revision.sha256 = literature.digest(previous_text)
        db.flush()
    seed_previous_frame(prepared)
    bindings = [{'provider': 'ollama', 'model': model, 'connection_id': 'conn',
                 'family': 'chatCompletions', 'credential_generation': 1} for model in ('first', 'second')]
    snapshot = disclosure.build_snapshot(db, project, target['id'], bindings)
    def result(model):
        return {'provider': 'ollama', 'model': model, 'actual_model': model, 'transport': 'provider', 'response_id': 'id',
                'snapshot_hash': manifest_hash(snapshot), 'output': {'status': 'PASS', 'sections': [
                    {'id': part['id'], 'status': 'PASS', 'reason': 'Проверено'} for part in snapshot['sections']]}}
    task = SimpleNamespace(status='succeeded', project_id=project, target_scene_id=target['id'],
                           snapshot=snapshot, snapshot_hash=manifest_hash(snapshot),
                           first_result=result('first'), second_result=result('second'))
    monkeypatch.setattr(disclosure, 'PORTABLE_DISCLOSURE_AVAILABLE', True)
    monkeypatch.setenv('BOOKFACTORY_SCENE_DISCLOSURE_ENABLED', 'true')
    monkeypatch.setattr(disclosure, 'freeze_routes', lambda *_: bindings)
    assert disclosure.verify_current(db, task, target_source=source)
    db.get(semantic.SceneScope, old['id']).pov_id = None
    db.flush()
    assert not disclosure.verify_current(db, task, target_source=source)


@pytest.mark.parametrize('mutation', ['missing_run', 'duplicate_run', 'changed_source', 'changed_review', 'new_pov'])
def test_previous_frame_requires_exact_accepted_run(prepared, mutation):
    from bookfactory import jobs, literature, semantic
    db, project, old, target, _, _, _ = prepared
    original = seed_previous_frame(prepared)
    bindings = [{'provider': 'ollama', 'model': model, 'connection_id': 'conn',
                 'family': 'chatCompletions', 'credential_generation': 1} for model in ('first', 'second')]
    assert disclosure.build_snapshot(db, project, target['id'], bindings)['previous_frame_provenance']['run_id'] == original.id
    if mutation == 'missing_run':
        db.delete(original)
    elif mutation == 'duplicate_run':
        db.add(jobs.Run(id=literature.uid(), project_id=project, scene_id=old['id'], kind='review',
                        body_hash='duplicate', status='succeeded', source=copy.deepcopy(original.source),
                        routing={}, instructions='', steps=copy.deepcopy(original.steps)))
    elif mutation == 'changed_source':
        altered = copy.deepcopy(original.source)
        altered['world']['frame']['pov_id'] = 'another-actor'
        original.source = altered
    elif mutation == 'changed_review':
        altered = copy.deepcopy(original.steps)
        altered[0]['output']['issues'] = [{'severity': 'major'}]
        original.steps = altered
    else:
        actor = semantic.Entity(id=literature.uid(), project_id=project, name='Другой', kind='character', aliases=[])
        db.add(actor); db.flush()
        db.get(semantic.SceneScope, old['id']).pov_id = actor.id
        db.get(semantic.SceneScope, target['id']).pov_id = actor.id
    db.flush()
    with pytest.raises(ValueError):
        disclosure.build_snapshot(db, project, target['id'], bindings)


def test_fenced_two_stage_completion_rejects_repeated_delivery(prepared, monkeypatch):
    db, project, _, target, _, _, _ = prepared
    snapshot, first, second = example()
    monkeypatch.setattr(disclosure, 'PORTABLE_DISCLOSURE_AVAILABLE', True)
    monkeypatch.setenv('BOOKFACTORY_SCENE_DISCLOSURE_ENABLED', 'true')
    monkeypatch.setattr(disclosure, 'snapshot_current', lambda *_: True)
    task = disclosure.SceneDisclosure(id='disclosure', project_id=project, target_scene_id=target['id'],
        status='queued', phase='first', request_key='key-unique', body_hash='body', snapshot=snapshot,
        snapshot_hash=manifest_hash(snapshot), created_at=1, fence=0, lease=0, due=0)
    db.add(task); db.flush()
    work = disclosure.claim(db, task.id)
    assert work['phase'] == 'first' and disclosure.claim(db, task.id) is None
    assert disclosure.complete(db, task.id, work['fence'], result=first).phase == 'second'
    assert disclosure.complete(db, task.id, work['fence'], result=first) is None
    work = disclosure.claim(db, task.id)
    assert disclosure.complete(db, task.id, work['fence'], result=second).status == 'succeeded'
    assert disclosure.claim(db, task.id) is None


def test_unknown_provider_outcome_never_requeues(prepared, monkeypatch):
    db, project, _, target, _, _, _ = prepared
    snapshot, _, _ = example()
    monkeypatch.setattr(disclosure, 'PORTABLE_DISCLOSURE_AVAILABLE', True)
    monkeypatch.setenv('BOOKFACTORY_SCENE_DISCLOSURE_ENABLED', 'true')
    monkeypatch.setattr(disclosure, 'snapshot_current', lambda *_: True)
    task = disclosure.SceneDisclosure(id='unknown', project_id=project, target_scene_id=target['id'],
        status='queued', phase='first', request_key='key-unknown', body_hash='body', snapshot=snapshot,
        snapshot_hash=manifest_hash(snapshot), created_at=1, fence=0, lease=0, due=0)
    db.add(task); db.flush()
    work = disclosure.claim(db, task.id)
    assert disclosure.complete(db, task.id, work['fence'], error=True).status == 'unknown_remote_outcome'
    assert disclosure.claim(db, task.id) is None


def test_changed_snapshot_after_provider_prevents_proof(prepared, monkeypatch):
    db, project, _, target, _, _, _ = prepared
    snapshot, first, _ = example()
    monkeypatch.setattr(disclosure, 'PORTABLE_DISCLOSURE_AVAILABLE', True)
    monkeypatch.setenv('BOOKFACTORY_SCENE_DISCLOSURE_ENABLED', 'true')
    monkeypatch.setattr(disclosure, 'snapshot_current', lambda *_: True)
    task = disclosure.SceneDisclosure(id='stale', project_id=project, target_scene_id=target['id'],
        status='queued', phase='first', request_key='key-stale', body_hash='body', snapshot=snapshot,
        snapshot_hash=manifest_hash(snapshot), created_at=1, fence=0, lease=0, due=0)
    db.add(task); db.flush()
    work = disclosure.claim(db, task.id)
    monkeypatch.setattr(disclosure, 'snapshot_current', lambda *_: False)
    assert disclosure.complete(db, task.id, work['fence'], result=first).status == 'paused_stale'
    assert task.first_result is None and task.second_result is None


def test_uncertain_model_result_is_recorded_but_never_disclosed(prepared, monkeypatch):
    db, project, _, target, _, _, _ = prepared
    snapshot, first, _ = example()
    first['output']['status'] = 'INCONCLUSIVE'
    first['output']['sections'][0]['status'] = 'INCONCLUSIVE'
    monkeypatch.setattr(disclosure, 'PORTABLE_DISCLOSURE_AVAILABLE', True)
    monkeypatch.setenv('BOOKFACTORY_SCENE_DISCLOSURE_ENABLED', 'true')
    monkeypatch.setattr(disclosure, 'snapshot_current', lambda *_: True)
    task = disclosure.SceneDisclosure(id='uncertain', project_id=project, target_scene_id=target['id'],
        status='queued', phase='first', request_key='key-uncertain', body_hash='body', snapshot=snapshot,
        snapshot_hash=manifest_hash(snapshot), created_at=1, fence=0, lease=0, due=0)
    db.add(task); db.flush()
    work = disclosure.claim(db, task.id)
    assert disclosure.complete(db, task.id, work['fence'], result=first).status == 'paused_review'
    assert task.first_result == first and task.second_result is None


@pytest.mark.parametrize('previous_text', [None, 'е\u0308ж нашёл письмо.', 'Письмо упало.\r\nТим поднял его.'], ids=['legacy', 'nfd', 'crlf'])
@pytest.mark.parametrize('complete', [True, False])
def test_synthetic_disclosure_archive_roundtrip(prepared, tmp_path, complete, previous_text):
    """Provider records are synthetic; restored proof is inert, not a new call."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from bookfactory import literature, jobs, writer_context
    from bookfactory.db import get_db
    from sqlalchemy.orm import Session
    from test_restore_original_ids import client_for, post_archive
    from test_disclosure_archive_portability import _edit_zip

    db, project, old, target, _, _, _ = prepared
    fact = db.query(literature.Fact).filter_by(project_id=project).one()
    from bookfactory.branches import CanonCommit
    commit = db.query(CanonCommit).filter_by(project_id=project).one()
    commit.fact_ids = []
    db.delete(fact)
    if previous_text is not None:
        revision = db.get(literature.Revision, old['revision_id'])
        revision.text = previous_text
        revision.sha256 = literature.digest(previous_text)
    db.commit()
    seed_previous_frame(prepared)
    bindings = [{'provider': 'ollama', 'model': model, 'connection_id': 'conn',
                 'family': 'chatCompletions', 'credential_generation': 1} for model in ('first', 'second')]
    snapshot = disclosure.build_snapshot(db, project, target['id'], bindings)
    assert (snapshot.get('previous_hash_method') == disclosure.PREVIOUS_HASH_METHOD) == (previous_text is not None)
    def result(model):
        return {'provider': 'ollama', 'model': model, 'actual_model': model, 'transport': 'provider', 'response_id': 'fixture',
                'snapshot_hash': manifest_hash(snapshot), 'output': {'status': 'PASS', 'sections': [
                    {'id': part['id'], 'status': 'PASS', 'reason': 'Проверено'} for part in snapshot['sections']]}}
    task = disclosure.SceneDisclosure(id=literature.uid(), project_id=project, target_scene_id=target['id'],
        status='succeeded' if complete else 'queued', phase='second' if complete else 'first', request_key='key-archive', body_hash='body', snapshot=snapshot,
        snapshot_hash=manifest_hash(snapshot), first_result=result('first') if complete else None, second_result=result('second') if complete else None,
        created_at=1, fence=0, lease=0, due=0)
    if complete:
        import json
        context = writer_context.build(db, project, target['id'], None, snapshot['target_source'], include_disclosure=False)
        context['previous_scene']['text'] = snapshot['previous_text']
        context['previous_scene']['disclosure_proof'] = {'id': task.id, 'snapshot_hash': task.snapshot_hash}
        excluded = {'extractor_entity_hints', 'style_scene_word_count', 'voice_reference', 'accepted_scene_anchor_evidence'}
        model_source = {k: v for k, v in snapshot['target_source'].items() if k not in excluded}
        model_source['writer_context'] = context
        payload = json.dumps({'источники': model_source, 'указания_автора': '', 'извлечения': None},
                             ensure_ascii=False, separators=(',', ':'))
        step = {'role': 'writer', 'status': 'succeeded', 'transport': 'test', 'output': 'Текст фикстуры',
                'source_hash': hashlib.sha256(payload.encode()).hexdigest(),
                'writer_context_sha256': manifest_hash(context), 'writer_context_included': True}
        db.add(jobs.Run(id=literature.uid(), project_id=project, scene_id=target['id'], kind='write',
            body_hash='fixture', status='succeeded', source=snapshot['target_source'], instructions='',
            routing={'bindings': {'writer': {'provider': 'ollama', 'model': 'author'}},
                     'writer_context': context, 'writer_context_sha256': manifest_hash(context)}, steps=[step]))
    db.add(task); db.commit()
    app = FastAPI()
    app.include_router(literature.router, prefix='/api/v1')
    def override():
        with Session(db.bind) as session:
            yield session
    app.dependency_overrides[get_db] = override
    target_client, target_engine = client_for(tmp_path / 'target-disclosure.db')
    with TestClient(app) as source:
        path = f'/api/v1/projects/{project}/archive-export'
        assert source.get(path).status_code == 409
        exported = source.get(path + '?include_evidence=true')
        assert exported.status_code == 200, exported.text
        if previous_text is not None:
            def tamper_raw_hash(data):
                bundle = next(x for x in data['history'] if x['kind'] == 'scene_disclosure')['data']['archived_scene_disclosure_bundle']
                bundle['snapshot']['previous_raw_sha256'] = '0' * 64
                bundle['snapshot_hash'] = manifest_hash(bundle['snapshot'])
                for answer in (bundle['first_result'], bundle['second_result']):
                    if answer:
                        answer['snapshot_hash'] = bundle['snapshot_hash']
            assert post_archive(target_client, _edit_zip(exported.content, tamper_raw_hash)).status_code == 422
        def tamper(data):
            proof = next(x for x in data['history'] if x['kind'] == 'scene_disclosure')['data']['archived_scene_disclosure_bundle']
            proof['second_result']['actual_model'] = 'first'
        if complete:
            assert post_archive(target_client, _edit_zip(exported.content, tamper)).status_code == 422
            def tamper_writer(data):
                proof = next(x for x in data['history'] if x['kind'] == 'scene_disclosure')['data']['archived_scene_disclosure_bundle']
                proof['writers'][0]['steps'][0]['source_hash'] = '0' * 64
            assert post_archive(target_client, _edit_zip(exported.content, tamper_writer)).status_code == 422
        def tamper_historical_frame(data):
            bundle = next(x for x in data['history'] if x['kind'] == 'scene_disclosure')['data']['archived_scene_disclosure_bundle']
            snap = bundle['snapshot']
            forged = '00000000-0000-0000-0000-000000000001'
            snap['previous_frame']['pov_id'] = forged
            snap['target_frame']['pov_id'] = forged
            snap['target_source']['world']['frame']['pov_id'] = forged
            snap['target_source_hash'] = manifest_hash(snap['target_source'])
            provenance = snap['previous_frame_provenance']
            provenance['source']['world']['frame']['pov_id'] = forged
            provenance['final_step']['output']['coverage']['source_manifest_hash'] = manifest_hash(provenance['source'])
            bundle['snapshot_hash'] = manifest_hash(snap)
            for result in (bundle['first_result'], bundle['second_result']):
                if result:
                    result['snapshot_hash'] = bundle['snapshot_hash']
        assert post_archive(target_client, _edit_zip(exported.content, tamper_historical_frame)).status_code == 422
        def remove_historical_run(data):
            bundle = next(x for x in data['history'] if x['kind'] == 'scene_disclosure')['data']['archived_scene_disclosure_bundle']
            origin = bundle['snapshot']['previous_frame_provenance']['run_id']
            data['history'] = [x for x in data['history'] if x['kind'] != 'run' or x['data'].get('origin_ref') != origin]
        assert post_archive(target_client, _edit_zip(exported.content, remove_historical_run)).status_code == 422
        restored = post_archive(target_client, exported.content)
        assert restored.status_code == 201, restored.text
        again = target_client.get(path + '?include_evidence=true')
        assert again.status_code == 200, again.text
    with Session(target_engine) as restored_db:
        assert restored_db.query(disclosure.SceneDisclosure).count() == 0
    target_client.close(); target_engine.dispose()


def test_disabled_release_gate_never_supplies_prose_even_with_environment_enabled(prepared, monkeypatch):
    db, project, _, target, _, _, source = prepared
    monkeypatch.setattr(disclosure, 'PORTABLE_DISCLOSURE_AVAILABLE', False)
    monkeypatch.setenv('BOOKFACTORY_SCENE_DISCLOSURE_ENABLED', 'true')
    assert disclosure.previous_text_for_writer(db, project, target['id'], source, {}) is None


def test_recorded_secret_mention_stops_snapshot_before_provider(prepared):
    from bookfactory import semantic
    db, project, _, target, _, _, _ = prepared
    db.add(semantic.Entity(id='secret', project_id=project, name='Тим', kind='secret', aliases=[]))
    db.flush()
    bindings = [{'provider': 'ollama', 'model': model, 'connection_id': 'conn',
                 'family': 'chatCompletions', 'credential_generation': 1} for model in ('first', 'second')]
    with pytest.raises(ValueError, match='недоступные сведения'):
        disclosure.build_snapshot(db, project, target['id'], bindings)


def test_writer_receives_only_current_verified_full_text(prepared, monkeypatch):
    from bookfactory import semantic, writer_context
    db, project, old, target, _, _, source = prepared
    seed_previous_frame(prepared)
    monkeypatch.setattr(disclosure, 'PORTABLE_DISCLOSURE_AVAILABLE', True)
    monkeypatch.setenv('BOOKFACTORY_SCENE_DISCLOSURE_ENABLED', 'true')
    bindings = [{'provider': 'ollama', 'model': model, 'connection_id': 'conn',
                 'family': 'chatCompletions', 'credential_generation': 1} for model in ('first', 'second')]
    monkeypatch.setattr(disclosure, 'freeze_routes', lambda *_: bindings)
    snapshot = disclosure.build_snapshot(db, project, target['id'], bindings)
    def result(model):
        return {'provider': 'ollama', 'model': model, 'actual_model': model, 'transport': 'provider', 'response_id': 'id',
                'snapshot_hash': manifest_hash(snapshot), 'output': {'status': 'PASS', 'sections': [
                    {'id': part['id'], 'status': 'PASS', 'reason': 'Проверено'} for part in snapshot['sections']]}}
    task = disclosure.SceneDisclosure(id='proof', project_id=project, target_scene_id=target['id'],
        status='succeeded', phase='second', request_key='key-proof', body_hash='body', snapshot=snapshot,
        snapshot_hash=manifest_hash(snapshot), first_result=result('first'), second_result=result('second'),
        created_at=1, fence=2, lease=0, due=0)
    db.add(task); db.flush()
    context = writer_context.build(db, project, target['id'], None, source)
    assert context['previous_scene']['text'] == old['text']
    assert context['previous_scene']['disclosure_proof'] == {'id': 'proof', 'snapshot_hash': task.snapshot_hash}
    db.get(semantic.SceneScope, old['id']).pov_id = None
    db.flush()
    assert writer_context.build(db, project, target['id'], None, source)['previous_scene'] is None
