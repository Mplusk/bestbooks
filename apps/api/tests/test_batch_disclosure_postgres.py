"""PostgreSQL migration test, no provider or model transport involved."""

import importlib.util
import os
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


def test_batch_disclosure_intent_postgres_immutability_and_downgrade(monkeypatch):
    address = os.getenv('BOOKFACTORY_TEST_POSTGRES')
    if not address:
        pytest.skip('Требуется отдельная тестовая PostgreSQL')
    schema = 'bf_batch_disc_' + uuid4().hex
    admin = sa.create_engine(address)
    with admin.begin() as conn:
        conn.execute(sa.schema.CreateSchema(schema))
    engine = sa.create_engine(address, connect_args={'options':'-csearch_path='+schema+',public'})
    try:
        path = Path(__file__).parents[1]/'alembic'/'versions'/'0067_batch_disclosure_intents.py'
        spec = importlib.util.spec_from_file_location('batch_disclosure_pg_migration', path)
        migration = importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
        with engine.begin() as conn:
            conn.execute(sa.text('CREATE TABLE literature_projects (id VARCHAR(36) PRIMARY KEY)'))
            conn.execute(sa.text('CREATE TABLE editorial_runs (id VARCHAR(36) PRIMARY KEY)'))
            conn.execute(sa.text("INSERT INTO literature_projects VALUES ('project')"))
            conn.execute(sa.text("INSERT INTO editorial_runs VALUES ('run'), ('prior')"))
            monkeypatch.setattr(migration, 'op', Operations(MigrationContext.configure(conn)))
            migration.upgrade()
            conn.execute(sa.text("INSERT INTO batch_disclosure_intents VALUES "
                                 "('intent','project','run','prior','{}','hash')"))
            for statement in ("UPDATE batch_disclosure_intents SET snapshot_sha256='changed'",
                              'DELETE FROM batch_disclosure_intents'):
                with pytest.raises(sa.exc.DBAPIError, match='immutable'):
                    with conn.begin_nested(): conn.execute(sa.text(statement))
            with pytest.raises(RuntimeError, match='Cannot discard'):
                migration.downgrade()
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(sa.schema.DropSchema(schema, cascade=True))
        admin.dispose()


def test_batch_disclosure_result_postgres_immutability_and_downgrade(monkeypatch):
    address = os.getenv('BOOKFACTORY_TEST_POSTGRES')
    if not address:
        pytest.skip('Требуется отдельная тестовая PostgreSQL')
    schema = 'bf_batch_result_' + uuid4().hex
    admin = sa.create_engine(address)
    with admin.begin() as conn: conn.execute(sa.schema.CreateSchema(schema))
    engine = sa.create_engine(address, connect_args={'options':'-csearch_path='+schema+',public'})
    try:
        path = Path(__file__).parents[1]/'alembic'/'versions'/'0069_batch_disclosure_results.py'
        spec = importlib.util.spec_from_file_location('batch_result_pg_migration', path)
        migration = importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
        with engine.begin() as conn:
            conn.execute(sa.text('CREATE TABLE literature_projects (id VARCHAR(36) PRIMARY KEY)'))
            conn.execute(sa.text('CREATE TABLE batch_disclosure_intents (id VARCHAR(36) PRIMARY KEY)'))
            conn.execute(sa.text("INSERT INTO literature_projects VALUES ('project')"))
            conn.execute(sa.text("INSERT INTO batch_disclosure_intents VALUES ('intent')"))
            monkeypatch.setattr(migration, 'op', Operations(MigrationContext.configure(conn)))
            migration.upgrade()
            conn.execute(sa.text("INSERT INTO batch_disclosure_results VALUES "
                                 "('result','project','intent',1,'{}','hash')"))
            for statement in ("UPDATE batch_disclosure_results SET result_sha256='changed'",
                              'DELETE FROM batch_disclosure_results'):
                with pytest.raises(sa.exc.DBAPIError, match='immutable'):
                    with conn.begin_nested(): conn.execute(sa.text(statement))
            with pytest.raises(RuntimeError, match='Cannot discard'):
                migration.downgrade()
    finally:
        engine.dispose()
        with admin.begin() as conn: conn.execute(sa.schema.DropSchema(schema, cascade=True))
        admin.dispose()


def test_batch_dispatch_concurrent_claim_and_late_receipt(postgres, monkeypatch):
    """Two DB sessions, synthetic transport, no model API call."""
    import json
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from sqlalchemy import select
    from bookfactory import batch_disclosure, jobs, literature
    from test_postgres_integration import postgres as _postgres  # noqa:F401

    monkeypatch.setattr(batch_disclosure,'WORKER_AVAILABLE',True)
    monkeypatch.setattr(batch_disclosure,'assert_current',lambda *_: True)
    with postgres() as db:
        project = literature.create_project(literature.ProjectCreate(title='Тест'),db)['id']
        book = literature.create_book(project,literature.BookCreate(title='Книга'),db)['id']
        scene = literature.create_scene(project,book,literature.SceneCreate(title='Сцена',text=''),db)
    from test_batch_disclosure import sample
    snap,_ = sample()
    with postgres.begin() as db:
        old=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='write',
                     body_hash='a'*64,status='succeeded',source={},routing={},steps=[])
        run=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='write',
                     body_hash='b'*64,status='queued',stage=0,source={},routing={},steps=[])
        db.add_all([old,run]); db.flush()
        intent=batch_disclosure.BatchDisclosureIntent(id=literature.uid(),project_id=project,run_id=run.id,
            source_run_id=old.id,snapshot=snap,snapshot_sha256=literature.manifest_hash(snap))
        db.add(intent); db.flush()
        task=batch_disclosure.BatchDisclosureTask(id=literature.uid(),project_id=project,intent_id=intent.id,
            status='queued',ordinal=1,fence=0,lease=0)
        db.add(task); db.flush(); task_id=task.id
    locked,release = Event(),Event()
    def first():
        with postgres.begin() as db:
            work=batch_disclosure.claim(db,task_id,100)
            locked.set(); assert release.wait(10)
            return work
    def second():
        assert locked.wait(10)
        with postgres.begin() as db:
            return batch_disclosure.claim(db,task_id,100)
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            a=pool.submit(first); b=pool.submit(second)
            assert b.result(timeout=10) is None
            release.set(); work=a.result(timeout=10)
    finally:
        release.set()
    assert work and work['ordinal']==1
    with postgres.begin() as db:
        task=db.get(batch_disclosure.BatchDisclosureTask,task_id)
        assert batch_disclosure.expire(task,1000); db.flush()
        result={'transport':'test','output':{'status':'PASS','sections':[]}}
        batch_disclosure.finish(db,task_id,work['fence'],result=result,raw_response=json.dumps(result['output']))
        assert task.status=='unknown_remote_outcome'
        assert len(db.scalars(select(batch_disclosure.BatchDisclosureWire).where(
            batch_disclosure.BatchDisclosureWire.task_id==task_id)).all()) == 2
        assert db.scalar(select(batch_disclosure.BatchDisclosureResult.id)) is None


def test_batch_dispatch_postgres_migration_is_immutable(monkeypatch):
    address=os.getenv('BOOKFACTORY_TEST_POSTGRES')
    if not address: pytest.skip('Требуется отдельная тестовая PostgreSQL')
    schema='bf_batch_wire_'+uuid4().hex; admin=sa.create_engine(address)
    with admin.begin() as conn: conn.execute(sa.schema.CreateSchema(schema))
    engine=sa.create_engine(address,connect_args={'options':'-csearch_path='+schema+',public'})
    try:
        path=Path(__file__).parents[1]/'alembic'/'versions'/'0070_batch_disclosure_dispatch.py'
        spec=importlib.util.spec_from_file_location('batch_wire_pg_migration',path)
        migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
        with engine.begin() as conn:
            conn.execute(sa.text('CREATE TABLE literature_projects (id VARCHAR(36) PRIMARY KEY)'))
            conn.execute(sa.text('CREATE TABLE batch_disclosure_intents (id VARCHAR(36) PRIMARY KEY)'))
            conn.execute(sa.text("INSERT INTO literature_projects VALUES ('project')"))
            conn.execute(sa.text("INSERT INTO batch_disclosure_intents VALUES ('intent')"))
            monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
            migration.upgrade()
            conn.execute(sa.text("INSERT INTO batch_disclosure_tasks VALUES ('task','project','intent','running',1,1,100,NULL)"))
            conn.execute(sa.text("INSERT INTO batch_disclosure_wires VALUES ('wire','project','task',1,1,'dispatch','{}','hash')"))
            for statement in ("UPDATE batch_disclosure_wires SET data_sha256='changed'",'DELETE FROM batch_disclosure_wires'):
                with pytest.raises(sa.exc.DBAPIError,match='immutable'):
                    with conn.begin_nested(): conn.execute(sa.text(statement))
            with pytest.raises(RuntimeError,match='Cannot discard'):
                migration.downgrade()
    finally:
        engine.dispose()
        with admin.begin() as conn: conn.execute(sa.schema.DropSchema(schema,cascade=True))
        admin.dispose()


from test_postgres_integration import postgres  # noqa:F401,E402
