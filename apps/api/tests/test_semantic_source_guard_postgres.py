"""Disposable PostgreSQL trigger checks; no provider/model calls."""
import importlib.util
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from bookfactory import jobs, literature, semantic_pair_tasks
from test_postgres_integration import postgres  # noqa:F401


def load_migration():
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0073_semantic_source_guard.py'
    spec=importlib.util.spec_from_file_location('semantic_source_guard_migration',path)
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def test_source_guard_tables_and_sqlite_noop(monkeypatch):
    from bookfactory.db import Base
    migration=load_migration()
    assert len(set(migration.GUARD_TABLES))==len(migration.GUARD_TABLES)
    assert all(len('semantic_source_guard_'+table)<=63 for table in migration.GUARD_TABLES)
    assert {'literature_projects','literature_revisions','literature_branch_heads',
            'retrieval_vectors','editorial_runs'} <= set(migration.GUARD_TABLES)
    assert 'semantic_pair_tasks' not in migration.GUARD_TABLES
    assert not (set(migration.GUARD_TABLES)-set(Base.metadata.tables))
    for table in migration.GUARD_TABLES:
        for argument in migration._arguments(table):
            name=argument.split(':',1)[1]
            assert name in Base.metadata.tables[table].columns
            assert Base.metadata.tables[table].c[name].nullable is False
    engine=sa.create_engine('sqlite://')
    try:
        with engine.begin() as conn:
            monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
            migration.upgrade(); migration.downgrade()
    finally: engine.dispose()


def install(postgres,monkeypatch):
    migration=load_migration()
    with postgres.begin() as db:
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(db.connection())))
        migration.upgrade()
    return migration


def seed(postgres):
    with postgres.begin() as db:
        ids=[]
        for i in range(2):
            project=literature.Project(id=str(uuid4()),title='Проект '+str(i)); db.add(project); db.flush()
            book=literature.Book(id=str(uuid4()),project_id=project.id,title='Книга'); db.add(book); db.flush()
            scene=literature.Scene(id=str(uuid4()),project_id=project.id,book_id=book.id,title='Сцена'); db.add(scene); db.flush()
            ids.append((project.id,book.id,scene.id))
        run=jobs.Run(id=str(uuid4()),project_id=ids[0][0],scene_id=ids[0][2],kind='review',
                     body_hash='hash',status='running',source={},routing={},steps=[])
        db.add(run); db.flush(); run_id=run.id
    return ids,run_id


def test_semantic_project_guard_and_heartbeat(postgres,monkeypatch):
    install(postgres,monkeypatch); ids,run_id=seed(postgres)
    with postgres.begin() as db:
        db.execute(sa.text('UPDATE literature_projects SET title=:title WHERE id=:id'),{'title':'До вызова','id':ids[0][0]})
        task=semantic_pair_tasks.SemanticPairTask(id=str(uuid4()),project_id=ids[0][0],scene_id=ids[0][2],
            request_key='fact',body_hash='hash',status='running',
            snapshot={'project_id':ids[0][0],'scene_id':ids[0][2],'fact_review_source':{}},routes={},configuration={},
            attempts=[],result=None,error=None,created_at=1,due=0,lease=99,fence=1)
        db.add(task); db.flush(); task_id=task.id
    with postgres.begin() as db:
        db.execute(sa.text('UPDATE literature_projects SET title=:title WHERE id=:id'),{'title':'Другой проект','id':ids[1][0]})
        db.execute(sa.text('UPDATE editorial_runs SET lease=200,due=201 WHERE id=:id'),{'id':run_id})
        with pytest.raises(sa.exc.DBAPIError,match='Semantic source guard active'):
            with db.begin_nested(): db.execute(sa.text('UPDATE literature_projects SET title=:title WHERE id=:id'),{'title':'Заблокировано','id':ids[0][0]})
        with pytest.raises(sa.exc.DBAPIError,match='Semantic source guard active'):
            with db.begin_nested(): db.execute(sa.text('UPDATE editorial_runs SET status=\'cancelled\' WHERE id=:id'),{'id':run_id})
        # Check both OLD and NEW project scopes, not just the destination.
        with pytest.raises(sa.exc.DBAPIError,match='Semantic source guard active'):
            with db.begin_nested(): db.execute(sa.text('UPDATE literature_scenes SET project_id=:p, book_id=:b WHERE id=:id'),
                {'p':ids[1][0],'b':ids[1][1],'id':ids[0][2]})
        with pytest.raises(sa.exc.DBAPIError,match='Semantic source guard active'):
            with db.begin_nested(): db.execute(sa.text('UPDATE literature_scenes SET project_id=:p, book_id=:b WHERE id=:id'),
                {'p':ids[0][0],'b':ids[0][1],'id':ids[1][2]})
    with postgres.begin() as db:
        task=db.get(semantic_pair_tasks.SemanticPairTask,task_id)
        task.status='unknown_remote_outcome'; task.fence=2
    with postgres.begin() as db:
        with pytest.raises(sa.exc.DBAPIError,match='Semantic source guard active'):
            with db.begin_nested(): db.execute(sa.text('UPDATE literature_projects SET title=\'blocked\' WHERE id=:id'),{'id':ids[0][0]})
        semantic_pair_tasks.attest_stopped_worker(db,task_id,'Проверены и остановлены все старые процессы воркеров',True)
    with postgres.begin() as db:
        db.execute(sa.text('UPDATE literature_projects SET title=\'released\' WHERE id=:id'),{'id':ids[0][0]})
        assert db.get(semantic_pair_tasks.SemanticPairTask,task_id).status=='unknown_remote_outcome'


def test_semantic_guard_fails_closed_for_unknown_parent_and_isolation(postgres,monkeypatch):
    install(postgres,monkeypatch); ids,_=seed(postgres)
    with postgres.begin() as db:
        with pytest.raises(sa.exc.DBAPIError,match='unknown parent'):
            with db.begin_nested():
                db.execute(sa.text("INSERT INTO literature_revisions (id,scene_id,text,sha256,source,created_at) VALUES ('missing','not-a-scene','x','hash','human',now())"))
    engine=postgres.kw['bind']
    with engine.connect().execution_options(isolation_level='REPEATABLE READ') as conn:
        with pytest.raises(sa.exc.DBAPIError,match='READ COMMITTED'):
            conn.execute(sa.text('UPDATE literature_projects SET title=\'blocked\' WHERE id=:id'),{'id':ids[0][0]})


def test_exclusive_claim_prevents_concurrent_project_mutation(postgres,monkeypatch):
    install(postgres,monkeypatch); ids,_=seed(postgres)
    with postgres.begin() as holder:
        holder.execute(sa.text("SELECT pg_advisory_xact_lock(hashtextextended('bookfactory:semantic-source:'||:id,0))"),{'id':ids[0][0]})
        with postgres.begin() as writer:
            with pytest.raises(sa.exc.DBAPIError,match='Semantic source guard busy'):
                with writer.begin_nested():
                    writer.execute(sa.text('UPDATE literature_projects SET title=\'blocked\' WHERE id=:id'),{'id':ids[0][0]})
            # A different project's shared lock remains independent.
            writer.execute(sa.text('UPDATE literature_projects SET title=\'allowed\' WHERE id=:id'),{'id':ids[1][0]})


def test_shared_writers_coexist_and_exclusive_claim_fails_fast(postgres,monkeypatch):
    install(postgres,monkeypatch); ids,_=seed(postgres)
    with postgres.begin() as writer_a:
        writer_a.execute(sa.text('UPDATE literature_scenes SET title=\'one\' WHERE id=:id'),{'id':ids[0][2]})
        with postgres.begin() as writer_b:
            writer_b.execute(sa.text('UPDATE literature_projects SET title=\'two\' WHERE id=:id'),{'id':ids[0][0]})
            with postgres.begin() as claim:
                available=claim.scalar(sa.text("SELECT pg_try_advisory_xact_lock(hashtextextended('bookfactory:semantic-source:'||:id,0))"),{'id':ids[0][0]})
                assert available is False


def test_guarded_chunk_cascade_is_fail_closed_until_verified(postgres,monkeypatch,record_property):
    """Exercise the vector FK cascade without permitting an unsafe bypass."""
    from bookfactory import branches, retrieval
    migration=install(postgres,monkeypatch); ids,_=seed(postgres)
    assert 'retrieval_chunks' in migration.BUILD_ID and 'retrieval_vectors' in migration.CHUNK_ID
    with postgres.begin() as db:
        branch=branches.Branch(id=str(uuid4()),project_id=ids[0][0],title='Ветка'); db.add(branch); db.flush()
        rev=literature.Revision(id=str(uuid4()),scene_id=ids[0][2],text='Текст',sha256=literature.digest('Текст'))
        db.add(rev); db.flush()
        build=retrieval.IndexBuild(id=str(uuid4()),project_id=ids[0][0],branch_id=branch.id,binding={},snapshot={})
        db.add(build); db.flush()
        chunk=retrieval.Chunk(id=str(uuid4()),build_id=build.id,scene_id=ids[0][2],revision_id=rev.id,start_offset=0,content='Текст')
        db.add(chunk); db.flush(); chunk_id=chunk.id
        db.execute(sa.text('INSERT INTO retrieval_vectors (chunk_id,embedding) VALUES (:id,CAST(:vector AS vector))'),
                   {'id':chunk_id,'vector':'[0.5]'})
        task=semantic_pair_tasks.SemanticPairTask(id=str(uuid4()),project_id=ids[0][0],scene_id=ids[0][2],
            request_key='fact',body_hash='hash',status='running',
            snapshot={'project_id':ids[0][0],'scene_id':ids[0][2],'fact_review_source':{}},routes={},configuration={},
            attempts=[],result=None,error=None,created_at=1,due=0,lease=99,fence=1)
        db.add(task); db.flush(); task_id=task.id
    with postgres.begin() as db:
        with pytest.raises(sa.exc.DBAPIError,match='Semantic source guard active'):
            with db.begin_nested(): db.execute(sa.text('DELETE FROM retrieval_chunks WHERE id=:id'),{'id':chunk_id})
        assert db.get(retrieval.Chunk,chunk_id) is not None
        db.get(semantic_pair_tasks.SemanticPairTask,task_id).status='succeeded'
    with postgres.begin() as db:
        try:
            with db.begin_nested(): db.execute(sa.text('DELETE FROM retrieval_chunks WHERE id=:id'),{'id':chunk_id})
        except sa.exc.DBAPIError as exc:
            assert 'unknown parent' in str(exc)
            assert db.get(retrieval.Chunk,chunk_id) is not None
            record_property('cascade','fail-closed due to missing parent')
        else:
            record_property('cascade','success')
