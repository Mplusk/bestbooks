"""Disposable PostgreSQL migration check; no provider calls."""
import importlib.util
import os
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


def test_semantic_pair_release_migration_postgres(monkeypatch):
    address=os.getenv('BOOKFACTORY_TEST_POSTGRES')
    if not address: pytest.skip('Требуется отдельная тестовая PostgreSQL')
    schema='bf_semantic_release_'+uuid4().hex
    admin=sa.create_engine(address)
    with admin.begin() as conn: conn.execute(sa.schema.CreateSchema(schema))
    engine=sa.create_engine(address,connect_args={'options':'-csearch_path='+schema+',public'})
    try:
        path=Path(__file__).parents[1]/'alembic'/'versions'/'0072_semantic_pair_barrier.py'
        spec=importlib.util.spec_from_file_location('semantic_release_pg_migration',path)
        migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
        with engine.begin() as conn:
            conn.execute(sa.text('CREATE TABLE literature_projects (id VARCHAR(36) PRIMARY KEY)'))
            conn.execute(sa.text('CREATE TABLE semantic_pair_tasks (id VARCHAR(36) PRIMARY KEY)'))
            conn.execute(sa.text("INSERT INTO literature_projects VALUES ('project')"))
            conn.execute(sa.text("INSERT INTO semantic_pair_tasks VALUES ('task')"))
            monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
            migration.upgrade()
            conn.execute(sa.text("INSERT INTO semantic_pair_releases VALUES ('r','project','task',2,'confirmed',1)"))
            for statement in ('UPDATE semantic_pair_releases SET fence=3','DELETE FROM semantic_pair_releases'):
                with pytest.raises(sa.exc.DBAPIError,match='immutable'):
                    with conn.begin_nested(): conn.execute(sa.text(statement))
            with pytest.raises(RuntimeError,match='Cannot discard'): migration.downgrade()
    finally:
        engine.dispose()
        with admin.begin() as conn: conn.execute(sa.schema.DropSchema(schema,cascade=True))
        admin.dispose()
