import os
import copy

os.environ.setdefault("DATABASE_URL", "sqlite://")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from bookfactory.db import Base, get_db
from bookfactory import (
    campaigns,
    literature,
    jobs,
    semantic,
    branches,
    providers,
    settings,
    files,
    chapter_audits,
    assertion_anchors,
)  # noqa: F401


def configured_test_route(db, project_id, book_id, bindings):
    """Real book snapshot for synthetic campaign records; no provider call."""
    for provider in {item['provider'] for item in bindings.values()}:
        db.add(providers.Connection(id='fixture-'+provider, provider=provider, name='test',
                                    generation=1, enabled=True, managed=False, secret=''))
    profile_bindings={role:{'connection_id':'fixture-'+item['provider'], 'model':item['model']}
                      for role,item in bindings.items()}
    db.add(providers.Profile(scope='book:'+book_id,preset='custom',bindings=profile_bindings))
    db.flush()
    frozen=campaigns._campaign_route_snapshot(db,project_id,book_id)
    route=copy.deepcopy(frozen['route'])
    for role,item in bindings.items(): route['bindings'][role]['provider']=item['provider']
    return frozen,route


@pytest.fixture
def client(tmp_path, request):
    from bookfactory import main  # noqa: F401  Register all mapped tables before create_all.

    external_engine = getattr(request, 'param', None) == 'isolated'
    if external_engine:
        engine = request.getfixturevalue('isolated_engine')
    else:
        engine = create_engine(
            f"sqlite:///{tmp_path / 'campaign.db'}", connect_args={"check_same_thread": False}
        )
        Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    app = FastAPI()
    app.include_router(literature.router, prefix="/api/v1")
    app.include_router(campaigns.router, prefix="/api/v1")
    app.include_router(branches.router, prefix="/api/v1")
    app.include_router(chapter_audits.router, prefix="/api/v1")

    def override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override
    with TestClient(app) as c:
        c.factory = factory
        yield c
    if not external_engine:
        engine.dispose()


def test_campaign_boundaries_idempotency_and_gate(client, monkeypatch):
    project = client.post("/api/v1/projects", json={"title": "Мир"}).json()
    base = "/api/v1/projects/" + project["id"]
    book = client.post(base + "/books", json={"title": "Книга"}).json()
    book_url = base + "/books/" + book["id"]
    scenes = [
        client.post(book_url + "/scenes", json={"title": f"Сцена {i}", "text": "Рукопись"}).json()
        for i in range(2)
    ]
    chapter = client.post(book_url + "/chapters", json={"title": "Глава"}).json()
    for i, s in enumerate(scenes):
        assert (
            client.post(
                base + "/chapters/" + chapter["id"] + "/scenes",
                json={"scene_id": s["id"], "order": i},
            ).status_code
            == 201
        )
    body = {
        "project_id": project["id"],
        "chapter_id": chapter["id"],
        "scene_ids": [s["id"] for s in scenes],
        "kind": "write",
    }
    assert client.post("/api/v1/campaigns", json=body).status_code == 422
    headers = {"Idempotency-Key": "one"}
    result = client.post("/api/v1/campaigns", json=body, headers=headers)
    assert result.status_code == 202
    campaign = result.json()
    assert (
        client.post("/api/v1/campaigns", json=body, headers=headers).json()["id"] == campaign["id"]
    )
    assert (
        client.post(
            "/api/v1/campaigns", json={**body, "kind": "review"}, headers=headers
        ).status_code
        == 409
    )
    assert (
        client.post(
            "/api/v1/campaigns",
            json={**body, "scene_ids": [scenes[0]["id"]] * 21},
            headers={"Idempotency-Key": "another"},
        ).status_code
        == 422
    )

    def fake_start(db, data, key=None, commit=True):
        assert not commit
        run = jobs.Run(
            id=literature.uid(),
            project_id=data.project_id,
            scene_id=data.scene_id,
            kind=data.kind,
            request_key=key,
            body_hash="test",
            status="queued",
            source={},
            routing=providers.effective(db, data.project_id, book['id']),
            instructions="",
        )
        db.add(run)
        db.flush()
        return run

    monkeypatch.setattr(jobs, "start", fake_start)
    with client.factory() as db:
        campaigns.tick_campaigns(db)
    current = client.get("/api/v1/campaigns/" + campaign["id"]).json()
    assert current["status"] == "running" and current["cursor"] == 0
    with client.factory.begin() as db:
        db.get(jobs.Run, current["job_id"]).status = "succeeded"
    with client.factory() as db:
        campaigns.tick_campaigns(db)
    current = client.get("/api/v1/campaigns/" + campaign["id"]).json()
    assert current["status"] == "paused_review" and current["cursor"] == 0
    assert client.post("/api/v1/campaigns/" + campaign["id"] + "/resume").status_code == 409
    with client.factory.begin() as db:
        scene = db.get(literature.Scene, scenes[0]["id"])
        scene.accepted_revision_id = scene.revision_id
    assert client.post("/api/v1/campaigns/" + campaign["id"] + "/resume").json()["cursor"] == 1
    audit = client.post(base + "/chapters/" + chapter["id"] + "/audit").json()
    assert audit["status"] == "INCONCLUSIVE" and audit["not_run"]
    # Cancelling before the dispatcher obtains the lock prevents another child run.
    assert (
        client.post("/api/v1/campaigns/" + campaign["id"] + "/cancel").json()["status"]
        == "cancelled"
    )
    with client.factory() as db:
        campaigns.tick_campaigns(db)
    with client.factory() as db:
        from sqlalchemy import select

        assert len(db.scalars(select(jobs.Run)).all()) == 1


def test_campaign_explicit_modes_require_safe_scope_and_idempotency(client):
    p = client.post('/api/v1/projects', json={'title': 'Мир'}).json()
    base = '/api/v1/projects/' + p['id']
    book = client.post(base + '/books', json={'title': 'Книга'}).json()
    root = base + '/books/' + book['id']
    scene = client.post(root + '/scenes', json={'title': 'Сцена', 'text': 'Текст'}).json()
    chapter = client.post(root + '/chapters', json={'title': 'Глава'}).json()
    client.post(base + '/chapters/' + chapter['id'] + '/scenes', json={'scene_id': scene['id']})
    body = {'project_id': p['id'], 'chapter_id': chapter['id'], 'scene_ids': [scene['id']]}
    headers = {'Idempotency-Key': 'modes'}
    assert client.post('/api/v1/campaigns', json={**body, 'workflow_mode': 'batch_draft'}, headers=headers).status_code == 409
    assert client.post('/api/v1/campaigns', json={**body, 'workflow_mode': 'semi_auto'}, headers=headers).status_code == 409
    response = client.post('/api/v1/campaigns', json={**body, 'workflow_mode': 'guided'}, headers=headers)
    assert response.status_code == 202
    assert response.json()['workflow_mode'] == 'guided'
    assert client.post('/api/v1/campaigns', json={**body, 'workflow_mode': 'guided'}, headers=headers).json()['id'] == response.json()['id']
    assert client.post('/api/v1/campaigns', json=body, headers=headers).status_code == 409
    legacy = client.post('/api/v1/campaigns', json=body, headers={'Idempotency-Key': 'legacy'})
    assert legacy.status_code == 202 and legacy.json()['workflow_mode'] is None


def test_batch_campaign_checks_frozen_prerequisites_before_creation(client,monkeypatch):
    from bookfactory import batch_disclosure, scene_branch_contract
    p=client.post('/api/v1/projects',json={'title':'Мир'}).json()
    base='/api/v1/projects/'+p['id']
    book=client.post(base+'/books',json={'title':'Книга'}).json()
    scene=client.post(base+'/books/'+book['id']+'/scenes',json={'title':'Сцена','text':''}).json()
    chapter=client.post(base+'/books/'+book['id']+'/chapters',json={'title':'Глава'}).json()
    assert client.post(base+'/chapters/'+chapter['id']+'/scenes',json={'scene_id':scene['id']}).status_code==201
    branch=client.post(base+'/branches',json={'title':'Рабочая'}).json()
    with client.factory.begin() as db:
        db.add(semantic.SceneScope(scene_id=scene['id'],project_id=p['id'],at=0,reading_order=0,layer='reality'))
    body={'project_id':p['id'],'chapter_id':chapter['id'],'branch_id':branch['id'],
          'scene_ids':[scene['id']],'kind':'write','workflow_mode':'batch_draft'}
    headers={'Idempotency-Key':'batch-prerequisites'}
    monkeypatch.setattr(scene_branch_contract,'ENABLED',True)
    monkeypatch.setattr(batch_disclosure,'WORKER_AVAILABLE',False)
    monkeypatch.setattr(batch_disclosure,'CONTEXT_TRANSFER_AVAILABLE',False)
    rejected=client.post('/api/v1/campaigns',json=body,headers=headers)
    assert rejected.status_code==409 and 'передача контекста' in rejected.text
    with client.factory.begin() as db:
        assert db.query(campaigns.Campaign).count()==0 and db.query(jobs.Run).count()==0
        db.add(settings.ConfigRevision(name='policies',payload={'mode':'manual'}))
    rejected=client.post('/api/v1/campaigns',json=body,headers=headers)
    assert rejected.status_code==409 and 'сопровождаемый режим или автопилот' in rejected.text
    with client.factory.begin() as db:
        db.add(settings.ConfigRevision(name='policies',payload={'mode':'assisted'}))
    monkeypatch.setattr(batch_disclosure,'WORKER_AVAILABLE',True)
    monkeypatch.setattr(batch_disclosure,'CONTEXT_TRANSFER_AVAILABLE',True)
    created=client.post('/api/v1/campaigns',json=body,headers=headers)
    assert created.status_code==202,created.text
    assert created.json()['batch_context_required'] is True
    monkeypatch.setattr(batch_disclosure,'WORKER_AVAILABLE',False)
    monkeypatch.setattr(batch_disclosure,'CONTEXT_TRANSFER_AVAILABLE',False)
    assert client.post('/api/v1/campaigns',json=body,headers=headers).json()['id']==created.json()['id']
    monkeypatch.setattr(scene_branch_contract,'ENABLED',False)
    with client.factory.begin() as db:
        db.add(settings.ConfigRevision(name='policies',payload={'mode':'guided'}))
    legacy=client.post('/api/v1/campaigns',json=body,headers={'Idempotency-Key':'legacy-batch'})
    assert legacy.status_code==202,legacy.text
    assert legacy.json()['batch_context_required'] is False


@pytest.mark.parametrize('client', ['isolated'], indirect=True)
@pytest.mark.parametrize('workflow_mode', ['semi_auto', 'batch_draft'])
def test_assisted_guarded_campaign_qualification_is_scoped(client, monkeypatch, workflow_mode):
    from fastapi import HTTPException
    from bookfactory import batch_disclosure, qualification, scene_branch_contract

    monkeypatch.setattr(scene_branch_contract, 'ENABLED', True)
    monkeypatch.setattr(batch_disclosure, 'WORKER_AVAILABLE', True)
    monkeypatch.setattr(batch_disclosure, 'CONTEXT_TRANSFER_AVAILABLE', True)
    p = client.post('/api/v1/projects', json={'title': 'Пилот'}).json()
    base = '/api/v1/projects/' + p['id']
    book = client.post(base + '/books', json={'title': 'Книга'}).json()
    scene = client.post(base + '/books/' + book['id'] + '/scenes', json={'title': 'Сцена'}).json()
    ch = client.post(base + '/books/' + book['id'] + '/chapters', json={'title': 'Глава'}).json()
    assert client.post(base + '/chapters/' + ch['id'] + '/scenes', json={'scene_id': scene['id']}).status_code == 201
    branch = client.post(base + '/branches', json={'title': 'Черновик'}).json()
    with client.factory.begin() as db:
        db.add(semantic.SceneScope(scene_id=scene['id'], project_id=p['id'], at=0, reading_order=0, layer='reality'))
    response = client.post('/api/v1/campaigns', headers={'Idempotency-Key': 'assisted-' + workflow_mode},
        json={'project_id': p['id'], 'chapter_id': ch['id'], 'branch_id': branch['id'],
              'scene_ids': [scene['id']], 'kind': 'write', 'workflow_mode': workflow_mode})
    assert response.status_code == 202, response.text
    campaign_id = response.json()['id']
    data = jobs.TaskInput(project_id=p['id'], scene_id=scene['id'], branch_id=branch['id'],
                          kind='write', scene_pipeline='local-preflight-v1')
    monkeypatch.setattr(qualification, 'current', lambda *_: {'status': 'qualified', 'configuration_hash': 'qualified-assisted'})
    with client.factory() as db:
        campaign = db.get(campaigns.Campaign, campaign_id)
        source = jobs.scene_context(db, p['id'], scene['id'], branch['id'])
        config = settings.snapshot(db)
        key = f'campaign:{campaign_id}:0'
        marker = ({'campaign_id': campaign_id, 'cursor': 0, 'pins': [],
                   'initial_revision_id': source['scene_revision_id']} if workflow_mode == 'batch_draft' else None)
        verify = lambda candidate_data=data, candidate_key=key, candidate_marker=marker, candidate_source=source, candidate_config=config: (
            jobs._assisted_campaign_qualification(db, candidate_data, candidate_key, campaign_id,
                                                   candidate_marker, candidate_source, candidate_config, book['id']))
        assert verify() == 'qualified-assisted'
        with pytest.raises(HTTPException):
            verify(candidate_key='campaign:someone-else:0')
        with pytest.raises(HTTPException):
            verify(candidate_source={**source, 'branch_id': 'other'})
        with pytest.raises(HTTPException):
            verify(candidate_config={**config, 'policies': {**config['policies'], 'version': -1}})
        with pytest.raises(HTTPException):
            verify(candidate_marker={'campaign_id': 'other'})
        monkeypatch.setattr(qualification, 'current', lambda *_: {'status': 'unverified', 'configuration_hash': 'unverified-assisted'})
        if workflow_mode == 'batch_draft':
            with pytest.raises(HTTPException):
                verify()
        else:
            # An unqualified Semi-Auto run may execute, but the normal
            # qualification gate still prevents automatic branch acceptance.
            assert verify() == 'unverified-assisted'
        campaign.status = 'cancelled'
        with pytest.raises(HTTPException):
            verify()

    # Exercise the real campaign dispatcher up to the job boundary. The fake
    # start makes no provider call and asserts the internal scope it receives.
    monkeypatch.setattr(qualification, 'current', lambda *_: {'status': 'qualified', 'configuration_hash': 'qualified-assisted'})
    calls = []
    def stopped_start(db, data, key=None, commit=True, **kwargs):
        calls.append(kwargs)
        assert commit is False and kwargs.get('assisted_campaign_id') == campaign_id
        assert jobs._assisted_campaign_qualification(db, data, key, kwargs['assisted_campaign_id'],
            kwargs.get('campaign_marker'), jobs.scene_context(db, p['id'], scene['id'], branch['id']),
            settings.snapshot(db), book['id']) == 'qualified-assisted'
        raise HTTPException(409, 'stopped before test provider call')
    monkeypatch.setattr(jobs, 'start', stopped_start)
    with client.factory() as db:
        campaigns.tick_campaigns(db)
    assert len(calls) == 1
    assert client.get('/api/v1/campaigns/' + campaign_id).json()['status'] == 'paused_provider'


def test_batch_never_starts_automatic_audit_or_promotion():
    from types import SimpleNamespace
    obj = SimpleNamespace(config_snapshot={'campaign_workflow_mode': 'batch_draft',
                                            'policies': {'values': {'mode': 'autopilot'}}},
                          status='queued', reason=None)
    campaigns.begin_branch_audit(None, obj)
    assert obj.status == 'needs_audit'
    obj.status = 'auditing'
    campaigns.finish_autopilot(None, obj)
    assert obj.status == 'needs_audit'


@pytest.mark.parametrize('mode,qualified,expected,advances', [
    ('guided', True, 'paused_review', False),
    ('semi_auto', False, 'paused_review', False),
    ('semi_auto', True, 'queued', True),
    (None, False, 'queued', True),  # existing campaigns keep their branch behavior
])
def test_campaign_mode_controls_branch_progress(client, monkeypatch, mode, qualified, expected, advances):
    from bookfactory import qualification
    p = client.post('/api/v1/projects', json={'title': 'Мир'}).json()
    base = '/api/v1/projects/' + p['id']
    book = client.post(base + '/books', json={'title': 'Книга'}).json()
    root = base + '/books/' + book['id']
    scene = client.post(root + '/scenes', json={'title': 'Сцена', 'text': 'Текст'}).json()
    chapter = client.post(root + '/chapters', json={'title': 'Глава'}).json()
    with client.factory.begin() as db:
        snapshot,route=configured_test_route(db,p['id'],book['id'],{})
        run = jobs.Run(id=literature.uid(), project_id=p['id'], scene_id=scene['id'], kind='write',
            request_key='run', body_hash='hash', status='succeeded', source={}, routing=route, instructions='')
        config = {'campaign_workflow_mode': mode, 'book_routing': snapshot}
        obj = campaigns.Campaign(id=literature.uid(), project_id=p['id'], chapter_id=chapter['id'],
            branch_id='branch', request_key='campaign', body_hash='hash', scene_ids=[scene['id'], 'next'],
            kind='write', config_snapshot=config, status='running', cursor=0, job_id=run.id)
        db.add_all([run, obj]); campaign_id = obj.id
    accepted = []
    monkeypatch.setattr(qualification, 'qualifies_for_automatic_acceptance', lambda *args: qualified)
    monkeypatch.setattr(campaigns, 'provider_steps_verified', lambda run, db=None: True)
    monkeypatch.setattr(campaigns, 'accept_local_step', lambda db, campaign, run: accepted.append(run.id))
    with client.factory() as db:
        campaigns.tick_campaigns(db)
    result = client.get('/api/v1/campaigns/' + campaign_id).json()
    assert result['status'] == expected
    assert result['cursor'] == (1 if advances else 0)
    assert bool(accepted) == advances


@pytest.mark.parametrize('client', ['isolated'], indirect=True)
def test_campaign_shows_linked_style_wait_progress_without_mutating_decisions(client):
    from sqlalchemy import event

    p = client.post('/api/v1/projects', json={'title': 'Мир'}).json()
    base = '/api/v1/projects/' + p['id']
    book = client.post(base + '/books', json={'title': 'Книга'}).json()
    scene = client.post(base + '/books/' + book['id'] + '/scenes', json={'title': 'Сцена'}).json()
    other_scene = client.post(base + '/books/' + book['id'] + '/scenes', json={'title': 'Другая сцена'}).json()
    other_project = client.post('/api/v1/projects', json={'title': 'Другой проект'}).json()
    chapter = client.post(base + '/books/' + book['id'] + '/chapters', json={'title': 'Глава'}).json()
    branch = client.post(base + '/branches', json={'title': 'Рабочая'}).json()
    wait = campaigns._STYLE_CONFIRMATION_WAIT
    with client.factory.begin() as db:
        run = jobs.Run(id=literature.uid(), project_id=p['id'], scene_id=scene['id'], kind='write',
            request_key='run-projection', body_hash='hash', status='paused_review',
            source={'branch_id': branch['id']}, routing={'sequence': ['writer']}, instructions='',
            error='Неполная проверка критериев или замечаний')
        first = campaigns.Campaign(id=literature.uid(), project_id=p['id'], chapter_id=chapter['id'],
            branch_id=branch['id'], request_key='projection-1', body_hash='hash', scene_ids=[scene['id']],
            kind='write', config_snapshot={'campaign_workflow_mode': 'guided'}, status='paused_review',
            cursor=0, job_id=run.id, reason=wait)
        second = campaigns.Campaign(id=literature.uid(), project_id=p['id'], chapter_id=chapter['id'],
            branch_id=branch['id'], request_key='projection-2', body_hash='hash', scene_ids=[scene['id']],
            kind='write', config_snapshot={'campaign_workflow_mode': 'guided'}, status='paused_review',
            cursor=0, job_id=run.id, reason=wait)
        db.add_all([run, first, second]); run_id, campaign_id = run.id, first.id

    queries = []
    engine = client.factory.kw['bind']
    def observe(_conn, _cursor, statement, _params, _context, _many):
        if statement.lstrip().lower().startswith('select') and 'editorial_runs' in statement:
            queries.append(statement)
    event.listen(engine, 'before_cursor_execute', observe)
    try:
        items = client.get('/api/v1/campaigns', params={'project_id': p['id']}).json()
    finally:
        event.remove(engine, 'before_cursor_execute', observe)
    assert len(queries) == 1
    assert 'editorial_runs.steps' not in queries[0] and 'editorial_runs.preview' not in queries[0]
    assert len(items) == 2 and all(x['reason'] == 'Неполная проверка критериев или замечаний' for x in items)
    assert client.get('/api/v1/campaigns/' + campaign_id).json()['reason'] == items[0]['reason']
    with client.factory() as db:
        assert db.get(campaigns.Campaign, campaign_id).reason == wait
        assert db.get(campaigns.Campaign, campaign_id).status == 'paused_review'

    for status, error, expected in (
        ('running', None, 'Связанная задача продолжает работу.'),
        ('succeeded', None, 'Связанная задача завершена.'),
        ('unknown_remote_outcome', 'sensitive raw data', 'Исход запроса связанной задачи неизвестен'),
        ('paused_review', 'sensitive raw data', 'Связанная задача ожидает проверки.'),
        ('paused_provider', 'sensitive raw data', 'Связанная задача остановлена.'),
    ):
        with client.factory.begin() as db:
            run = db.get(jobs.Run, run_id); run.status, run.error = status, error
        body = client.get('/api/v1/campaigns/' + campaign_id).json()
        assert body['reason'].startswith(expected) and 'sensitive raw data' not in body['reason']
        assert body['status'] == 'paused_review'

    with client.factory.begin() as db:
        run = db.get(jobs.Run, run_id); run.status = 'paused_review'; run.error = 'Неполная проверка критериев или замечаний'
        run.source = {'branch_id': 'other-branch'}
    assert client.get('/api/v1/campaigns/' + campaign_id).json()['reason'] == wait
    with client.factory.begin() as db:
        run = db.get(jobs.Run, run_id); run.source = {'branch_id': branch['id']}
        run.scene_id = other_scene['id']
    assert client.get('/api/v1/campaigns/' + campaign_id).json()['reason'] == wait
    with client.factory.begin() as db:
        run = db.get(jobs.Run, run_id); run.scene_id = scene['id']; run.project_id = other_project['id']
    assert client.get('/api/v1/campaigns/' + campaign_id).json()['reason'] == wait
    assert all(x['reason'] == wait for x in client.get('/api/v1/campaigns', params={'project_id': p['id']}).json())
    with client.factory.begin() as db:
        run = db.get(jobs.Run, run_id); run.project_id = p['id']
        obj = db.get(campaigns.Campaign, campaign_id); obj.reason = 'Требуется решение автора'
    assert client.get('/api/v1/campaigns/' + campaign_id).json()['reason'] == 'Требуется решение автора'


@pytest.mark.parametrize('branch_mode', [False, True])
def test_style_confirmation_rejoins_only_matching_campaign(client, monkeypatch, branch_mode):
    from bookfactory import scene_branch_contract, scene_resume, scene_stage_evidence, specialist_source_guard
    from bookfactory import scene_pipeline_intent, style_confirmation_apply
    for module in (scene_branch_contract, scene_resume, scene_stage_evidence, specialist_source_guard):
        monkeypatch.setattr(module, 'ENABLED', True)
    project = client.post('/api/v1/projects', json={'title': 'Мир'}).json()['id']
    base = '/api/v1/projects/' + project
    book = client.post(base + '/books', json={'title': 'Книга'}).json()['id']
    scene = client.post(base + '/books/' + book + '/scenes', json={'title': 'Сцена'}).json()['id']
    chapter = client.post(base + '/books/' + book + '/chapters', json={'title': 'Глава'}).json()['id']
    branch = client.post(base + '/branches', json={'title': 'Ветка'}).json()['id'] if branch_mode else None
    campaign_id, run_id = literature.uid(), literature.uid()
    bindings = {}
    route = {'version': 1, 'preset': 'custom', 'sources': {}, 'bindings': bindings}
    routing = {**route, 'scene_pipeline': scene_pipeline_intent.METHOD}
    if branch_mode:
        routing['scene_branch_pipeline'] = scene_branch_contract.METHOD
    with client.factory.begin() as db:
        run = jobs.Run(id=run_id, project_id=project, scene_id=scene, kind='write',
            request_key=f'campaign:{campaign_id}:0', body_hash='hash', status='queued',
            source={'branch_id': branch} if branch_mode else {}, routing=routing, instructions='')
        campaign = campaigns.Campaign(id=campaign_id, project_id=project, chapter_id=chapter,
            branch_id=branch, request_key='scope-test', body_hash='hash', scene_ids=[scene],
            kind='write', config_snapshot={'campaign_workflow_mode': 'semi_auto' if branch_mode else 'guided',
                'scene_pipeline_policy': 'guarded_branch' if branch_mode else 'guarded_main',
                'book_routing': {'route': route, 'connections': {}}},
            status='paused_review', cursor=0, job_id=run_id, reason=campaigns._STYLE_CONFIRMATION_WAIT)
        db.add_all([run, campaign])
    with client.factory.begin() as db:
        run, campaign = db.get(jobs.Run, run_id), db.get(campaigns.Campaign, campaign_id)
        original = run.source
        run.source = {'branch_id': 'wrong'}
        with pytest.raises(ValueError, match='границы'):
            style_confirmation_apply._resume_waiting_campaign(db, run)
        run.source = original
        original_key = run.request_key
        run.request_key = 'wrong'
        with pytest.raises(ValueError, match='границы'):
            style_confirmation_apply._resume_waiting_campaign(db, run)
        run.request_key = original_key
        if not branch_mode:
            campaign.config_snapshot = {**campaign.config_snapshot, 'campaign_workflow_mode': 'semi_auto'}
            with pytest.raises(ValueError, match='границы'):
                style_confirmation_apply._resume_waiting_campaign(db, run)
            campaign.config_snapshot = {**campaign.config_snapshot, 'campaign_workflow_mode': 'guided'}
        style_confirmation_apply._resume_waiting_campaign(db, run)
        assert campaign.status == 'running' and campaign.reason is None and campaign.cursor == 0
        style_confirmation_apply._resume_waiting_campaign(db, run)
        assert campaign.status == 'running' and campaign.reason is None


def test_auto_advance_requires_real_provider_and_actual_model():
    from types import SimpleNamespace
    step = {'role': 'writer', 'status': 'succeeded', 'provider': 'ollama', 'model': 'model-a',
            'actual_model': 'model-a', 'transport': 'provider'}
    reviewers = [{'role': 'continuity_reviewer', 'status': 'succeeded', 'provider': 'deepseek',
                  'model': 'model-b', 'actual_model': 'model-b', 'transport': 'provider'},
                 {'role': 'style_reviewer', 'status': 'succeeded', 'provider': 'ollama',
                  'model': 'model-c', 'actual_model': 'model-c', 'transport': 'provider'}]
    bindings = {'writer': {'provider': 'ollama', 'model': 'model-a'},
                'continuity_reviewer': {'provider': 'deepseek', 'model': 'model-b'},
                'style_reviewer': {'provider': 'ollama', 'model': 'model-c'}}
    run = SimpleNamespace(steps=[step, *reviewers, {'role': 'final_validate', 'status': 'PASS'}],
        routing={'bindings': bindings})
    assert campaigns.provider_steps_verified(run)
    for changed in ({'transport': 'test'}, {'transport': None}, {'actual_model': None}, {'model': 'other'}):
        run.steps = [{**step, **changed}, *reviewers, {'role': 'final_validate', 'status': 'PASS'}]
        assert not campaigns.provider_steps_verified(run)
    same = {**reviewers[1], 'provider': 'deepseek', 'model': 'model-b', 'actual_model': 'model-b'}
    run.steps = [step, reviewers[0], same, {'role': 'final_validate', 'status': 'PASS'}]
    run.routing['bindings']['style_reviewer'] = {'provider': 'deepseek', 'model': 'model-b'}
    assert not campaigns.provider_steps_verified(run)


@pytest.mark.parametrize('bad', ['test_transport', 'run_unknown', 'step_unknown', 'run_exhausted', 'step_exhausted', 'run_unrepresentable'])
def test_semi_auto_does_not_promote_unproven_or_uncertain_run(client, monkeypatch, bad):
    from bookfactory import qualification
    p = client.post('/api/v1/projects', json={'title': 'Мир'}).json()
    base = '/api/v1/projects/' + p['id']
    book = client.post(base + '/books', json={'title': 'Книга'}).json()
    root = base + '/books/' + book['id']
    scene = client.post(root + '/scenes', json={'title': 'Сцена', 'text': 'Текст'}).json()
    chapter = client.post(root + '/chapters', json={'title': 'Глава'}).json()
    step = {'role': 'writer', 'status': 'succeeded', 'provider': 'ollama', 'model': 'm',
            'actual_model': 'm', 'transport': 'test' if bad == 'test_transport' else 'provider'}
    if bad == 'step_unknown': step['error'] = 'unknown_remote_outcome'
    if bad == 'step_exhausted': step['error'] = 'attempt_budget_exhausted'
    with client.factory.begin() as db:
        snapshot,route=configured_test_route(db,p['id'],book['id'],{'writer':{'provider':'ollama','model':'m'}})
        run = jobs.Run(id=literature.uid(), project_id=p['id'], scene_id=scene['id'], kind='write',
            request_key='run-test', body_hash='hash', status='succeeded', source={},
            routing=route,
            instructions='', steps=[step, {'role': 'final_validate', 'status': 'PASS'}],
            error={'run_unknown': 'unknown_remote_outcome', 'run_exhausted': 'attempt_budget_exhausted',
                   'run_unrepresentable': 'retry_after_unrepresentable'}.get(bad))
        obj = campaigns.Campaign(id=literature.uid(), project_id=p['id'], chapter_id=chapter['id'],
            branch_id='branch', request_key='campaign-test', body_hash='hash', scene_ids=[scene['id']],
            kind='write', config_snapshot={'campaign_workflow_mode': 'semi_auto','book_routing':snapshot},
            status='running', cursor=0, job_id=run.id)
        db.add_all([run, obj]); campaign_id = obj.id
    accepted = []
    monkeypatch.setattr(qualification, 'qualifies_for_automatic_acceptance', lambda *args: True)
    monkeypatch.setattr(campaigns, 'accept_local_step', lambda *args: accepted.append(True))
    with client.factory() as db:
        campaigns.tick_campaigns(db)
    result = client.get('/api/v1/campaigns/' + campaign_id).json()
    assert result['status'] == 'paused_review' and result['cursor'] == 0 and not accepted
    if bad != 'test_transport':
        assert client.post('/api/v1/campaigns/' + campaign_id + '/resume').status_code == 409
        assert not accepted


def test_semi_auto_checks_real_qualification_and_model_trace(client, monkeypatch):
    from bookfactory import qualification
    p = client.post('/api/v1/projects', json={'title': 'Мир'}).json()
    base = '/api/v1/projects/' + p['id']
    b = client.post(base + '/books', json={'title': 'Книга'}).json()
    root = base + '/books/' + b['id']
    scene = client.post(root + '/scenes', json={'title': 'Сцена', 'text': 'Текст'}).json()
    chapter = client.post(root + '/chapters', json={'title': 'Глава'}).json()
    bindings = {r: {'model': 'author', 'provider': 'ollama'} for r in ('writer', 'extractor')}
    bindings['continuity_reviewer'] = {'model': 'critic-a', 'provider': 'deepseek'}
    bindings['style_reviewer'] = {'model': 'critic-b', 'provider': 'ollama'}
    cfg = {'bindings': bindings}
    steps = [{'role': r, 'status': 'succeeded', 'provider': v['provider'], 'model': v['model'],
              'actual_model': v['model'], 'transport': 'provider'} for r, v in bindings.items()]
    steps.append({'role': 'final_validate', 'status': 'PASS'})
    monkeypatch.setattr(qualification, 'configuration', lambda *args: cfg)
    monkeypatch.setattr(qualification, 'current', lambda *args: {'status': 'qualified'})
    with client.factory.begin() as db:
        snapshot,route=configured_test_route(db,p['id'],b['id'],bindings)
        run = jobs.Run(id=literature.uid(), project_id=p['id'], scene_id=scene['id'], kind='write',
            request_key='verified-run', body_hash='hash', status='succeeded', source={},
            routing={**route,'qualification_hash': literature.manifest_hash(cfg)}, instructions='', steps=steps)
        obj = campaigns.Campaign(id=literature.uid(), project_id=p['id'], chapter_id=chapter['id'],
            branch_id='branch', request_key='verified-campaign', body_hash='hash', scene_ids=[scene['id'], 'next'],
            kind='write', config_snapshot={'campaign_workflow_mode': 'semi_auto','book_routing':snapshot}, status='running', cursor=0, job_id=run.id)
        db.add_all([run, obj]); campaign_id, run_id = obj.id, run.id
    accepted = []
    monkeypatch.setattr(campaigns, 'accept_local_step', lambda *args: accepted.append(True))
    # A stale qualification must stop even with otherwise valid model traces.
    with client.factory.begin() as db:
        db.get(jobs.Run, run_id).routing = {**route,'qualification_hash': 'stale'}
    with client.factory() as db: campaigns.tick_campaigns(db)
    assert client.get('/api/v1/campaigns/' + campaign_id).json()['status'] == 'paused_review'
    assert not accepted
    # Restoring the current qualification allows the worker to reach the separately guarded acceptance step.
    with client.factory.begin() as db:
        db.get(jobs.Run, run_id).routing = {**route,'qualification_hash': literature.manifest_hash(cfg)}
        db.get(campaigns.Campaign, campaign_id).status = 'running'
    with client.factory() as db: campaigns.tick_campaigns(db)
    assert accepted and client.get('/api/v1/campaigns/' + campaign_id).json()['cursor'] == 1


def test_same_reviewer_model_stops_before_real_acceptance(client, monkeypatch):
    from bookfactory import qualification
    p = client.post('/api/v1/projects', json={'title': 'Мир'}).json()
    base = '/api/v1/projects/' + p['id']
    b = client.post(base + '/books', json={'title': 'Книга'}).json()
    root = base + '/books/' + b['id']
    scene = client.post(root + '/scenes', json={'title': 'Сцена', 'text': 'Текст'}).json()
    chapter = client.post(root + '/chapters', json={'title': 'Глава'}).json()
    bindings = {r: {'model': 'author', 'provider': 'ollama'} for r in ('writer', 'extractor')}
    bindings.update({r: {'model': 'same-critic', 'provider': 'deepseek'} for r in ('continuity_reviewer', 'style_reviewer')})
    cfg = {'bindings': bindings}
    steps = [{'role': r, 'status': 'succeeded', 'provider': v['provider'], 'model': v['model'],
              'actual_model': v['model'], 'transport': 'provider'} for r, v in bindings.items()]
    steps.append({'role': 'final_validate', 'status': 'PASS'})
    monkeypatch.setattr(qualification, 'configuration', lambda *args: cfg)
    monkeypatch.setattr(qualification, 'current', lambda *args: {'status': 'qualified'})
    with client.factory.begin() as db:
        snapshot,route=configured_test_route(db,p['id'],b['id'],bindings)
        run = jobs.Run(id=literature.uid(), project_id=p['id'], scene_id=scene['id'], kind='write', request_key='same-run',
            body_hash='hash', status='succeeded', source={}, routing={**route,'qualification_hash': literature.manifest_hash(cfg)}, instructions='', steps=steps)
        obj = campaigns.Campaign(id=literature.uid(), project_id=p['id'], chapter_id=chapter['id'], branch_id='branch',
            request_key='same-campaign', body_hash='hash', scene_ids=[scene['id']], kind='write',
            config_snapshot={'campaign_workflow_mode': 'semi_auto','book_routing':snapshot}, status='running', cursor=0, job_id=run.id)
        db.add_all([run, obj]); campaign_id = obj.id
    with client.factory() as db:
        campaigns.tick_campaigns(db)
    result = client.get('/api/v1/campaigns/' + campaign_id).json()
    assert result['status'] == 'paused_review' and result['cursor'] == 0


@pytest.mark.parametrize('error', ['unknown_remote_outcome', 'attempt_budget_exhausted'])
def test_new_mode_resume_never_retries_uncertain_or_exhausted_run(client, error):
    p = client.post('/api/v1/projects', json={'title': 'Мир'}).json()
    base = '/api/v1/projects/' + p['id']
    b = client.post(base + '/books', json={'title': 'Книга'}).json()
    chapter = client.post(base + '/books/' + b['id'] + '/chapters', json={'title': 'Глава'}).json()
    with client.factory.begin() as db:
        run = jobs.Run(id=literature.uid(), project_id=p['id'], scene_id='scene', kind='write', request_key='r',
            body_hash='hash', status='paused_provider', error=error, source={}, routing={}, instructions='')
        obj = campaigns.Campaign(id=literature.uid(), project_id=p['id'], chapter_id=chapter['id'],
            request_key='c', body_hash='hash', scene_ids=['scene'], kind='write', config_snapshot={'campaign_workflow_mode': 'guided'},
            status='paused_provider', cursor=0, job_id=run.id)
        db.add_all([run, obj]); campaign_id, run_id = obj.id, run.id
    assert client.post('/api/v1/campaigns/' + campaign_id + '/resume').status_code == 409
    with client.factory() as db:
        assert db.get(jobs.Run, run_id).status == 'paused_provider'


def test_guided_never_autopromotes_even_with_autopilot_policy_or_audit(client, monkeypatch):
    from types import SimpleNamespace
    obj = SimpleNamespace(config_snapshot={'campaign_workflow_mode': 'guided',
        'policies': {'values': {'mode': 'autopilot'}}}, status='running', reason=None, audit_id='existing')
    monkeypatch.setattr(campaigns, 'accept_chapter_atomic', lambda *args: pytest.fail('must not promote'))
    campaigns.begin_branch_audit(None, obj)
    assert obj.status == 'needs_audit'
    obj.status = 'auditing'
    campaigns.finish_autopilot(None, obj)
    assert obj.status == 'needs_audit' and 'отдельно' in obj.reason


def test_unknown_saved_campaign_mode_stops_without_a_job(client, monkeypatch):
    p = client.post('/api/v1/projects', json={'title': 'Мир'}).json()
    base = '/api/v1/projects/' + p['id']
    book = client.post(base + '/books', json={'title': 'Книга'}).json()
    chapter = client.post(base + '/books/' + book['id'] + '/chapters', json={'title': 'Глава'}).json()
    with client.factory.begin() as db:
        obj = campaigns.Campaign(id=literature.uid(), project_id=p['id'], chapter_id=chapter['id'],
            request_key='corrupt-mode', body_hash='hash', scene_ids=['scene'], kind='write',
            config_snapshot={'campaign_workflow_mode': 'future_unknown'}, status='queued', cursor=0)
        db.add(obj); campaign_id = obj.id
    calls = []
    monkeypatch.setattr(jobs, 'start', lambda *args, **kwargs: calls.append(True))
    with client.factory() as db:
        campaigns.tick_campaigns(db)
    result = client.get('/api/v1/campaigns/' + campaign_id).json()
    assert result['status'] == 'paused_review' and not calls
    assert client.post('/api/v1/campaigns/' + campaign_id + '/resume').status_code == 409


def test_demo_fixture_scope_and_minimum_length():
    import json
    from pathlib import Path

    fixture = (
        Path(os.environ["BOOKFACTORY_DEMO_FIXTURE"])
        if os.environ.get("BOOKFACTORY_DEMO_FIXTURE")
        else Path(__file__).resolve().parents[3] / "fixtures" / "demo" / "series.json"
    )
    data = json.loads(fixture.read_text(encoding="utf-8"))
    assert data["title"] == "Архив северного порта"
    assert len(data["books"]) == 2
    for book in data["books"]:
        assert len(book["scenes"]) == 6
        for scene in book["scenes"]:
            assert 300 <= len(scene["text"].split()) <= 500


def test_chapter_acceptance_promotes_all_only_after_audits(client, monkeypatch):
    p = client.post("/api/v1/projects", json={"title": "Мир"}).json()
    base = "/api/v1/projects/" + p["id"]
    b = client.post(base + "/books", json={"title": "Книга"}).json()
    scenes = [
        client.post(
            base + "/books/" + b["id"] + "/scenes",
            json={"title": f"Сцена {i}", "text": f"Начало {i}"},
        ).json()
        for i in range(2)
    ]
    ch = client.post(base + "/books/" + b["id"] + "/chapters", json={"title": "Глава"}).json()
    for i, s in enumerate(scenes):
        client.post(
            base + "/chapters/" + ch["id"] + "/scenes", json={"scene_id": s["id"], "order": i}
        )
    with client.factory.begin() as db:
        main = branches.main_branch(db, p["id"])
        db.get(literature.Scene, scenes[0]["id"]).accepted_revision_id = scenes[0]["revision_id"]
        db.get(branches.BranchHead, (main.id, scenes[0]["id"])).accepted_revision_id = scenes[0][
            "revision_id"
        ]
        old = literature.Fact(
            id=literature.uid(),
            project_id=p["id"],
            subject="Марк",
            predicate="holder",
            value="ключ",
            status="accepted",
            source_revision_id=scenes[0]["revision_id"],
        )
        db.add(old)
        old_fact_id = old.id
    br = client.post(base + "/branches", json={"title": "Вариант"}).json()
    edited = [
        client.put(
            base + "/branches/" + br["id"] + "/scenes/" + s["id"],
            json={"text": f"Вариант {i}", "expected_revision_id": s["revision_id"]},
        ).json()
        for i, s in enumerate(scenes)
    ]

    def context(db, project_id, scene_id, branch_id=None):
        head = db.get(branches.BranchHead, (branch_id, scene_id))
        rev = db.get(literature.Revision, head.draft_revision_id)
        return {
            "scene_revision_id": rev.id,
            "text": rev.text,
            "branch_id": branch_id,
            "base_canon_head_id": None,
            "plan": {"id": "p"},
            "style": {"id": "s"},
            "world": {"frame": {"at": 1, "layer": "reality"}},
        }

    monkeypatch.setattr(jobs, "scene_context", context)
    monkeypatch.setattr(chapter_audits, "scene_context", context)
    reports = {}
    with client.factory.begin() as db:
        for i, s in enumerate(scenes):
            source = context(db, p["id"], s["id"], br["id"])
            h = literature.manifest_hash(source)
            rev = edited[i]["revision_id"]
            steps = [
                {
                    "role": "extractor",
                    "status": "succeeded",
                    "target_revision_id": rev,
                    "source_manifest_hash": h,
                    "output": {"facts": []},
                    "extraction": {"ids": [], "rejected": []},
                },
                {
                    "role": "continuity_reviewer",
                    "status": "succeeded",
                    "target_revision_id": rev,
                    "source_manifest_hash": h,
                    "output": {
                        "findings": [],
                        "plan_compliance": {
                            "status": "PASS",
                            "reason": "Да",
                            "quote": f"Вариант {i}",
                        },
                        "extraction_coverage": {"status": "PASS", "reason": "Проверено"},
                    },
                },
                {
                    "role": "style_reviewer",
                    "status": "succeeded",
                    "target_revision_id": rev,
                    "source_manifest_hash": h,
                    "output": {"findings": []},
                },
            ]
            steps[0].update(provider="openai", actual_model="extractor", model="extractor", transport="provider")
            steps[1].update(provider="openai", actual_model="critic-a", model="critic-a", transport="provider")
            steps[2].update(provider="deepseek", actual_model="critic-b", model="critic-b", transport="provider")
            run = jobs.Run(id=literature.uid(), project_id=p["id"], scene_id=s["id"],
                kind="review", body_hash="synthetic", status="succeeded", source=source,
                routing={"bindings": {step["role"]: {"provider": step["provider"], "model": step["model"]} for step in steps}}, instructions="", steps=[])
            db.add(run)
            checked = literature.final_validate(db, p["id"], s["id"], rev, source, steps, run)
            assert checked["status"] == "PASS"
            from fastapi.encoders import jsonable_encoder
            run.steps = steps + [{"role": "final_validate", "status": "PASS", "output": jsonable_encoder(checked)}]
            reports[s["id"]] = checked["id"]
    import json
    from types import SimpleNamespace
    from contextlib import nullcontext
    from bookfactory import permits
    from bookfactory import independent_audits

    coverage = {k: {"status": "PASS", "reason": "Проверено"} for k in chapter_audits.DIMENSIONS}

    class FakeAdapter:
        def count_tokens(self, *args):
            return 100

        def generate(self, *args):
            return SimpleNamespace(
                text=json.dumps({"summary": "Глава проверена", "findings": [], **coverage}),
                model=args[0],
                response_id="response",
            )

        def close(self):
            pass

    monkeypatch.setattr(chapter_audits, "SessionLocal", client.factory)
    monkeypatch.setattr(
        chapter_audits,
        "get_binding",
        lambda *_: (
            SimpleNamespace(generation=1, provider="openai"),
            SimpleNamespace(
                input_limit=10000,
                output_limit=1000,
                methods=[],
                raw={},
                probes={"responses/structured": {"result": "supported", "generation": 1}},
            ),
            "responses",
        ),
    )
    monkeypatch.setattr(
        chapter_audits,
        "effective",
        lambda *_: {
            "bindings": {"series_auditor": {"model": "fixture"}},
            "preset": "openai",
            "version": 1,
        },
    )
    monkeypatch.setattr(chapter_audits, "adapter", lambda *_: FakeAdapter())
    # This fixture is explicitly synthetic; arbitrary adapters in production
    # remain unknown unless their actual HTTP transport can be identified.
    monkeypatch.setattr(chapter_audits.chapter_audit_ledger, "transport_label", lambda _: "test")
    monkeypatch.setattr(independent_audits, "choose", lambda *_: {"independent_review_method": "blind-source-only-v1", "connection_id": "critic", "model": "critic", "provider": "gemini", "family": "responses", "role": "style_reviewer"})
    monkeypatch.setattr(independent_audits, "current", lambda *_: True)
    monkeypatch.setattr(chapter_audits, "heartbeat", lambda *_: nullcontext())
    monkeypatch.setattr(permits, "permit", lambda: nullcontext())
    scheduled = client.post(
        base + "/chapters/" + ch["id"] + "/branch-audits", json={"branch_id": br["id"]}
    )
    assert scheduled.status_code == 202, scheduled.text
    audit_id = scheduled.json()["id"]
    chapter_audits.audit_chapter.run(audit_id)
    chapter_audits.audit_chapter.run(audit_id)
    with client.factory() as db:
        audit = db.get(chapter_audits.ChapterAudit, audit_id)
        assert audit.status == "PASS"
        for binding, report in ((audit.binding, audit.primary_report),
                                (audit.verification_binding, audit.verification_report)):
            assert report['transport'] == 'test'
            assert report['requested_model'] == binding['model']
            assert report['binding_sha256'] == literature.manifest_hash(binding)
            assert report['source_manifest_sha256'] == audit.manifest_sha256
    body = {
        "branch_id": br["id"],
        "expected_canon_head_id": None,
        "expected_revisions": {s["id"]: edited[i]["revision_id"] for i, s in enumerate(scenes)},
        "audit_id": audit_id,
        "validation_ids": reports,
    }
    url = base + "/chapters/" + ch["id"] + "/accept"
    mismatch = {
        **body,
        "expected_revisions": {**body["expected_revisions"], scenes[1]["id"]: "stale"},
    }
    assert client.post(url, json=mismatch).status_code == 409
    for s in scenes:
        assert client.get(base + "/scenes/" + s["id"]).json()["revision_id"] == s["revision_id"]
    rejected = client.post(url, json=body)
    assert rejected.status_code == 409 and "удалённые факты" in rejected.json()["detail"]
    # Even a matching synthetic proposal is not evidence that the earlier
    # accepted citation can be carried across revisions. The whole chapter
    # must stay unchanged, not only the first scene.
    with client.factory.begin() as db:
        proposal = literature.Fact(id=literature.uid(), project_id=p['id'], subject='Марк',
            predicate='holder', value='ключ', status='proposal', source_type='model_extraction',
            modality='narrated_observation', source_revision_id=edited[0]['revision_id'])
        db.add(proposal)
        proposal_id = proposal.id
        report = db.get(literature.Validation, reports[scenes[0]['id']])
        old_coverage = dict(report.coverage)
        report.coverage = {**old_coverage, 'canon_fact_ids': [proposal_id]}
    with monkeypatch.context() as isolated:
        isolated.setattr(literature, 'require_current_scene_review_method', lambda *_: None)
        blocked = client.post(url, json=body)
        assert blocked.status_code == 409, blocked.text
        assert 'Принятые факты сохранены' in blocked.json()['detail']
    with client.factory.begin() as db:
        assert db.get(literature.Fact, old_fact_id).status == 'accepted'
        assert db.get(literature.Fact, proposal_id).status == 'proposal'
        assert all(db.get(literature.Scene, s['id']).revision_id == s['revision_id'] for s in scenes)
        db.get(literature.Validation, reports[scenes[0]['id']]).coverage = old_coverage
        db.delete(db.get(literature.Fact, proposal_id))
    with client.factory.begin() as db:
        assert db.get(literature.Fact, old_fact_id).status == "accepted"
        db.get(
            literature.Fact, old_fact_id
        ).status = "superseded"  # Simulate the separately reviewed canon change.
    # A later failed or incomplete LQE review must block branch promotion even
    # when each older canon validation and the chapter audit have passed.
    import time
    for status in ("failed", "paused_review"):
        run_id = literature.uid()
        with client.factory.begin() as db:
            db.add(jobs.Run(id=run_id, project_id=p["id"], scene_id=scenes[0]["id"], kind="quality",
                body_hash="test-branch-lqe", source=context(db, p["id"], scenes[0]["id"], br["id"]),
                routing={}, status=status, steps=[], created_at=int(time.time()) + 2))
        blocked = client.post(url, json=body)
        assert blocked.status_code == 409 and "литературную проверку" in blocked.json()["detail"]
        with client.factory.begin() as db:
            db.delete(db.get(jobs.Run, run_id))
    result = client.post(url, json=body)
    assert result.status_code == 200, result.text
    assert len(result.json()["commit_ids"]) == 2
    for i, s in enumerate(scenes):
        main = client.get(base + "/scenes/" + s["id"]).json()
        assert main["revision_id"] == edited[i]["revision_id"] == main["accepted_revision_id"]
    assert client.post(url, json=body).status_code == 409


@pytest.mark.parametrize('guided', [False, True])
def test_branch_campaign_advances_only_after_branch_final_validation(client, monkeypatch, guided):
    p = client.post("/api/v1/projects", json={"title": "Мир"}).json()
    base = "/api/v1/projects/" + p["id"]
    b = client.post(base + "/books", json={"title": "Книга"}).json()
    scenes = [
        client.post(
            base + "/books/" + b["id"] + "/scenes",
            json={"title": f"Сцена {i}", "text": f"Текст {i}"},
        ).json()
        for i in range(2)
    ]
    ch = client.post(base + "/books/" + b["id"] + "/chapters", json={"title": "Глава"}).json()
    for i, s in enumerate(scenes):
        client.post(
            base + "/chapters/" + ch["id"] + "/scenes", json={"scene_id": s["id"], "order": i}
        )
    br = client.post(base + "/branches", json={"title": "Вариант"}).json()
    body = {
        "project_id": p["id"],
        "chapter_id": ch["id"],
        "branch_id": br["id"],
        "scene_ids": [s["id"] for s in scenes],
        "kind": "review",
    }
    if guided:
        body['workflow_mode'] = 'guided'
    assert (
        client.post(
            "/api/v1/campaigns", json=body, headers={"Idempotency-Key": "missing-scope"}
        ).status_code
        == 409
    )
    with client.factory.begin() as db:
        _snapshot, route = configured_test_route(db,p['id'],b['id'],{
            'extractor': {'provider':'openai','model':'writer-model'},
            'continuity_reviewer': {'provider':'openai','model':'reviewer-one'},
            'style_reviewer': {'provider':'deepseek','model':'reviewer-two'},
        })
        for i, s in enumerate(scenes):
            db.add(
                semantic.SceneScope(
                    scene_id=s["id"], project_id=p["id"], at=i, reading_order=i, layer="reality"
                )
            )
    created = client.post(
        "/api/v1/campaigns", json=body, headers={"Idempotency-Key": "branch-campaign"}
    )
    assert created.status_code == 202, created.text
    cid = created.json()["id"]

    def context(db, project_id, scene_id, branch_id=None):
        head = db.get(branches.BranchHead, (branch_id, scene_id))
        rev = db.get(literature.Revision, head.draft_revision_id)
        return {
            "scene_revision_id": rev.id,
            "text": rev.text,
            "branch_id": branch_id,
            "base_canon_head_id": None,
            "plan": {"id": "p"},
            "style": {"id": "s"},
            "world": {"frame": {"at": 1, "layer": "reality"}},
        }

    monkeypatch.setattr(jobs, "scene_context", context)

    def fake_start(db, data, key=None, commit=True):
        assert data.branch_id == br["id"] and not commit
        run = jobs.Run(
            id=literature.uid(),
            project_id=data.project_id,
            scene_id=data.scene_id,
            kind=data.kind,
            request_key=key,
            body_hash="test",
            status="queued",
            source=context(db, data.project_id, data.scene_id, data.branch_id),
            routing=copy.deepcopy(route),
            instructions="",
            steps=[],
        )
        db.add(run)
        db.flush()
        return run

    monkeypatch.setattr(jobs, "start", fake_start)
    with client.factory() as db:
        campaigns.tick_campaigns(db)
    running = client.get("/api/v1/campaigns/" + cid).json()
    assert running["status"] == "running" and running["cursor"] == 0
    with client.factory.begin() as db:
        run = db.get(jobs.Run, running["job_id"])
        source = run.source
        rev = source["scene_revision_id"]
        h = literature.manifest_hash(source)
        steps = [
            {
                "role": "extractor",
                "status": "succeeded",
                "target_revision_id": rev,
                "source_manifest_hash": h,
                "output": {"facts": []},
                "extraction": {"ids": [], "rejected": []},
            },
            {
                "role": "continuity_reviewer",
                "status": "succeeded",
                "target_revision_id": rev,
                "source_manifest_hash": h,
                "output": {
                    "findings": [],
                    "plan_compliance": {"status": "PASS", "reason": "Да", "quote": "Текст 0"},
                    "extraction_coverage": {"status": "PASS", "reason": "Проверено"},
                },
            },
            {
                "role": "style_reviewer",
                "status": "succeeded",
                "target_revision_id": rev,
                "source_manifest_hash": h,
                "output": {"findings": []},
            },
        ]
        steps[0].update(provider="openai", actual_model="writer-model", model="writer-model", transport="provider")
        steps[1].update(provider="openai", actual_model="reviewer-one", model="reviewer-one", transport="provider")
        steps[2].update(provider="deepseek", actual_model="reviewer-two", model="reviewer-two", transport="provider")
        run.routing = copy.deepcopy(route)
        report = literature.final_validate(db, p["id"], scenes[0]["id"], rev, source, steps, run)
        assert report["status"] == "PASS"
        from fastapi.encoders import jsonable_encoder

        run.steps = steps + [
            {"role": "final_validate", "status": "PASS", "output": jsonable_encoder(report)}
        ]
        run.status = "succeeded"
        # A reviewer using the extraction model cannot advance the branch.
        run.steps[1]["provider"] = "openai"
        run.steps[1]["actual_model"] = "writer-model"
        from sqlalchemy.orm.attributes import flag_modified
        flag_modified(run, "steps")
    with client.factory() as db:
        campaigns.tick_campaigns(db)
    blocked = client.get("/api/v1/campaigns/" + cid).json()
    assert blocked["status"] == "paused_review"
    if guided:
        assert client.post('/api/v1/campaigns/' + cid + '/resume').status_code == 409
    else:
        assert "независимой проверки" in blocked["reason"]
    with client.factory.begin() as db:
        obj = db.get(campaigns.Campaign, cid)
        run = db.get(jobs.Run, obj.job_id)
        run.steps[1].update(provider="openai", actual_model="reviewer-one")
        flag_modified(run, "steps")
        if not guided:
            obj.status = "running"
    if guided:
        assert client.post('/api/v1/campaigns/' + cid + '/resume').status_code == 200
    else:
        with client.factory() as db:
            campaigns.tick_campaigns(db)
    current = client.get("/api/v1/campaigns/" + cid).json()
    assert current["cursor"] == 1 and current["status"] == "queued"
    with client.factory() as db:
        h = db.get(branches.BranchHead, (br["id"], scenes[0]["id"]))
        assert h.accepted_revision_id == h.draft_revision_id
        assert db.get(literature.Scene, scenes[0]["id"]).accepted_revision_id is None
    with client.factory() as db:
        campaigns.tick_campaigns(db)
    second = client.get("/api/v1/campaigns/" + cid).json()
    assert second["status"] == "running"
    from bookfactory import qualification, permits
    from types import SimpleNamespace
    from contextlib import nullcontext
    import json

    with client.factory.begin() as db:
        run = db.get(jobs.Run, second["job_id"])
        source = run.source
        rev = source["scene_revision_id"]
        h = literature.manifest_hash(source)
        steps = [
            {
                "role": "extractor",
                "status": "succeeded",
                "target_revision_id": rev,
                "source_manifest_hash": h,
                "output": {"facts": []},
                "extraction": {"ids": [], "rejected": []},
            },
            {
                "role": "continuity_reviewer",
                "status": "succeeded",
                "target_revision_id": rev,
                "source_manifest_hash": h,
                "output": {
                    "findings": [],
                    "plan_compliance": {"status": "PASS", "reason": "Да", "quote": "Текст 1"},
                    "extraction_coverage": {"status": "PASS", "reason": "Проверено"},
                },
            },
            {
                "role": "style_reviewer",
                "status": "succeeded",
                "target_revision_id": rev,
                "source_manifest_hash": h,
                "output": {"findings": []},
            },
        ]
        steps[0].update(provider="openai", actual_model="writer-model", model="writer-model", transport="provider")
        steps[1].update(provider="openai", actual_model="reviewer-one", model="reviewer-one", transport="provider")
        steps[2].update(provider="deepseek", actual_model="reviewer-two", model="reviewer-two", transport="provider")
        run.routing = copy.deepcopy(route)
        report = literature.final_validate(db, p["id"], scenes[1]["id"], rev, source, steps, run)
        assert report["status"] == "PASS"
        from fastapi.encoders import jsonable_encoder

        run.steps = steps + [
            {"role": "final_validate", "status": "PASS", "output": jsonable_encoder(report)}
        ]
        run.status = "succeeded"
        obj = db.get(campaigns.Campaign, cid)
        config = {**obj.config_snapshot}
        config["policies"] = {
            **config["policies"],
            "values": {**config["policies"]["values"], "mode": "autopilot"},
        }
        obj.config_snapshot = config
    monkeypatch.setattr(qualification, "qualifies_for_automatic_acceptance", lambda *_: False)
    with client.factory() as db:
        campaigns.tick_campaigns(db)
    if guided:
        assert client.get('/api/v1/campaigns/' + cid).json()['status'] == 'paused_review'
        assert client.post('/api/v1/campaigns/' + cid + '/resume').status_code == 200
        assert client.get('/api/v1/campaigns/' + cid).json()['status'] == 'needs_audit'
        with client.factory() as db:
            assert all(db.get(literature.Scene, s['id']).accepted_revision_id is None for s in scenes)
        return
    assert client.get("/api/v1/campaigns/" + cid).json()["status"] == "needs_audit"
    with client.factory() as db:
        assert all(db.get(literature.Scene, s["id"]).accepted_revision_id is None for s in scenes)
    monkeypatch.setattr(qualification, "qualifies_for_automatic_acceptance", lambda *_: True)
    binding = {
        "connection_id": "fixture",
        "provider": "openai",
        "model": "fixture",
        "family": "responses",
        "resolved": "fixture",
    }
    monkeypatch.setattr(
        qualification, "configuration", lambda *_: {"bindings": {"series_auditor": binding}}
    )
    monkeypatch.setattr(
        chapter_audits,
        "effective",
        lambda *_: {
            "bindings": {"series_auditor": {"connection_id": "fixture", "model": "fixture"}},
            "preset": "openai",
            "version": 1,
        },
    )
    monkeypatch.setattr(
        chapter_audits,
        "get_binding",
        lambda *_: (
            SimpleNamespace(generation=1, provider="openai"),
            SimpleNamespace(
                input_limit=10000,
                output_limit=1000,
                methods=[],
                raw={},
                probes={"responses/structured": {"result": "supported", "generation": 1}},
            ),
            "responses",
        ),
    )
    monkeypatch.setattr(chapter_audits, "SessionLocal", client.factory)
    monkeypatch.setattr(chapter_audits, "scene_context", context)
    monkeypatch.setattr(chapter_audits, "heartbeat", lambda *_: nullcontext())
    monkeypatch.setattr(permits, "permit", lambda: nullcontext())
    coverage = {k: {"status": "PASS", "reason": "Проверено"} for k in chapter_audits.DIMENSIONS}

    class FakeAdapter:
        def count_tokens(self, *args):
            return 100

        def generate(self, *args):
            return SimpleNamespace(
                text=json.dumps({"summary": "OK", "findings": [], **coverage}),
                model=args[0],
                response_id="response",
            )

        def close(self):
            pass

    monkeypatch.setattr(chapter_audits, "adapter", lambda *_: FakeAdapter())
    from bookfactory import independent_audits
    monkeypatch.setattr(independent_audits, "choose", lambda *_: {"independent_review_method": "blind-source-only-v1", "connection_id": "critic", "model": "critic", "provider": "gemini", "family": "responses", "role": "style_reviewer"})
    monkeypatch.setattr(independent_audits, "current", lambda *_: True)
    with client.factory.begin() as db:
        campaigns.begin_branch_audit(db, db.get(campaigns.Campaign, cid))
    auditing = client.get("/api/v1/campaigns/" + cid).json()
    # No automatic audit or network call is started while provenance is incomplete.
    assert auditing["status"] == "needs_audit"
    assert auditing["audit_id"] is None
    assert "доказательств" in auditing["reason"]
    with client.factory() as db:
        assert all(
            db.get(literature.Scene, s["id"]).accepted_revision_id is None
            for s in scenes
        )
