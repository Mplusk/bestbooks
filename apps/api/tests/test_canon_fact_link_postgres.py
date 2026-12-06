"""PostgreSQL race around actual acceptance; reviews are synthetic test data."""

from concurrent.futures import ThreadPoolExecutor, TimeoutError
from threading import Event

from fastapi import HTTPException
from sqlalchemy import create_engine, select, text

from bookfactory import literature, jobs, lqe_independent, semantic_diff_guard
from bookfactory.branches import BranchHead, main_branch
from bookfactory.canon_fact_link import CanonFactLink
from test_postgres_integration import postgres  # noqa:F401


def test_link_migration_postgres_immutable_and_downgrade_guard(monkeypatch):
    import importlib.util
    import os
    from pathlib import Path
    from uuid import uuid4
    import pytest
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    address = os.getenv('BOOKFACTORY_TEST_POSTGRES')
    if not address:
        pytest.skip('Требуется отдельная тестовая PostgreSQL')
    schema = 'bf_link_' + uuid4().hex
    admin = create_engine(address)
    with admin.begin() as conn:
        conn.execute(sa.schema.CreateSchema(schema))
    engine = create_engine(address, connect_args={'options':'-csearch_path='+schema+',public'})
    try:
        path = Path(__file__).parents[1] / 'alembic' / 'versions' / '0065_canon_fact_revision_links.py'
        spec = importlib.util.spec_from_file_location('canon_link_pg_migration', path)
        migration = importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
        with engine.begin() as conn:
            for name in ('literature_projects','literature_scenes','literature_revisions','literature_validations'):
                conn.execute(text(f'CREATE TABLE {name} (id VARCHAR(36) PRIMARY KEY)'))
            for name, ids in [('literature_projects',['project']),('literature_scenes',['scene']),
                              ('literature_revisions',['before','after']),
                              ('literature_validations',['old-report','new-report'])]:
                for identifier in ids:
                    conn.execute(text(f'INSERT INTO {name}(id) VALUES (:id)'), {'id':identifier})
            monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
            migration.upgrade()
            conn.execute(text("INSERT INTO canon_fact_revision_links VALUES "
                "('id','project','scene','before','after','old-report','new-report','{}','hash')"))
            for statement in ("UPDATE canon_fact_revision_links SET evidence_sha256='changed'",
                              'DELETE FROM canon_fact_revision_links'):
                with pytest.raises(sa.exc.DBAPIError,match='immutable'):
                    with conn.begin_nested():
                        conn.execute(text(statement))
            with pytest.raises(RuntimeError,match='Cannot discard'):
                migration.downgrade()
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(sa.schema.DropSchema(schema,cascade=True))
        admin.dispose()


def test_link_waits_for_acceptance_and_reloads_previously_cached_scene(postgres, monkeypatch):
    with postgres() as db:
        project = literature.create_project(literature.ProjectCreate(title='Мир'), db)['id']
        book = literature.create_book(project, literature.BookCreate(title='Книга'), db)['id']
        scene = literature.create_scene(project, book,
            literature.SceneCreate(title='Сцена', text='Начало.'), db)
    with postgres.begin() as db:
        branch = main_branch(db, project)
        row = db.get(literature.Scene, scene['id'])
        row.accepted_revision_id = row.revision_id
        db.get(BranchHead, (branch.id, row.id)).accepted_revision_id = row.revision_id
    with postgres() as db:
        updated = literature.update_scene(project, scene['id'], literature.SceneUpdate(
            text='Начало!', expected_revision_id=scene['revision_id']), db)
    with postgres.begin() as db:
        source = jobs.scene_context(db, project, scene['id'])
        report = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene['id'],
            revision_id=updated['revision_id'], status='PASS', issues=[], coverage={
                'kind':'final_validation','branch_id':None,'not_run':[],'canon_fact_ids':[],
                'base_canon_head_id':None,'source_manifest_hash':literature.manifest_hash(source)})
        db.add(report); db.flush(); report_id = report.id
    locked, release, started = Event(), Event(), Event()
    monkeypatch.setattr(literature, 'require_current_scene_review_method', lambda *_: None)
    def wait_inside_acceptance(*_args, **_kwargs):
        locked.set()
        assert release.wait(10)
    monkeypatch.setattr(lqe_independent, 'require_latest_for_acceptance', wait_inside_acceptance)

    def accept():
        with postgres() as db:
            return literature.accept_scene(project, scene['id'], literature.Accept(
                expected_revision_id=updated['revision_id'], check_id=report_id,
                expected_canon_head_id=None), db)

    def record():
        with postgres() as db:
            assert db.get(literature.Scene,scene['id']).accepted_revision_id == scene['revision_id']
            started.set()
            try:
                semantic_diff_guard.record_fact_correspondence(project, scene['id'], scene['revision_id'],
                    updated['revision_id'], 'old-report', report_id, db)
            except HTTPException as exc:
                return exc.status_code, exc.detail
            return 201, 'unexpected success'

    with ThreadPoolExecutor(max_workers=2) as pool:
        accepted = pool.submit(accept)
        assert locked.wait(10)
        saved = pool.submit(record)
        assert started.wait(10)
        try:
            saved.result(timeout=0.3)
            raise AssertionError('recording must wait for the acceptance project lock')
        except TimeoutError:
            pass
        finally:
            release.set()
        accepted.result(timeout=10)
        status, detail = saved.result(timeout=10)
    assert status == 409 and 'Исходная ревизия больше не принята' in detail
    with postgres() as db:
        assert db.get(literature.Scene,scene['id']).accepted_revision_id == updated['revision_id']
        assert db.scalars(select(CanonFactLink)).all() == []
