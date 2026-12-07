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


def test_runtime_image_contains_all_verified_migration_bodies():
    # Docker's test image inherits the runtime image, so CI exercises the same
    # files that an API or worker needs before permitting network dispatch.
    bodies=guard.expected_function_bodies('public')
    assert set(bodies)=={'semantic_source_write_guard','protect_semantic_pair_frozen_input',
                         'protect_semantic_pair_release'}
    assert all(body.strip() for body in bodies.values())


def test_runtime_guard_fails_closed_on_missing_or_altered_trigger():
    class Rows:
        def __init__(self,rows): self.rows=rows
        def all(self): return self.rows
    class Session:
        def __init__(self,rows,isolation='read committed',fk=True,immutable=True,alter_body=False):
            self.rows=rows; self.isolation=isolation; self.fk=fk; self.immutable=immutable; self.alter_body=alter_body
        def get_bind(self): return SimpleNamespace(dialect=SimpleNamespace(name='postgresql',
            identifier_preparer=SimpleNamespace(quote_schema=lambda value:value)))
        def scalar(self,statement):
            query=str(statement)
            return self.isolation if query.startswith('SHOW ') else ('public' if 'SELECT current_schema()' in query else self.fk)
        def execute(self,statement):
            query=str(statement)
            if 'FROM pg_catalog.pg_proc AS p' in query:
                bodies=guard.expected_function_bodies('public')
                if self.alter_body: bodies={**bodies,'semantic_source_write_guard':'BEGIN RETURN NEW; END;'}
                return Rows([(name,body,['search_path=pg_catalog'] if name=='semantic_source_write_guard' else None,False)
                             for name,body in bodies.items()])
            if "t.tgname IN ('semantic_pair_frozen_input'" in query:
                entries=[('semantic_pair_frozen_input','semantic_pair_tasks','protect_semantic_pair_frozen_input',19,b''),
                         ('semantic_pair_release_immutable','semantic_pair_releases','protect_semantic_pair_release',27,b'')]
                return Rows(entries if self.immutable else entries[:-1])
            return Rows(self.rows)
    rows=[(table,b''.join(arg.encode()+b'\0' for arg in guard.arguments(table)))
          for table in guard.GUARD_TABLES]
    assert guard.installed(Session(rows)) is True
    assert guard.installed(Session(rows[:-1])) is False
    assert guard.installed(Session(rows,isolation='repeatable read')) is False
    assert guard.installed(Session(rows,fk=False)) is False
    assert guard.installed(Session(rows,immutable=False)) is False
    assert guard.installed(Session(rows,alter_body=True)) is False
    changed=list(rows); changed[0]=(changed[0][0],b'direct:incorrect\0')
    assert guard.installed(Session(changed)) is False


def test_runtime_guard_rejects_old_schema_before_dispatch(postgres,monkeypatch):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from bookfactory import jobs, semantic_pair_tasks
    from test_semantic_pair_postgres import build
    original_barrier=semantic_pair_tasks.fact_review_barrier_supported
    client,route,scene,task_id=build(postgres,monkeypatch)
    monkeypatch.setattr(semantic_pair_tasks,'fact_review_barrier_supported',original_barrier)
    with postgres() as db:
        before=db.get(semantic_pair_tasks.SemanticPairTask,task_id).snapshot['before_revision_id']
    body={'before_revision_id':before,'after_revision_id':scene['revision_id'],
          'before_report_id':'report-a','after_report_id':'report-b'}
    monkeypatch.setattr(semantic_pair_tasks,'SEMANTIC_FACT_REVIEW_ENABLED',True)
    def forbidden(*_args,**_kwargs): raise AssertionError('The provider must not be called')
    monkeypatch.setattr(jobs,'call',forbidden)
    assert client.post(route+'/semantic-pair',headers={'Idempotency-Key':'missing-schema'},json=body).status_code==409
    migration_path=Path(__file__).parents[1]/'alembic'/'versions'/'0073_semantic_source_guard.py'
    spec=importlib.util.spec_from_file_location('semantic_guard_pg',migration_path)
    migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    with postgres.begin() as db:
        assert guard.installed(db) is False
        conn=db.connection()
        from test_semantic_source_guard_postgres import install_baseline_guards
        install_baseline_guards(conn)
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
        fk=conn.exec_driver_sql("""SELECT con.conname FROM pg_constraint con
            JOIN pg_class child ON child.oid=con.conrelid
            JOIN pg_namespace n ON n.oid=child.relnamespace
            WHERE n.nspname=current_schema() AND child.relname='retrieval_vectors'
              AND con.contype='f' AND con.confdeltype='c'""").scalar_one()
        quoted_fk=conn.dialect.identifier_preparer.quote(fk)
        conn.exec_driver_sql(f'ALTER TABLE retrieval_vectors DROP CONSTRAINT {quoted_fk}')
        assert guard.installed(db) is False
        conn.exec_driver_sql(f'ALTER TABLE retrieval_vectors ADD CONSTRAINT {quoted_fk} FOREIGN KEY (chunk_id) REFERENCES retrieval_chunks(id) ON DELETE CASCADE')
        assert guard.installed(db) is True
        conn.exec_driver_sql('DROP TRIGGER semantic_pair_frozen_input ON semantic_pair_tasks')
        assert guard.installed(db) is False
    assert client.post(route+'/semantic-pair',headers={'Idempotency-Key':'missing-frozen'},json=body).status_code==409
    with postgres.begin() as db:
        conn=db.connection()
        conn.exec_driver_sql('CREATE TRIGGER semantic_pair_frozen_input BEFORE UPDATE ON semantic_pair_tasks FOR EACH ROW EXECUTE FUNCTION protect_semantic_pair_frozen_input()')
        assert guard.installed(db) is True
        conn.exec_driver_sql('DROP TRIGGER semantic_pair_release_immutable ON semantic_pair_releases')
        assert guard.installed(db) is False
    assert client.post(route+'/semantic-pair',headers={'Idempotency-Key':'missing-release'},json=body).status_code==409
    with postgres.begin() as db:
        conn=db.connection()
        conn.exec_driver_sql('CREATE TRIGGER semantic_pair_release_immutable BEFORE UPDATE OR DELETE ON semantic_pair_releases FOR EACH ROW EXECUTE FUNCTION protect_semantic_pair_release()')
        assert guard.installed(db) is True
        schema=conn.exec_driver_sql('SELECT current_schema()').scalar_one()
        quoted=conn.dialect.identifier_preparer.quote_schema(schema)
    bodies=guard.expected_function_bodies(quoted)
    for function in ('protect_semantic_pair_frozen_input','protect_semantic_pair_release'):
        with postgres.begin() as db:
            conn=db.connection()
            conn.exec_driver_sql(f'CREATE OR REPLACE FUNCTION {quoted}.{function}() RETURNS trigger AS $$ BEGIN RETURN NEW; END; $$ LANGUAGE plpgsql')
            assert guard.installed(db) is False
        assert client.post(route+'/semantic-pair',headers={'Idempotency-Key':'fake-'+function},json=body).status_code==409
        with postgres.begin() as db:
            conn=db.connection()
            conn.exec_driver_sql(f'CREATE OR REPLACE FUNCTION {quoted}.{function}() RETURNS trigger AS $body${bodies[function]}$body$ LANGUAGE plpgsql')
            assert guard.installed(db) is True
    with postgres.begin() as db:
        conn=db.connection()
        schema=conn.exec_driver_sql('SELECT current_schema()').scalar_one()
        quoted=conn.dialect.identifier_preparer.quote_schema(schema)
        conn.exec_driver_sql(f'CREATE OR REPLACE FUNCTION {quoted}.semantic_source_write_guard() RETURNS trigger AS $$ BEGIN RETURN NEW; END; $$ LANGUAGE plpgsql SET search_path = pg_catalog')
        assert guard.installed(db) is False
    assert client.post(route+'/semantic-pair',headers={'Idempotency-Key':'fake-function'},json=body).status_code==409
    with postgres.begin() as db:
        conn=db.connection()
        conn.exec_driver_sql(migration.function_ddl(quoted).replace('CREATE FUNCTION','CREATE OR REPLACE FUNCTION',1))
        assert guard.installed(db) is True
        conn.exec_driver_sql('DROP TRIGGER semantic_source_guard_literature_scenes ON literature_scenes')
        assert guard.installed(db) is False
    assert client.post(route+'/semantic-pair',headers={'Idempotency-Key':'missing-trigger'},json=body).status_code==409
    client.close()


from test_postgres_integration import postgres  # noqa:F401,E402
