"""Disposable PostgreSQL races and migration checks; no external provider."""
import importlib.util
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from bookfactory import jobs, literature, scene_pipeline_intent, scene_pipeline_preflight
from bookfactory.branches import BranchHead
from test_postgres_integration import postgres  # noqa:F401


def seed(factory):
    with factory() as s:
        project=literature.create_project(literature.ProjectCreate(title='Мир'),s)['id']
        book=literature.create_book(project,literature.BookCreate(title='Книга'),s)['id']
        scene=literature.create_scene(project,book,literature.SceneCreate(title='Сцена',text='Текст.'),s)
        source={'project_id':project,'scene_id':scene['id'],'scene_revision_id':scene['revision_id'],
                'text':'Текст.','branch_id':None,'protected':[]}
        routing={'scene_pipeline':'local-preflight-v1','sequence':[scene_pipeline_preflight.ROLE,'extractor'],
                 'bindings':{'extractor':{'provider':'ollama','model':'model-a'}},'configuration':{}}
        run=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='review',
                     body_hash='a'*64,status='queued',stage=0,source=source,routing=routing,steps=[])
        s.add(run); s.flush(); scene_pipeline_intent.attach(s,run)
        run_id=run.id; s.commit()
        return project,run_id


def test_busy_project_requeues_without_network_or_partial_result(postgres,monkeypatch):
    project,run_id=seed(postgres)
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    calls=[]; monkeypatch.setattr(jobs,'adapter',lambda *_:calls.append('network'))
    with postgres.begin() as holder:
        literature.project(holder,project,writable=True)
        with ThreadPoolExecutor(1) as pool:
            pool.submit(jobs.execute.run,run_id).result(timeout=5)
    with postgres() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='queued' and run.stage==0 and run.steps==[] and run.due>jobs.now()
    assert not calls


@pytest.mark.parametrize('locked_kind',['scene','head'])
def test_busy_provisional_rows_requeue_without_network(postgres,monkeypatch,locked_kind):
    project,run_id=seed(postgres)
    with postgres.begin() as s:
        run=s.get(jobs.Run,run_id)
        run.routing={**run.routing,'provisional_base':run.source['scene_revision_id']}
        scene_id=run.scene_id
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    calls=[]; monkeypatch.setattr(jobs,'adapter',lambda *_:calls.append('network'))
    with postgres.begin() as holder:
        model=literature.Scene if locked_kind=='scene' else BranchHead
        field=literature.Scene.id if locked_kind=='scene' else BranchHead.scene_id
        assert holder.scalar(select(model).where(field==scene_id).with_for_update())
        with ThreadPoolExecutor(1) as pool:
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
