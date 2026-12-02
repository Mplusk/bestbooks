import base64
import json
import os
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import auth, db, jobs, providers
from bookfactory.adapters import Result, GeminiAdapter
from bookfactory.main import app


@pytest.fixture
def site(isolated_engine, monkeypatch):
    monkeypatch.setenv("APP_SECRET", base64.urlsafe_b64encode(os.urandom(32)).decode())
    monkeypatch.setenv("PUBLIC_URL", "https://testserver")
    engine = isolated_engine
    factory = sessionmaker(engine, expire_on_commit=False)

    def sessions():
        with factory() as session:
            yield session

    app.dependency_overrides[db.get_db] = sessions
    monkeypatch.setattr(db, "SessionLocal", factory)
    monkeypatch.setattr(providers, "SessionLocal", factory)
    monkeypatch.setattr(jobs, "SessionLocal", factory)
    mailbox = []
    monkeypatch.setattr(auth, "send_link", mailbox.append)
    with TestClient(
        app, base_url="https://testserver", headers={"Origin": "https://testserver"}
    ) as client:
        yield client, mailbox, factory
    app.dependency_overrides.clear()
    engine.dispose()


P = "/api/v1"


def login(client, mailbox):
    assert client.post(P + "/auth/request", json={"email": auth.OWNER.upper()}).status_code == 202
    result = client.post(P + "/auth/verify", json={"token": mailbox[-1]})
    assert result.status_code == 200, result.text
    assert "HttpOnly" in result.headers["set-cookie"]
    client.headers["X-CSRF-Token"] = result.json()["csrf_token"]


def test_closed_auth_and_single_use(site):
    client, mailbox, factory = site
    for path in (
        "/projects",
        "/jobs",
        "/routing",
        "/providers",
        "/system/status",
        "/jobs/private/events",
        "/projects/private/archive-export",
        "/projects/private/books/book/export",
        "/projects/private/files/file",
        "/projects/private/branches",
        "/qualifications/current",
    ):
        assert client.get(P + path).status_code == 401
    assert client.post(P + "/auth/request", json={"email": "other@example.org"}).status_code == 202
    assert not mailbox
    login(client, mailbox)
    assert client.get(P + "/auth/me").json()["email"] == auth.OWNER
    with factory() as session:
        assert not session.get(auth.Credential, mailbox[-1])
    assert client.post(P + "/auth/verify", json={"token": mailbox[-1]}).status_code == 401
    for headers in ({"Origin": "https://other.example"}, {"X-CSRF-Token": "x"}):
        assert (
            client.post(P + "/projects", json={"title": "Роман"}, headers=headers).status_code
            == 403
        )
    assert client.post(P + "/auth/logout").status_code == 200
    assert client.get(P + "/projects").status_code == 401


def test_expiry_and_throttle(site, monkeypatch):
    client, mailbox, _ = site
    for _ in range(8):
        client.post(P + "/auth/request", json={"email": auth.OWNER})
    assert len(mailbox) == 5
    stamp = auth.time.time()
    monkeypatch.setattr(auth.time, "time", lambda: stamp + 901)
    assert client.post(P + "/auth/verify", json={"token": mailbox[-1]}).status_code == 401


@pytest.mark.parametrize("preset", ["openai_gemini", "gemini_openai", "openai", "gemini"])
def test_catalog_routing_and_durable_jobs(site, monkeypatch, preset):
    client, mailbox, factory = site
    login(client, mailbox)

    class Transport:
        def __init__(self, p):
            self.provider = p

        def close(self):
            pass

        def list_models(self):
            yield "fixture-model", "Test", {}, [], 16000, 1000

        def count_tokens(self, *args):
            return 50

        def generate(self, model, family, instructions, payload, limit, schema=None, stream=False):
            if not schema:
                content = "В архив легла серебряная нить."
            elif "ok" in schema["properties"]:
                content = json.dumps({"ok": True})
            elif "facts" in schema["properties"]:
                content = json.dumps({"facts": []})
            else:
                output = {"findings": [], "summary": "Тест транспорта"}
                if "plan_compliance" in schema["properties"]:
                    output["extraction_coverage"] = {
                        "status": "PASS",
                        "reason": "Проверка фикстуры",
                    }
                    output["plan_compliance"] = {
                        "status": "PASS",
                        "reason": "Проверка фикстуры",
                        "quote": "серебряная нить",
                    }
                content = json.dumps(output)
            return Result(content, "version", "response", {"fixture": True})

    factory_adapter = lambda c: Transport(c.provider)
    monkeypatch.setattr(providers, "adapter", factory_adapter)
    monkeypatch.setattr(jobs, "adapter", factory_adapter)
    ids = {}
    sides = preset.split("_")
    for kind in sides:
        response = client.post(
            P + "/providers", json={"provider": kind, "name": kind, "api_key": "synthetic-secret"}
        )
        assert response.status_code == 201, response.text
        assert "synthetic-secret" not in response.text
        id = ids[kind] = response.json()["id"]
        with factory() as dbs:
            assert "synthetic-secret" not in dbs.get(providers.Connection, id).secret
        providers.sync_one(id)
        assert client.get(P + f"/providers/{id}/models").json()["items"][0]["id"] == "fixture-model"
        for operation in ("stream", "structured"):
            checked = client.post(
                P + f"/providers/{id}/probe",
                json={"model": "fixture-model", "operation": operation},
            )
            assert checked.json()["result"] == "supported"
    bindings = {
        role: {
            "connection_id": ids[
                sides[-1] if role in (*providers.REVIEWERS, "extractor") else sides[0]
            ],
            "model": "fixture-model",
        }
        for role in providers.ROLES
    }
    result = client.put(P + "/routing", json={"preset": preset, "bindings": bindings})
    assert result.status_code == 200, result.text
    project = client.post(P + "/projects", json={"title": "Архив"}).json()["id"]
    book = client.post(P + f"/projects/{project}/books", json={"title": "Книга"}).json()["id"]
    path = P + f"/projects/{project}/books/{book}/scenes"
    scene = client.post(path, json={"title": "Порог", "text": "Утро."}).json()["id"]
    path = P + f"/projects/{project}/documents"
    for kind in ("style", "plan"):
        doc = client.post(path, json={"kind": kind, "title": kind, "content": "Для теста"}).json()
        assert client.post(path + "/" + doc["id"] + "/approve").status_code == 200
    assert (
        client.put(
            P + f"/projects/{project}/scenes/{scene}/scope", json={"plan_id": doc["id"]}
        ).status_code
        == 200
    )
    data = {"project_id": project, "scene_id": scene, "kind": "write"}
    req = lambda data: client.post(P + "/jobs", json=data, headers={"Idempotency-Key": "test-run"})
    result = req(data)
    assert result.status_code == 202, result.text
    run = result.json()["id"]
    assert req(data).json()["id"] == run
    assert req({**data, "kind": "review"}).status_code == 409
    for _ in range(6):
        jobs.execute.run(run)
    result = client.get(P + "/jobs/" + run).json()
    assert result["status"] == "succeeded", result
    assert [s["provider"] for s in result["steps"] if "provider" in s] == [
        sides[0],
        sides[-1],
        sides[-1],
        sides[-1],
    ]
    assert (
        result["steps"][0]["output"]
        in client.get(P + f"/projects/{project}/scenes/{scene}").json()["text"]
    )
    assert result["steps"][-1]["status"] == "PASS"
    assert len(result["steps"]) == 5


def test_interactions_controlled_continuation():
    responses = iter(
        [
            SimpleNamespace(
                output_text="Бу",
                status="requires_continuation",
                continuation_token="next",
                model="m",
                id="first",
                usage=None,
            ),
            SimpleNamespace(
                output_text="ква", status="completed", model="m", id="second", usage=None
            ),
        ]
    )
    requests = []

    def create(**kwargs):
        requests.append(kwargs)
        return next(responses)

    client = object.__new__(GeminiAdapter)
    client.client = SimpleNamespace(interactions=SimpleNamespace(create=create))
    output = client.interact("m", "s", "original", 128, None, False)
    assert output.text == "Буква" and len(output.hops) == 2
    assert requests[0]["store"] is False and requests[1]["automatic_continuation"] is False
    assert requests[1]["input"] == "original" and requests[1]["continuation_token"] == "next"
    assert "previous_interaction_id" not in requests[1]
