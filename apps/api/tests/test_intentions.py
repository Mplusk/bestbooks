"""Synthetic text: no provider calls, canon writes, or real manuscript."""
from types import SimpleNamespace
import os

import pytest
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory.intentions import validate_entities, validate_text
from bookfactory.omission_formal import assess
from test_extraction_decisions import fixture  # noqa: F401

TEXT = "Кот Тим разобрал письма. Потом он решил показать письмо сове Соне."
QUOTE = "решил показать письмо сове Соне"


def input_data():
    actor = SimpleNamespace(id="tim", project_id="p", kind="character", name="Тим", aliases=[])
    letter = SimpleNamespace(id="letter", project_id="p", kind="item", name="Письмо", aliases=[])
    owl = SimpleNamespace(id="sonya", project_id="p", kind="character", name="Соня", aliases=["Соне"])
    entities = {e.id: e for e in (actor, letter, owl)}
    class DB:
        def get(self, cls, key): return entities.get(key)
    value = {"actor_entity_id": "tim", "actor_quote": "Кот Тим разобрал письма",
             "action_quote": "решил показать", "object_entity_id": "letter", "object_quote": "письмо",
             "recipient_entity_id": "sonya", "recipient_quote": "Соне",
             "modality": "narrated_intention", "visibility": "actor_only"}
    return DB(), value, entities


def test_intention_preserves_decision_without_claiming_action_or_other_knowledge():
    db, value, _ = input_data()
    assert validate_entities(db, "p", "tim", value, QUOTE, TEXT) == value
    checks, missing, issues = assess(db, "p", [{"source_omission_hash": "h", "predicate": "intention", "intention": value}], None, [], [])
    assert not checks and not issues and "intention_coreference_and_visibility_unverified" in missing


@pytest.mark.parametrize("field,bad", [("action_quote", "показал"), ("object_quote", "птица"),
    ("recipient_quote", "Саша"), ("actor_quote", "потом"), ("visibility", "everyone"),
    ("modality", "narrated_observation"), ("recipient_entity_id", "missing")])
def test_no_fabricated_quote_identity_or_visibility(field, bad):
    db, value, _ = input_data()
    value[field] = bad
    with pytest.raises(HTTPException):
        validate_entities(db, "p", "tim", value, QUOTE, TEXT)


def test_intention_cannot_cross_projects_or_name_a_different_holder():
    db, value, entities = input_data()
    with pytest.raises(HTTPException): validate_entities(db, "p", "sonya", value, QUOTE, TEXT)
    entities["sonya"].project_id = "other"
    with pytest.raises(HTTPException): validate_entities(db, "p", "tim", value, QUOTE, TEXT)


def test_inflected_names_stay_proposals_without_adding_aliases():
    db, value, entities = input_data()
    entities["sonya"].aliases = []
    entities["letter"].name = "Письмо без адреса"
    assert validate_entities(db, "p", "tim", value, QUOTE, TEXT) == value
    assert entities["sonya"].aliases == []


def test_review_requires_two_real_distinct_models_and_explicit_modality():
    import copy
    from bookfactory.intention_review import METHOD, verify
    from bookfactory.literature import manifest_hash
    _, intention, _ = input_data()
    fact = {"predicate": "intention", "subject_entity_id": "tim", "quote": QUOTE, "intention": intention}
    rev = SimpleNamespace(id="r", scene_id="s", text=TEXT)
    evidence = {"method": METHOD, "revision_id": "r", "fact_hash": manifest_hash(fact),
                "quote": QUOTE, "intention_hash": manifest_hash(intention)}
    source = {"project_id": "p", "scene_id": "s", "scene_revision_id": "r", "text": TEXT, "intention_evidence": evidence}
    routing, steps = {}, []
    for role, provider, model in (("intention_reviewer_a", "openai", "first"), ("intention_reviewer_b", "deepseek", "second")):
        routing[role] = {"provider": provider, "model": model}
        output = {**evidence, "actor_coreference": "PASS", "object_identity": "PASS", "recipient_identity": "PASS",
                  "narrated_intention": "PASS", "actor_only_visibility": "PASS", "action_not_shown_completed": "PASS", "reason": "Основано на цитате"}
        steps.append({"role": role, "status": "succeeded", "target_revision_id": "r", "source_manifest_hash": manifest_hash(source),
                      "provider": provider, "model": model, "actual_model": model, "transport": "provider", "output": output})
    run = SimpleNamespace(project_id="p", scene_id="s", kind="intention_review", status="succeeded", source=source, routing={"bindings": routing}, steps=steps)
    # Fabricated responses exercise validation only, not real provider calls.
    assert verify(run, rev, fact)["status"] == "reviewed"
    for field in ("actor_coreference", "object_identity", "recipient_identity", "narrated_intention", "actor_only_visibility", "action_not_shown_completed"):
        changed = copy.deepcopy(run)
        changed.steps[1]["output"][field] = "INCONCLUSIVE"
        with pytest.raises(HTTPException): verify(changed, rev, fact)
    changed = copy.deepcopy(run); changed.steps[1]["transport"] = "test"
    with pytest.raises(HTTPException): verify(changed, rev, fact)
    changed = copy.deepcopy(run); changed.steps[1]["actual_model"] = "first"
    with pytest.raises(HTTPException): verify(changed, rev, fact)


def test_http_intention_is_only_a_versioned_proposal_and_roundtrips_as_history(fixture):
    import hashlib
    from bookfactory import jobs, literature, omission_proposals, archive_full
    from bookfactory.correction_snapshot import build
    client, factory, project, scene, actor, _, _, _ = fixture
    client.app.include_router(omission_proposals.router, prefix="/api/v1")
    client.app.include_router(archive_full.router, prefix="/api/v1")
    base = f"/api/v1/projects/{project}"
    updated = client.put(base + f"/scenes/{scene['id']}", json={"text": TEXT, "expected_revision_id": scene["revision_id"]})
    assert updated.status_code == 200, updated.text
    scene = updated.json()
    letter = client.post(base + "/entities", json={"name": "Письмо без адреса", "kind": "item"}).json()["id"]
    owl = client.post(base + "/entities", json={"name": "Соня", "kind": "character"}).json()["id"]
    with factory.begin() as db:
        revision = db.get(literature.Revision, scene["revision_id"])
        source = jobs.scene_context(db, project, scene["id"])
        source_hash = literature.manifest_hash(source)
        raw = {"facts": []}
        extractor = {"role": "extractor", "status": "succeeded", "target_revision_id": revision.id,
                     "source_manifest_hash": source_hash, "output": raw, "extraction": {"ids": [], "rejected": []}}
        offset = TEXT.index(QUOTE)
        issue = {"category": "EXTRACTION_OMISSION", "quote": QUOTE, "start_offset": offset,
                 "end_offset": offset + len(QUOTE), "quote_sha256": hashlib.sha256(QUOTE.encode()).hexdigest(),
                 "reviewer_role": "continuity_reviewer", "description": "Пропущено решение", "suggestion": "Проверить намерение"}
        run_id = literature.uid()
        snap = build(project, scene["id"], run_id, revision, source_hash, extractor, [], [issue])
        coverage = {"source_manifest_hash": source_hash, "extraction_snapshot_v1": snap}
        report = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene["id"], revision_id=revision.id,
                                       status="FAIL", issues=[issue], coverage=coverage)
        db.add(report)
        db.add(jobs.Run(id=run_id, project_id=project, scene_id=scene["id"], kind="review", body_hash="test",
            status="paused_review", stage=3, source=source, routing={}, instructions="", steps=[extractor,
                {"role": "final_validate", "output": {"id": report.id, "coverage": coverage}}]))
        report_id = report.id
    _, intention, _ = input_data()
    intention.update(actor_entity_id=actor, object_entity_id=letter, recipient_entity_id=owl)
    body = {"expected_revision_id": scene["revision_id"], "expected_snapshot_hash": snap["snapshot_hash"],
            "omission_hash": literature.manifest_hash(issue), "expected_version": 0, "subject_entity_id": actor,
            "predicate": "intention", "value": "показать письмо Соне", "intention": intention,
            "timing": {"at": "101", "calendar_id": "story", "layer": "reality", "justification": "Утром", "quote": QUOTE}}
    response = client.post(base + f"/scenes/{scene['id']}/validations/{report_id}/omission-proposals", json=body)
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "pending_review"
    with factory() as db:
        from bookfactory.corrected_span_coverage import build_effective_snapshot
        proposals, _ = omission_proposals.latest_for_snapshot(db, project, scene["id"], snap)
        derivative = build_effective_snapshot(snap, db.get(literature.Revision, scene["revision_id"]), proposals)
        candidate = derivative["effective_facts"][0]
        assert candidate["predicate"] == "intention" and candidate["intention"]["modality"] == "narrated_intention"
        assert candidate["intention"]["visibility"] == "actor_only"
        assert db.get(literature.Scene, scene["id"]).accepted_revision_id is None
    exported = client.get(base + "/archive-export")
    assert exported.status_code == 200, exported.text
    restored = client.post("/api/v1/archives/import", files={"file": ("project.zip", exported.content, "application/zip")})
    assert restored.status_code == 201, restored.text
    assert restored.json()["content_hash_verified"] is True
    from sqlalchemy import select
    from bookfactory.archived_omission_proposals import ArchivedOmissionProposal
    with factory() as db:
        row = db.scalar(select(ArchivedOmissionProposal).where(ArchivedOmissionProposal.project_id == restored.json()["id"]))
        assert row and row.entity_id != actor and row.object_entity_id != letter and row.recipient_entity_id != owl
        assert db.get(omission_proposals.OmissionProposal, row.id) is None
        assert row.original["record"]["payload"]["intention"]["object_entity_id"] == letter
        new_scene = row.scene_id
    history = client.get(f"/api/v1/projects/{restored.json()['id']}/scenes/{new_scene}/omission-proposal-history")
    assert history.status_code == 200, history.text
    assert history.json()["items"][0]["status"] == "restored_unverified"
    reexport = client.get(f"/api/v1/projects/{restored.json()['id']}/archive-export")
    assert reexport.status_code == 200, reexport.text
    again = client.post("/api/v1/archives/import", files={"file": ("again.zip", reexport.content, "application/zip")})
    assert again.status_code == 201, again.text
    assert again.json()["content_hash_verified"] is True
    # Even if the outer checksums are recalculated, changing the intended
    # recipient must not silently remap the reviewed entity to another one.
    import io, json, zipfile
    with zipfile.ZipFile(io.BytesIO(exported.content)) as source_zip:
        parts = {name: source_zip.read(name) for name in source_zip.namelist()}
    data = json.loads(parts["project.json"])
    data["archived_omission_proposals"][0]["recipient_entity_id"] = actor
    parts["project.json"] = json.dumps(data, ensure_ascii=False).encode()
    manifest_data = json.loads(parts["manifest.json"])
    manifest_data["sha256"] = hashlib.sha256(parts["project.json"]).hexdigest()
    manifest_data["content_sha256"] = archive_full.content_hash(archive_full.Archive.model_validate(data))
    parts["manifest.json"] = json.dumps(manifest_data, ensure_ascii=False).encode()
    altered = io.BytesIO()
    with zipfile.ZipFile(altered, "w", zipfile.ZIP_DEFLATED) as z:
        for name, value in parts.items(): z.writestr(name, value)
    bad = client.post("/api/v1/archives/import", files={"file": ("bad.zip", altered.getvalue(), "application/zip")})
    assert bad.status_code == 422, bad.text


def test_intention_is_visible_only_to_owner_point_of_view(fixture):
    from bookfactory import literature, semantic
    from bookfactory.context_facts import visible_facts
    client, factory, project, scene, actor, _, _, _ = fixture
    owl = client.post(f"/api/v1/projects/{project}/entities", json={"name": "Соня", "kind": "character"}).json()["id"]
    with factory.begin() as db:
        fact = literature.Fact(id=literature.uid(), project_id=project, subject="Тим", predicate="intention", value="показать письмо",
            source_type="manual", status="accepted", modality="narrated_observation", holder="Тим")
        scope = semantic.SceneScope(project_id=project, scene_id=scene["id"], at=1, reading_order=1,
                                    calendar_id="story", layer="reality", pov_id=owl)
        db.add_all([fact, scope]); db.flush()
        assert fact.id not in {x["id"] for x in visible_facts(db, project, scene["id"])}
        scope.pov_id = actor; db.flush()
        assert fact.id in {x["id"] for x in visible_facts(db, project, scene["id"])}
        scope.pov_id = None; db.flush()
        assert fact.id not in {x["id"] for x in visible_facts(db, project, scene["id"])}
