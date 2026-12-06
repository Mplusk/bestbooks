"""PostgreSQL race around actual acceptance; reviews are synthetic test data."""

from concurrent.futures import ThreadPoolExecutor, TimeoutError
from threading import Event

from fastapi import HTTPException
from sqlalchemy import select

from bookfactory import literature, jobs, lqe_independent, semantic_diff_guard
from bookfactory.branches import BranchHead, main_branch
from bookfactory.canon_fact_link import CanonFactLink
from test_postgres_integration import postgres  # noqa:F401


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
