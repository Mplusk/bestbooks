"""Lock-order test against disposable PostgreSQL; no provider calls."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from bookfactory import literature, branches, campaigns, jobs
from bookfactory.db import get_db
from test_guided_main_resume import seed
from test_postgres_integration import postgres  # noqa: F401


@pytest.mark.parametrize('locked', ['project', 'run', 'branch'])
def test_guided_resume_fails_closed_instead_of_waiting_for_other_locks(postgres, monkeypatch, locked):
    app = FastAPI()
    app.include_router(literature.router, prefix='/api/v1')
    app.include_router(campaigns.router, prefix='/api/v1')
    app.include_router(branches.router, prefix='/api/v1')

    def override():
        with postgres() as db:
            db.execute(text("SET LOCAL lock_timeout = '2s'"))
            yield db

    app.dependency_overrides[get_db] = override
    monkeypatch.setattr(literature, 'require_current_scene_review_method', lambda *args: None)
    with TestClient(app) as client:
        client.factory = postgres
        ids = seed(client)
        model, key = {
            'project': (literature.Project, ids['project']),
            'run': (jobs.Run, ids['run']),
            'branch': (branches.Branch, ids['branch']),
        }[locked]
        with postgres() as holder:
            holder.scalar(select(model).where(model.id == key).with_for_update())
            response = client.post('/api/v1/campaigns/' + ids['campaign'] + '/resume')
            assert response.status_code == 409
        with postgres() as db:
            assert db.get(campaigns.Campaign, ids['campaign']).cursor == 0
            assert db.get(branches.Branch, ids['branch']).canon_head_id == ids['commit']
