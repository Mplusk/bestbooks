"""Database-level immutability for inert evidence, including direct SQL."""
import importlib.util
from pathlib import Path
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from bookfactory import literature, main  # noqa:F401 register models
from bookfactory.db import Base
from bookfactory.history import ArchiveHistory
from test_postgres_integration import postgres  # noqa:F401


def migration(monkeypatch, connection):
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0060_semantic_guard_evidence.py'
    spec=importlib.util.spec_from_file_location('semantic_guard_evidence_migration',path)
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(connection)))
    return module


def exercise(engine, monkeypatch):
    with engine.begin() as connection:
        module=migration(monkeypatch,connection)
        module.upgrade()
    factory=sessionmaker(engine,expire_on_commit=False)
    with factory.begin() as db:
        project=literature.Project(id=literature.uid(),title='Тест',description='',status='active')
        db.add(project); db.flush()
        db.add(ArchiveHistory(id=literature.uid(),project_id=project.id,kind='semantic_guard',data={}))
    for sql in ("UPDATE archive_history SET kind='run' WHERE kind='semantic_guard'",
                "DELETE FROM archive_history WHERE kind='semantic_guard'"):
        with pytest.raises(DBAPIError):
            with engine.begin() as connection: connection.execute(text(sql))
    with engine.begin() as connection:
        monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(connection)))
        with pytest.raises(RuntimeError,match='Cannot discard'):
            module.downgrade()


def test_sqlite_trigger(monkeypatch):
    engine=create_engine('sqlite://')
    try:
        Base.metadata.create_all(engine)
        exercise(engine,monkeypatch)
    finally: engine.dispose()


def test_postgresql_trigger(postgres,monkeypatch):
    exercise(postgres.kw['bind'],monkeypatch)


def test_postgresql_missing_local_table_never_touches_other_schema(postgres,monkeypatch):
    from uuid import uuid4
    engine=postgres.kw['bind']
    local='bf_guard_local_' + uuid4().hex
    other='bf_guard_other_' + uuid4().hex
    # Both names are generated internally and used only in this test database.
    try:
        with engine.begin() as c:
            c.execute(text(f'CREATE SCHEMA "{local}"'))
            c.execute(text(f'CREATE SCHEMA "{other}"'))
            c.execute(text(f'CREATE TABLE "{other}".archive_history (kind text)'))
            c.execute(text(f"INSERT INTO \"{other}\".archive_history VALUES ('other-row')"))
            c.execute(text(f'''CREATE FUNCTION "{other}".prevent_semantic_guard_mutation() RETURNS trigger AS $$
                BEGIN RETURN OLD; END; $$ LANGUAGE plpgsql'''))
            c.execute(text(f'''CREATE TRIGGER semantic_guard_immutable BEFORE DELETE ON "{other}".archive_history
                FOR EACH ROW EXECUTE FUNCTION "{other}".prevent_semantic_guard_mutation()'''))
        for operation in ('upgrade','downgrade'):
            with pytest.raises(DBAPIError):
                with engine.begin() as c:
                    c.execute(text(f'SET LOCAL search_path TO "{local}", "{other}", public'))
                    getattr(migration(monkeypatch,c),operation)()
        with engine.begin() as c:
            assert c.scalar(text(f'SELECT count(*) FROM "{other}".archive_history')) == 1
            trigger=c.scalar(text('''SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
                JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=:schema
                AND c.relname='archive_history' AND t.tgname='semantic_guard_immutable' AND NOT t.tgisinternal'''),
                {'schema':other})
            assert trigger == 1
    finally:
        with engine.begin() as c:
            c.execute(text(f'DROP SCHEMA IF EXISTS "{local}" CASCADE'))
            c.execute(text(f'DROP SCHEMA IF EXISTS "{other}" CASCADE'))
