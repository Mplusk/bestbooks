"""Lock-order tests use disposable databases and never call providers."""
from concurrent.futures import ThreadPoolExecutor
import pytest
from sqlalchemy import select, text

from bookfactory import jobs, literature, semantic_guard_bundle as evidence
from test_postgres_integration import postgres  # noqa:F401


def test_disabled_capture_never_touches_session(monkeypatch):
    monkeypatch.setattr(evidence, 'RECORDING_ENABLED', False)
    class NoDatabase:
        def __getattribute__(self, _): raise AssertionError('unexpected database access')
    assert evidence.record_if_available(NoDatabase(), object(), 'report') is False


def seed(factory):
    with factory() as db:
        project = literature.create_project(literature.ProjectCreate(title='Тест'),db)['id']
        book = literature.create_book(project,literature.BookCreate(title='Книга'),db)['id']
        scene = literature.create_scene(project,book,literature.SceneCreate(title='Сцена',text='Тест.'),db)
    with factory.begin() as db:
        run = jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='review',
                       body_hash='x'*64,status='running',source={},routing={},steps=[])
        db.add(run); db.flush()
        return project,run.id


def test_optional_capture_failure_rolls_back_only_evidence(tmp_path,monkeypatch):
    from sqlalchemy.orm import sessionmaker
    from bookfactory.history import ArchiveHistory
    from test_restore_original_ids import client_for
    client,engine=client_for(tmp_path/'optional-capture.db')
    factory=sessionmaker(engine,expire_on_commit=False)
    try:
        project,run_id=seed(factory)
        monkeypatch.setattr(evidence,'RECORDING_ENABLED',True)
        def fail(db,run,report_id):
            db.add(ArchiveHistory(project_id=project,kind='semantic_guard',data={}))
            db.flush()
            raise ValueError('synthetic evidence failure')
        monkeypatch.setattr(evidence,'record_current',fail)
        with factory.begin() as db:
            run=db.get(jobs.Run,run_id); run.status='succeeded'
            with pytest.raises(ValueError,match='synthetic evidence failure'):
                evidence.record_if_available(db,run,'report')
        with factory() as db:
            assert db.get(jobs.Run,run_id).status == 'succeeded'
            assert db.scalar(select(ArchiveHistory.id).where(ArchiveHistory.kind=='semantic_guard')) is None
    finally:
        client.close(); engine.dispose()


@pytest.mark.parametrize('busy', ['project', 'run'])
def test_optional_capture_skips_busy_rows_before_flushing(postgres,monkeypatch,busy):
    project,run_id=seed(postgres)
    monkeypatch.setattr(evidence,'RECORDING_ENABLED',True)
    calls=[]
    monkeypatch.setattr(evidence,'record_current',lambda *args: calls.append('capture'))
    def worker():
        with postgres() as db:
            db.execute(text("SET LOCAL lock_timeout = '2s'"))
            db.execute(text("SET LOCAL statement_timeout = '4s'"))
            run=db.get(jobs.Run,run_id)
            run.status='succeeded'
            result=evidence.record_if_available(db,run,'report')
            # SQLAlchemy clears dirty state when begin_nested autoflushes. The
            # failed try-lock must leave this ordinary change unflushed.
            assert run in db.dirty
            if busy == 'project':
                # Finalization does not depend on capturing optional evidence.
                db.commit()
            else:
                # Another transaction owns Run; never wait to write it.
                db.rollback()
            return result
    with ThreadPoolExecutor(1) as pool:
        with postgres.begin() as holder:
            model, key = (literature.Project,project) if busy == 'project' else (jobs.Run,run_id)
            assert holder.scalar(select(model).where(model.id == key).with_for_update())
            assert pool.submit(worker).result(timeout=5) is False
    assert calls == []
    with postgres() as db:
        assert db.get(jobs.Run,run_id).status == ('succeeded' if busy == 'project' else 'running')
