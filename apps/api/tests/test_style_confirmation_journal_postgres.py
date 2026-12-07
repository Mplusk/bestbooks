"""Disposable PostgreSQL journal/fence tests; no provider/model calls."""
import importlib.util
from pathlib import Path
from uuid import uuid4
import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from bookfactory import jobs, literature, style_confirmation_journal as journal
from test_postgres_integration import postgres  # noqa:F401
from test_semantic_source_guard_postgres import seed
from test_specialist_source_guard_postgres import install as install_specialist


def load():
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0081_style_confirmation_journal.py'
    spec=importlib.util.spec_from_file_location('bf_style_confirmation_test',path)
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def install(postgres,monkeypatch):
    install_specialist(postgres,monkeypatch)
    migration=load()
    with postgres.begin() as db:
        conn=db.connection()
        conn.exec_driver_sql('DROP TABLE style_confirmation_releases')
        conn.exec_driver_sql('DROP TABLE style_confirmation_evidence')
        conn.exec_driver_sql('DROP TABLE style_confirmation_tasks')
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
        migration.upgrade()
    return migration


def task(db,project,scene,run):
    obj=journal.StyleConfirmationTask(id=str(uuid4()),project_id=project,scene_id=scene,run_id=run,
        style_step_hash='a'*64,input={'method':'synthetic'},input_hash='b'*64,status='queued',fence=0)
    db.add(obj); db.flush(); return obj


def test_postgres_immutable_evidence_and_safe_unknown_release(postgres,monkeypatch):
    migration=install(postgres,monkeypatch); ids,run=seed(postgres)
    with postgres.begin() as db:
        assert journal.installed(db,require_enabled=False)
        obj=task(db,ids[0][0],ids[0][2],run); task_id=obj.id
        obj.status='running'; obj.fence=1; db.flush()
    with postgres.begin() as db:
        with pytest.raises(sa.exc.DBAPIError,match='guard active'):
            with db.begin_nested():
                db.execute(sa.text("UPDATE literature_projects SET title='changed' WHERE id=:id"),{'id':ids[0][0]})
        with pytest.raises(sa.exc.DBAPIError,match='Invalid style confirmation evidence|Missing predecessor'):
            with db.begin_nested():
                db.add(journal.StyleConfirmationEvidence(id=str(uuid4()),task_id=task_id,kind='dispatch',data={},data_hash='c'*64)); db.flush()
        for kind in ('plan','dispatch','wire','raw','result'):
            db.add(journal.StyleConfirmationEvidence(id=str(uuid4()),task_id=task_id,kind=kind,data={'kind':kind},data_hash='c'*64)); db.flush()
        with pytest.raises(sa.exc.DBAPIError,match='immutable'):
            with db.begin_nested(): db.execute(sa.text("UPDATE style_confirmation_evidence SET data_hash='tampered' WHERE task_id=:id"),{'id':task_id})
        obj=db.get(journal.StyleConfirmationTask,task_id); obj.status='unknown_remote_outcome'; db.flush()
    with postgres.begin() as db:
        with pytest.raises(sa.exc.DBAPIError,match='guard active'):
            with db.begin_nested(): db.execute(sa.text("UPDATE literature_projects SET title='blocked' WHERE id=:id"),{'id':ids[0][0]})
        db.add(journal.StyleConfirmationRelease(id=str(uuid4()),task_id=task_id,attestation='Исполнители остановлены, повторная отправка отключена.')); db.flush()
        db.execute(sa.text("UPDATE literature_projects SET title='unblocked' WHERE id=:id"),{'id':ids[0][0]})
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(db.connection())))
        with pytest.raises(RuntimeError,match='Cannot discard'): migration.downgrade()


def test_claim_cannot_race_with_existing_source_write(postgres,monkeypatch):
    install(postgres,monkeypatch); ids,run=seed(postgres)
    with postgres.begin() as db:
        obj=task(db,ids[0][0],ids[0][2],run); task_id=obj.id
    with postgres() as writer:
        writer.execute(sa.text("UPDATE literature_projects SET title='held' WHERE id=:id"),{'id':ids[0][0]})
        with postgres() as claimant:
            claimant.execute(sa.text("SET LOCAL lock_timeout='2s'"))
            with pytest.raises(sa.exc.DBAPIError,match='busy|lock timeout'):
                claimant.execute(sa.text("UPDATE style_confirmation_tasks SET status='running',fence=1 WHERE id=:id"),{'id':task_id})
            claimant.rollback()
        writer.rollback()
    with postgres.begin() as db:
        assert db.get(journal.StyleConfirmationTask,task_id).status=='queued'
