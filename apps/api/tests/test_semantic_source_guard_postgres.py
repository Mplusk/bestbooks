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
    assert {'stage_attempt_plans','stage_attempt_dispatches','stage_checkpoints',
            'stage_reuse_intents','stage_reuse_chain_intents','stage_reuse_decisions'} <= set(migration.PROJECT_ID)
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
        install_baseline_guards(db.connection())
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(db.connection())))
        migration.upgrade()
    return migration


def install_baseline_guards(conn):
    """create_all omits migration DDL; install the real versioned bodies."""
    from bookfactory.semantic_source_guard import expected_function_bodies
    schema=conn.exec_driver_sql('SELECT current_schema()').scalar_one()
    q=conn.dialect.identifier_preparer.quote_schema(schema)
    bodies=expected_function_bodies(q)
    for name in ('protect_semantic_pair_frozen_input','protect_semantic_pair_release'):
        conn.exec_driver_sql(f'CREATE FUNCTION {q}.{name}() RETURNS trigger AS $body${bodies[name]}$body$ LANGUAGE plpgsql')
    conn.exec_driver_sql(f'CREATE TRIGGER semantic_pair_frozen_input BEFORE UPDATE ON {q}.semantic_pair_tasks FOR EACH ROW EXECUTE FUNCTION {q}.protect_semantic_pair_frozen_input()')
    conn.exec_driver_sql(f'CREATE TRIGGER semantic_pair_release_immutable BEFORE UPDATE OR DELETE ON {q}.semantic_pair_releases FOR EACH ROW EXECUTE FUNCTION {q}.protect_semantic_pair_release()')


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
        db.execute(sa.text('UPDATE semantic_pair_tasks SET lease=200 WHERE id=:id'),{'id':task_id})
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


def test_ordinary_create_edit_restore_and_delete(postgres,monkeypatch):
    install(postgres,monkeypatch)
    with postgres() as db:
        project=literature.create_project(literature.ProjectCreate(title='Обычный проект'),db)['id']
        book=literature.create_book(project,literature.BookCreate(title='Книга'),db)['id']
        scene=literature.create_scene(project,book,literature.SceneCreate(title='Сцена',text='Первый текст'),db)
        changed=literature.update_scene(project,scene['id'],literature.SceneUpdate(text='Новый текст',
            expected_revision_id=scene['revision_id']),db)
        restored=literature.restore_revision(project,scene['id'],literature.Restore(revision_id=scene['revision_id'],
            expected_revision_id=changed['revision_id']),db)
        assert restored['revision_id'] != changed['revision_id']
        assert db.get(literature.Revision,restored['revision_id']).text == 'Первый текст'
        fact=literature.Fact(id=str(uuid4()),project_id=project,subject='Кот',predicate='живет',value='дом')
        db.add(fact); db.commit(); db.delete(fact); db.commit()
        literature.archive_project(project,db); literature.unarchive_project(project,db)


def test_ordinary_http_archive_restore_branch_and_jobs_with_triggers(postgres,monkeypatch):
    """Use ordinary HTTP routes on a real isolated PG schema after 0073."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from bookfactory.db import get_db
    install(postgres,monkeypatch)
    app=FastAPI()
    app.include_router(literature.router,prefix='/api/v1')
    app.include_router(jobs.router,prefix='/api/v1')
    def override():
        with postgres() as db: yield db
    app.dependency_overrides[get_db]=override
    with TestClient(app) as client:
        result=client.post('/api/v1/projects',json={'title':'Обычный проект'})
        assert result.status_code==201,result.text
        project=result.json()['id']; base=f'/api/v1/projects/{project}'
        result=client.post(base+'/books',json={'title':'Книга'})
        assert result.status_code==201,result.text
        book=result.json()['id']
        result=client.post(base+f'/books/{book}/scenes',json={'title':'Сцена','text':'Начало'})
        assert result.status_code==201,result.text
        scene=result.json(); path=base+'/scenes/'+scene['id']
        result=client.put(path,json={'text':'Продолжение','expected_revision_id':scene['revision_id']})
        assert result.status_code==200,result.text
        revision=result.json()['revision_id']
        result=client.post(path+'/restore',json={'revision_id':scene['revision_id'],'expected_revision_id':revision})
        assert result.status_code==200,result.text
        result=client.post(base+'/facts',json={'subject':'Кот','predicate':'живет','value':'дом'})
        assert result.status_code==201,result.text
        result=client.post(base+'/branches',json={'title':'Черновик'})
        assert result.status_code==201,result.text
        exported=client.get(base+'/archive-export?include_evidence=true')
        assert exported.status_code==200,exported.text
        # Evidence-bearing archives require original IDs and an empty target.
        # Use a second isolated PostgreSQL schema with the same 0073 triggers.
        import os
        from sqlalchemy.orm import sessionmaker
        from bookfactory.db import Base
        schema='bf_guard_restore_'+uuid4().hex
        address=os.environ['BOOKFACTORY_TEST_POSTGRES']
        admin=sa.create_engine(address)
        with admin.begin() as conn: conn.execute(sa.schema.CreateSchema(schema))
        target=sa.create_engine(address,connect_args={'options':'-csearch_path='+schema+',public'})
        try:
            with target.begin() as conn: Base.metadata.create_all(conn,checkfirst=False)
            target_factory=sessionmaker(target,expire_on_commit=False)
            install(target_factory,monkeypatch)
            target_app=FastAPI(); target_app.include_router(literature.router,prefix='/api/v1')
            def target_db():
                with target_factory() as db: yield db
            target_app.dependency_overrides[get_db]=target_db
            with TestClient(target_app) as restored_client:
                restored=restored_client.post('/api/v1/archives/import?preserve_ids=true',
                    files={'file':('project.zip',exported.content,'application/zip')})
                assert restored.status_code==201,restored.text
                assert restored.json()['id']==project and restored.json()['identifiers_preserved'] is True
        finally:
            target.dispose()
            with admin.begin() as conn: conn.execute(sa.schema.DropSchema(schema,cascade=True))
            admin.dispose()
        with postgres.begin() as db:
            run=jobs.Run(id=str(uuid4()),project_id=project,scene_id=scene['id'],kind='review',
                body_hash='synthetic',status='queued',source={'project_id':project,'scene_id':scene['id'],
                'scene_title':'Сцена','scene_revision_id':revision},routing={'sequence':['extractor']},steps=[])
            db.add(run); run_id=run.id
        result=client.post(f'/api/v1/jobs/{run_id}/cancel')
        assert result.status_code==200 and result.json()['status']=='cancelled',result.text
        for action in ('archive','unarchive'):
            result=client.post(base+'/'+action)
            assert result.status_code==200,result.text


def test_http_edit_and_archive_return_safe_busy_message(postgres,monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.exc import DBAPIError
    from bookfactory.db import get_db
    from bookfactory.main import semantic_source_write_error
    install(postgres,monkeypatch); ids,_=seed(postgres)
    with postgres.begin() as db:
        db.add(semantic_pair_tasks.SemanticPairTask(id=str(uuid4()),project_id=ids[0][0],scene_id=ids[0][2],
            request_key='http-guard',body_hash='hash',status='running',
            snapshot={'project_id':ids[0][0],'scene_id':ids[0][2],'fact_review_source':{}},routes={},configuration={},
            attempts=[],result=None,error=None,created_at=1,due=0,lease=99,fence=1))
    app=FastAPI(); app.include_router(literature.router,prefix='/api/v1')
    app.add_exception_handler(DBAPIError,semantic_source_write_error)
    def override():
        with postgres() as db: yield db
    app.dependency_overrides[get_db]=override
    with TestClient(app) as client:
        base='/api/v1/projects/'+ids[0][0]
        for result in (client.patch(base,json={'title':'Изменение'}),client.post(base+'/archive')):
            assert result.status_code==409,result.text
            assert 'семантической проверки' in result.json()['detail']
            assert 'semantic_source_write_guard' not in result.text


def test_ordinary_writers_on_different_projects_do_not_block(postgres,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    install(postgres,monkeypatch); ids,_=seed(postgres); together=Barrier(2,timeout=10)
    def update(index):
        with postgres.begin() as db:
            db.execute(sa.text('UPDATE literature_projects SET title=:title WHERE id=:id'),
                       {'title':'Независимая запись','id':ids[index][0]})
            together.wait()
    with ThreadPoolExecutor(2) as pool:
        futures=[pool.submit(update,i) for i in range(2)]
        for future in futures: future.result(timeout=15)


def test_runtime_role_can_write_but_cannot_bypass_active_guard(postgres,monkeypatch):
    install(postgres,monkeypatch); ids,_=seed(postgres)
    role='bf_guard_'+uuid4().hex[:16]
    engine=postgres.kw['bind']; quote=engine.dialect.identifier_preparer.quote
    with engine.begin() as conn:
        schema=conn.execute(sa.text('SELECT current_schema()')).scalar_one()
        conn.exec_driver_sql(f'CREATE ROLE {quote(role)} NOLOGIN')
        conn.exec_driver_sql(f'GRANT USAGE ON SCHEMA {quote(schema)} TO {quote(role)}')
        conn.exec_driver_sql(f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {quote(schema)} TO {quote(role)}')
        conn.exec_driver_sql(f'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA {quote(schema)} TO {quote(role)}')
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL ROLE {quote(role)}')
            conn.execute(sa.text('UPDATE literature_projects SET title=\'runtime\' WHERE id=:id'),{'id':ids[0][0]})
        with postgres.begin() as db:
            task=semantic_pair_tasks.SemanticPairTask(id=str(uuid4()),project_id=ids[0][0],scene_id=ids[0][2],
                request_key='role',body_hash='hash',status='running',
                snapshot={'project_id':ids[0][0],'scene_id':ids[0][2],'fact_review_source':{}},routes={},configuration={},
                attempts=[],result=None,error=None,created_at=1,due=0,lease=99,fence=1)
            db.add(task)
        with engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL ROLE {quote(role)}')
            with pytest.raises(sa.exc.DBAPIError,match='Semantic source guard active'):
                with conn.begin_nested():
                    conn.execute(sa.text('UPDATE literature_projects SET title=\'blocked\' WHERE id=:id'),{'id':ids[0][0]})
            with pytest.raises(sa.exc.DBAPIError):
                with conn.begin_nested():
                    conn.exec_driver_sql(f'ALTER TABLE {quote(schema)}.literature_projects DISABLE TRIGGER semantic_source_guard_literature_projects')
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f'DROP OWNED BY {quote(role)}')
            conn.exec_driver_sql(f'DROP ROLE {quote(role)}')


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


def test_queued_fact_claim_is_redispatched_after_writer_commits(postgres,monkeypatch):
    from bookfactory import dispatcher
    install(postgres,monkeypatch); ids,run_id=seed(postgres)
    with postgres.begin() as db:
        db.get(jobs.Run,run_id).status='succeeded'
        task=semantic_pair_tasks.SemanticPairTask(id=str(uuid4()),project_id=ids[0][0],scene_id=ids[0][2],
            request_key='retry-claim',body_hash='hash',status='queued',
            snapshot={'project_id':ids[0][0],'scene_id':ids[0][2],'fact_review_source':{},
                      'source_guard_version':'semantic-source-guard-v1'},routes={},configuration={},
            attempts=[],result=None,error=None,created_at=1,due=0,lease=0,fence=0)
        db.add(task); task_id=task.id
    monkeypatch.setattr(semantic_pair_tasks,'SEMANTIC_FACT_REVIEW_ENABLED',True)
    monkeypatch.setattr(semantic_pair_tasks,'SessionLocal',postgres)
    monkeypatch.setattr(dispatcher,'SessionLocal',postgres)
    monkeypatch.setattr(jobs,'call',lambda *_a,**_k:pytest.fail('A blocked claim must not call a model'))
    scheduled=[]
    monkeypatch.setattr(semantic_pair_tasks.execute,'apply_async',lambda **kw:scheduled.append(kw['args'][0]))
    clock=[1000]
    monkeypatch.setattr(dispatcher,'now',lambda:clock[0])
    with postgres.begin() as writer:
        # A guarded writer holds the shared source lock until this transaction commits.
        writer.execute(sa.text('UPDATE literature_scenes SET title=\'Writer in flight\' WHERE id=:id'),{'id':ids[0][2]})
        dispatcher.dispatch()
        assert scheduled==[task_id]
        semantic_pair_tasks.execute.run(task_id)
        with postgres() as db:
            task=db.get(semantic_pair_tasks.SemanticPairTask,task_id)
            assert task.status=='queued' and task.fence==0 and task.attempts==[] and task.due==1030
    clock[0]=1031
    dispatcher.dispatch()
    assert scheduled==[task_id,task_id]


def test_guarded_chunk_cascade_is_safe(postgres,monkeypatch):
    """A guarded parent permits FK cleanup only when no task is active."""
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
        schema=db.execute(sa.text('SELECT current_schema()')).scalar_one()
        quoted=db.get_bind().dialect.identifier_preparer.quote_schema(schema)
        # A separate nested trigger must not bypass the guard when the parent
        # still exists, even though its trigger depth is greater than one.
        db.execute(sa.text('CREATE TEMP TABLE semantic_probe (target VARCHAR(36))'))
        db.execute(sa.text(f'''CREATE FUNCTION pg_temp.delete_vector_probe() RETURNS trigger AS $$
            BEGIN DELETE FROM {quoted}.retrieval_vectors WHERE chunk_id=NEW.target; RETURN NEW; END;
            $$ LANGUAGE plpgsql'''))
        db.execute(sa.text('CREATE TRIGGER semantic_probe BEFORE INSERT ON semantic_probe FOR EACH ROW EXECUTE FUNCTION pg_temp.delete_vector_probe()'))
        with pytest.raises(sa.exc.DBAPIError,match='Semantic source guard active'):
            with db.begin_nested(): db.execute(sa.text('INSERT INTO semantic_probe (target) VALUES (:id)'),{'id':chunk_id})
        with pytest.raises(sa.exc.DBAPIError,match='Semantic source guard active'):
            with db.begin_nested(): db.execute(sa.text('DELETE FROM retrieval_chunks WHERE id=:id'),{'id':chunk_id})
        assert db.get(retrieval.Chunk,chunk_id) is not None
        db.get(semantic_pair_tasks.SemanticPairTask,task_id).status='succeeded'
    with postgres.begin() as db:
        db.execute(sa.text('DELETE FROM retrieval_chunks WHERE id=:id'),{'id':chunk_id})
        assert db.get(retrieval.Chunk,chunk_id) is None
        assert db.get(retrieval.StoredVector,chunk_id) is None
