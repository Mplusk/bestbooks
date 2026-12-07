"""PostgreSQL integration with explicitly simulated provider identities."""
import os
from uuid import uuid4
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from bookfactory import branches, campaigns, chapter_audits, literature
from bookfactory.db import Base, get_db
import test_restore_original_ids
from test_postgres_integration import postgres  # noqa: F401
from test_batch_draft_executor_synthetic import test_two_scene_executor_with_explicit_test_only_identity_gate as exercise_two_scene
from test_batch_source_guard_postgres import install_batch_guard


@pytest.mark.parametrize('scenario',['continuity','continuity_many','continuity_disabled_between','continuity_guard_missing','continuity_soft','continuity_hard'])
def test_two_scene_disclosure_and_writer_on_postgres(postgres, monkeypatch, tmp_path,scenario):
    # This exercises the actual 0073/0076 database guard, not a SQLite mock.
    # Provider identities remain explicitly simulated by the shared fixture.
    install_batch_guard(postgres, monkeypatch)
    app = FastAPI()
    for module in (literature, campaigns, branches, chapter_audits):
        app.include_router(module.router, prefix='/api/v1')

    def override():
        with postgres() as db:
            yield db

    app.dependency_overrides[get_db] = override
    address=os.environ['BOOKFACTORY_TEST_POSTGRES']
    admin=create_engine(address)
    schema='bf_batch_restore_'+uuid4().hex
    with admin.begin() as conn:
        conn.exec_driver_sql('CREATE SCHEMA "'+schema+'"')
    def restore_client(_path):
        from bookfactory import omission_proposals
        engine=create_engine(address,connect_args={'options':'-csearch_path='+schema+',public'})
        Base.metadata.create_all(engine,checkfirst=False)
        factory=sessionmaker(engine,expire_on_commit=False)
        restore_app=FastAPI()
        restore_app.include_router(literature.router,prefix='/api/v1')
        restore_app.include_router(omission_proposals.router,prefix='/api/v1')
        def restore_db():
            with factory() as db:
                yield db
        restore_app.dependency_overrides[get_db]=restore_db
        return TestClient(restore_app),engine
    monkeypatch.setattr(test_restore_original_ids,'client_for',restore_client)
    try:
        with TestClient(app) as client:
            client.factory = postgres
            exercise_two_scene(client, monkeypatch, tmp_path, scenario, real_pg_guard=True)
    finally:
        with admin.begin() as conn:
            conn.exec_driver_sql('DROP SCHEMA "'+schema+'" CASCADE')
        admin.dispose()
