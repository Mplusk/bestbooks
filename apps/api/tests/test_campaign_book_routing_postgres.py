"""PostgreSQL rotation versus campaign dispatch; synthetic data, no model call."""
from concurrent.futures import ThreadPoolExecutor
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from bookfactory import campaigns, jobs, literature, providers
from bookfactory.db import get_db
from test_campaign_book_routing import create
from test_postgres_integration import postgres  # noqa:F401
from test_campaigns import client  # noqa:F401


def test_rotation_during_dispatch_never_uses_stale_connection(postgres,monkeypatch):
    app=FastAPI()
    for router in (literature.router,campaigns.router): app.include_router(router,prefix='/api/v1')
    def override():
        with postgres() as db: yield db
    app.dependency_overrides[get_db]=override
    with TestClient(app) as client:
        client.factory=postgres
        _,_,_,_,campaign_id=create(client)
        calls=[]; monkeypatch.setattr(jobs,'start',lambda *_a,**_k:calls.append('network'))
        def dispatch():
            with postgres() as db: campaigns.tick_campaigns(db)
        with ThreadPoolExecutor(1) as pool:
            with postgres.begin() as writer:
                writer.execute(text('SELECT pg_advisory_xact_lock(:key)'),{'key':18695673560544068})
                writer.get(providers.Connection,'route-test').generation+=1
                pool.submit(dispatch).result(timeout=5)
                with postgres() as db:
                    obj=db.get(campaigns.Campaign,campaign_id)
                    assert obj.status=='queued' and obj.job_id is None and 'изменяются' in obj.reason
            pool.submit(dispatch).result(timeout=5)
        with postgres() as db:
            obj=db.get(campaigns.Campaign,campaign_id)
            assert obj.status=='paused_stale' and obj.job_id is None and 'изменились' in obj.reason
        assert calls==[]


def test_queued_worker_does_not_send_during_rotation(postgres,monkeypatch):
    app=FastAPI()
    for router in (literature.router,campaigns.router): app.include_router(router,prefix='/api/v1')
    def override():
        with postgres() as db: yield db
    app.dependency_overrides[get_db]=override
    with TestClient(app) as client:
        client.factory=postgres
        project,_,scene,_,campaign_id=create(client)
        run_id=literature.uid()
        with postgres.begin() as db:
            db.add(jobs.Run(id=run_id,project_id=project,scene_id=scene,kind='review',body_hash='test',
                status='queued',stage=0,source={},routing={'sequence':['extractor']},instructions='',steps=[]))
            campaign=db.get(campaigns.Campaign,campaign_id); campaign.job_id=run_id; campaign.status='running'
        calls=[]; monkeypatch.setattr(jobs,'call',lambda *_a,**_k:calls.append('network'))
        monkeypatch.setattr(jobs,'SessionLocal',postgres)
        with ThreadPoolExecutor(1) as pool:
            with postgres.begin() as writer:
                writer.execute(text('SELECT pg_advisory_xact_lock(:key)'),{'key':18695673560544068})
                writer.get(providers.Connection,'route-test').generation+=1
                pool.submit(jobs.execute.run,run_id).result(timeout=5)
                with postgres() as db: assert db.get(jobs.Run,run_id).status=='queued'
            pool.submit(jobs.execute.run,run_id).result(timeout=5)
        with postgres() as db:
            assert db.get(jobs.Run,run_id).status=='paused_stale'
        assert calls==[]


def test_snapshot_changed_inflight_discards_result(postgres,monkeypatch):
    import copy
    from contextlib import nullcontext
    from threading import Event
    from types import SimpleNamespace
    from bookfactory import branches, capabilities, permits, voice_signals, writer_context

    app=FastAPI()
    for router in (literature.router,campaigns.router,branches.router): app.include_router(router,prefix='/api/v1')
    def override():
        with postgres() as db: yield db
    app.dependency_overrides[get_db]=override
    with TestClient(app) as client:
        client.factory=postgres
        project,book,scene,chapter,campaign_id=create(client)
        branch=client.post(f'/api/v1/projects/{project}/branches',json={'title':'Черновик'}).json()['id']
        with postgres.begin() as db:
            campaign=db.get(campaigns.Campaign,campaign_id)
            campaign.status='running'; campaign.branch_id=branch
            revision=db.get(literature.Scene,scene).revision_id
            route=copy.deepcopy(campaign.config_snapshot['book_routing']['route'])
            route['sequence']=['writer']
            route['writer_context']={'method':'writer-context-v1','previous_scene':None,'prior_scene_summaries':[]}
            route['writer_context_sha256']=literature.manifest_hash(route['writer_context'])
            run=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene,kind='write',body_hash='test',
                status='queued',stage=0,source={'project_id':project,'scene_id':scene,'scene_revision_id':revision,
                  'branch_id':branch,'canon':[],'text':''},routing=route,instructions='',steps=[])
            db.add(run); campaign.job_id=run.id; run_id=run.id
        monkeypatch.setattr(jobs,'get_binding',lambda *_: (SimpleNamespace(id='route-test',provider='ollama',generation=1),SimpleNamespace(),'chatCompletions'))
        monkeypatch.setattr(providers,'require_operation',lambda *_args,**_kwargs: None)
        monkeypatch.setattr(voice_signals,'frozen_reference_current',lambda *_: True)
        monkeypatch.setattr(voice_signals,'previous_examples_current',lambda *_: True)
        monkeypatch.setattr(writer_context,'build',lambda _db,_p,_s,_b,_source: route['writer_context'])
        monkeypatch.setattr(jobs,'current_run_source',lambda _db,run: run.source)
        monkeypatch.setattr(jobs,'heartbeat',lambda *_args: nullcontext())
        monkeypatch.setattr(permits,'permit',lambda *_args: nullcontext())
        monkeypatch.setattr(capabilities,'observe',lambda *_args: None)
        started,release=Event(),Event()
        def fake_call(*_args,**_kwargs):
            started.set(); assert release.wait(10)
            return {'role':'writer','status':'succeeded','output':'Тест','provider':'ollama',
                    'model':'writer','actual_model':'writer','transport':'test'}
        monkeypatch.setattr(jobs,'call',fake_call)
        try:
            with ThreadPoolExecutor(1) as pool:
                future=pool.submit(jobs.execute.run,run_id)
                assert started.wait(10), 'Тестовый вызов не достигнут'
                with postgres.begin() as db:
                    campaign=db.get(campaigns.Campaign,campaign_id)
                    config=copy.deepcopy(campaign.config_snapshot)
                    config['book_routing']['route']['bindings']['writer']['model']='tampered'
                    campaign.config_snapshot=config
                release.set(); future.result(timeout=10)
        finally:
            release.set()
        with postgres() as db:
            run=db.get(jobs.Run,run_id)
            assert run.status=='paused_stale' and 'ответ не применён' in run.error
            assert run.steps==[]
            assert db.get(branches.BranchHead,(branch,scene)).draft_revision_id==revision


def test_snapshot_changed_inflight_discards_result_sqlite(client,monkeypatch):
    monkeypatch.setattr(jobs,'SessionLocal',client.factory)
    test_snapshot_changed_inflight_discards_result(client.factory,monkeypatch)
