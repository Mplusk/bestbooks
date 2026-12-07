"""Disposable PostgreSQL trigger coverage; no external model calls."""
import importlib.util
import re
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from bookfactory import batch_disclosure, batch_source_guard, providers
from test_postgres_integration import postgres  # noqa:F401
from test_semantic_source_guard_postgres import install, seed


def test_sqlite_migration_never_discards_writer_history(monkeypatch):
    path=Path(__file__).parents[1] / 'alembic' / 'versions' / '0076_batch_source_guard.py'
    spec=importlib.util.spec_from_file_location('bf_batch_guard_sqlite',path)
    migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    engine=sa.create_engine('sqlite://')
    with engine.begin() as conn:
        conn.exec_driver_sql('CREATE TABLE literature_projects (id VARCHAR(36) PRIMARY KEY)')
        conn.exec_driver_sql('CREATE TABLE editorial_runs (id VARCHAR(36) PRIMARY KEY)')
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
        migration.upgrade()
        conn.exec_driver_sql("INSERT INTO batch_writer_fences(id,project_id,run_id,fence,status) VALUES ('f','p','r',1,'running')")
        with pytest.raises(RuntimeError,match='Cannot discard'):
            migration.downgrade()
        conn.exec_driver_sql('DELETE FROM batch_writer_fences')
        migration.downgrade()
    engine.dispose()


def install_batch_guard(postgres, monkeypatch):
    install(postgres, monkeypatch)
    path = Path(__file__).parents[1] / 'alembic' / 'versions' / '0076_batch_source_guard.py'
    spec = importlib.util.spec_from_file_location('bf_batch_guard_test', path)
    migration = importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    with postgres.begin() as db:
        conn = db.connection()
        schema=conn.exec_driver_sql('SELECT current_schema()').scalar_one()
        q=conn.dialect.identifier_preparer.quote_schema(schema)
        for filename,function,trigger,table in (
            ('0067_batch_disclosure_intents.py','protect_batch_disclosure_intent','batch_disclosure_intent_immutable','batch_disclosure_intents'),
            ('0069_batch_disclosure_results.py','protect_batch_disclosure_result','batch_disclosure_result_immutable','batch_disclosure_results'),
            ('0070_batch_disclosure_dispatch.py','protect_batch_disclosure_wire','batch_disclosure_wire_immutable','batch_disclosure_wires'),
            ('0071_batch_disclosure_releases.py','protect_batch_disclosure_release','batch_disclosure_release_immutable','batch_disclosure_releases'),
        ):
            source=(path.parent/filename).read_text(encoding='utf-8')
            body=re.search(re.escape(function)+r'\(\) RETURNS trigger AS \$\$(.*?)\$\$',source,re.DOTALL).group(1)
            conn.exec_driver_sql(f'CREATE FUNCTION {q}.{function}() RETURNS trigger AS $body${body}$body$ LANGUAGE plpgsql')
            conn.exec_driver_sql(f'CREATE TRIGGER {trigger} BEFORE UPDATE OR DELETE ON {q}.{table} FOR EACH ROW EXECUTE FUNCTION {q}.{function}()')
        # Metadata creates the tables but not migration triggers.
        conn.exec_driver_sql('DROP TABLE batch_writer_fence_releases')
        conn.exec_driver_sql('DROP TABLE batch_writer_fences')
        monkeypatch.setattr(migration, 'op', Operations(MigrationContext.configure(conn)))
        migration.upgrade()


def test_downgrade_fails_closed_for_concurrent_writer_fence(postgres, monkeypatch):
    install_batch_guard(postgres, monkeypatch)
    ids, run_id = seed(postgres)
    path = Path(__file__).parents[1] / 'alembic' / 'versions' / '0076_batch_source_guard.py'
    spec = importlib.util.spec_from_file_location('batch_guard_downgrade_race', path)
    migration = importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    fence_id = str(uuid4())
    with postgres() as writer:
        writer.add(batch_disclosure.BatchWriterFence(id=fence_id, project_id=ids[0][0],
                   run_id=run_id, fence=1, status='running'))
        writer.flush()  # The uncommitted insertion holds a table lock.
        with postgres() as rollback:
            monkeypatch.setattr(migration, 'op', Operations(MigrationContext.configure(rollback.connection())))
            with pytest.raises(sa.exc.OperationalError, match='lock'):
                migration.downgrade()
            rollback.rollback()
        writer.commit()
    with postgres.begin() as rollback:
        monkeypatch.setattr(migration, 'op', Operations(MigrationContext.configure(rollback.connection())))
        with pytest.raises(RuntimeError, match='Cannot remove'):
            migration.downgrade()
        assert rollback.get(batch_disclosure.BatchWriterFence, fence_id) is not None
        assert batch_source_guard.installed(rollback)


def test_batch_writer_fence_blocks_source_and_config_until_known(postgres, monkeypatch):
    install_batch_guard(postgres, monkeypatch)
    # Execute the real row trigger against each guarded table, including empty
    # tables. Other expected constraint/parent failures are harmless here;
    # accessing a column absent from that table is always a migration bug.
    from bookfactory.semantic_source_guard import GUARD_TABLES
    import psycopg
    with postgres.begin() as db:
        schema=db.connection().exec_driver_sql('SELECT current_schema()').scalar_one()
        quote=db.get_bind().dialect.identifier_preparer.quote
        qschema=quote(schema)
        for table in sorted(GUARD_TABLES):
            qtable=quote(table)
            nested=db.begin_nested()
            try:
                db.connection().exec_driver_sql(
                    f"INSERT INTO {qschema}.{qtable} SELECT (jsonb_populate_record(NULL::{qschema}.{qtable}, '{{}}'::jsonb)).*")
            except sa.exc.DBAPIError as exc:
                assert not isinstance(exc.orig,psycopg.errors.UndefinedColumn), (table,str(exc.orig))
            finally:
                nested.rollback()
    ids, run_id = seed(postgres)
    with postgres.begin() as db:
        connection=providers.Connection(id=str(uuid4()),provider='ollama',name='synthetic')
        db.add(connection); db.flush(); connection_id=connection.id
    held=Event(); release=Event()
    def concurrent_source_update():
        with postgres.begin() as db:
            db.execute(sa.text('UPDATE literature_projects SET title=:x WHERE id=:id'),
                       {'x':'concurrent','id':ids[0][0]})
            held.set()
            assert release.wait(20)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(concurrent_source_update)
        try:
            assert held.wait(20)
            with postgres.begin() as db:
                # The claim must not wait or race with a source transaction.
                assert not batch_source_guard.lock(db, ids[0][0])
        finally:
            release.set()
        future.result(timeout=20)
    held=Event(); release=Event()
    def concurrent_configuration_update():
        with postgres.begin() as db:
            db.execute(sa.text('UPDATE provider_connections SET generation=generation+1 WHERE id=:id'),
                       {'id':connection_id})
            held.set()
            assert release.wait(20)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(concurrent_configuration_update)
        try:
            assert held.wait(20)
            with postgres.begin() as db:
                assert not batch_source_guard.lock(db, ids[0][0])
        finally:
            release.set()
        future.result(timeout=20)
    with postgres.begin() as db:
        assert batch_source_guard.installed(db)
        schema=db.connection().exec_driver_sql('SELECT current_schema()').scalar_one()
        q=db.get_bind().dialect.identifier_preparer.quote_schema(schema)
        for trigger,table in (
            ('batch_disclosure_intent_immutable','batch_disclosure_intents'),
            ('batch_disclosure_result_immutable','batch_disclosure_results'),
            ('batch_disclosure_wire_immutable','batch_disclosure_wires'),
            ('batch_disclosure_release_immutable','batch_disclosure_releases'),
            ('batch_writer_fences_immutable','batch_writer_fences'),
            ('batch_writer_fence_releases_immutable','batch_writer_fence_releases'),
        ):
            nested=db.begin_nested()
            db.connection().exec_driver_sql(f'DROP TRIGGER {trigger} ON {q}.{table}')
            assert not batch_source_guard.installed(db)
            nested.rollback()
        for function in ('batch_source_write_guard','batch_config_write_guard','batch_writer_evidence_guard',
                         'protect_batch_disclosure_intent','protect_batch_disclosure_result',
                         'protect_batch_disclosure_wire','protect_batch_disclosure_release'):
            nested=db.begin_nested()
            db.connection().exec_driver_sql(f'CREATE OR REPLACE FUNCTION {q}.{function}() RETURNS trigger AS $$ BEGIN RETURN NEW; END $$ LANGUAGE plpgsql')
            assert not batch_source_guard.installed(db)
            nested.rollback()
        assert batch_source_guard.installed(db)
        assert batch_source_guard.lock(db, ids[0][0])
        row=batch_disclosure.BatchWriterFence(id=str(uuid4()),project_id=ids[0][0],
                                             run_id=run_id,fence=1,status='running')
        db.add(row); db.flush(); fence_id=row.id
    with postgres.begin() as db:
        with pytest.raises(sa.exc.DBAPIError):
            with db.begin_nested():
                db.execute(sa.text('UPDATE literature_projects SET title=:x WHERE id=:id'),
                           {'x':'blocked','id':ids[0][0]})
        with pytest.raises(sa.exc.DBAPIError):
            with db.begin_nested():
                db.execute(sa.text('UPDATE provider_connections SET generation=generation+1 WHERE id=:id'),
                           {'id':connection_id})
        # An unrelated project is unaffected.
        db.execute(sa.text('UPDATE literature_projects SET title=:x WHERE id=:id'),
                   {'x':'allowed','id':ids[1][0]})
        with pytest.raises(sa.exc.DBAPIError):
            with db.begin_nested():
                db.execute(sa.text('DELETE FROM batch_writer_fences WHERE id=:id'),{'id':fence_id})
    with postgres.begin() as db:
        assert batch_source_guard.lock(db, ids[0][0])
        row=db.get(batch_disclosure.BatchWriterFence,fence_id); row.status='completed'; db.flush()
        db.execute(sa.text('UPDATE literature_projects SET title=:x WHERE id=:id'),
                   {'x':'allowed','id':ids[0][0]})
        db.execute(sa.text('UPDATE provider_connections SET generation=generation+1 WHERE id=:id'),
                   {'id':connection_id})
        from bookfactory import jobs
        db.get(jobs.Run,run_id).fence=2
        with pytest.raises(sa.exc.DBAPIError):
            with db.begin_nested():
                db.execute(sa.text("UPDATE batch_writer_fences SET status='running' WHERE id=:id"),{'id':fence_id})
    with postgres.begin() as db:
        assert batch_source_guard.lock(db, ids[0][0])
        lost=batch_disclosure.BatchWriterFence(id=str(uuid4()),project_id=ids[0][0],run_id=run_id,
                                              fence=2,status='running')
        db.add(lost); db.flush(); lost_id=lost.id
        lost.status='unknown_remote_outcome'; db.flush()
    with postgres.begin() as db:
        with pytest.raises(sa.exc.DBAPIError):
            with db.begin_nested():
                db.execute(sa.text('UPDATE literature_projects SET title=:x WHERE id=:id'),
                           {'x':'blocked-unknown','id':ids[0][0]})
        # A separately recorded explicit attestation releases the barrier; it
        # does not certify the lost response or cause a retry.
        from bookfactory import jobs
        run=db.get(jobs.Run,run_id)
        run.status='unknown_remote_outcome'; run.fence=3; db.flush()
        with pytest.raises(ValueError):
            batch_disclosure.attest_stopped_writer(db,lost_id,'Operator verified the external worker is permanently stopped.',False)
        batch_disclosure.attest_stopped_writer(db,lost_id,
            'Operator verified the external worker is permanently stopped.',True)
        db.execute(sa.text('UPDATE literature_projects SET title=:x WHERE id=:id'),
                   {'x':'released','id':ids[0][0]})
        assert run.status=='unknown_remote_outcome'
