"""The fact worker must not dispatch on an incomplete source-guard schema."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

from bookfactory import semantic_source_guard as guard


def test_guard_manifest_matches_versioned_migration():
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0073_semantic_source_guard.py'
    spec=importlib.util.spec_from_file_location('semantic_guard_v73',path)
    migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    assert set(migration.GUARD_TABLES)==guard.GUARD_TABLES
    assert all(tuple(migration._arguments(table))==guard.arguments(table) for table in guard.GUARD_TABLES)


def test_runtime_guard_fails_closed_on_missing_or_altered_trigger():
    class Rows:
        def __init__(self,rows): self.rows=rows
        def all(self): return self.rows
    class Session:
        def __init__(self,rows,isolation='read committed'): self.rows=rows; self.isolation=isolation
        def get_bind(self): return SimpleNamespace(dialect=SimpleNamespace(name='postgresql'))
        def scalar(self,_statement): return self.isolation
        def execute(self,_statement): return Rows(self.rows)
    rows=[(table,b''.join(arg.encode()+b'\0' for arg in guard.arguments(table)))
          for table in guard.GUARD_TABLES]
    assert guard.installed(Session(rows)) is True
    assert guard.installed(Session(rows[:-1])) is False
    assert guard.installed(Session(rows,isolation='repeatable read')) is False
    changed=list(rows); changed[0]=(changed[0][0],b'direct:incorrect\0')
    assert guard.installed(Session(changed)) is False


def test_runtime_guard_rejects_old_schema_before_dispatch(postgres,monkeypatch):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from bookfactory import jobs, semantic_pair_tasks
    from test_semantic_pair_postgres import build
    client,path,scene,task_id=build(postgres,monkeypatch)
    with postgres() as db:
        before=db.get(semantic_pair_tasks.SemanticPairTask,task_id).snapshot['before_revision_id']
    body={'before_revision_id':before,'after_revision_id':scene['revision_id'],
          'before_report_id':'report-a','after_report_id':'report-b'}
    monkeypatch.setattr(semantic_pair_tasks,'SEMANTIC_FACT_REVIEW_ENABLED',True)
    def forbidden(*_args,**_kwargs): raise AssertionError('The provider must not be called')
    monkeypatch.setattr(jobs,'call',forbidden)
    assert client.post(path+'/semantic-pair',headers={'Idempotency-Key':'missing-schema'},json=body).status_code==409
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0073_semantic_source_guard.py'
    spec=importlib.util.spec_from_file_location('semantic_guard_pg',path)
    migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    with postgres.begin() as db:
        assert guard.installed(db) is False
        conn=db.connection()
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
        migration.upgrade()
        assert guard.installed(db) is True
        # A non-owner runtime role needs only schema usage and table reads;
        # verification must not depend on migration-owner privileges.
        from uuid import uuid4
        role='bf_guard_reader_'+uuid4().hex
        schema=conn.exec_driver_sql('SELECT current_schema()').scalar_one()
        quoted=conn.dialect.identifier_preparer.quote_schema(schema)
        conn.exec_driver_sql(f'CREATE ROLE {role} NOLOGIN')
        conn.exec_driver_sql(f'GRANT USAGE ON SCHEMA {quoted} TO {role}')
        conn.exec_driver_sql(f'GRANT SELECT ON ALL TABLES IN SCHEMA {quoted} TO {role}')
        conn.exec_driver_sql(f'SET LOCAL ROLE {role}')
        assert guard.installed(db) is True
        conn.exec_driver_sql('RESET ROLE')
        conn.exec_driver_sql(f'DROP OWNED BY {role}')
        conn.exec_driver_sql(f'DROP ROLE {role}')
        conn.exec_driver_sql('DROP TRIGGER semantic_source_guard_literature_scenes ON literature_scenes')
        assert guard.installed(db) is False
    assert client.post(path+'/semantic-pair',headers={'Idempotency-Key':'missing-trigger'},json=body).status_code==409
    client.close()


from test_postgres_integration import postgres  # noqa:F401,E402
