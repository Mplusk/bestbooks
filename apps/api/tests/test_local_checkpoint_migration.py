"""Local checkpoint migration protects persisted results; no model calls."""
import importlib.util
from pathlib import Path
import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from test_postgres_integration import postgres  # noqa:F401


def test_sqlite_checkpoint_is_immutable_and_downgrade_refuses_evidence(monkeypatch):
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0078_scene_local_checkpoints.py'
    spec=importlib.util.spec_from_file_location('checkpoint_migration_test',path)
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    engine=sa.create_engine('sqlite://')
    with engine.begin() as conn:
        conn.exec_driver_sql('CREATE TABLE literature_projects (id VARCHAR(36) PRIMARY KEY)')
        conn.exec_driver_sql('CREATE TABLE editorial_runs (id VARCHAR(36) PRIMARY KEY)')
        monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(conn)))
        module.upgrade()
        conn.exec_driver_sql("INSERT INTO scene_local_checkpoints VALUES ('a','p','r',0,'{}','hash')")
        with pytest.raises(sa.exc.DBAPIError,match='immutable'):
            conn.exec_driver_sql("UPDATE scene_local_checkpoints SET record='{}' WHERE id='a'")
        with pytest.raises(sa.exc.DBAPIError,match='immutable'):
            conn.exec_driver_sql("DELETE FROM scene_local_checkpoints WHERE id='a'")
        with pytest.raises(RuntimeError,match='Cannot discard'):
            module.downgrade()
    engine.dispose()


def test_postgres_checkpoint_guards_are_installed_and_nonempty_downgrade_fails(postgres,monkeypatch):
    from bookfactory import jobs, literature
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0078_scene_local_checkpoints.py'
    spec=importlib.util.spec_from_file_location('checkpoint_pg_migration_test',path)
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    with postgres.begin() as db:
        conn=db.connection()
        conn.exec_driver_sql('DROP TABLE scene_local_checkpoints')
        monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(conn)))
        module.upgrade()
    from bookfactory import scene_pipeline_preflight as local, scene_stage_evidence as proof
    from test_scene_pipeline_postgres import seed
    monkeypatch.setattr(proof,'ENABLED',True)
    _,worker_id=seed(postgres,full_context=True)
    jobs.execute.run(worker_id)
    with postgres() as db:
        run=db.get(jobs.Run,worker_id)
        assert run.status=='queued' and run.stage==1
        assert local.checkpoint_matches(db,run,run.steps[0]) and local.extraction_allowed(db,run)
    with postgres() as db:
        project=literature.create_project(literature.ProjectCreate(title='Тест'),db)['id']
        book=literature.create_book(project,literature.BookCreate(title='Книга'),db)['id']
        scene=literature.create_scene(project,book,literature.SceneCreate(title='Сцена',text='Текст'),db)
        run=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='write',
                     body_hash='synthetic',status='queued',source={},routing={},steps=[])
        db.add(run); db.commit(); run_id=run.id
    with postgres.begin() as db:
        db.execute(sa.text("INSERT INTO scene_local_checkpoints VALUES (:id,:project,:run,0,'{}','hash')"),
                   {'id':literature.uid(),'project':project,'run':run_id})
        for action in ('UPDATE scene_local_checkpoints SET record_hash=\'changed\'',
                       'DELETE FROM scene_local_checkpoints'):
            with pytest.raises(sa.exc.DBAPIError,match='immutable'):
                with db.begin_nested(): db.execute(sa.text(action))
    with postgres.begin() as db:
        monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(db.connection())))
        with pytest.raises(RuntimeError,match='Cannot discard'):
            module.downgrade()
