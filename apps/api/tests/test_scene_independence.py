"""Synthetic provider identities; no external model calls."""
from types import SimpleNamespace
import time
import pytest
from bookfactory.literature import independent_scene_review
from test_private_workspace import site, login, P  # noqa: F401
from bookfactory import providers


def step(actual, provider="openai", **extra):
    return {"provider": provider, "actual_model": actual, "model": actual, "transport": "provider", "status": "succeeded", **extra}


def configured(run, selected, **producers):
    def binding(item):
        return {"provider": item.get("provider"), "model": item.get("model")}
    run.routing = {"bindings": {**{role: binding(item) for role, item in selected.items()},
                                **{role: binding(item) for role, item in producers.items()}}}


class EmptyDB:
    def scalars(self, _query):
        class EmptyResult:
            def all(self): return []
            def __iter__(self): return iter(())
        return EmptyResult()

    def execute(self, _query):
        return []


def test_extraction_needs_an_independent_actual_reviewer():
    run = SimpleNamespace(project_id="p", scene_id="s")
    rev = SimpleNamespace(id="r", source="human")
    selected = {"extractor": step("models/a"), "continuity_reviewer": step("A"), "style_reviewer": step("b")}
    configured(run, selected)
    assert independent_scene_review(EmptyDB(), run, rev, selected, [])
    selected["style_reviewer"] = step("models/A")
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [])
    selected["style_reviewer"] = step(None)
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [])


def test_ai_draft_requires_proven_writer_or_editor_identity():
    run = SimpleNamespace(project_id="p", scene_id="s")
    rev = SimpleNamespace(id="r", source="ai")
    selected = {"extractor": step("a"), "continuity_reviewer": step("b"), "style_reviewer": step("c")}
    configured(run, selected, writer=step("a"), editor=step("a"))
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [])
    writer = step("a", role="writer", status="succeeded", result_revision_id="r")
    assert independent_scene_review(EmptyDB(), run, rev, selected, [writer])
    writer["actual_model"] = "models/B"
    selected["style_reviewer"] = step("models/B")
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [writer])
    selected["style_reviewer"] = step("c")
    editor = step("a", role="editor", status="succeeded")
    comparison = step("b", role="regression_previous", status="succeeded", result_revision_id="r")
    assert independent_scene_review(EmptyDB(), run, rev, selected, [editor, comparison])
    editor["actual_model"] = None
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [editor, comparison])


def test_two_reviewers_must_be_distinct_even_if_both_differ_from_extractor():
    run = SimpleNamespace(project_id="p", scene_id="s")
    rev = SimpleNamespace(id="r", source="human")
    selected = {"extractor": step("a"), "continuity_reviewer": step("B"), "style_reviewer": step("models/b")}
    configured(run, selected)
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [])
    selected["style_reviewer"] = {"provider": "openai", "model": "different"}
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [])
    selected["style_reviewer"] = step("b", provider="deepseek")
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [])
    selected["style_reviewer"] = step("c", provider="deepseek")
    configured(run, selected)
    assert independent_scene_review(EmptyDB(), run, rev, selected, [])
    selected["continuity_reviewer"]["model"] = "alias"
    selected["style_reviewer"]["resolved_model"] = "models/ALIAS"
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [])


def test_fallback_route_and_resolved_alias_are_checked():
    run = SimpleNamespace(project_id="p", scene_id="s", routing={"bindings": {
        "extractor": {"provider": "openai", "model": "producer"},
        "continuity_reviewer": {"provider": "openai", "model": "requested-a", "resolved_model": "same"},
        "style_reviewer": {"provider": "deepseek", "model": "requested-b", "fallbacks": [
            {"provider": "openai", "model": "fallback", "resolved_model": "models/SAME"}]}}})
    rev = SimpleNamespace(id="r", source="human")
    selected = {"extractor": step("producer"),
                "continuity_reviewer": step("same", model="requested-a"),
                "style_reviewer": step("same", model="fallback", fallback_index=0)}
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [])
    selected["style_reviewer"] = step("other", provider="deepseek", model="requested-b")
    assert independent_scene_review(EmptyDB(), run, rev, selected, [])
    selected["style_reviewer"]["fallback_index"] = 9
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [])


def test_missing_routes_and_synthetic_transport_never_prove_independence():
    run = SimpleNamespace(project_id="p", scene_id="s")
    rev = SimpleNamespace(id="r", source="human")
    selected = {"extractor": step("a"), "continuity_reviewer": step("b"), "style_reviewer": step("c")}
    configured(run, selected)
    assert independent_scene_review(EmptyDB(), run, rev, selected, [])
    del run.routing["bindings"]["style_reviewer"]
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [])
    configured(run, selected)
    selected["extractor"]["transport"] = "test"
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [])
    selected["extractor"]["transport"] = "provider"
    selected["continuity_reviewer"]["fallback_index"] = 0
    assert not independent_scene_review(EmptyDB(), run, rev, selected, [])


def test_historical_writer_uses_its_own_frozen_route():
    run = SimpleNamespace(project_id="p", scene_id="s")
    rev = SimpleNamespace(id="r", source="ai")
    selected = {"extractor": step("a"), "continuity_reviewer": step("b"), "style_reviewer": step("c")}
    configured(run, selected)
    writer = step("author", role="writer", status="succeeded", result_revision_id="r")
    origin = SimpleNamespace(project_id="p", scene_id="s", steps=[writer])
    configured(origin, {}, writer=writer)
    class HistoricalDB:
        def scalars(self, _query):
            class Result:
                def all(self): return [origin]
                def __iter__(self): return iter([origin])
            return Result()
        def execute(self, _query):
            return []
    assert independent_scene_review(HistoricalDB(), run, rev, selected, [])
    origin.routing["bindings"]["writer"]["model"] = "different"
    assert not independent_scene_review(HistoricalDB(), run, rev, selected, [])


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


@pytest.mark.parametrize("old_coverage", [
    {}, {"independent_review": "PASS"},
    {"independent_review": "PASS", "scene_review_method": "two-actual-reviewers-v1"},
])
def test_legacy_custom_pass_cannot_be_accepted_without_independence(site, old_coverage):
    from bookfactory import jobs, literature
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + "/projects", json={"title": "Серия"}).json()["id"]
    book = client.post(P + f"/projects/{project}/books", json={"title": "Книга"}).json()["id"]
    scene = client.post(P + f"/projects/{project}/books/{book}/scenes", json={"title": "Сцена", "text": "Текст."}).json()
    with factory.begin() as db:
        check = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene["id"],
            revision_id=scene["revision_id"], status="PASS", coverage={"kind": "final_validation", "not_run": [], **old_coverage}, issues=[])
        db.add(check)
        db.add(jobs.Run(id=providers.uid(), project_id=project, scene_id=scene["id"], kind="review", body_hash="old",
            source={}, routing={"preset": "custom"}, status="succeeded",
            steps=[{"role": "final_validate", "output": {"id": check.id}}]))
        check_id = check.id
    response = client.post(P + f"/projects/{project}/scenes/{scene['id']}/accept", json={
        "expected_revision_id": scene["revision_id"], "check_id": check_id, "expected_canon_head_id": None,
    })
    assert response.status_code == 409
    assert response.json()["detail"]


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
            "independent_review": "PASS", "scene_review_method": "two-actual-reviewers-v1",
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
    assert response.status_code == 409
    accepted = client.get(P + f"/projects/{project}/scenes/{scene['id']}").json()["accepted_revision_id"]
    assert accepted is None


def test_imported_pass_marker_without_original_run_cannot_accept(site):
    from bookfactory import jobs, literature
    from bookfactory.branches import main_branch
    from sqlalchemy import select
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + "/projects", json={"title": "Архив"}).json()["id"]
    book = client.post(P + f"/projects/{project}/books", json={"title": "Книга"}).json()["id"]
    scene = client.post(P + f"/projects/{project}/books/{book}/scenes", json={"title": "Сцена", "text": "Текст."}).json()
    with factory.begin() as db:
        source = jobs.scene_context(db, project, scene["id"])
        head = main_branch(db, project).canon_head_id
        db.add(literature.Validation(id=literature.uid(), project_id=project, scene_id=scene["id"],
            revision_id=scene["revision_id"], status="PASS", issues=[], coverage={
                "kind": "final_validation", "not_run": [], "independent_review": "PASS",
                "scene_review_method": "two-actual-reviewers-v1", "source_manifest_hash": literature.manifest_hash(source),
                "base_canon_head_id": head, "canon_fact_ids": []}))
    exported = client.get(P + f"/projects/{project}/archive-export")
    assert exported.status_code == 200
    restored = client.post(P + "/archives/import", files={"file": ("project.zip", exported.content)})
    assert restored.status_code == 201, restored.text
    restored_id = restored.json()["id"]
    with factory() as db:
        imported_scene = db.scalar(select(literature.Scene).where(literature.Scene.project_id == restored_id))
        report = db.scalar(select(literature.Validation).where(literature.Validation.project_id == restored_id))
        restored_scene, restored_revision, report_id = imported_scene.id, imported_scene.revision_id, report.id
        restored_head = main_branch(db, restored_id).canon_head_id
    response = client.post(P + f"/projects/{restored_id}/scenes/{restored_scene}/accept", json={
        "expected_revision_id": restored_revision, "check_id": report_id, "expected_canon_head_id": restored_head})
    assert response.status_code == 409
    assert "независимая проверка" in response.json()["detail"]
