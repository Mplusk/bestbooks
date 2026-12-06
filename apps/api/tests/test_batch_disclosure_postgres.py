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
