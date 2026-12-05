"""Synthetic author decisions remain scoped, versioned and non-canonical."""

import copy
import os

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import extraction_decisions as decisions, jobs, literature, semantic
from bookfactory.db import get_db


@pytest.fixture
def fixture(isolated_engine, request):
    from bookfactory import assertion_anchors
    app = FastAPI()
    app.include_router(assertion_anchors.router, prefix="/api/v1")
    app.include_router(literature.router, prefix="/api/v1")
    app.include_router(semantic.router, prefix="/api/v1")
    app.include_router(decisions.router, prefix="/api/v1")
    factory = sessionmaker(isolated_engine, expire_on_commit=False)

    def db_override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = db_override
    with TestClient(app) as client:
        p = client.post("/api/v1/projects", json={"title": "Мир"}).json()["id"]
        base = f"/api/v1/projects/{p}"
        b = client.post(base + "/books", json={"title": "Книга"}).json()["id"]
        modality = getattr(request, "param", "narrated_observation")
        narrated = modality == "narrated_observation"
        s = client.post(base + f"/books/{b}/scenes", json={
            "title": "Утро", "text": "Тим открыл ставни, поставил чайник и разобрал письма." if narrated else "— Открыть ставни?"
        }).json()
        actor = client.post(base + "/entities", json={"name": "Тим", "kind": "character"}).json()["id"]
        with factory.begin() as db:
            source = jobs.scene_context(db, p, s["id"])
            raw = {"subject": "Тим", "predicate": "unclassified", "value": "утренние дела",
                   "quote": s["text"], "modality": modality, "holder": None, "basis_event_id": None}
            if not narrated:
                raw.update(predicate="opened", value="ставни открыты")
            evidence = literature.save_ai_extractions(db, p, s["id"], s["revision_id"], [raw])
            run = jobs.Run(id=literature.uid(), project_id=p, scene_id=s["id"], kind="review", body_hash="fixture",
                status="paused_review", stage=3, source=source, routing={}, instructions="", steps=[{
                    "role": "extractor", "status": "succeeded", "target_revision_id": s["revision_id"],
                    "source_manifest_hash": literature.manifest_hash(source), "output": {"facts": [raw]},
                    "extraction": evidence,
                }])
            db.add(run)
            run_id, fact_id = run.id, evidence["ids"][0]
        path = base + f"/scenes/{s['id']}/extractions/{run_id}/{fact_id}/decisions"
        yield client, factory, p, s, actor, run_id, fact_id, path


def test_review_exposes_exact_anchor_and_rejects_changed_evidence(fixture):
    client, factory, p, s, actor, run_id, fact_id, path = fixture
    source = client.get(path).json()
    assert source["anchor"] is None and not source["accepted"]
    assert source["fact"]["start_offset"] == 0
    assert source["fact"]["end_offset"] == len(s["text"])
    url = path.split("/extractions/")[0] + "/assertion-time-anchor"
    body = dict(expected_revision_id=s["revision_id"], fact_id=fact_id, at="9007199254740993",
                calendar_id="story", layer="reality", justification="По авторской хронологии",
                expected_evidence_fingerprint=source["evidence_fingerprint"])
    assert client.put(url,json={**body,"expected_evidence_fingerprint":"0"*64}).status_code == 409
    created = client.put(url,json=body)
    assert created.status_code == 200, created.text
    assert client.put(url,json=body).status_code == 409
    response = client.get(path)
    assert response.status_code == 200, response.text
    updated = response.json()
    assert updated["anchor"] == created.json()
    assert updated["anchor"]["at"] == body["at"]
    assert updated["context_hash"] != source["context_hash"]
    with factory() as db:
        assert db.get(literature.Scene,s["id"]).accepted_revision_id is None
        assert db.get(literature.Fact,fact_id).status == "proposal"


def test_accepted_scene_exposes_only_first_proposal_anchor(fixture, monkeypatch):
    client, factory, p, scene, _, _, fact_id, path = fixture
    with factory.begin() as db:
        db.get(literature.Scene, scene["id"]).accepted_revision_id = scene["revision_id"]
    source = client.get(path).json()
    assert source["accepted"] and source["can_set_anchor"] and source["anchor"] is None
    url = path.split("/extractions/")[0] + "/assertion-time-anchor"
    body = dict(expected_revision_id=scene["revision_id"], fact_id=fact_id, at="1",
                calendar_id="story", layer="reality", justification="Утро в сцене",
                expected_evidence_fingerprint=source["evidence_fingerprint"], expected_version=None)
    assert client.put(url, json=body).status_code == 200
    # This fixture has no canon commit for its artificial accepted pointer.
    # The source eligibility still has to reflect the persisted anchor.
    monkeypatch.setattr(jobs, "scene_context", lambda *args: {})
    response = client.get(path)
    assert response.status_code == 200, response.text
    updated = response.json()
    assert updated["accepted"] and not updated["can_set_anchor"]
    assert client.put(url, json={**body, "expected_version": 1, "at": "2"}).status_code == 409
    with factory.begin() as db:
        db.get(literature.Fact, fact_id).status = "accepted"
    assert not client.get(path).json()["can_set_anchor"]


def preflight(client, path):
    response = client.get(path)
    assert response.status_code == 200, response.text
    source = response.json()
    return {"expected_revision_id": source["revision_id"], "expected_manifest_hash": source["original_manifest_hash"],
            "expected_output_hash": source["original_output_hash"], "expected_evidence_fingerprint": source["evidence_fingerprint"],
            "expected_context_hash": source["context_hash"], "expected_version": 0}


@pytest.mark.parametrize("fixture", ["dialogue", "belief", "plan", "uncertain_memory"], indirect=True)
def test_non_narrated_decision_survives_recheck_without_becoming_an_event(fixture):
    client, factory, project, scene, _, _, fact_id, path = fixture
    body = {**preflight(client, path), "kind": "reject_inaccurate",
            "reason": "Вопрос не доказывает, что ставни открыты"}
    result = client.post(path, json=body)
    assert result.status_code == 201, result.text
    assert client.get(path).json()["anchor"] is None
    url = path.split("/extractions/")[0] + "/assertion-time-anchor"
    anchor = dict(expected_revision_id=scene["revision_id"], fact_id=fact_id, at="10",
                  calendar_id="story", layer="reality", justification="Попытка привязки",
                  expected_evidence_fingerprint=body["expected_evidence_fingerprint"])
    assert client.put(url, json=anchor).status_code == 409
    with factory.begin() as db:
        context = jobs.scene_context(db, project, scene["id"])
        assert [d["id"] for d in context["extraction_decisions"]] == [result.json()["id"]]
        fact = db.get(literature.Fact, fact_id)
        assert fact.status == "proposal"
        fact.quote_sha256 = "0" * 64
    assert client.get(path).status_code == 409
    with factory() as db, pytest.raises(HTTPException) as error:
        decisions.latest_scene_decisions(db, project, scene["id"], scene["revision_id"])
    assert error.value.status_code == 409


def test_event_atoms_are_evidence_backed_and_do_not_change_canon(fixture):
    client, factory, project, scene, actor, run, fact_id, path = fixture
    body = {**preflight(client, path), "kind": "classify_event", "reason": "Разделение действий",
            "atoms": [{"quote": quote, "action": description, "actor_entity_id": actor,
                       "consequences": "unknown", "consequences_reason": "Требует независимой проверки"}
                      for quote, description in [("открыл ставни", "открыл ставни"),
                          ("поставил чайник", "поставил чайник"), ("разобрал письма", "разобрал письма")]]}
    created = client.post(path, json=body)
    assert created.status_code == 201, created.text
    data = created.json()
    assert len(data["payload"]["atoms"]) == 3 and data["active"]
    assert all(x["consequences"] == "unknown" for x in data["payload"]["atoms"])
    with factory() as db:
        fact = db.get(literature.Fact, fact_id)
        assert fact.status == "proposal" and fact.predicate == "unclassified"
        assert db.get(literature.Scene, scene["id"]).accepted_revision_id is None
        latest = decisions.latest_scene_decisions(db, project, scene["id"], scene["revision_id"])
        assert latest[0]["evidence_snapshot"]["quote"] == scene["text"]
        assert "context_snapshot" not in latest[0]


def test_scope_conflicts_stale_and_immutable_versions(fixture):
    client, factory, project, scene, actor, run, fact_id, path = fixture
    first = {**preflight(client, path), "kind": "resolve_entity", "reason": "Указан в тексте",
             "target": "subject", "entity_id": actor}
    response = client.post(path, json=first)
    assert response.status_code == 201, response.text
    first_id = response.json()["id"]
    assert client.post(path, json=first).status_code == 409
    conflict = {**preflight(client, path), "kind": "reject_inaccurate", "reason": "Ошибочно"}
    assert client.post(path, json=conflict).status_code == 409
    revoked = {**preflight(client, path), "kind": "resolve_entity", "reason": "Повторное рассмотрение",
               "expected_version": 1, "active": False, "target": "subject"}
    response = client.post(path, json=revoked)
    assert response.status_code == 201 and response.json()["supersedes_id"] == first_id
    assert client.get(path).json()["decisions"] == []
    audit = client.get(path).json()["history"]
    assert [(d["version"], d["active"]) for d in audit] == [(2, False), (1, True)]
    assert "context_snapshot" not in audit[0]
    conflict = {**preflight(client, path), "kind": "reject_inaccurate", "reason": "Ошибочно"}
    assert client.post(path, json=conflict).status_code == 201
    other = client.post("/api/v1/projects", json={"title": "Другой"}).json()["id"]
    assert client.get(path.replace(project, other)).status_code == 404
    with factory() as db:
        rows = db.scalars(select(decisions.ExtractionDecision).order_by(decisions.ExtractionDecision.created_at)).all()
        assert len(rows) == 3 and rows[0].active and not rows[1].active


def test_corrections_require_valid_citations_scope_and_live_evidence(fixture):
    client, factory, project, scene, actor, run, fact_id, path = fixture
    correct = {**preflight(client, path), "kind": "correct_assertion", "reason": "Исправить вывод",
               "corrections": [{"quote": "открыл ставни", "subject_entity_id": actor,
                                "predicate": "unclassified", "value": "открыл ставни"}]}
    bad = copy.deepcopy(correct)
    bad["corrections"][0]["quote"] = "открыл почту"
    assert client.post(path, json=bad).status_code == 422
    bad = copy.deepcopy(correct)
    bad["expected_context_hash"] = "0" * 64
    assert client.post(path, json=bad).status_code == 409
    assert client.post(path, json=correct).status_code == 201
    with factory.begin() as db:
        db.get(literature.Fact, fact_id).value = "другая формулировка"
    with factory() as db:
        with pytest.raises(HTTPException):
            decisions.latest_scene_decisions(db, project, scene["id"], scene["revision_id"])


def test_stale_revision_and_branch_are_rejected(fixture):
    client, factory, project, scene, actor, run, fact_id, path = fixture
    body = {**preflight(client, path), "kind": "resolve_entity", "reason": "Из текста", "target": "subject", "entity_id": actor}
    with factory.begin() as db:
        job = db.get(jobs.Run, run)
        job.source = {**job.source, "branch_id": "other"}
    assert client.post(path, json=body).status_code == 409


def test_event_rejects_overlap_unsupported_quote_and_foreign_actor(fixture):
    client, factory, project, scene, actor, run, fact_id, path = fixture
    base = {**preflight(client, path), "kind": "classify_event", "reason": "Разделение",
            "atoms": [{"quote": "открыл ставни", "action": "открыл ставни", "actor_entity_id": actor,
                       "consequences": "unknown", "consequences_reason": "Требует проверки"}]}
    other = client.post("/api/v1/projects", json={"title": "Другой"}).json()["id"]
    foreign = client.post(f"/api/v1/projects/{other}/entities", json={"name": "Тим", "kind": "character"}).json()["id"]
    bad = copy.deepcopy(base)
    bad["atoms"][0]["actor_entity_id"] = foreign
    assert client.post(path, json=bad).status_code == 422
    bad = copy.deepcopy(base)
    bad["atoms"][0]["quote"] = "порвал письма"
    assert client.post(path, json=bad).status_code == 422
    bad = copy.deepcopy(base)
    bad["atoms"].append({**bad["atoms"][0], "quote": "ставни"})
    assert client.post(path, json=bad).status_code == 422
    bad = copy.deepcopy(base)
    bad["atoms"][0]["consequences_reason"] = "  "
    assert client.post(path, json=bad).status_code == 422


def test_saved_context_and_evidence_tampering_fails_closed(fixture):
    client, factory, project, scene, actor, run, fact_id, path = fixture
    body = {**preflight(client, path), "kind": "resolve_entity", "reason": "Из текста",
            "target": "subject", "entity_id": actor}
    response = client.post(path, json=body)
    assert response.status_code == 201, response.text
    decision_id = response.json()["id"]
    with factory.begin() as db:
        row = db.get(decisions.ExtractionDecision, decision_id)
        row.context_snapshot = {**row.context_snapshot, "scene_title": "Подмена"}
    with factory() as db:
        with pytest.raises(HTTPException):
            decisions.latest_scene_decisions(db, project, scene["id"], scene["revision_id"])


def test_subject_and_holder_have_independent_versions(fixture):
    client, factory, project, scene, actor, run, fact_id, path = fixture
    with factory.begin() as db:
        fact = db.get(literature.Fact, fact_id)
        fact.holder = "Тим"
        job = db.get(jobs.Run, run)
        steps = copy.deepcopy(job.steps)
        steps[0]["output"]["facts"][0]["holder"] = "Тим"
        job.steps = steps
    for target in ("subject", "holder"):
        body = {**preflight(client, path), "kind": "resolve_entity", "reason": "Из текста",
                "target": target, "entity_id": actor}
        response = client.post(path, json=body)
        assert response.status_code == 201, response.text
        assert response.json()["version"] == 1
    assert {d["slot"] for d in client.get(path).json()["decisions"]} == {"subject", "holder"}
    revoke = {**preflight(client, path), "kind": "resolve_entity", "reason": "Отзыв",
              "target": "holder", "expected_version": 1, "active": False}
    assert client.post(path, json=revoke).status_code == 201
    assert [d["slot"] for d in client.get(path).json()["decisions"]] == ["subject"]


def test_decisions_cannot_change_accepted_revision_in_any_branch(fixture):
    from bookfactory.branches import Branch, BranchHead
    client, factory, project, scene, actor, run, fact_id, path = fixture
    body = {**preflight(client, path), "kind": "resolve_entity", "reason": "Из текста",
            "target": "subject", "entity_id": actor}
    with factory.begin() as db:
        branch = Branch(id=literature.uid(), project_id=project, title="alternate", is_main=False, parent_snapshot={})
        db.add(branch)
        db.flush()
        db.add(BranchHead(branch_id=branch.id, scene_id=scene["id"],
                          draft_revision_id=scene["revision_id"], accepted_revision_id=scene["revision_id"]))
    response = client.post(path, json=body)
    assert response.status_code == 409


@pytest.mark.parametrize("field", ["output", "evidence", "source"])
def test_original_extraction_tampering_invalidates_saved_decision(fixture, field):
    client, factory, project, scene, actor, run, fact_id, path = fixture
    body = {**preflight(client, path), "kind": "resolve_entity", "reason": "Из текста",
            "target": "subject", "entity_id": actor}
    assert client.post(path, json=body).status_code == 201
    with factory.begin() as db:
        job = db.get(jobs.Run, run)
        if field == "source":
            job.source = {**job.source, "scene_title": "Подмена"}
        else:
            steps = copy.deepcopy(job.steps)
            if field == "output":
                steps[0]["output"]["facts"][0]["value"] = "Подмена"
            else:
                steps[0]["extraction"]["ids"] = [literature.uid()]
            job.steps = steps
    with factory() as db:
        with pytest.raises(HTTPException):
            decisions.latest_scene_decisions(db, project, scene["id"], scene["revision_id"])


def test_atom_timing_records_unique_evidence_and_big_tick():
    from types import SimpleNamespace
    from fastapi import HTTPException
    from bookfactory.extraction_decisions import AtomTime, EventAtom, _atom_payload

    quote = "Тим открыл ставни."
    timing = AtomTime(at="9007199254740993", calendar_id="story", layer="reality",
                      justification="Начало сцены", quote=quote)
    atom = EventAtom(quote=quote, action="открыл", actor_entity_id="tim",
                     consequences="unknown", consequences_reason="Требуется проверка", timing=timing)
    saved = _atom_payload(atom, SimpleNamespace(text=quote))
    assert saved["timing"]["at"] == "9007199254740993"
    assert saved["timing"]["start_offset"] == 0
    assert saved["timing"]["end_offset"] == len(quote)
    with pytest.raises(HTTPException):
        _atom_payload(atom, SimpleNamespace(text=quote + quote))
