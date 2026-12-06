"""Exercise the synthetic HTTP edit scenario with PostgreSQL as the source."""
from fastapi import FastAPI
from fastapi.testclient import TestClient
from bookfactory import literature
from bookfactory.db import get_db
from test_postgres_integration import postgres  # noqa:F401
import test_small_edit_empty_canon_transfer as scenario


def test_postgres_small_edit_and_inert_archive(postgres, monkeypatch, tmp_path):
    app=FastAPI()
    app.include_router(literature.router,prefix='/api/v1')
    def override():
        with postgres() as db:
            yield db
    app.dependency_overrides[get_db]=override
    monkeypatch.setattr(scenario,'login',lambda *_:None)
    with TestClient(app) as client:
        scenario.test_small_edit_accepts_without_replacing_facts_or_rechecking_unchanged_neighbor(
            (client,[],postgres),monkeypatch,tmp_path)
