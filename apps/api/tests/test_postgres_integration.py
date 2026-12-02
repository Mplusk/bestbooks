"""Runs only on an explicitly provisioned disposable PostgreSQL and Redis pair."""
import os
import time
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("DATABASE_URL","sqlite://")
from bookfactory import dispatcher, jobs, literature, providers
from bookfactory.db import Base

@pytest.fixture
def postgres(monkeypatch):
    address=os.getenv("BOOKFACTORY_TEST_POSTGRES")
    if not address:
        pytest.skip("Требуется отдельная тестовая PostgreSQL")
    admin=sa.create_engine(address)
    schema="bf_test_"+uuid4().hex
    with admin.begin() as db:
        db.execute(sa.schema.CreateSchema(schema))
    engine=sa.create_engine(address,connect_args={"options":"-csearch_path="+schema+",public"})
    try:
        # Create actual tables in the isolated schema even when public also has migrations.
        with engine.begin() as conn:
            Base.metadata.create_all(conn,checkfirst=False)
        factory=sessionmaker(engine,expire_on_commit=False)
        for mod in (jobs,dispatcher,providers):
            monkeypatch.setattr(mod,"SessionLocal",factory)
        yield factory
    finally:
        engine.dispose()
        with admin.begin() as db:
            db.execute(sa.schema.DropSchema(schema,cascade=True))
        admin.dispose()

def test_concurrent_edits_have_one_winner(postgres):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from fastapi import HTTPException
    with postgres() as db:
        project=literature.create_project(literature.ProjectCreate(title="Тест Postgres"),db)["id"]
        book=literature.create_book(project,literature.BookCreate(title="Первая"),db)["id"]
        scene=literature.create_scene(project,book,literature.SceneCreate(title="На станции",text="Утро."),db)
    ready=Barrier(2,timeout=10)
    def save(text):
        with postgres() as db:
            ready.wait()
            try:
                literature.update_scene(project,scene["id"],literature.SceneUpdate(text=text,expected_revision_id=scene["revision_id"]),db)
            except HTTPException as error:
                return error.status_code
            return 200
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(save,("Первый текст","Второй текст")))==[200,409]
    with postgres() as db:
        assert len(literature.list_revisions(project,scene["id"],db))==2

def test_actual_redis_worker_and_watchdog(postgres,monkeypatch):
    from celery.contrib.testing.worker import start_worker
    from bookfactory.adapters import Result
    redis_url=os.getenv("BOOKFACTORY_TEST_REDIS")
    if not redis_url:
        pytest.skip("Требуется отдельная тестовая Redis")
    queue="bf_test_"+uuid4().hex
    monkeypatch.setenv("APP_SECRET","AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")
    monkeypatch.setitem(jobs.celery.conf,"broker_url",redis_url)
    monkeypatch.setitem(jobs.celery.conf,"task_default_queue",queue)
    monkeypatch.setitem(jobs.celery.conf,"task_routes",{"bookfactory.execute":{"queue":queue}})
    def fixture_call(*_):
        return {"role":"planner","status":"succeeded","output":"Авторский план","provider":"openai","model":"offline-test"}
    monkeypatch.setattr(jobs,"call",fixture_call)
    with postgres() as db:
        p=literature.create_project(literature.ProjectCreate(title="Диагностика очереди"),db)["id"]
        b=literature.create_book(p,literature.BookCreate(title="Серия"),db)["id"]
        s=literature.create_scene(p,b,literature.SceneCreate(title="Первая"),db)["id"]
        c=providers.Connection(id=providers.uid(),provider="openai",name="Тест",secret="test-only",enabled=True)
        db.add(c)
        db.flush()
        db.add(providers.Catalog(connection_id=c.id,model="fixture",name="fixture",raw={},methods=[]))
        db.add(providers.Profile(scope="workspace",preset="openai",bindings={"planner":{"connection_id":c.id,"model":"fixture"}}))
        db.commit()
        data=jobs.TaskInput(project_id=p,scene_id=s,kind="plan")
        r=jobs.start(db,data)
        id=r.id
    with start_worker(jobs.celery,pool="solo",concurrency=1,queues=[queue],perform_ping_check=False,shutdown_timeout=10):
        dispatcher.dispatch()
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            with postgres() as db:
                if db.get(jobs.Run,id).status=="succeeded":
                    break
            time.sleep(.15)
        with postgres.begin() as db:
            assert db.get(jobs.Run,id).status=="succeeded"
            broken=jobs.Run(id=providers.uid(),project_id=p,scene_id=s,kind="plan",body_hash="x",source={},
                            routing={},status="running",lease=0)
            db.add(broken)
            lost_id=broken.id
        dispatcher.dispatch()
        with postgres() as db:
            assert db.get(jobs.Run,lost_id).status=="unknown_remote_outcome"

