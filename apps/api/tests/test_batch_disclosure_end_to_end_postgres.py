"""PostgreSQL integration with explicitly simulated provider identities."""
from fastapi import FastAPI
from fastapi.testclient import TestClient

from bookfactory import branches, campaigns, chapter_audits, literature
from bookfactory.db import get_db
from test_postgres_integration import postgres  # noqa: F401
from test_batch_draft_executor_synthetic import test_two_scene_executor_with_explicit_test_only_identity_gate as exercise_two_scene
from test_batch_source_guard_postgres import install_batch_guard


def test_two_scene_disclosure_and_writer_on_postgres(postgres, monkeypatch, tmp_path):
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
    with TestClient(app) as client:
        client.factory = postgres
        exercise_two_scene(client, monkeypatch, tmp_path, 'continuity', real_pg_guard=True)
