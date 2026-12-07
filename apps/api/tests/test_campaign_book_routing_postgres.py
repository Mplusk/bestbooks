"""PostgreSQL rotation versus campaign dispatch; synthetic data, no model call."""
from concurrent.futures import ThreadPoolExecutor
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text
from bookfactory import campaigns, jobs, literature, providers
from bookfactory.db import get_db
from test_campaign_book_routing import create
from test_postgres_integration import postgres  # noqa:F401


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
