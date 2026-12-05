"""Synthetic worker wiring; no provider is contacted."""
import copy
import json
from contextlib import nullcontext
from types import SimpleNamespace

from test_extraction_decisions import fixture  # noqa: F401
from bookfactory import capabilities, intention_source, jobs, literature, providers, settings
from bookfactory.intention_review import METHOD


def test_intention_worker_requires_independent_provider_identity(fixture, monkeypatch):
    client, factory, project, scene, _, _, _, _ = fixture
    client.app.include_router(jobs.router, prefix="/api/v1")
    with factory() as db:
        revision = db.get(literature.Revision, scene["revision_id"])
    quote = "Тим открыл ставни"
    intent = {"actor_entity_id": "tim", "actor_quote": quote, "action_quote": "открыл", "object_entity_id": "window",
              "object_quote": "ставни", "recipient_entity_id": "tim", "recipient_quote": "Тим",
              "modality": "narrated_intention", "visibility": "actor_only"}
    fact = {"predicate": "intention", "subject_entity_id": "tim", "quote": quote, "intention": intent}
    evidence = {"method": METHOD, "revision_id": revision.id, "fact_hash": literature.manifest_hash(fact),
                "quote": quote, "intention_hash": literature.manifest_hash(intent)}
    def build(db, p, s, ctx):
        return ({**jobs.scene_context(db, p, s), "intention_evidence": evidence,
                 "intention_fact": fact, "intention_review_context": ctx}, (revision, fact))
    monkeypatch.setattr(intention_source, "build", build)
    base = {"bindings": {"continuity_reviewer": {"connection_id": "a", "model": "model-a"},
                         "style_reviewer": {"connection_id": "b", "model": "model-b"}}}
    monkeypatch.setattr(jobs, "effective", lambda *_: copy.deepcopy(base))
    def binding(db, b):
        return (SimpleNamespace(id=b["connection_id"], provider="openai" if b["connection_id"] == "a" else "deepseek", generation=1),
                SimpleNamespace(model=b["model"], input_limit=64000, output_limit=8000, probes={}), "responses")
    monkeypatch.setattr(jobs, "get_binding", binding)
    monkeypatch.setattr(providers, "require_operation", lambda *a, **k: None)
    monkeypatch.setattr(capabilities, "manual", lambda *a: None)
    monkeypatch.setattr(settings, "snapshot", lambda *_: {})
    url = f"/api/v1/projects/{project}/scenes/{scene['id']}/intention-reviews"
    body = {"validation_id": "v", "derivative_run_id": "d", "parent_review_run_id": "p", "proposal_id": "prop"}
    monkeypatch.setattr(jobs, "get_binding", lambda db, b: (SimpleNamespace(id="g", provider="gemini", generation=1),
        SimpleNamespace(model=b["model"], input_limit=64000, output_limit=8000, probes={}), "interactions"))
    assert client.post(url, json=body).status_code == 409
    monkeypatch.setattr(jobs, "get_binding", binding)
    response = client.post(url, json=body)
    assert response.status_code == 202, response.text
    run_id = response.json()["id"]
    assert len(response.json()["kind"]) <= jobs.Run.__table__.c.kind.type.length
    assert client.post(url, json={**body, "proposal_id": "another-version"}).status_code == 409
    class FakeAdapter:
        on_delta = None
        def count_tokens(self, *args): return 1
        def generate(self, model, family, instruction, payload, *args, **kwargs):
            item = json.loads(payload)["источники"]["intention_evidence"]
            output = {k: item[k] for k in ("fact_hash", "intention_hash", "quote")}
            output.update({k: "PASS" for k in ("actor_coreference", "object_identity", "recipient_identity", "narrated_intention", "actor_only_visibility", "action_not_shown_completed")})
            output["reason"] = "Подтверждено"
            return SimpleNamespace(model=model, response_id="test", usage={}, hops=[], text=json.dumps(output))
        def close(self): pass
    monkeypatch.setattr(jobs, "SessionLocal", factory)
    monkeypatch.setattr(jobs, "heartbeat", lambda *a, **k: nullcontext())
    monkeypatch.setattr(jobs, "adapter", lambda c: FakeAdapter())
    monkeypatch.setattr(capabilities, "generation_limits", lambda *a, **k: (64000, 8000))
    monkeypatch.setattr(capabilities, "observe", lambda *a: None)
    jobs.execute.run(run_id); jobs.execute.run(run_id)
    with factory.begin() as db:
        run = db.get(jobs.Run, run_id)
        assert run.status == "paused_review" and all(step["transport"] == "test" for step in run.steps)
        run.status, run.stage, run.steps, run.error = "queued", 0, [], None
    # Explicitly simulate provider identity solely to test orchestration.
    monkeypatch.setattr(jobs, "OpenAIAdapter", FakeAdapter)
    jobs.execute.run(run_id); jobs.execute.run(run_id)
    with factory() as db:
        run = db.get(jobs.Run, run_id)
        assert run.status == "succeeded", run.error
    with factory.begin() as db:
        run = db.get(jobs.Run, run_id)
        run.status = "paused_review"
        for i in range(2):
            revised = copy.deepcopy(run.source)
            revised["intention_review_context"]["proposal_id"] = "version-" + str(i)
            db.add(jobs.Run(id=literature.uid(), project_id=project, scene_id=scene["id"], kind="intention_review",
                body_hash="test", status="paused_review", stage=0, source=revised, routing=copy.deepcopy(run.routing), instructions="", steps=[]))
    denied = client.post(url, json={**body, "proposal_id": "fourth-version"})
    assert denied.status_code == 409 and "трёх" in denied.json()["detail"]


def test_source_rejects_stale_version_and_derivative_mismatch(monkeypatch):
    import pytest
    from fastapi import HTTPException
    from bookfactory import corrected_span_coverage, correction_snapshot_review, omission_proposals, intentions

    revision = SimpleNamespace(id="r", scene_id="s", text="Тим решил показать письмо Соне.")
    parent = {"snapshot_hash": "a" * 64}
    fact = {"source_omission_hash": "omission", "predicate": "intention", "subject_entity_id": "tim",
            "quote": "решил показать письмо Соне", "intention": {"synthetic": True}}
    snapshot = {"parent_snapshot_hash": parent["snapshot_hash"], "effective_facts": [fact]}
    versions = [{"proposal_id": "proposal", "omission_hash": "omission", "version": 1}]
    derivative = SimpleNamespace(project_id="p", scene_id="s", source={"correction_snapshot": snapshot,
                                 "omission_proposal_versions": versions})
    report = SimpleNamespace(project_id="p", scene_id="s", revision_id="r", coverage={"extraction_snapshot_v1": parent})
    entities = {key: SimpleNamespace(id=key, name=key, aliases=[], kind=kind) for key, kind in
                (("tim", "character"), ("letter", "item"), ("owl", "character"))}
    class DB:
        def get(self, cls, key):
            return {"Revision": revision, "Validation": report, "Run": derivative}.get(cls.__name__) or entities.get(key)
    context = {"validation_id": "v", "derivative_run_id": "d", "parent_review_run_id": "parent", "proposal_id": "proposal"}
    monkeypatch.setattr(literature, "scene", lambda *a: SimpleNamespace(revision_id="r"))
    monkeypatch.setattr(jobs, "scene_context", lambda *a: {"project_id": "p", "scene_id": "s", "scene_revision_id": "r", "text": revision.text})
    monkeypatch.setattr(jobs, "current_run_source", lambda *a: derivative.source)
    monkeypatch.setattr(correction_snapshot_review, "require", lambda *a: None)
    monkeypatch.setattr(omission_proposals, "latest_for_snapshot", lambda *a: ([{"synthetic": True}], versions))
    monkeypatch.setattr(corrected_span_coverage, "build_effective_snapshot", lambda *a: snapshot)
    monkeypatch.setattr(corrected_span_coverage, "verify", lambda *a: None)
    monkeypatch.setattr(intentions, "validate_entities", lambda *a: {"actor_entity_id": "tim", "object_entity_id": "letter", "recipient_entity_id": "owl"})
    source, args = intention_source.build(DB(), "p", "s", context)
    assert source["intention_fact"] == fact and args == (revision, fact)
    derivative.source["omission_proposal_versions"] = [{"proposal_id": "older", "omission_hash": "omission", "version": 1}]
    with pytest.raises(HTTPException): intention_source.build(DB(), "p", "s", context)
    derivative.source["omission_proposal_versions"] = versions
    derivative.source["correction_snapshot"] = {"different": True}
    with pytest.raises(HTTPException): intention_source.build(DB(), "p", "s", context)
