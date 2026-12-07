"""Private route coverage using synthetic catalog only, without provider calls."""

import pytest
from sqlalchemy import func, select

from test_private_workspace import P, login, site as site

from bookfactory import jobs, literature, ollama_literary, providers


ACTIVATION = P + "/routing/ollama-literary"


@pytest.fixture
def workspace(site, monkeypatch):
    client, mailbox, factory = site
    assert client.get(ACTIVATION, params={"project_id": "p", "connection_id": "c"}).status_code == 401
    login(client, mailbox)

    def create(path, title):
        response = client.post(P + path, json={"title": title})
        assert response.status_code == 201, response.text
        return response.json()["id"]

    project = create("/projects", "Серия у реки")
    other = create("/projects", "Другая серия")
    inherited = create(f"/projects/{project}/books", "Книга серии")
    overridden = create(f"/projects/{project}/books", "Книга с собственными назначениями")
    cloud = providers.uid()
    existing = providers.uid()

    def no_provider_calls(_):
        pytest.fail("Activation or queueing unexpectedly contacted a provider")

    monkeypatch.setattr(providers, "adapter", no_provider_calls)
    with factory.begin() as db:
        db.add_all([
            providers.Connection(id=cloud, provider="ollama", name="Ollama Cloud"),
            providers.Connection(id=existing, provider="openai", name="Другое подключение"),
        ])
        db.flush()
        for model, operations in ollama_literary.OPERATIONS.items():
            db.add(providers.Catalog(
                connection_id=cloud, model=model, name=model, raw={}, methods=["completion"],
                probes={
                    **{f"chatCompletions/{op}": {"result": "supported", "generation": 1} for op in operations},
                    "resolved/chatCompletions": f"{model}:0813" if model == "deepseek-v4-pro" else model,
                },
            ))
        prior = {"connection_id": existing, "model": "fixture", "family": "responses"}
        db.add_all([
            providers.Profile(scope="workspace", preset="custom", bindings={"architect": prior, "embeddings": prior}),
            providers.Profile(scope=other, preset="custom", bindings={"writer": prior}),
            providers.Profile(scope=project, preset="custom", bindings={"planner": prior}),
            providers.Profile(scope="book:" + overridden, preset="custom", bindings={"writer": prior, "character_expert": prior}),
        ])
    return client, factory, {"project_id": project, "connection_id": cloud}, other, inherited, overridden


def routing(client, project_id=None, book_id=None):
    params = {name: value for name, value in (("project_id", project_id), ("book_id", book_id)) if value is not None}
    response = client.get(P + "/routing", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def profile_count(factory):
    with factory() as db:
        return db.scalar(select(func.count()).select_from(providers.Profile))


def test_optional_specialist_can_be_disabled_and_inherited_per_book(workspace):
    client, _, request, _, inherited, overridden = workspace
    project = request["project_id"]
    assert client.post(ACTIVATION, json=request).status_code == 200
    original = routing(client, project, inherited)
    other_book = routing(client, project, overridden)
    profile = {"project_id": project, "book_id": inherited, "preset": "custom", "bindings": {}}
    for wrong in (
        {**profile, "disabled_specialists": ["continuity_reviewer"]},
        {**profile, "book_id": None, "disabled_specialists": ["plot_expert"]},
        {**profile, "bindings": {"plot_expert": original["bindings"]["plot_expert"]},
         "disabled_specialists": ["plot_expert"]},
    ):
        assert client.put(P + "/routing", json=wrong).status_code == 422

    update = client.put(P + "/routing", json={**profile, "disabled_specialists": ["plot_expert"]})
    assert update.status_code == 200, update.text
    actual = routing(client, project, inherited)
    assert actual["disabled_specialists"] == ["plot_expert"]
    assert actual["bindings"] == {k: v for k, v in original["bindings"].items() if k != "plot_expert"}
    assert "plot_expert" not in actual["sources"]

    # Reapplying the series' Ollama profile must preserve the book's explicit choice.
    assert client.post(ACTIVATION, json=request).status_code == 200
    refreshed = routing(client, project, inherited)
    assert refreshed["disabled_specialists"] == ["plot_expert"]
    assert refreshed["bindings"] == actual["bindings"]
    assert routing(client, project, overridden) == other_book
    restored = client.put(P + "/routing", json=profile)
    assert restored.status_code == 200
    assert restored.json()["disabled_specialists"] == []
    assert restored.json()["bindings"] == original["bindings"]


def test_activation_replaces_series_and_book_overrides_and_queues_the_verified_routes(workspace):
    client, factory, request, other, inherited, overridden = workspace
    project, cloud = request["project_id"], request["connection_id"]
    base = routing(client)
    unrelated = routing(client, other)
    before = profile_count(factory)
    assert client.get(ACTIVATION, params=request).json()["active"] is False
    enabled = client.post(ACTIVATION, json=request)
    assert enabled.status_code == 200, enabled.text
    assert client.get(ACTIVATION, params=request).json()["active"] is True

    expected = {
        "architect": "glm-5.3", "planner": "glm-5.3", "writer": "glm-5.3",
        "editor": "kimi-k3.1-pro", "continuity_reviewer": "deepseek-v4-pro", "plot_expert": "deepseek-v4-pro",
        "style_reviewer": "glm-5.3", "linguist": "glm-5.3", "extractor": "glm-5.3-flash",
        "summarizer": "glm-5.3-flash", "series_auditor": "kimi-k3.1-pro",
        "regression_reviewer": "deepseek-v4-pro", "final_reviewer": "deepseek-v4-pro",
    }
    for book_id in (None, inherited, overridden):
        actual = routing(client, project, book_id)
        bindings = actual["bindings"]
        assert actual["preset"] == "custom"
        assert {
            role: (bindings[role]["connection_id"], bindings[role]["model"], bindings[role]["family"], bindings[role]["output_limit"])
            for role in expected
        } == {
            role: (cloud, model, "chatCompletions", 32000 if model == "deepseek-v4-pro" else None)
            for role, model in expected.items()
        }
        assert bindings["embeddings"] == base["bindings"]["embeddings"]
        if book_id == overridden:
            assert bindings["character_expert"]["model"] == "glm-5.3"
            assert actual["sources"]["writer"] == "book"
        else:
            assert "character_expert" not in bindings
            assert actual["sources"]["writer"] == "series"

    assert routing(client) == base
    assert routing(client, other) == unrelated
    assert profile_count(factory) == before + 2
    same = client.post(ACTIVATION, json=request)
    assert same.status_code == 200 and same.json() == enabled.json()
    assert profile_count(factory) == before + 2

    queued = client.post(P + "/jobs", json={"project_id": project, "kind": "concept", "instructions": "Новый сюжет"})
    assert queued.status_code == 202, queued.text
    with factory() as db:
        task = db.get(jobs.Run, queued.json()["id"])
        assert task.routing["bindings"]["architect"]["model"] == "glm-5.3"
        assert task.routing["proposal_reviewer_role"] == "continuity_reviewer"
        assert task.routing["bindings"]["proposal_reviewer"]["model"] == "deepseek-v4-pro"


@pytest.mark.parametrize("problem", ["missing_probe", "stale_probe", "wrong_actual_identity"])
def test_activation_refuses_incomplete_probes_or_wrong_identity_without_writes(workspace, problem):
    client, factory, request, other, inherited, overridden = workspace
    project, cloud = request["project_id"], request["connection_id"]
    with factory.begin() as db:
        model = db.get(providers.Catalog, (cloud, "kimi-k3.1-pro"))
        probes = dict(model.probes)
        if problem == "missing_probe":
            del probes["chatCompletions/structured"]
        elif problem == "stale_probe":
            probes["chatCompletions/structured"] = {"result": "supported", "generation": 0}
        else:
            probes["resolved/chatCompletions"] = "glm-5.3"
        model.probes = probes
    before = profile_count(factory)
    profiles = [routing(client, project, book) for book in (None, inherited, overridden)]
    preview = client.get(ACTIVATION, params=request).json()
    assert preview["active"] is False
    kimi = next(row for row in preview["models"] if row["model"] == "kimi-k3.1-pro")
    if problem == "wrong_actual_identity":
        assert preview["independent"] is False and kimi["ready"] == ["structured"]
    else:
        assert kimi["ready"] == []
    blocked = client.post(ACTIVATION, json=request)
    assert blocked.status_code == 409, blocked.text
    assert profile_count(factory) == before
    assert [routing(client, project, book) for book in (None, inherited, overridden)] == profiles


def test_ollama_scene_quality_requires_proven_author_and_keeps_a_distinct_blind_reviewer(workspace):
    client, factory, request, _, inherited, _ = workspace
    project = request["project_id"]
    assert client.post(ACTIVATION, json=request).status_code == 200
    scene = client.post(P + f"/projects/{project}/books/{inherited}/scenes", json={"title": "Письмо"}).json()
    with factory.begin() as db:
        revision_id = literature.save_ai_draft(
            db, project, scene["id"], scene["revision_id"], "Кот нашёл письмо.", "ollama",
        )
        writer = jobs.Run(
            project_id=project, scene_id=scene["id"], kind="write", status="succeeded", body_hash="fixture",
            source={}, routing={"bindings": {"writer": {"provider": "ollama", "model": "glm-5.3"}}},
            steps=[{"role": "writer", "status": "succeeded", "transport": "test", "provider": "ollama",
                    "model": "glm-5.3", "actual_model": "glm-5.3", "result_revision_id": revision_id}],
        )
        db.add(writer)
    payload = {"project_id": project, "scene_id": scene["id"], "kind": "quality"}
    assert client.post(P + "/jobs", json=payload).status_code == 409

    # Synthetic persisted trace validates the identity policy without making a provider request.
    with factory.begin() as db:
        writer = db.scalar(select(jobs.Run).where(jobs.Run.kind == "write"))
        writer.steps = [{**writer.steps[0], "transport": "provider"}]
        edited_id = literature.save_ai_draft(
            db, project, scene["id"], revision_id, "Кот поднял письмо.", "ollama", revision_source="reviewed_edit",
        )
    queued = client.post(P + "/jobs", json=payload)
    assert queued.status_code == 202, queued.text
    with factory() as db:
        task = db.get(jobs.Run, queued.json()["id"])
        assert task.source["scene_revision_id"] == edited_id
        assert task.source["ollama_author"] == {"model": "glm-5.3", "actual_model": "glm-5.3"}
        assert task.routing["bindings"]["quality"]["model"] == "deepseek-v4-pro"
        assert task.routing["bindings"]["quality_verifier"]["model"] == "glm-5.3-flash"
