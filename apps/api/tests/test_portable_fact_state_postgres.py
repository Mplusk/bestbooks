"""Run the atomic state/archive scenario in isolated PostgreSQL schemas.

Model responses and identity are synthetic exactly as in the reused test.
No external provider is contacted.
"""
import os
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from bookfactory import literature, omission_proposals
from bookfactory.db import Base, get_db
import test_portable_fact_state as scenario


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'), reason='PostgreSQL required')
def test_atomic_state_and_archive_postgres(tmp_path, monkeypatch):
    url=os.environ['BOOKFACTORY_TEST_POSTGRES']
    admin=create_engine(url)
    schemas=[]
    # A sibling schema with a same-named table emulates a populated public
    # schema without touching the actual shared public schema.
    decoy='bf_state_decoy_'+uuid4().hex
    with admin.begin() as conn:
        conn.execute(CreateSchema(decoy))
        conn.exec_driver_sql(f'CREATE TABLE "{decoy}".literature_projects (id VARCHAR(36) PRIMARY KEY)')
        conn.exec_driver_sql(f'INSERT INTO "{decoy}".literature_projects (id) VALUES (\'decoy\')')
    schemas.append(decoy)
    def pg_client(_path):
        schema='bf_state_path_'+uuid4().hex
        with admin.begin() as conn: conn.execute(CreateSchema(schema))
        schemas.append(schema)
        engine=create_engine(url,connect_args={'options':'-csearch_path='+schema+','+decoy+',public'})
        # A full CI run already has tables in public. With public in the
        # search path, checkfirst could mistake those for this schema's tables
        # and silently make all clients share the same database contents.
        Base.metadata.create_all(engine,checkfirst=False)
        assert 'literature_projects' in inspect(engine).get_table_names(schema=schema)
        factory=sessionmaker(engine,expire_on_commit=False)
        app=FastAPI()
        app.include_router(literature.router,prefix='/api/v1')
        app.include_router(omission_proposals.router,prefix='/api/v1')
        def override():
            with factory() as db: yield db
        app.dependency_overrides[get_db]=override
        return TestClient(app),engine
    try:
        monkeypatch.setattr(scenario,'client_for',pg_client)
        scenario.test_state_evidence_survives_archive_and_tampering_is_rejected(tmp_path,monkeypatch)
    finally:
        for schema in reversed(schemas):
            with admin.begin() as conn: conn.execute(DropSchema(schema,cascade=True))
        admin.dispose()
