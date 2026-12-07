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


def test_concurrent_batch_resume_records_completed_step_once(postgres, monkeypatch):
    """The row lock serializes two resume clicks; no model is called here."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from bookfactory import batch_draft_guard

    monkeypatch.setattr(campaigns, 'BATCH_DRAFT_AVAILABLE', True)
    monkeypatch.setattr(batch_draft_guard, 'completed_draft_pin', lambda db, campaign, run: {'run_id': run.id})
    with postgres() as db:
        project = literature.create_project(literature.ProjectCreate(title='Тест'), db)['id']
        book = literature.create_book(project, literature.BookCreate(title='Книга'), db)['id']
        scene = literature.create_scene(project, book, literature.SceneCreate(title='Сцена', text=''), db)
        chapter = campaigns.create_chapter(project, book, campaigns.ChapterInput(title='Глава'), db)
        branch = branches.create_branch(project, branches.CreateBranch(title='Черновик'), db)
    campaign_id, run_id = literature.uid(), literature.uid()
    with postgres.begin() as db:
        routing = campaigns._campaign_route_snapshot(db, project, book)
        db.add(jobs.Run(id=run_id, project_id=project, scene_id=scene['id'], kind='write',
                        body_hash='synthetic', status='succeeded', source={}, routing=routing['route'], steps=[]))
        db.add(campaigns.Campaign(id=campaign_id, project_id=project, chapter_id=chapter['id'],
            branch_id=branch['id'], request_key='concurrent-resume', body_hash='synthetic',
            scene_ids=[scene['id']], kind='write', cursor=0, job_id=run_id, status='paused_review',
            config_snapshot={'campaign_workflow_mode': 'batch_draft', 'batch_pins': [], 'book_routing':routing}))
    barrier = Barrier(2, timeout=10)
    def resume(_):
        with postgres() as db:
            barrier.wait()
            try:
                campaigns.campaign_action(campaign_id, 'resume', db)
                return 200
            except HTTPException as error:
                return error.status_code
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(resume, range(2))) == [200, 409]
    with postgres() as db:
        row = db.get(campaigns.Campaign, campaign_id)
        assert row.cursor == 1 and row.job_id is None and row.status == 'needs_audit'
        assert row.config_snapshot['batch_pins'] == [{'run_id': run_id}]


def test_cancel_waits_for_inflight_worker_response_postgres(postgres, monkeypatch):
    """Simulate a worker outside a DB transaction; retain its late test result."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    monkeypatch.setattr(campaigns, 'BATCH_DRAFT_AVAILABLE', True)
    with postgres() as db:
        project = literature.create_project(literature.ProjectCreate(title='Тест'), db)['id']
        book = literature.create_book(project, literature.BookCreate(title='Книга'), db)['id']
        scene = literature.create_scene(project, book, literature.SceneCreate(title='Сцена', text=''), db)
        chapter = campaigns.create_chapter(project, book, campaigns.ChapterInput(title='Глава'), db)
        branch = branches.create_branch(project, branches.CreateBranch(title='Черновик'), db)
    campaign_id, run_id = literature.uid(), literature.uid()
    with postgres.begin() as db:
        db.add(jobs.Run(id=run_id, project_id=project, scene_id=scene['id'], kind='write',
                        body_hash='synthetic', status='running', source={}, routing={}, steps=[]))
        db.add(campaigns.Campaign(id=campaign_id, project_id=project, chapter_id=chapter['id'],
            branch_id=branch['id'], request_key='inflight-cancel', body_hash='synthetic',
            scene_ids=[scene['id']], kind='write', cursor=0, job_id=run_id, status='running',
            config_snapshot={'campaign_workflow_mode': 'batch_draft', 'batch_pins': []}))
    started, finish = Event(), Event()
    def worker():
        started.set()
        assert finish.wait(10)
        with postgres.begin() as db:
            run = db.scalar(select(jobs.Run).where(jobs.Run.id == run_id).with_for_update())
            assert run.status == 'cancel_requested'
            run.steps = [{'role':'writer','output':'Поздний ответ','transport':'test'}]
            run.status = 'cancelled'
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(worker)
            assert started.wait(10)
            with postgres() as db:
                campaigns.campaign_action(campaign_id, 'cancel', db)
            for _ in range(2):
                with postgres() as db:
                    campaigns.tick_campaigns(db)
                with postgres() as db:
                    assert db.get(campaigns.Campaign, campaign_id).status == 'cancel_requested'
                    assert db.get(jobs.Run, run_id).status == 'cancel_requested'
            finish.set()
            future.result(timeout=10)
    finally:
        finish.set()
    with postgres() as db:
        campaigns.tick_campaigns(db)
    with postgres() as db:
        assert db.get(campaigns.Campaign, campaign_id).status == 'cancelled'
        assert db.get(jobs.Run, run_id).steps[0]['output'] == 'Поздний ответ'


@pytest.mark.parametrize('scenario', ['archive_cancel', 'archive_cancel_pending', 'archive_stale',
                                     'archive_cancel_inflight', 'archive_cancel_unknown', 'archive_cancel_lease'])
def test_historical_batch_archive_export_from_postgres(postgres, monkeypatch, tmp_path, scenario):
    """Use a real PostgreSQL source; restored target and model transport are synthetic."""
    from bookfactory import chapter_audits
    from test_batch_draft_executor_synthetic import test_two_scene_executor_with_explicit_test_only_identity_gate
    app = FastAPI()
    for router in (literature.router, campaigns.router, branches.router, chapter_audits.router):
        app.include_router(router, prefix='/api/v1')
    def override():
        with postgres() as db:
            yield db
    app.dependency_overrides[get_db] = override
    with TestClient(app) as client:
        client.factory = postgres
        test_two_scene_executor_with_explicit_test_only_identity_gate(client, monkeypatch, tmp_path, scenario)
