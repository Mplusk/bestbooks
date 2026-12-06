"""Disposable PostgreSQL races and migration checks; no external provider."""
import importlib.util
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from threading import Event
from types import SimpleNamespace
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import event, select, text
from sqlalchemy.exc import DBAPIError
from bookfactory import jobs, literature, scene_pipeline_intent, scene_pipeline_preflight
from bookfactory.branches import BranchHead
from test_postgres_integration import postgres  # noqa:F401


def seed(factory,full_context=False):
    with factory() as s:
        project=literature.create_project(literature.ProjectCreate(title='Мир'),s)['id']
        book=literature.create_book(project,literature.BookCreate(title='Книга'),s)['id']
        scene=literature.create_scene(project,book,literature.SceneCreate(title='Сцена',text='Текст.'),s)
        source={'project_id':project,'scene_id':scene['id'],'scene_revision_id':scene['revision_id'],
                'text':'Текст.','branch_id':None,'protected':[]}
        if full_context: source=jobs.scene_context(s,project,scene['id'])
        routing={'scene_pipeline':'local-preflight-v1','sequence':[scene_pipeline_preflight.ROLE,'extractor'],
                 'bindings':{'extractor':{'provider':'ollama','model':'model-a','fallbacks':[]}},'configuration':{}}
        run=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='review',
                     body_hash='a'*64,status='queued',stage=0,source=source,routing=routing,steps=[])
        s.add(run); s.flush(); scene_pipeline_intent.attach(s,run)
        run_id=run.id; s.commit()
        return project,run_id


@pytest.fixture(autouse=True)
def finite_db_timeouts(postgres):
    engine=postgres.kw['bind']
    def limit(dbapi, *_):
        cursor=dbapi.cursor()
        try:
            cursor.execute("SET lock_timeout = '2s'")
            cursor.execute("SET statement_timeout = '4s'")
        finally:
            cursor.close()
    event.listen(engine,'checkout',limit)
    yield
    event.remove(engine,'checkout',limit)


@pytest.mark.parametrize('damaged',[False,True])
def test_busy_project_requeues_without_network_or_partial_result(postgres,monkeypatch,damaged):
    project,run_id=seed(postgres)
    if damaged:
        with postgres.begin() as s:
            run=s.get(jobs.Run,run_id)
            run.routing={k:v for k,v in run.routing.items() if k!='scene_pipeline'}
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    calls=[]; monkeypatch.setattr(jobs,'adapter',lambda *_:calls.append('network'))
    with ThreadPoolExecutor(1) as pool:
        with postgres.begin() as holder:
            literature.project(holder,project,writable=True)
            pool.submit(jobs.execute.run,run_id).result(timeout=5)
    with postgres() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='queued' and run.stage==0 and run.steps==[]
        assert not list(s.scalars(select(jobs.Event).where(jobs.Event.run_id==run_id)))
    assert not calls


def test_changed_scene_after_delivery_does_not_apply_old_answer(postgres,monkeypatch):
    from bookfactory import capabilities, permits, providers
    project,run_id=seed(postgres,full_context=True)
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    monkeypatch.setattr(jobs,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda *_:nullcontext())
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(capabilities,'observe',lambda *_a,**_k:None)
    monkeypatch.setattr(jobs,'get_binding',lambda *_:(SimpleNamespace(id='synthetic',provider='ollama',generation=1),None,'test'))
    sent=Event(); release=Event()
    def fake_call(binding,connection,role,source,*args,**kwargs):
        sent.set()
        assert release.wait(5)
        return {'role':role,'status':'succeeded','provider':'ollama','model':'model-a',
                'actual_model':'model-a','transport':'test','output':{'facts':[]}}
    monkeypatch.setattr(jobs,'call',fake_call)
    jobs.execute.run(run_id)
    with postgres() as s:
        run=s.get(jobs.Run,run_id); scene_id=run.scene_id; revision=run.source['scene_revision_id']
        assert run.status=='queued' and run.stage==1
    with ThreadPoolExecutor(1) as pool:
        future=pool.submit(jobs.execute.run,run_id)
        try:
            assert sent.wait(5)
            with postgres() as s:
                literature.update_scene(project,scene_id,literature.SceneUpdate(text='Другая версия.',expected_revision_id=revision),s)
        finally:
            release.set()
        future.result(timeout=5)
    with postgres() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='paused_stale' and run.stage==1
        assert not any(step.get('extraction') for step in run.steps)


@pytest.mark.parametrize('locked_kind',['scene','head'])
def test_busy_provisional_rows_requeue_without_network(postgres,monkeypatch,locked_kind):
    project,run_id=seed(postgres)
    with postgres.begin() as s:
        run=s.get(jobs.Run,run_id)
        run.routing={**run.routing,'provisional_base':run.source['scene_revision_id']}
        scene_id=run.scene_id
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    calls=[]; monkeypatch.setattr(jobs,'adapter',lambda *_:calls.append('network'))
    with ThreadPoolExecutor(1) as pool:
        with postgres.begin() as holder:
            model=literature.Scene if locked_kind=='scene' else BranchHead
            field=literature.Scene.id if locked_kind=='scene' else BranchHead.scene_id
            assert holder.scalar(select(model).where(field==scene_id).with_for_update())
            pool.submit(jobs.execute.run,run_id).result(timeout=5)
    with postgres() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='queued' and run.stage==0 and run.steps==[] and run.due>jobs.now()
    assert not calls


def test_postgres_migration_forbids_intent_mutation_and_nonempty_downgrade(postgres,monkeypatch):
    engine=postgres.kw['bind']
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0061_scene_pipeline_intent.py'
    spec=importlib.util.spec_from_file_location('pipeline_migration_test',path)
    migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    with engine.begin() as connection:
        scene_pipeline_intent.ScenePipelineIntent.__table__.drop(connection)
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(connection)))
        migration.upgrade()
    seed(postgres)
    for sql in ("UPDATE scene_pipeline_intents SET intent_hash='broken'",'DELETE FROM scene_pipeline_intents'):
        with pytest.raises(DBAPIError):
            with engine.begin() as connection: connection.execute(text(sql))
    with engine.begin() as connection:
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(connection)))
        with pytest.raises(RuntimeError,match='Cannot discard'):
            migration.downgrade()
