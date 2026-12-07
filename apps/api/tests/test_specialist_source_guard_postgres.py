"""Disposable PostgreSQL guards; no real provider requests."""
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
from bookfactory import jobs, providers, specialist_source_guard as guard
from test_postgres_integration import postgres  # noqa:F401
from test_batch_source_guard_postgres import install_batch_guard
from test_semantic_source_guard_postgres import seed


def load():
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0079_specialist_source_guard.py'
    spec=importlib.util.spec_from_file_location('bf_specialist_guard_test',path)
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def install(postgres,monkeypatch):
    install_batch_guard(postgres,monkeypatch)
    module=load()
    with postgres.begin() as db:
        conn=db.connection()
        schema=conn.exec_driver_sql('SELECT current_schema()').scalar_one()
        q=conn.dialect.identifier_preparer.quote_schema(schema)
        versions=Path(__file__).parents[1]/'alembic'/'versions'
        for filename,function,trigger,table in (
            ('0061_scene_pipeline_intent.py','prevent_scene_pipeline_intent_mutation','scene_pipeline_intent_immutable','scene_pipeline_intents'),
            ('0062_scene_stage_evidence.py','prevent_scene_stage_evidence_mutation','scene_stage_evidence_immutable','scene_stage_evidence'),
            ('0078_scene_local_checkpoints.py','prevent_scene_local_checkpoint_mutation','scene_local_checkpoint_immutable','scene_local_checkpoints')):
            source=(versions/filename).read_text(encoding='utf-8')
            body=re.search(re.escape(function)+r'\(\) RETURNS trigger AS \$\$(.*?)\$\$',source,re.DOTALL).group(1)
            conn.exec_driver_sql(f'CREATE FUNCTION {q}.{function}() RETURNS trigger AS $body${body}$body$ LANGUAGE plpgsql')
            conn.exec_driver_sql(f'CREATE TRIGGER {trigger} BEFORE UPDATE OR DELETE ON {q}.{table} FOR EACH ROW EXECUTE FUNCTION {q}.{function}()')
        conn.exec_driver_sql('DROP TABLE specialist_source_fence_releases')
        conn.exec_driver_sql('DROP TABLE specialist_source_fences')
        monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(conn)))
        module.upgrade()
    monkeypatch.setattr(guard,'ENABLED',True)
    return module


def test_sqlite_downgrade_refuses_history(monkeypatch):
    module=load(); engine=sa.create_engine('sqlite://')
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql('CREATE TABLE literature_projects (id VARCHAR(36) PRIMARY KEY)')
            conn.exec_driver_sql('CREATE TABLE editorial_runs (id VARCHAR(36) PRIMARY KEY)')
            monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(conn)))
            module.upgrade()
            conn.exec_driver_sql("INSERT INTO specialist_source_fences VALUES ('f','p','r',1,'w','h','running')")
            with pytest.raises(RuntimeError,match='Cannot discard'): module.downgrade()
            conn.exec_driver_sql('DELETE FROM specialist_source_fences'); module.downgrade()
    finally: engine.dispose()


def test_archived_fence_rejects_missing_or_mismatched_history():
    import copy
    bundle={'project_id':'p','run_id':'r','fence':1,'entries':[{'id':'w','kind':'wire','data_hash':'h',
        'data':{'source_fence':{'method':'specialist-source-fence-v1','id':'f','run_id':'r','fence':1}}}],
        'source_fence_history':{'method':'specialist-source-fence-history-v1','id':'f','project_id':'p','run_id':'r',
         'fence':1,'wire_id':'w','wire_hash':'h','status':'unknown_remote_outcome',
         'release':{'id':'x','attestation':'Все процессы исполнителей остановлены и проверены вручную.'}}}
    guard.verify_archive(bundle)
    broken=copy.deepcopy(bundle); broken['source_fence_history']['wire_hash']='other'
    with pytest.raises(ValueError): guard.verify_archive(broken)
    broken=copy.deepcopy(bundle); del broken['source_fence_history']
    with pytest.raises(ValueError): guard.verify_archive(broken)


def test_fence_blocks_source_configuration_and_requires_attested_recovery(postgres,monkeypatch):
    module=install(postgres,monkeypatch); ids,run_id=seed(postgres)
    with postgres.begin() as db:
        connection=providers.Connection(id=str(uuid4()),provider='ollama',name='synthetic')
        db.add(connection); db.flush(); connection_id=connection.id
        run=db.get(jobs.Run,run_id); run.fence=1
    held=Event(); release=Event()
    def writer():
        with postgres.begin() as db:
            db.execute(sa.text("UPDATE literature_projects SET title='in progress' WHERE id=:id"),{'id':ids[0][0]})
            held.set(); assert release.wait(10)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future=pool.submit(writer)
        try:
            assert held.wait(10)
            with postgres.begin() as db: assert not guard.lock(db,ids[0][0])
        finally: release.set()
        future.result(timeout=10)
    fence_id=str(uuid4())
    with postgres.begin() as db:
        assert guard.installed(db) and guard.lock(db,ids[0][0])
        db.add(guard.SpecialistSourceFence(id=fence_id,project_id=ids[0][0],run_id=run_id,
                                         fence=1,wire_id='wire',wire_hash='hash',status='running'))
    with postgres.begin() as db:
        for sql,params in (("UPDATE literature_projects SET title='blocked' WHERE id=:id",{'id':ids[0][0]}),
                           ("UPDATE provider_connections SET generation=generation+1 WHERE id=:id",{'id':connection_id}),
                           ("DELETE FROM specialist_source_fences WHERE id=:id",{'id':fence_id})):
            with pytest.raises(sa.exc.DBAPIError):
                with db.begin_nested(): db.execute(sa.text(sql),params)
        db.execute(sa.text("UPDATE literature_projects SET title='other project' WHERE id=:id"),{'id':ids[1][0]})
        db.get(jobs.Run,run_id).status='unknown_remote_outcome'
    # Configuration routes fail predictably before their database triggers.
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from bookfactory.db import get_db
    app=FastAPI(); app.include_router(providers.router,prefix='/api/v1')
    def sessions():
        with postgres() as db: yield db
    app.dependency_overrides[get_db]=sessions
    with TestClient(app) as client:
        assert client.post(f'/api/v1/providers/{connection_id}/disable').status_code==409
        assert client.post(f'/api/v1/providers/{connection_id}/rotate',json={'api_key':'synthetic-secret'}).status_code==409
    monkeypatch.setattr(guard,'ENABLED',False)
    with postgres.begin() as db:
        assert not guard.installed(db) and guard.installed(db,require_enabled=False)
        row=db.get(guard.SpecialistSourceFence,fence_id); row.status='unknown_remote_outcome'; db.flush()
        with pytest.raises(ValueError): guard.attest_stopped(db,fence_id,'too short',True)
        result=guard.attest_stopped(db,fence_id,'Все процессы исполнителей остановлены и проверены вручную.',True)
        assert result.fence_id==fence_id
    with postgres.begin() as db:
        db.execute(sa.text("UPDATE literature_projects SET title='unblocked' WHERE id=:id"),{'id':ids[0][0]})
        assert db.get(jobs.Run,run_id).status=='unknown_remote_outcome'
        monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(db.connection())))
        with pytest.raises(RuntimeError,match='Cannot discard'): module.downgrade()


def test_migration_guard_readiness_detects_missing_trigger(postgres,monkeypatch):
    install(postgres,monkeypatch)
    with postgres.begin() as db:
        assert guard.installed(db)
        # Each trigger sees a different composite row type. Do not rely on
        # boolean short-circuiting to hide fields that the row does not have.
        import psycopg
        from bookfactory.semantic_source_guard import GUARD_TABLES
        schema=db.connection().exec_driver_sql('SELECT current_schema()').scalar_one()
        quote=db.get_bind().dialect.identifier_preparer.quote
        for table in sorted(GUARD_TABLES):
            nested=db.begin_nested()
            try:
                # PostgreSQL orders triggers by name. Temporarily remove the
                # two preceding source guards so this test reaches 0079.
                db.connection().exec_driver_sql(f'ALTER TABLE {quote(schema)}.{quote(table)} DISABLE TRIGGER {quote("batch_source_guard_"+table)}')
                db.connection().exec_driver_sql(f'ALTER TABLE {quote(schema)}.{quote(table)} DISABLE TRIGGER {quote("semantic_source_guard_"+table)}')
                db.connection().exec_driver_sql(f"INSERT INTO {quote(schema)}.{quote(table)} "
                    f"SELECT (jsonb_populate_record(NULL::{quote(schema)}.{quote(table)}, '{{}}'::jsonb)).*")
            except sa.exc.DBAPIError as exc:
                assert not isinstance(exc.orig,psycopg.errors.UndefinedColumn), (table,str(exc.orig))
            finally: nested.rollback()
        nested=db.begin_nested()
        db.connection().exec_driver_sql('DROP TRIGGER sp_cfg_provider_connections ON provider_connections')
        assert not guard.installed(db)
        nested.rollback()
        assert guard.installed(db)
        for trigger,table,function in (
            ('scene_pipeline_intent_immutable','scene_pipeline_intents','prevent_scene_pipeline_intent_mutation'),
            ('scene_stage_evidence_immutable','scene_stage_evidence','prevent_scene_stage_evidence_mutation'),
            ('scene_local_checkpoint_immutable','scene_local_checkpoints','prevent_scene_local_checkpoint_mutation')):
            nested=db.begin_nested()
            db.connection().exec_driver_sql(f'DROP TRIGGER {trigger} ON {table}')
            assert not guard.installed(db)
            nested.rollback()
            nested=db.begin_nested()
            db.connection().exec_driver_sql(f'CREATE OR REPLACE FUNCTION {function}() RETURNS trigger AS $$ BEGIN RETURN NEW; END $$ LANGUAGE plpgsql')
            assert not guard.installed(db)
            nested.rollback()
