import pytest
from bookfactory import jobs, providers, literature
from bookfactory.planning import SeriesOutline
from test_private_workspace import site as site, login, P


@pytest.mark.parametrize("critic_provider,critic_actual,verdict,accepted,shared_style", [
    ("gemini", "critic", "PASS", True, False),
    ("openai", "model", "PASS", False, False),
    ("openai", "models/MODEL", "PASS", False, False),
    ("gemini", None, "PASS", False, False),
    ("gemini", "critic", "INCONCLUSIVE", False, False),
    ("openai", "critic", "PASS", True, True),
])
def test_series_proposal_precedes_first_scene_and_preserves_canon(site, monkeypatch, critic_provider, critic_actual, verdict, accepted, shared_style):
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
        reviewer = providers.Connection(id=providers.uid(), provider=critic_provider, name="Независимый адаптер")
        db.add(reviewer)
        db.flush()
        db.add(providers.Catalog(connection_id=reviewer.id, model="critic", name="fixture", raw={}, methods=[],
                                 probes={("interactions" if critic_provider == "gemini" else "responses") + "/structured": {"result": "supported", "generation": 1}}))
        author = {"connection_id": conn.id, "model": "model"}
        critic = {"connection_id": reviewer.id, "model": "critic"}
        bindings = {"architect": author, "style_reviewer": author if shared_style else critic}
        if shared_style:
            bindings["continuity_reviewer"] = critic
        db.add(providers.Profile(scope=p, preset="custom", bindings=bindings))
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
        review = {k: {"status": verdict, "reason": "Соответствует источникам"}
                  for k in ("canon", "source_fidelity", "completeness")}
        review["findings"] = []
        return {
            "role": role,
            "status": "succeeded",
            "provider": c.provider,
            "model": binding["model"],
            "actual_model": critic_actual if role == "proposal_reviewer" else binding["model"],
            "output": review if role == "proposal_reviewer" else SeriesOutline.model_validate(output).model_dump(),
        }

    monkeypatch.setattr(jobs, "call", native)
    task = client.post(P + "/jobs", json=request)
    assert task.status_code == 202, task.text
    with factory() as db:
        queued = db.get(jobs.Run, task.json()["id"])
        assert queued.routing["proposal_reviewer_role"] == ("continuity_reviewer" if shared_style else "style_reviewer")
        assert queued.routing["bindings"]["proposal_reviewer"]["model"] == "critic"
    jobs.execute.run(task.json()["id"])
    assert client.get(P + "/projects/" + p + "/documents").json() == []
    jobs.execute.run(task.json()["id"])
    run = client.get(P + "/jobs/" + task.json()["id"]).json()
    if not accepted:
        assert run["status"] == "paused_review"
        assert client.get(P + "/projects/" + p + "/documents").json() == []
        return
    assert run["status"] == "succeeded"
    docs = client.get(P + "/projects/" + p + "/documents").json()
    assert len(docs) == 1 and docs[0]["kind"] == "concept" and docs[0]["approved_at"] is None
    assert (
        "Письмо" in docs[0]["content"] and client.get(P + "/projects/" + p + "/books").json() == []
    )
    assert run["steps"][1]["document_id"] == docs[0]["id"]
    assert docs[0]["origin"] == "ai"
    with factory.begin() as db:
        project = db.get(literature.Project, p)
        old_description = project.description
        project.description = "Изменённый контекст"
    assert client.post(P + "/projects/" + p + "/documents/" + docs[0]["id"] + "/approve").status_code == 409
    with factory.begin() as db:
        db.get(literature.Project, p).description = old_description
        document = db.get(literature.PlanningDocument, docs[0]["id"])
        original_content, original_hash = document.content, document.sha256
        document.content, document.sha256 = "Изменённый документ", literature.digest("Изменённый документ")
    assert client.post(P + "/projects/" + p + "/documents/" + docs[0]["id"] + "/approve").status_code == 409
    with factory.begin() as db:
        document = db.get(literature.PlanningDocument, docs[0]["id"])
        document.content, document.sha256 = original_content, original_hash
    assert client.post(P + "/projects/" + p + "/documents/" + docs[0]["id"] + "/approve").status_code == 200


def test_review_requires_complete_grounded_checks_and_actual_distinct_models():
    from bookfactory.planning import proposal_review_passes, different_models
    good = {key: {"status": "PASS", "reason": "Подтверждено"} for key in ("canon", "source_fidelity", "completeness")}
    good["findings"] = []
    assert proposal_review_passes("Первая сцена", good)
    assert not proposal_review_passes("Первая сцена", {**good, "canon": {"status": "INCONCLUSIVE", "reason": "Данных нет"}})
    assert not proposal_review_passes("Первая сцена", {**good, "findings": [{"severity": "minor", "description": "Замечание", "quote": "Нет в тексте"}]})
    assert not proposal_review_passes("Первая сцена", {**good, "findings": [{"severity": "major", "description": "Ошибка", "quote": "Первая"}]})
    a = {"provider": "OpenAI", "actual_model": "models/MODEL"}
    assert not different_models(a, {"provider": "openai", "actual_model": "model"})
    assert not different_models(a, {"provider": "openai", "model": "another"})
    assert different_models(a, {"provider": "openai", "actual_model": "another"})


@pytest.mark.parametrize("mode", ["same", "alias", "fallback"])
def test_same_known_author_or_fallback_is_rejected_before_provider_calls(site, monkeypatch, mode):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + "/projects", json={"title": "Серия"}).json()["id"]
    with factory.begin() as db:
        conn = providers.Connection(id=providers.uid(), provider="openai", name="fixture")
        db.add(conn)
        db.flush()
        for model in ("writer", "critic", "backup"):
            resolved = "same-resolved" if mode == "alias" and model in {"writer", "critic"} else model
            db.add(providers.Catalog(connection_id=conn.id, model=model, name=model, raw={}, methods=[],
                probes={"responses/structured": {"result": "supported", "generation": 1}, "resolved/responses": resolved}))
        author = {"connection_id": conn.id, "model": "writer"}
        critic = {"connection_id": conn.id, "model": "writer" if mode == "same" else "critic"}
        if mode == "fallback":
            critic["fallbacks"] = [{"connection_id": conn.id, "model": "writer", "reasons": ["model_unavailable"]}]
        db.add(providers.Profile(scope=project, preset="custom", bindings={"architect": author, "style_reviewer": critic}))
    call = []
    monkeypatch.setattr(jobs, "call", lambda *args: call.append(args))
    response = client.post(P + "/jobs", json={"project_id": project, "kind": "concept"})
    assert response.status_code == 409
    assert "разные модели" in response.json()["detail"]
    assert call == []


def test_legacy_ai_is_identified_but_unknown_and_manual_remain_author_approvable(site):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + "/projects", json={"title": "Серия"}).json()["id"]
    path = P + "/projects/" + project + "/documents"
    def create(title):
        return client.post(path, json={"kind": "plan", "title": title, "content": "Текст"}).json()["id"]
    legacy_ai, unknown, manual = create("ИИ"), create("Неизвестный"), create("Авторский")
    with factory.begin() as db:
        db.get(literature.PlanningDocument, legacy_ai).origin = "unknown"
        db.get(literature.PlanningDocument, unknown).origin = "unknown"
        db.add(jobs.Run(id=providers.uid(), project_id=project, scene_id=None, kind="concept", body_hash="old",
                        source={}, routing={}, steps=[{"role": "architect", "document_id": legacy_ai}], status="succeeded"))
    origins = {row["id"]: row["origin"] for row in client.get(path).json()}
    assert origins == {legacy_ai: "ai_unverified", unknown: "unknown", manual: "manual"}
    assert client.post(path + "/" + legacy_ai + "/approve").status_code == 409
    assert client.post(path + "/" + unknown + "/approve").status_code == 200
    assert client.post(path + "/" + manual + "/approve").status_code == 200
