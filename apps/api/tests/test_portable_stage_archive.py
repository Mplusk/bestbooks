"""Synthetic archive round-trip; no external model is contacted."""
import copy
import hashlib
import io
import json
import zipfile
import pytest
from sqlalchemy import select, update
from sqlalchemy.orm import sessionmaker
from bookfactory import db, jobs, literature
from bookfactory.history import ArchiveHistory
from bookfactory.semantic_pair_tasks import SemanticPairTask
from bookfactory.semantic_diff_evidence import build_source
from bookfactory.stage_checkpoints import StageAttemptPlan, StageAttemptDispatch, StageCheckpoint, prepare_review_attempt, confirm_review_dispatch, finish_review_attempt
from test_restore_original_ids import client_for, post_archive


def archive_json(raw):
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        return json.loads(z.read('project.json'))


def test_complete_and_uncertain_attempt_round_trip(tmp_path, monkeypatch):
    source_client, source_engine = client_for(tmp_path / 'stage-source.db')
    target_client, target_engine = client_for(tmp_path / 'stage-target.db')
    target_client.app.include_router(jobs.router, prefix='/api/v1')
    source_factory = sessionmaker(source_engine, expire_on_commit=False)
    target_factory = sessionmaker(target_engine, expire_on_commit=False)
    monkeypatch.setattr(db, 'SessionLocal', source_factory)
    monkeypatch.setattr(jobs, 'current_run_source', lambda _db, run: run.source)
    try:
        project = source_client.post('/api/v1/projects', json={'title': 'Мир'}).json()['id']
        book = source_client.post(f'/api/v1/projects/{project}/books', json={'title': 'Книга'}).json()['id']
        scene = source_client.post(f'/api/v1/projects/{project}/books/{book}/scenes', json={'title':'Сцена', 'text':'Текст сцены.'}).json()
        source = {'project_id':project, 'scene_id':scene['id'], 'scene_revision_id':scene['revision_id'], 'text':'Текст сцены.', 'branch_id':None}
        with source_factory.begin() as s:
            revision = s.get(literature.Revision, scene['revision_id'])
            snapshot = build_source(project, scene['id'], None, revision, revision, revision.id, source)
            routes = {'continuity_reviewer':{'provider':'ollama', 'model':'model-a', 'family':'x'},
                      'style_reviewer':{'provider':'deepseek', 'model':'model-b', 'family':'x'}}
            s.add(SemanticPairTask(id=literature.uid(), project_id=project, scene_id=scene['id'],
                request_key='test', body_hash='x'*64, status='queued', snapshot=snapshot, routes=routes,
                configuration={}, attempts=[], result=None, error=None, created_at=1, due=0, lease=0, fence=0))
        # A self-consistent snapshot must still refer to a branch in this project.
        with source_factory.begin() as s:
            task = s.scalar(select(SemanticPairTask))
            revision = s.get(literature.Revision, scene['revision_id'])
            missing_branch_source = {**source, 'branch_id':'missing-branch'}
            s.execute(update(SemanticPairTask).where(SemanticPairTask.id==task.id).values(
                snapshot=build_source(project, scene['id'], 'missing-branch', revision, revision, revision.id, missing_branch_source)))
        assert source_client.get(f'/api/v1/projects/{project}/archive-export?include_evidence=true').status_code == 409
        with source_factory.begin() as s:
            task=s.scalar(select(SemanticPairTask))
            s.execute(update(SemanticPairTask).where(SemanticPairTask.id==task.id).values(snapshot=snapshot))
        binding = {'provider':'fixture', 'model':'fixture', 'family':'test', 'credential_generation':1}
        routing = {'sequence':['continuity_reviewer'], 'bindings':{'continuity_reviewer':binding}}
        schema, prompt, payload = {'type':'object'}, 'system', '{}'
        run_ids = []
        for done in (True, False, None):
            run_id = literature.uid(); run_ids.append(run_id)
            with source_factory.begin() as s:
                s.add(jobs.Run(id=run_id, project_id=project, scene_id=scene['id'], kind='review', body_hash='x'*64,
                               status='running', stage=0, fence=4, source=source, routing=routing, steps=[]))
            prepare_review_attempt(run_id, 4, 'continuity_reviewer', binding, payload, prompt, schema)
            if done is None:
                continue
            confirm_review_dispatch(run_id, 4, payload, prompt, schema)
            with source_factory.begin() as s:
                run = s.get(jobs.Run, run_id)
                record = {'role':'continuity_reviewer', 'stage_index':0, 'attempt_fence':4,
                          'status':'succeeded' if done else 'failed', 'provider':'fixture', 'model':'fixture',
                          'actual_model':'fixture', 'transport':'test',
                          'source_hash':hashlib.sha256(payload.encode()).hexdigest(),
                          'prompt_sha256':hashlib.sha256(prompt.encode()).hexdigest(),
                          'schema_sha256':hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest(),
                          'output':{'findings':[], 'summary':'ok'}}
                if done:
                    record['validation_id'] = literature.save_ai_review(s, project, scene['id'], scene['revision_id'], record['role'], record['output'])
                    run.steps = [dict(record)]
                    assert finish_review_attempt(s, run, 4, record)
                    run.status = 'succeeded'
                else:
                    record['error'] = 'unknown_remote_outcome'; record.pop('output')
                    run.steps = [dict(record)]; run.status = 'unknown_remote_outcome'
        path=f'/api/v1/projects/{project}/archive-export'
        assert source_client.get(path).status_code == 409
        other = source_client.post('/api/v1/projects', json={'title':'Другой проект'}).json()['id']
        with source_factory.begin() as s:
            s.execute(update(StageAttemptDispatch).where(StageAttemptDispatch.run_id == run_ids[0]).values(project_id=other))
        assert source_client.get(path + '?include_evidence=true').status_code == 409
        with source_factory.begin() as s:
            s.execute(update(StageAttemptDispatch).where(StageAttemptDispatch.run_id == run_ids[0]).values(project_id=project))
        exported = source_client.get(path + '?include_evidence=true')
        assert exported.status_code == 200, exported.text
        before = archive_json(exported.content)
        bundles = [h['data']['archived_stage_attempt'] for h in before['history'] if h['kind']=='stage_attempt']
        assert len(bundles) == 3 and sum(x['completed'] is not None for x in bundles) == 1
        assert any(x['record']['error']=='unknown_remote_outcome' for x in bundles if x['record'] and x['record'].get('error'))
        assert any(x['record'] is None and x['dispatch'] is None for x in bundles)
        assert {x['state'] for x in bundles} == {'recorded', 'unknown', 'not_dispatched'}
        assert len([h for h in before['history'] if h['kind']=='semantic_pair']) == 1
        from bookfactory.portable_stage_checkpoint import verify_attempt
        uncertain = copy.deepcopy(next(x for x in bundles if x['record'] and x['record'].get('error')))
        uncertain['record']['error'] = 'different outcome'
        with pytest.raises(ValueError): verify_attempt(uncertain)
        # A recomputed outer checksum must not make a modified stage record valid.
        with zipfile.ZipFile(io.BytesIO(exported.content)) as source_zip:
            entries = {name: source_zip.read(name) for name in source_zip.namelist()}
        damaged = copy.deepcopy(before)
        h = next(x for x in damaged['history'] if x['kind'] == 'stage_attempt' and x['data']['archived_stage_attempt']['completed'])
        h['data']['archived_stage_attempt']['completed']['record']['output']['summary'] = 'подмена'
        from bookfactory.archive_full import Archive
        payload = Archive.model_validate(damaged).model_dump_json().encode()
        manifest = json.loads(entries['manifest.json']); manifest['sha256'] = hashlib.sha256(payload).hexdigest()
        entries['project.json'] = payload; entries['manifest.json'] = json.dumps(manifest).encode()
        changed_zip = io.BytesIO()
        with zipfile.ZipFile(changed_zip, 'w', zipfile.ZIP_DEFLATED) as z:
            for name, value in entries.items(): z.writestr(name, value)
        tamper_client, tamper_engine = client_for(tmp_path / 'stage-tampered.db')
        try:
            tampered = post_archive(tamper_client, changed_zip.getvalue())
            assert tampered.status_code in {400, 409, 422}, tampered.text
        finally:
            tamper_client.close(); tamper_engine.dispose()
        rejected = target_client.post('/api/v1/archives/import', files={'file':('book.zip', exported.content, 'application/zip')})
        assert rejected.status_code == 422 or rejected.status_code == 409
        restored = post_archive(target_client, exported.content)
        assert restored.status_code == 201, restored.text
        with target_factory() as s:
            assert s.scalar(select(StageAttemptPlan.id)) is None
            assert s.scalar(select(StageAttemptDispatch.id)) is None
            assert s.scalar(select(StageCheckpoint.id)) is None
            assert s.scalar(select(jobs.Run.id)) is None
            assert s.scalar(select(SemanticPairTask.id)) is None
            assert len(s.scalars(select(ArchiveHistory).where(ArchiveHistory.kind=='stage_attempt')).all()) == 3
            assert len(s.scalars(select(ArchiveHistory).where(ArchiveHistory.kind=='semantic_pair')).all()) == 1
        assert target_client.post('/api/v1/jobs/' + run_ids[0] + '/resume').status_code == 404
        repeat = target_client.get(path + '?include_evidence=true')
        assert repeat.status_code == 200, repeat.text
        after = archive_json(repeat.content)
        assert sorted((h['id'], h['data']) for h in after['history'] if h['kind']=='stage_attempt') == sorted((h['id'], h['data']) for h in before['history'] if h['kind']=='stage_attempt')
        assert [h for h in after['history'] if h['kind']=='semantic_pair'] == [h for h in before['history'] if h['kind']=='semantic_pair']
    finally:
        source_client.close(); target_client.close(); source_engine.dispose(); target_engine.dispose()
