"""Disposable PostgreSQL trigger coverage; no external model calls."""
import importlib.util
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from bookfactory import batch_disclosure, batch_source_guard
from test_postgres_integration import postgres  # noqa:F401
from test_semantic_source_guard_postgres import install, seed


def test_batch_writer_fence_blocks_source_and_config_until_known(postgres, monkeypatch):
    install(postgres, monkeypatch)
    ids, run_id = seed(postgres)
    path = Path(__file__).parents[1] / 'alembic' / 'versions' / '0076_batch_source_guard.py'
    spec = importlib.util.spec_from_file_location('bf_batch_guard_test', path)
    migration = importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    with postgres.begin() as db:
        conn = db.connection()
        # Metadata creates the tables but not migration triggers.
        conn.exec_driver_sql('DROP TABLE batch_writer_fence_releases')
        conn.exec_driver_sql('DROP TABLE batch_writer_fences')
        monkeypatch.setattr(migration, 'op', Operations(MigrationContext.configure(conn)))
        migration.upgrade()
    with postgres.begin() as db:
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
        with pytest.raises(sa.exc.DBAPIError):
            with db.begin_nested():
                db.execute(sa.text("UPDATE batch_writer_fences SET status='running' WHERE id=:id"),{'id':fence_id})
