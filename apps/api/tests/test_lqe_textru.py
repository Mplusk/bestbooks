"""Only local HTTP fixtures. No manuscript is submitted to Text.ru."""

import json
import httpx
from test_literature import client, make_scene
from bookfactory import lqe_textru as adapter, lqe_publication


def setup(client):
    client.app.include_router(adapter.router, prefix="/api/v1")
    client.app.include_router(lqe_publication.router, prefix="/api/v1")
    p, b, s = make_scene(client)
    base = "/api/v1/projects/" + p["id"]
    scene = base + "/scenes/" + s["id"]
    text = "Синтетический пример. " * 10
    rev = client.put(
        scene, json={"text": text, "expected_revision_id": s["revision_id"]}
    ).json()
    return base + "/books/" + b["id"] + "/lqe/text-ru", scene, rev


def test_scoped_consent_poll_and_gate(client, monkeypatch):
    path, scene, rev = setup(client)
    gate = path.replace("text-ru", "publication")
    monkeypatch.delenv("TEXTRU_API_KEY", raising=False)
    monkeypatch.setenv("BOOKFACTORY_REQUIRE_TEXTRU", "true")
    state = client.get(path).json()
    assert not state["enabled"] and state["required"]
    body = {
        "fingerprint": state["fingerprint"],
        "send_to": "Text.ru",
        "previous_id": None,
    }
    assert client.post(path, json=body).status_code == 409
    monkeypatch.setenv("TEXTRU_API_KEY", "fixture-private-key")
    calls = []
    replies = iter(
        [
            {"text_uid": "fixture-uid"},
            {"error_code": 181},
            {
                "text_unique": "82.5",
                "result_json": json.dumps(
                    {
                        "unique": 82.5,
                        "urls": [{"url": "https://example.org/book", "plagiat": 17.5}],
                    }
                ),
            },
        ]
    )

    def reply(req):
        assert str(req.url) == "https://api.text.ru/post"
        calls.append(json.loads(req.content))
        return httpx.Response(200, json=next(replies))

    request = adapter.request
    monkeypatch.setattr(
        adapter,
        "request",
        lambda data, key: request(data, key, httpx.MockTransport(reply)),
    )
    assert client.post(path, json={**body, "fingerprint": "stale"}).status_code == 409
    assert (
        client.post(path, json={"fingerprint": state["fingerprint"]}).status_code == 422
    )
    assert not calls
    response = client.post(path, json=body)
    assert (
        "fixture-private-key" not in response.text
        and "fixture-uid" not in response.text
    )
    row = response.json()["history"][0]
    assert row["status"] == "PENDING"
    assert calls == [
        {"userkey": "fixture-private-key", "copying": "noadd", "text": rev["text"]}
    ]
    assert client.post(path, json=body).status_code == 409
    report = path + "/" + row["id"]
    assert client.post(report + "/poll").json()["history"][0]["status"] == "PENDING"
    done = client.post(report + "/poll").json()["history"][0]
    assert (
        done["status"] == "COMPLETE"
        and done["percent"] == 82.5
        and done["sources"][0]["percent"] == 17.5
    )
    assert calls[1:] == [{"uid": "fixture-uid", "userkey": "fixture-private-key"}] * 2
    assert any("Text.ru" in x for x in client.get(gate).json()["blockers"])
    decision = {
        "fingerprint": state["fingerprint"],
        "accepted": True,
        "reason": "Тестовый пример",
        "previous_count": 0,
    }
    assert client.post(report + "/decision", json=decision).status_code == 200
    assert client.post(report + "/decision", json=decision).status_code == 409
    assert client.get(gate).json()["originality_review"]["id"] == row["id"]
    assert (
        client.put(
            scene,
            json={
                "text": rev["text"] + "!",
                "expected_revision_id": rev["revision_id"],
            },
        ).status_code
        == 200
    )
    assert not client.get(gate).json()["originality_review"]
    assert (
        client.post(
            report + "/decision", json={**decision, "previous_count": 1}
        ).status_code
        == 409
    )
    assert client.post(path, json={**body, "previous_id": row["id"]}).status_code == 409
    other, _, _ = setup(client)
    assert client.post(other + "/" + row["id"] + "/poll").status_code == 404
    assert len(calls) == 3


def test_uncertain_and_malformed_responses_are_not_success(monkeypatch):
    request = adapter.request
    for raw in [
        {"text_uid": "echo-secret"},
        {"text_unique": 100, "result_json": {"unique": 99, "urls": []}},
        {
            "text_unique": 99,
            "result_json": {
                "unique": 99,
                "urls": [{"url": "javascript:x", "plagiat": 1}],
            },
        },
        {"text_unique": 100},
        {"error_code": "echo-secret"},
    ]:
        transport = httpx.MockTransport(lambda req: httpx.Response(200, json=raw))
        monkeypatch.setattr(
            adapter, "request", lambda data, key: request(data, key, transport)
        )
        result = adapter.perform({"uid": "test"}, "echo-secret")
        assert result["status"] != "COMPLETE" and "echo-secret" not in str(result)

    def timeout(*args):
        raise httpx.ReadTimeout("fixture")

    monkeypatch.setattr(adapter, "request", timeout)
    assert adapter.perform({"text": "test"}, "echo-secret")["status"] == "UNKNOWN"
