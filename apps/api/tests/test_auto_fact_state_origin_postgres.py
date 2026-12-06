"""PostgreSQL migration and immutability; synthetic data, no model requests."""
import importlib.util
from pathlib import Path
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from bookfactory import branches, literature, auto_fact_state_origin as origin
from test_chapter_audit_ledger_postgres import build
from test_postgres_integration import postgres  # noqa:F401


def test_postgres_migration_blocks_origin_and_marker_changes(postgres,monkeypatch):
    client,project,work=build(postgres); engine=postgres.kw['bind']
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0066_auto_fact_state_origins.py'
    spec=importlib.util.spec_from_file_location('state_origin_pg_migration',path)
    migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    try:
        with engine.begin() as conn:
            schema=conn.exec_driver_sql('SELECT current_schema()').scalar_one()
            q=conn.dialect.identifier_preparer.quote_schema(schema)
            conn.execute(text(f'DROP TABLE {q}.auto_fact_state_origins'))
            conn.execute(text(f'ALTER TABLE {q}.literature_canon_commits DROP COLUMN auto_state_fact_ids'))
            monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
            migration.upgrade()
        book=client.post(f'/api/v1/projects/{project}/books',json={'title':'Synthetic'}).json()['id']
        scene=client.post(f'/api/v1/projects/{project}/books/{book}/scenes',json={'title':'S','text':'Synthetic'}).json()
        with postgres.begin() as db:
            branch=branches.main_branch(db,project)
            fact=literature.Fact(id=literature.uid(),project_id=project,subject='x',predicate='location',value='y',
                status='proposal',source_revision_id=scene['revision_id'])
            report=literature.Validation(id=literature.uid(),project_id=project,scene_id=scene['id'],
                revision_id=scene['revision_id'],status='PASS',coverage={},issues=[])
            db.add_all([fact,report]); db.flush()
            commit=branches.CanonCommit(id=literature.uid(),project_id=project,branch_id=branch.id,
                scene_id=scene['id'],revision_id=scene['revision_id'],validation_id=report.id,
                snapshot={},fact_ids=[fact.id],auto_state_fact_ids=[fact.id])
            db.add(commit); db.flush()
            row=origin.AutoFactStateOrigin(id=literature.uid(),project_id=project,fact_id=fact.id,
                commit_id=commit.id,validation_id=report.id,audit_id=work['id'],snapshot={},snapshot_sha256='x'*64)
            db.add(row); db.flush(); commit_id=commit.id; origin_id=row.id
        for statement,params in ((f'UPDATE {q}.literature_canon_commits SET auto_state_fact_ids=NULL WHERE id=:id',{'id':commit_id}),
                                 (f'DELETE FROM {q}.auto_fact_state_origins WHERE id=:id',{'id':origin_id})):
            with pytest.raises(DBAPIError):
                with engine.begin() as conn: conn.execute(text(statement),params)
        with engine.begin() as conn:
            monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
            with pytest.raises(RuntimeError,match='Cannot discard'): migration.downgrade()
    finally:
        client.close()
