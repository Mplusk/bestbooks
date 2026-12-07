"""Actual PostgreSQL revision/checkpoint lookup; provider records are synthetic."""
import base64
import os
from fastapi.testclient import TestClient
from bookfactory import auth, db, jobs, providers
from bookfactory.main import app
from test_postgres_integration import postgres  # noqa:F401
from test_semi_auto_local_preflight import test_local_preflight_is_checked_without_treating_it_as_provider as exercise_local


def test_postgres_qualification_and_campaign_reject_stale_or_missing_checkpoint(postgres,monkeypatch):
    monkeypatch.setenv('APP_SECRET',base64.urlsafe_b64encode(os.urandom(32)).decode())
    monkeypatch.setenv('PUBLIC_URL','https://testserver')
    monkeypatch.setattr(db,'SessionLocal',postgres)
    monkeypatch.setattr(providers,'SessionLocal',postgres)
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    mailbox=[]
    monkeypatch.setattr(auth,'send_link',mailbox.append)
    def sessions():
        with postgres() as session: yield session
    app.dependency_overrides[db.get_db]=sessions
    try:
        with TestClient(app,base_url='https://testserver',headers={'Origin':'https://testserver'}) as client:
            exercise_local((client,mailbox,postgres),monkeypatch)
    finally:
        app.dependency_overrides.clear()
