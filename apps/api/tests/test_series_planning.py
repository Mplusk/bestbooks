from bookfactory import jobs, providers
from bookfactory.planning import SeriesOutline
from test_private_workspace import site as site, login, P


def test_series_proposal_precedes_first_scene_and_preserves_canon(site, monkeypatch):
    client, mailbox, factory = site
    login(client, mailbox)
    p = client.post(P + "/projects", json={"title": "Весна у реки"}).json()["id"]
    request = {"project_id": p, "kind": "concept", "instructions": "Роман в трёх частях"}
    assert client.post(P + "/jobs", json=request).status_code == 409
    with factory.begin() as db:
        conn = providers.Connection(id=providers.uid(), provider="openai", name="Тестовый адаптер")
        db.add(conn)
        db.flush()
        db.add(
            providers.Catalog(
                connection_id=conn.id,
                model="model",
                name="fixture",
                raw={},
                methods=[],
                probes={"responses/structured": {"result": "supported", "generation": 1}},
            )
        )
        db.add(
            providers.Profile(
                scope=p,
                preset="custom",
                bindings={"architect": {"connection_id": conn.id, "model": "model"}},
            )
        )
    output = {
        "title": "Половодье",
        "logline": "Лида ищет пропавшую переправу.",
        "promise": "Найти достоверную карту.",
        "conflict": "Река меняет русло.",
        "synopsis": "Работа над картой продолжается весной.",
        "books": [
            {
                "title": "Вода",
                "dramatic_question": "Где переправа?",
                "character_arc": "От сомнения к доверию.",
                "chapters": ["Письмо", "Карта"],
            }
        ],
        "open_questions": [],
    }

    def native(binding, c, role, source, *args):
        assert source["scope"] == "series" and source["books"] == []
        return {
            "role": role,
            "status": "succeeded",
            "provider": c.provider,
            "model": binding["model"],
            "output": SeriesOutline.model_validate(output).model_dump(),
        }

    monkeypatch.setattr(jobs, "call", native)
    task = client.post(P + "/jobs", json=request)
    assert task.status_code == 202, task.text
    jobs.execute.run(task.json()["id"])
    run = client.get(P + "/jobs/" + task.json()["id"]).json()
    assert run["status"] == "succeeded"
    docs = client.get(P + "/projects/" + p + "/documents").json()
    assert len(docs) == 1 and docs[0]["kind"] == "concept" and docs[0]["approved_at"] is None
    assert (
        "Письмо" in docs[0]["content"] and client.get(P + "/projects/" + p + "/books").json() == []
    )
    assert run["steps"][0]["document_id"] == docs[0]["id"]
