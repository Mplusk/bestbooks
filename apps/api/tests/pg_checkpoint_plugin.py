"""Temporary CI-only plugin: migrated guards and PostgreSQL restore target."""
import copy
import hashlib
import io
import json
import os
import zipfile
from uuid import uuid4
import pytest
import sqlalchemy as sa
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.orm import sessionmaker


def postgres_client(_path):
    from bookfactory.db import Base,get_db
    from bookfactory import literature,omission_proposals
    address=os.environ['BOOKFACTORY_TEST_POSTGRES']; schema='bf_restore_'+uuid4().hex
    admin=sa.create_engine(address)
    with admin.begin() as conn: conn.execute(sa.schema.CreateSchema(schema))
    engine=sa.create_engine(address,connect_args={'options':'-csearch_path='+schema+',public'})
    with engine.begin() as conn: Base.metadata.create_all(conn,checkfirst=False)
    @event.listens_for(engine,'engine_disposed')
    def cleanup(_):
        with admin.begin() as conn: conn.execute(sa.schema.DropSchema(schema,cascade=True))
        admin.dispose()
    factory=sessionmaker(engine,expire_on_commit=False)
    app=FastAPI(); app.include_router(literature.router,prefix='/api/v1'); app.include_router(omission_proposals.router,prefix='/api/v1')
    def override():
        with factory() as db: yield db
    app.dependency_overrides[get_db]=override
    return TestClient(app),engine


@pytest.fixture(autouse=True)
def migrated_0079_guards(request,monkeypatch):
    if 'trace_job' not in request.fixturenames: return
    _,factory,*_=request.getfixturevalue('trace_job')
    from test_specialist_source_guard_postgres import install
    install(factory,monkeypatch)
    from bookfactory import specialist_source_guard
    with factory() as db: assert specialist_source_guard.installed(db)
    import test_restore_original_ids
    monkeypatch.setattr(test_restore_original_ids,'client_for',postgres_client)
    if request.node.module.__name__=='test_scene_pipeline_preflight':
        monkeypatch.setattr(request.node.module,'client_for',postgres_client)


def corrupted_archive_without_writes(client,engine,content,post_archive):
    with zipfile.ZipFile(io.BytesIO(content)) as zipped:
        files={name:zipped.read(name) for name in zipped.namelist()}
    data=json.loads(files['project.json']); damaged=copy.deepcopy(data)
    point=next(h['data']['archived_scene_final_checkpoint'] for h in damaged['history'] if h['kind']=='scene_final_checkpoint')
    point['record']['revision_id']='not-the-revision'
    payload=json.dumps(damaged,ensure_ascii=False,separators=(',',':')).encode()
    manifest=json.loads(files['manifest.json']); manifest['sha256']=hashlib.sha256(payload).hexdigest()
    out=io.BytesIO()
    with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as zipped:
        for name,value in files.items():
            zipped.writestr(name,payload if name=='project.json' else json.dumps(manifest).encode() if name=='manifest.json' else value)
    writes=[]
    def record(_conn,_cursor,statement,_params,_context,_many):
        if statement.lstrip().split(None,1)[0].upper() in {'INSERT','UPDATE','DELETE','MERGE','TRUNCATE'}: writes.append(statement)
    event.listen(engine,'before_cursor_execute',record)
    try: response=post_archive(client,out.getvalue())
    finally: event.remove(engine,'before_cursor_execute',record)
    assert response.status_code in {400,409,422},response.text
    assert not writes,writes
