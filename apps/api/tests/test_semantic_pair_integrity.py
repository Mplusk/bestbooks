"""Frozen inputs: local SQLite + optional disposable PostgreSQL; no provider calls."""
import copy
import importlib.util
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError
from alembic.migration import MigrationContext
from alembic.operations import Operations

from bookfactory import semantic_pair_integrity as integrity, literature
from test_postgres_integration import postgres  # noqa:F401
from test_private_workspace import site  # noqa:F401
from test_semantic_pair_tasks import ready


def input_row():
    return SimpleNamespace(project_id='p',scene_id='s',body_hash='b'*64,
        snapshot={'project_id':'p','scene_id':'s','blind_label':'A','text':'Текст'},
        routes={'a':{'model':'model-one'}},configuration={'output':500},snapshot_hash=None)


def test_hash_is_canonical_and_detects_each_changed_frozen_field():
    value=input_row(); value.snapshot_hash=integrity.fingerprint(value)
    reordered=copy.deepcopy(value); reordered.snapshot=dict(reversed(list(reordered.snapshot.items())))
    assert integrity.fingerprint(reordered)==value.snapshot_hash and integrity.verify(value)
    for field in integrity.FIELDS:
        damaged=copy.deepcopy(value)
        if isinstance(getattr(damaged,field),dict): getattr(damaged,field)['changed']=True
        else: setattr(damaged,field,getattr(damaged,field)+'x')
        with pytest.raises(ValueError): integrity.verify(damaged)


def test_bad_orientation_and_non_json_are_not_committed():
    row=input_row(); row.snapshot['blind_label']='unknown'
    with pytest.raises(ValueError): integrity.fingerprint(row)
    row=input_row(); row.configuration['value']=float('nan')
    with pytest.raises(ValueError): integrity.fingerprint(row)


def test_orm_freezes_every_identity_and_input_but_allows_status_and_fence(site,monkeypatch):
    from bookfactory.semantic_pair_tasks import SemanticPairTask
    client,factory,path,body,routes=ready(site,monkeypatch)
    response=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'frozen'},json=body)
    assert response.status_code==202, response.text
    task=response.json()['id']
    with factory.begin() as db:
        row=db.get(SemanticPairTask,task); row.status='running'; row.fence=1
    frozen=('id','created_at','project_id','scene_id','request_key','body_hash','snapshot','routes','configuration','snapshot_hash')
    for field in frozen:
        with pytest.raises(ValueError,match='неизменяемы'):
            with factory.begin() as db:
                row=db.get(SemanticPairTask,task); old=getattr(row,field)
                value={**old,'tampered':True} if isinstance(old,dict) else old+1 if isinstance(old,int) else old+'x'
                setattr(row,field,value)
    with factory() as db:
        row=db.get(SemanticPairTask,task)
        assert row.id==task and row.status=='running' and row.fence==1


def load_migration(monkeypatch,connection):
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0059_semantic_pair_tasks.py'
    spec=importlib.util.spec_from_file_location('semantic_frozen_migration_test',path)
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(connection)))
    return module


def insert(connection,project_id,scene_id):
    row=input_row(); row.project_id=project_id; row.scene_id=scene_id
    row.snapshot={'project_id':project_id,'scene_id':scene_id,'blind_label':'A','text':'Тест'}
    columns={name:sa.column(name,sa.JSON if name in {'snapshot','routes','configuration','attempts'} else
                            sa.Integer if name in {'created_at','due','lease','fence'} else sa.String)
             for name in ('id','project_id','scene_id','request_key','body_hash','snapshot_hash','status','snapshot',
                          'routes','configuration','attempts','created_at','due','lease','fence')}
    table=sa.table('semantic_pair_tasks',*columns.values())
    connection.execute(table.insert().values(id='test-task',project_id=project_id,scene_id=scene_id,
        request_key='key',body_hash=row.body_hash,snapshot_hash=integrity.fingerprint(row),status='queued',
        snapshot=row.snapshot,routes=row.routes,configuration=row.configuration,attempts=[],created_at=1,due=0,lease=0,fence=0))


def test_sqlite_migration_freezes_inputs_but_allows_lifecycle_changes(monkeypatch):
    engine=sa.create_engine('sqlite://')
    try:
        with engine.begin() as conn:
            conn.execute(sa.text('CREATE TABLE literature_projects (id VARCHAR(36) PRIMARY KEY)'))
            conn.execute(sa.text('CREATE TABLE literature_scenes (id VARCHAR(36) PRIMARY KEY)'))
            conn.execute(sa.text("INSERT INTO literature_projects(id) VALUES ('p')"))
            conn.execute(sa.text("INSERT INTO literature_scenes(id) VALUES ('s')"))
            load_migration(monkeypatch,conn).upgrade(); insert(conn,'p','s')
            conn.execute(sa.text("UPDATE semantic_pair_tasks SET status='running', fence=1 WHERE id='test-task'"))
        for field in ('snapshot','routes','configuration','snapshot_hash','body_hash','project_id','scene_id','request_key','id','created_at'):
            with pytest.raises(DBAPIError):
                with engine.begin() as conn:
                    conn.execute(sa.text('UPDATE semantic_pair_tasks SET '+field+"='changed' WHERE id='test-task'"))
        with engine.begin() as conn:
            assert conn.scalar(sa.text("SELECT status FROM semantic_pair_tasks WHERE id='test-task'"))=='running'
            with pytest.raises(RuntimeError,match='semantic comparison evidence'): load_migration(monkeypatch,conn).downgrade()
            # Only the disposable in-memory database is changed here.
            conn.execute(sa.text('DELETE FROM semantic_pair_tasks'))
            load_migration(monkeypatch,conn).downgrade()
            assert 'semantic_pair_tasks' not in sa.inspect(conn).get_table_names()
    finally: engine.dispose()


def test_postgres_migration_freezes_json_and_allows_status(postgres,monkeypatch):
    engine=postgres.kw['bind']
    with postgres() as db:
        project=literature.create_project(literature.ProjectCreate(title='Тест'),db)['id']
        book=literature.create_book(project,literature.BookCreate(title='Книга'),db)['id']
        scene=literature.create_scene(project,book,literature.SceneCreate(title='Сцена',text=''),db)['id']
    with engine.begin() as conn:
        schema=conn.scalar(sa.text('SELECT current_schema()'))
        assert re.fullmatch(r'bf_test_[0-9a-f]{32}',schema or '')
        assert 'semantic_pair_tasks' in sa.inspect(conn).get_table_names(schema=schema)
        from migration_test_helpers import drop_empty_semantic_carry_journal
        drop_empty_semantic_carry_journal(conn, schema)
        # Exact checked disposable schema, never an unqualified DROP against public.
        assert 'semantic_pair_releases' in sa.inspect(conn).get_table_names(schema=schema)
        conn.execute(sa.text('DROP TABLE "'+schema+'"."semantic_pair_releases"'))
        conn.execute(sa.text('DROP TABLE "'+schema+'"."semantic_pair_tasks"'))
        load_migration(monkeypatch,conn).upgrade(); insert(conn,project,scene)
        conn.execute(sa.text("UPDATE semantic_pair_tasks SET status='running', fence=1 WHERE id='test-task'"))
    for field in ('snapshot','routes','configuration','id','created_at'):
        with pytest.raises(DBAPIError):
            with engine.begin() as conn:
                replacement='2' if field=='created_at' else "'{}'"
                conn.execute(sa.text('UPDATE semantic_pair_tasks SET '+field+'='+replacement+" WHERE id='test-task'"))
    with engine.begin() as conn:
        assert conn.scalar(sa.text("SELECT status FROM semantic_pair_tasks WHERE id='test-task'"))=='running'
        with pytest.raises(RuntimeError,match='semantic comparison evidence'): load_migration(monkeypatch,conn).downgrade()


def test_postgres_downgrade_never_falls_through_to_another_schema(postgres, monkeypatch):
    engine=postgres.kw['bind']
    with engine.begin() as conn:
        schema=conn.scalar(sa.text('SELECT current_schema()'))
        assert re.fullmatch(r'bf_test_[0-9a-f]{32}',schema or '')
        sibling=schema+'_other'
        from migration_test_helpers import drop_empty_semantic_carry_journal
        drop_empty_semantic_carry_journal(conn, schema)
        conn.execute(sa.text('CREATE SCHEMA "'+sibling+'"'))
        conn.execute(sa.text('CREATE TABLE "'+sibling+'".semantic_pair_tasks (id VARCHAR PRIMARY KEY)'))
        assert 'semantic_pair_releases' in sa.inspect(conn).get_table_names(schema=schema)
        conn.execute(sa.text('DROP TABLE "'+schema+'"."semantic_pair_releases"'))
        conn.execute(sa.text('DROP TABLE "'+schema+'".semantic_pair_tasks'))
    try:
        with pytest.raises(DBAPIError):
            with engine.begin() as conn:
                conn.execute(sa.text('SET LOCAL search_path TO "'+schema+'", "'+sibling+'"'))
                load_migration(monkeypatch,conn).downgrade()
        with engine.begin() as conn:
            assert sa.inspect(conn).has_table('semantic_pair_tasks',schema=sibling)
    finally:
        with engine.begin() as conn:
            conn.execute(sa.text('DROP SCHEMA "'+sibling+'" CASCADE'))


def test_postgres_stage_downgrade_never_falls_through_to_another_schema(postgres, monkeypatch):
    engine=postgres.kw['bind']
    with engine.begin() as conn:
        schema=conn.scalar(sa.text('SELECT current_schema()'))
        assert re.fullmatch(r'bf_test_[0-9a-f]{32}',schema or '')
        sibling=schema+'_other'
        conn.execute(sa.text('CREATE SCHEMA "'+sibling+'"'))
        conn.execute(sa.text('CREATE TABLE "'+sibling+'".stage_checkpoints (id VARCHAR PRIMARY KEY)'))
        conn.execute(sa.text('DROP TABLE "'+schema+'".stage_checkpoints'))
    try:
        with pytest.raises(DBAPIError):
            with engine.begin() as conn:
                conn.execute(sa.text('SET LOCAL search_path TO "'+schema+'", "'+sibling+'"'))
                path=Path(__file__).parents[1]/'alembic'/'versions'/'0058_stage_checkpoints.py'
                spec=importlib.util.spec_from_file_location('stage_schema_migration_test',path)
                module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
                monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(conn)))
                module.downgrade()
        with engine.begin() as conn:
            assert sa.inspect(conn).has_table('stage_checkpoints',schema=sibling)
            assert sa.inspect(conn).has_table('stage_attempt_plans',schema=schema)
    finally:
        with engine.begin() as conn:
            conn.execute(sa.text('DROP SCHEMA "'+sibling+'" CASCADE'))
