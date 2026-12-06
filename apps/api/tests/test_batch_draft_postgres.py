"""PostgreSQL nonblocking isolation checks; no external model calls."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from bookfactory import literature, branches, campaigns, jobs
from bookfactory.batch_draft_guard import capture, validate_campaign_pins, validate_independent_source
from bookfactory.batch_draft_archive import require_portable_batch_state
from bookfactory.db import get_db
from test_postgres_integration import postgres  # noqa: F401


@pytest.mark.parametrize('locked', ['project', 'branch', 'head'])
def test_batch_context_fails_closed_when_rows_are_locked(postgres, locked):
    app = FastAPI()
    app.include_router(literature.router, prefix='/api/v1')
    app.include_router(branches.router, prefix='/api/v1')
    def override():
        with postgres() as db:
            db.execute(text("SET LOCAL lock_timeout = '2s'"))
            yield db
    app.dependency_overrides[get_db] = override
    with TestClient(app) as client:
        project = client.post('/api/v1/projects', json={'title': 'Тест'}).json()
        base = '/api/v1/projects/' + project['id']
        book = client.post(base + '/books', json={'title': 'Книга'}).json()
        scene = client.post(base + '/books/' + book['id'] + '/scenes', json={'title': 'Сцена', 'text': ''}).json()
        branch = client.post(base + '/branches', json={'title': 'Черновики'}).json()
    run = SimpleNamespace(project_id=project['id'], source={'branch_id': branch['id'], 'canon': []},
        routing={'writer_context': {'method': 'writer-context-v1', 'previous_scene': None, 'prior_scene_summaries': []}})
    with postgres() as holder:
        if locked == 'project':
            holder.scalar(select(literature.Project).where(literature.Project.id == project['id']).with_for_update())
        elif locked == 'branch':
            holder.scalar(select(branches.Branch).where(branches.Branch.id == branch['id']).with_for_update())
        else:
            holder.scalar(select(branches.BranchHead).where(branches.BranchHead.branch_id == branch['id'],
                          branches.BranchHead.scene_id == scene['id']).with_for_update())
        with postgres() as db:
            db.execute(text("SET LOCAL lock_timeout = '2s'"))
            with pytest.raises(ValueError):
                validate_independent_source(db, run)


def test_batch_previous_draft_changed_during_call_fails_closed(postgres, monkeypatch):
    monkeypatch.setattr(campaigns, 'BATCH_DRAFT_AVAILABLE', True)
    app = FastAPI()
    app.include_router(literature.router, prefix='/api/v1')
    app.include_router(branches.router, prefix='/api/v1')
    app.include_router(campaigns.router, prefix='/api/v1')
    def override():
        with postgres() as db:
            db.execute(text("SET LOCAL lock_timeout = '2s'"))
            yield db
    app.dependency_overrides[get_db] = override
    with TestClient(app) as client:
        project = client.post('/api/v1/projects', json={'title': 'Тест'}).json()
        base = '/api/v1/projects/' + project['id']
        book = client.post(base + '/books', json={'title': 'Книга'}).json()
        scenes = [client.post(base + '/books/' + book['id'] + '/scenes', json={'title': str(i), 'text': ''}).json() for i in range(2)]
        chapter = client.post(base + '/books/' + book['id'] + '/chapters', json={'title': 'Глава'}).json()
        branch = client.post(base + '/branches', json={'title': 'Черновики'}).json()
    campaign_id, previous_id, current_id = literature.uid(), literature.uid(), literature.uid()
    with postgres.begin() as db:
        first = db.get(branches.BranchHead, (branch['id'], scenes[0]['id']))
        revision = literature.Revision(id=literature.uid(), scene_id=scenes[0]['id'], parent_id=first.draft_revision_id,
            text='Черновик', sha256=literature.digest('Черновик'), source='ai')
        db.add(revision)
        db.flush()
        first.draft_revision_id = revision.id
        source = {'branch_id': branch['id'], 'scene_revision_id': revision.id, 'text': revision.text, 'canon': []}
        coverage = {'kind': 'final_validation', 'not_run': [], 'branch_id': branch['id'],
                    'source_manifest_hash': literature.manifest_hash(source)}
        report = literature.Validation(id=literature.uid(), project_id=project['id'], scene_id=scenes[0]['id'],
                                       revision_id=revision.id, status='PASS', coverage=coverage, issues=[])
        db.add(report)
        db.flush()
        output = {'id': report.id, 'status': 'PASS', 'scene_id': scenes[0]['id'], 'revision_id': revision.id,
                  'coverage': coverage, 'issues': []}
        prior = jobs.Run(id=previous_id, project_id=project['id'], scene_id=scenes[0]['id'], kind='write',
            body_hash='synthetic', status='succeeded', source=source, routing={},
            steps=[{'role': 'final_validate', 'status': 'PASS', 'output': output}])
        db.add(prior)
        db.flush()
        pin = capture(project['id'], branch['id'], scenes[0]['id'], first, revision, prior, report, source)
        context = {'method': 'writer-context-v1', 'previous_scene': None, 'prior_scene_summaries': []}
        db.add(campaigns.Campaign(id=campaign_id, project_id=project['id'], chapter_id=chapter['id'], branch_id=branch['id'],
            request_key='synthetic', body_hash='synthetic', scene_ids=[s['id'] for s in scenes], kind='write',
            config_snapshot={'campaign_workflow_mode': 'batch_draft', 'batch_pins': [pin]}, cursor=1,
            job_id=current_id, status='running'))
        db.add(jobs.Run(id=current_id, project_id=project['id'], scene_id=scenes[1]['id'], kind='write',
            body_hash='synthetic', status='running', stage=0,
            source={'branch_id': branch['id'], 'scene_revision_id': scenes[1]['revision_id'], 'canon': []},
            routing={'writer_context': context, 'sequence': ['writer'], 'batch_draft': {
                'campaign_id': campaign_id, 'cursor': 1, 'pins': [pin], 'initial_revision_id': scenes[1]['revision_id']}}, steps=[]))
    monkeypatch.setattr(jobs, 'current_run_source', lambda _db, run: run.source)
    with postgres.begin() as holder:
        changed = holder.scalar(select(branches.BranchHead).where(branches.BranchHead.branch_id == branch['id'],
                                  branches.BranchHead.scene_id == scenes[0]['id']).with_for_update())
        changed.draft_revision_id = scenes[0]['revision_id']
        holder.flush()
        with postgres() as db:
            db.execute(text("SET LOCAL lock_timeout = '2s'"))
            with pytest.raises(ValueError): validate_campaign_pins(db, db.get(jobs.Run, current_id))
    with postgres() as db:
        with pytest.raises(ValueError): validate_campaign_pins(db, db.get(jobs.Run, current_id))


def test_batch_archive_does_not_wait_for_busy_campaign(postgres):
    app = FastAPI()
    app.include_router(literature.router, prefix='/api/v1')
    app.include_router(campaigns.router, prefix='/api/v1')
    app.include_router(branches.router, prefix='/api/v1')
    def override():
        with postgres() as db:
            yield db
    app.dependency_overrides[get_db] = override
    with TestClient(app) as client:
        project = client.post('/api/v1/projects', json={'title': 'Тест'}).json()
        base = '/api/v1/projects/' + project['id']
        book = client.post(base + '/books', json={'title': 'Книга'}).json()
        chapter = client.post(base + '/books/' + book['id'] + '/chapters', json={'title': 'Глава'}).json()
        branch = client.post(base + '/branches', json={'title': 'Черновики'}).json()
    campaign_id = literature.uid()
    with postgres.begin() as db:
        db.add(campaigns.Campaign(id=campaign_id, project_id=project['id'], chapter_id=chapter['id'], branch_id=branch['id'],
            request_key='synthetic', body_hash='synthetic', scene_ids=[], kind='write', status='cancelled',
            cursor=0, config_snapshot={'campaign_workflow_mode': 'batch_draft', 'batch_pins': []}))
    with postgres() as holder:
        holder.scalar(select(campaigns.Campaign).where(campaigns.Campaign.id == campaign_id).with_for_update())
        with postgres() as db:
            db.execute(text("SET LOCAL lock_timeout = '2s'"))
            literature.project(db, project['id'], lock=True)
            with pytest.raises(HTTPException) as exc:
                require_portable_batch_state(db, project['id'])
            assert exc.value.status_code == 409
    with postgres() as db:
        literature.project(db, project['id'], lock=True)
        require_portable_batch_state(db, project['id'])
