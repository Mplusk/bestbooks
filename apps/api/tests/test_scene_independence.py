"""Synthetic provider identities; no external model calls."""
from types import SimpleNamespace
import time
import pytest
from bookfactory.literature import independent_scene_review
from test_private_workspace import site, login, P  # noqa: F401
from bookfactory import providers


def step(model, provider="openai", **extra):
    return {"provider": provider, "actual_model": model, **extra}


class EmptyDB:
    def scalars(self, _query):
        return SimpleNamespace(all=lambda: [])


def test_extraction_needs_an_independent_actual_reviewer():
    run = SimpleNamespace(project_id="p", scene_id="s")
    rev = SimpleNamespace(id="r", source="human")
    selected = {"extractor": step("models/a"), "continuity_reviewer": step("A"), "style_reviewer": step("b")}
    assert independent_scene_review(EmptyDB(), run, rev, selected, [])
    selected["style_reviewer"] = step("models/A")
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [])
    selected["style_reviewer"] = step(None)
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [])


def test_ai_draft_requires_proven_writer_or_editor_identity():
    run = SimpleNamespace(project_id="p", scene_id="s")
    rev = SimpleNamespace(id="r", source="ai")
    selected = {"extractor": step("a"), "continuity_reviewer": step("b"), "style_reviewer": step("b")}
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [])
    writer = step("a", role="writer", status="succeeded", result_revision_id="r")
    assert independent_scene_review(EmptyDB(), run, rev, selected, [writer])
    writer["actual_model"] = "models/B"
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [writer])
    editor = step("a", role="editor", status="succeeded")
    comparison = step("b", role="regression_previous", status="succeeded", result_revision_id="r")
    assert independent_scene_review(EmptyDB(), run, rev, selected, [editor, comparison])
    editor["actual_model"] = None
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [editor, comparison])


def test_custom_review_rejects_same_model_before_any_external_call(site, monkeypatch):
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + "/projects", json={"title": "Серия"}).json()["id"]
    book = client.post(P + f"/projects/{project}/books", json={"title": "Книга"}).json()["id"]
    scene = client.post(P + f"/projects/{project}/books/{book}/scenes", json={"title": "Сцена", "text": "Текст."}).json()["id"]
    with factory.begin() as db:
        conn = providers.Connection(id=providers.uid(), provider="openai", name="fixture")
        db.add(conn)
        db.flush()
        db.add(providers.Catalog(connection_id=conn.id, model="same", name="fixture", raw={}, methods=[],
                                 probes={"responses/structured": {"result": "supported", "generation": 1}}))
        binding = {"connection_id": conn.id, "model": "same"}
        db.add(providers.Profile(scope=project, preset="custom", bindings={role: binding for role in ("extractor", "continuity_reviewer", "style_reviewer")}))
    from bookfactory import jobs
    calls = []
    monkeypatch.setattr(jobs, "call", lambda *a: calls.append(a))
    response = client.post(P + "/jobs", json={"project_id": project, "scene_id": scene, "kind": "review"})
    assert response.status_code == 409
    assert calls == []


def test_legacy_custom_pass_cannot_be_accepted_without_independence(site):
    from bookfactory import jobs, literature
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + "/projects", json={"title": "Серия"}).json()["id"]
    book = client.post(P + f"/projects/{project}/books", json={"title": "Книга"}).json()["id"]
    scene = client.post(P + f"/projects/{project}/books/{book}/scenes", json={"title": "Сцена", "text": "Текст."}).json()
    with factory.begin() as db:
        check = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene["id"],
            revision_id=scene["revision_id"], status="PASS", coverage={"kind": "final_validation", "not_run": []}, issues=[])
        db.add(check)
        db.add(jobs.Run(id=providers.uid(), project_id=project, scene_id=scene["id"], kind="review", body_hash="old",
            source={}, routing={"preset": "custom"}, status="succeeded",
            steps=[{"role": "final_validate", "output": {"id": check.id}}]))
        check_id = check.id
    response = client.post(P + f"/projects/{project}/scenes/{scene['id']}/accept", json={
        "expected_revision_id": scene["revision_id"], "check_id": check_id, "expected_canon_head_id": None,
    })
    assert response.status_code == 409
    assert "независимая проверка" in response.json()["detail"]


def test_regression_rejects_unknown_or_same_actual_model(monkeypatch):
    from bookfactory import lqe_edits
    editor = {"provider": "OpenAI", "model": "editor", "actual_model": "models/MODEL", "regression": {"previous_revision_id": "r"}}
    monkeypatch.setattr(lqe_edits, "editor_step", lambda _: editor)
    monkeypatch.setattr(lqe_edits, "policy", lambda _: {})
    run = SimpleNamespace(steps=[])
    for record in [
        {"role": "regression_previous", "provider": "openai", "model": "critic", "actual_model": "model"},
        {"role": "regression_previous", "provider": "gemini", "model": "critic", "actual_model": None},
    ]:
        assert lqe_edits.compare(None, run, record)["status"] == "REVIEW"


@pytest.mark.parametrize("status", ["failed", "paused_review", "queued", "no_lqe"])
def test_newer_incomplete_lqe_blocks_older_scene_pass(site, status):
    from bookfactory import jobs, literature
    from bookfactory.branches import main_branch
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + "/projects", json={"title": "Серия"}).json()["id"]
    book = client.post(P + f"/projects/{project}/books", json={"title": "Книга"}).json()["id"]
    scene = client.post(P + f"/projects/{project}/books/{book}/scenes", json={"title": "Сцена", "text": "Текст."}).json()
    with factory.begin() as db:
        source = jobs.scene_context(db, project, scene["id"])
        branch = main_branch(db, project)
        check = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene["id"],
            revision_id=scene["revision_id"], status="PASS", coverage={"kind": "final_validation", "not_run": [],
            "source_manifest_hash": literature.manifest_hash(source), "base_canon_head_id": branch.canon_head_id,
            "canon_fact_ids": []}, issues=[])
        db.add(check)
        if status != "no_lqe":
            db.add(jobs.Run(id=providers.uid(), project_id=project, scene_id=scene["id"], kind="quality", body_hash="new",
                source=source, routing={}, status=status, steps=[], created_at=int(time.time()) + 2))
        check_id, head = check.id, branch.canon_head_id
    response = client.post(P + f"/projects/{project}/scenes/{scene['id']}/accept", json={
        "expected_revision_id": scene["revision_id"], "check_id": check_id, "expected_canon_head_id": head,
    })
    assert response.status_code == (200 if status == "no_lqe" else 409)
    accepted = client.get(P + f"/projects/{project}/scenes/{scene['id']}").json()["accepted_revision_id"]
    assert accepted == (scene["revision_id"] if status == "no_lqe" else None)
