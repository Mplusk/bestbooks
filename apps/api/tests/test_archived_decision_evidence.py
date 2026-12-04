"""Archived model evidence is read-only and must retain its original hashes."""

import copy
import hashlib
import io
import json
import os
import zipfile
import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory.archived_decision_evidence import validate_provenance, validate_decision_provenance
from bookfactory.literature import digest, manifest_hash
from test_extraction_decisions import fixture, preflight  # noqa: F401


def test_archived_evidence_rejects_tampering_and_ambiguous_quotes():
    text = "Тим открыл окно."
    fact = {"subject": "Тим", "predicate": "opened", "value": "окно", "quote": text,
            "modality": "narrated_observation", "holder": None, "basis_event_id": None}
    evidence = {**fact, "start_offset": 0, "end_offset": len(text), "quote_sha256": digest(text)}
    source, output = {"text": text}, {"facts": [fact]}
    hashes = {"source_hash": manifest_hash(source), "output_hash": manifest_hash(output), "text": text}
    validate_provenance(source, output, evidence, **hashes)
    bad = copy.deepcopy(evidence)
    bad["value"] = "дверь"
    with pytest.raises(ValueError):
        validate_provenance(source, output, bad, **hashes)
    bad = {**evidence, "start_offset": True}
    with pytest.raises(ValueError):
        validate_provenance(source, output, bad, **hashes)
    with pytest.raises(ValueError):
        validate_provenance({"text": text + text}, output, evidence, **hashes)


def test_archived_decision_links_exact_original_fact():
    text = "Тим открыл окно."
    fact = {"subject": "Тим", "predicate": "opened", "value": "окно", "quote": text,
            "modality": "narrated_observation", "holder": None, "basis_event_id": None}
    evidence = {**fact, "start_offset": 0, "end_offset": len(text), "quote_sha256": digest(text)}
    source = {"text": text, "scene_revision_id": "revision"}
    output = {"facts": [fact]}
    decision = {"run_id": "run", "project_id": "project", "scene_id": "scene", "revision_id": "revision", "fact_id": "fact",
                "evidence_snapshot": evidence, "original_manifest_hash": manifest_hash(source),
                "original_output_hash": manifest_hash(output), "context_snapshot": {}, "context_hash": manifest_hash({})}
    parts = ["revision", *[evidence.get(k) for k in ("subject", "predicate", "value", "modality", "holder",
             "basis_event_id", "quote_sha256", "start_offset", "end_offset")]]
    decision["evidence_fingerprint"] = hashlib.sha256(json.dumps(parts, ensure_ascii=False,
        separators=(",", ":")).encode()).hexdigest()
    step = {"role": "extractor", "status": "succeeded", "target_revision_id": "revision",
            "source_manifest_hash": manifest_hash(source), "output": output,
            "extraction": {"ids": ["fact"], "rejected": []}}
    provenance = {"decision": decision, "run": {"id": "run", "kind": "review", "project_id": "project", "scene_id": "scene", "source": source}, "step": step}
    validate_decision_provenance(provenance, text=text)
    tampered = copy.deepcopy(provenance)
    tampered["step"]["extraction"]["ids"] = ["other"]
    with pytest.raises(ValueError):
        validate_decision_provenance(tampered, text=text)


def test_archived_history_roundtrip_remains_non_executable(fixture):
    from sqlalchemy import select
    from bookfactory.archived_decisions import ArchivedDecision, ArchivedDecisionCanon
    from bookfactory.assertion_anchors import assertion_fingerprint
    from bookfactory.branches import CanonCommit, main_branch
    from bookfactory.jobs import Run
    from bookfactory.literature import Fact, Revision, Validation, uid
    from bookfactory.history import router as history_router

    client, factory, project, scene, actor, run_id, fact_id, path = fixture
    client.app.include_router(history_router, prefix="/api/v1")
    with factory.begin() as db:
        run, fact = db.get(Run, run_id), db.get(Fact, fact_id)
        revision = db.get(Revision, scene["revision_id"])
        step = run.steps[0]
        evidence = {k: getattr(fact, k) for k in ("subject", "predicate", "value", "quote", "modality",
                    "holder", "basis_event_id", "start_offset", "end_offset", "quote_sha256")}
        history_id = uid()
        timing = {"at": "101", "calendar_id": "story", "layer": "reality", "justification": "Утро",
                  "quote": fact.quote, "start_offset": fact.start_offset, "end_offset": fact.end_offset,
                  "quote_sha256": fact.quote_sha256}
        decision = {"id": history_id, "run_id": run_id, "project_id": project, "scene_id": scene["id"], "revision_id": revision.id,
                    "fact_id": fact_id, "evidence_snapshot": evidence, "context_snapshot": {},
                    "context_hash": manifest_hash({}), "original_manifest_hash": manifest_hash(run.source),
                    "original_output_hash": manifest_hash(step["output"]),
                    "evidence_fingerprint": assertion_fingerprint(fact, revision),
                    "kind": "correct_assertion", "active": True, "slot": "", "version": 1, "supersedes_id": None,
                    "payload": {"corrections": [{"subject_entity_id": actor, "predicate": "opened",
                                "value": "ставни", "quote": fact.quote,
                                "holder_entity_id": None, "basis_event_id": None, "timing": timing}]}}
        provenance = {"decision": decision, "run": {"id": run_id, "kind": "review", "project_id": project,
                      "scene_id": scene["id"], "source": run.source}, "step": step}
        db.add(ArchivedDecision(id=history_id, project_id=project, scene_id=scene["id"],
                               revision_id=revision.id, fact_id=fact_id, provenance=provenance))
        db.flush()
        accepted = Fact(id=uid(), project_id=project, subject="Тим", predicate="opened", value="ставни",
                        source_type="author_correction", status="accepted", source_revision_id=revision.id,
                        quote=fact.quote, quote_sha256=fact.quote_sha256, start_offset=fact.start_offset,
                        end_offset=fact.end_offset, modality="narrated_observation")
        proposal = {"decision_id": history_id, "original_fact_id": fact_id, "kind": "correct_assertion",
                    "entity_id": actor, "predicate": "opened", "value": "ставни", "quote": fact.quote,
                    "holder_entity_id": None, "basis_event_id": None, "time_status": "author_declared", "timing": timing}
        check = Validation(id=uid(), project_id=project, scene_id=scene["id"], revision_id=revision.id,
                           status="PASS", coverage={"kind": "final_validation", "not_run": [],
                               "approved_decision_ids": [history_id], "canon_fact_ids": [accepted.id],
                               "decision_proposals": [proposal], "verified_decision_proposals": [{"proposal_hash": manifest_hash(proposal), "status": "PASS"}]}, issues=[])
        db.add_all([accepted, check])
        db.flush()
        branch = main_branch(db, project)
        commit = CanonCommit(id=uid(), project_id=project, branch_id=branch.id, scene_id=scene["id"],
                             revision_id=revision.id, validation_id=check.id, snapshot={}, fact_ids=[accepted.id])
        db.add(commit)
        db.flush()
        evidence = {"decision": history_id, "validation": check.id, "quote_sha256": accepted.quote_sha256,
                    "start": accepted.start_offset, "end": accepted.end_offset,
                    "original": provenance["decision"]["evidence_snapshot"],
                    "correction": {"subject_entity_id": actor, "predicate": accepted.predicate,
                                   "value": accepted.value, "quote": accepted.quote,
                                   "holder_entity_id": None, "basis_event_id": None, "timing": timing},
                    "verified_proposal": proposal}
        db.add(ArchivedDecisionCanon(id=uid(), project_id=project, scene_id=scene["id"], revision_id=revision.id,
            commit_id=commit.id, original_fact_id=fact_id, decision_id=history_id, validation_id=check.id,
            accepted_fact_id=accepted.id, evidence=evidence, evidence_hash=manifest_hash(evidence),
            identity_bindings={"subject_entity_original": actor, "subject_entity_id": actor,
                "holder_entity_original": None, "holder_entity_id": None,
                "basis_event_original": None, "basis_event_id": None,
                "subject_entity_snapshot": {"name": "Тим", "kind": "character"},
                "holder_entity_snapshot": None, "basis_event_snapshot": None,
                "original_proposal": proposal, "original_proposal_hash": manifest_hash(proposal)}))
    response = client.get(f"/api/v1/projects/{project}/archive-export")
    assert response.status_code == 200, response.text
    original = zipfile.ZipFile(io.BytesIO(response.content))
    contents = {name: original.read(name) for name in original.namelist()}
    manifest = json.loads(contents["manifest.json"])
    project_data = json.loads(contents["project.json"])
    project_data["archived_decisions"][0]["provenance"]["step"]["output"]["facts"][0]["value"] = "подмена"
    payload = json.dumps(project_data, ensure_ascii=False).encode()
    manifest["sha256"] = hashlib.sha256(payload).hexdigest()
    contents["project.json"] = payload
    contents["manifest.json"] = json.dumps(manifest, ensure_ascii=False).encode()
    altered = io.BytesIO()
    with zipfile.ZipFile(altered, "w", zipfile.ZIP_DEFLATED) as z:
        for name, value in contents.items():
            z.writestr(name, value)
    rejected = client.post("/api/v1/archives/import", files={"file": ("bad.zip", altered.getvalue(), "application/zip")})
    assert rejected.status_code == 422, rejected.text
    restored = client.post("/api/v1/archives/import", files={"file": ("project.zip", response.content, "application/zip")})
    assert restored.status_code == 201, restored.text
    assert restored.json()["content_hash_verified"] is True
    historical = client.get(f"/api/v1/projects/{restored.json()['id']}/history").json()
    row = next(item for item in historical if item["kind"] == "extraction_decision")
    assert row["read_only"] and row["data"]["status"] == "restored_unverified"
    with factory() as db:
        rows = db.scalars(select(ArchivedDecision).where(ArchivedDecision.project_id == restored.json()["id"])).all()
        assert len(rows) == 1 and rows[0].provenance == provenance
        assert rows[0].scene_id != scene["id"] and rows[0].revision_id != revision.id
        links = db.scalars(select(ArchivedDecisionCanon).where(ArchivedDecisionCanon.project_id == restored.json()["id"])).all()
        assert len(links) == 1 and links[0].decision_id == rows[0].id
        assert links[0].evidence["decision"] == rows[0].id and links[0].evidence_hash == manifest_hash(links[0].evidence)


def test_live_decision_roundtrip(fixture):
    from sqlalchemy import select
    from bookfactory.archived_decisions import ArchivedDecision
    from bookfactory.extraction_decisions import ExtractionDecision
    from bookfactory.jobs import Run

    client, factory, project, scene, actor, run_id, fact_id, path = fixture
    body = {**preflight(client, path), "kind": "resolve_entity", "reason": "Из текста",
            "target": "subject", "entity_id": actor}
    assert client.post(path, json=body).status_code == 201
    exported = client.get(f"/api/v1/projects/{project}/archive-export")
    assert exported.status_code == 200, exported.text
    restored = client.post("/api/v1/archives/import", files={"file": ("project.zip", exported.content, "application/zip")})
    assert restored.status_code == 201, restored.text
    with factory() as db:
        imported_project = restored.json()["id"]
        history = db.scalars(select(ArchivedDecision).where(ArchivedDecision.project_id == imported_project)).all()
        assert len(history) == 1 and history[0].provenance["run"]["id"] == run_id
        assert not db.scalars(select(ExtractionDecision).where(ExtractionDecision.project_id == imported_project)).all()
        assert not db.scalars(select(Run).where(Run.project_id == imported_project)).all()


def test_live_canon_roundtrip(fixture):
    from sqlalchemy import select
    from bookfactory import archive_full
    from bookfactory.archived_decisions import ArchivedDecisionCanon
    from bookfactory.branches import CanonCommit, main_branch
    from bookfactory.decision_canon import DecisionCanonProvenance
    from bookfactory.literature import Fact, Validation, uid

    client, factory, project, scene, actor, run_id, fact_id, path = fixture
    other = client.post(f"/api/v1/projects/{project}/entities", json={"name": "Другой", "kind": "character"}).json()["id"]
    atom = {"subject_entity_id": actor, "predicate": "opened", "value": "ставни",
            "quote": scene["text"], "holder_entity_id": None, "basis_event_id": None,
            "timing": {"at": "101", "calendar_id": "story", "layer": "reality",
                       "justification": "Утро", "quote": scene["text"]}}
    body = {**preflight(client, path), "kind": "correct_assertion", "reason": "Из текста", "corrections": [atom]}
    response = client.post(path, json=body)
    assert response.status_code == 201, response.text
    decision_id, atom = response.json()["id"], response.json()["payload"]["corrections"][0]
    with factory.begin() as db:
        original = db.get(Fact, fact_id)
        accepted = Fact(id=uid(), project_id=project, subject="Тим", predicate="opened", value="ставни",
            source_type="author_correction", status="accepted", source_revision_id=scene["revision_id"],
            quote=original.quote, quote_sha256=original.quote_sha256, start_offset=original.start_offset,
            end_offset=original.end_offset, modality="narrated_observation")
        proposal = {"decision_id": decision_id, "original_fact_id": fact_id, "kind": "correct_assertion",
                    "entity_id": actor, "predicate": atom["predicate"], "value": atom["value"], "quote": atom["quote"],
                    "holder_entity_id": None, "basis_event_id": None, "time_status": "author_declared", "timing": atom["timing"]}
        check = Validation(id=uid(), project_id=project, scene_id=scene["id"], revision_id=scene["revision_id"],
                           status="PASS", coverage={"kind": "final_validation", "not_run": [],
                               "approved_decision_ids": [decision_id], "canon_fact_ids": [accepted.id],
                               "decision_proposals": [proposal], "verified_decision_proposals": [{"proposal_hash": manifest_hash(proposal), "status": "PASS"}]}, issues=[])
        db.add_all([accepted, check]); db.flush()
        commit = CanonCommit(id=uid(), project_id=project, branch_id=main_branch(db, project).id,
            scene_id=scene["id"], revision_id=scene["revision_id"], validation_id=check.id,
            snapshot={}, fact_ids=[accepted.id])
        db.add(commit); db.flush()
        evidence = {"decision": decision_id, "validation": check.id, "correction": atom,
            "original": response.json()["evidence_snapshot"], "quote_sha256": accepted.quote_sha256,
            "start": accepted.start_offset, "end": accepted.end_offset, "verified_proposal": proposal}
        db.add(DecisionCanonProvenance(id=uid(), project_id=project, scene_id=scene["id"],
            revision_id=scene["revision_id"], commit_id=commit.id, original_fact_id=fact_id,
            decision_id=decision_id, validation_id=check.id, accepted_fact_id=accepted.id,
            evidence=evidence, evidence_hash=manifest_hash(evidence)))
    exported = client.get(f"/api/v1/projects/{project}/archive-export")
    assert exported.status_code == 200, exported.text
    contents = {name: zipfile.ZipFile(io.BytesIO(exported.content)).read(name)
                for name in zipfile.ZipFile(io.BytesIO(exported.content)).namelist()}
    manifest = json.loads(contents["manifest.json"])
    project_data = json.loads(contents["project.json"])
    link = project_data["archived_decision_canon"][0]
    link["identity_bindings"]["subject_entity_id"] = other
    link["evidence"]["correction"]["subject_entity_id"] = other
    link["evidence_hash"] = manifest_hash(link["evidence"])
    next(f for f in project_data["facts"] if f["id"] == link["accepted_fact_id"])["subject"] = "Другой"
    payload = json.dumps(project_data, ensure_ascii=False).encode()
    manifest["sha256"] = hashlib.sha256(payload).hexdigest()
    manifest["content_sha256"] = archive_full.content_hash(archive_full.Archive.model_validate(project_data))
    contents["project.json"], contents["manifest.json"] = payload, json.dumps(manifest, ensure_ascii=False).encode()
    altered = io.BytesIO()
    with zipfile.ZipFile(altered, "w", zipfile.ZIP_DEFLATED) as z:
        for name, value in contents.items(): z.writestr(name, value)
    tampered = client.post("/api/v1/archives/import", files={"file": ("bad.zip", altered.getvalue(), "application/zip")})
    assert tampered.status_code == 422, tampered.text
    assert any(reason in tampered.json()["detail"] for reason in ("снимку", "проверка исправления"))
    restored = client.post("/api/v1/archives/import", files={"file": ("project.zip", exported.content, "application/zip")})
    assert restored.status_code == 201, restored.text
    with factory() as db:
        links = db.scalars(select(ArchivedDecisionCanon).where(ArchivedDecisionCanon.project_id == restored.json()["id"])).all()
        assert len(links) == 1 and links[0].identity_bindings["subject_entity_original"] == actor
        assert links[0].identity_bindings["subject_entity_id"] != actor


def test_live_event_roundtrip(fixture):
    from sqlalchemy import select
    from bookfactory import archive_full
    from bookfactory.archived_decisions import ArchivedDecisionEvent
    from bookfactory.branches import CanonCommit, main_branch
    from bookfactory.decision_canon import DecisionCanonEvent
    from bookfactory.literature import Fact, Validation, uid

    client, factory, project, scene, actor, run_id, fact_id, path = fixture
    quote = scene["text"]
    timing = {"at": "101", "calendar_id": "story", "layer": "reality",
              "justification": "Утро", "quote": quote}
    atom = {"actor_entity_id": actor, "action": "открыл ставни", "quote": quote,
            "consequences": "none", "consequences_reason": "Проверено", "timing": timing}
    response = client.post(path, json={**preflight(client, path), "kind": "classify_event",
                           "reason": "В тексте", "atoms": [atom]})
    assert response.status_code == 201, response.text
    decision_id, atom = response.json()["id"], response.json()["payload"]["atoms"][0]
    proposal = {"decision_id": decision_id, "original_fact_id": fact_id, "kind": "classify_event",
                "atom_hash": manifest_hash(atom), "entity_id": actor, "quote": quote,
                "action": atom["action"], "consequences": "none", "consequences_reason": "Проверено",
                "time_status": "author_declared", "timing": atom["timing"]}
    with factory.begin() as db:
        check = Validation(id=uid(), project_id=project, scene_id=scene["id"], revision_id=scene["revision_id"],
            status="PASS", coverage={"kind": "final_validation", "not_run": [], "approved_decision_ids": [decision_id],
                "decision_proposals": [proposal], "verified_decision_events": [{"proposal_hash": manifest_hash(proposal), "status": "PASS"}]}, issues=[])
        db.add(check); db.flush()
        commit = CanonCommit(id=uid(), project_id=project, branch_id=main_branch(db, project).id,
            scene_id=scene["id"], revision_id=scene["revision_id"], validation_id=check.id, snapshot={}, fact_ids=[])
        db.add(commit); db.flush()
        evidence = {"original": response.json()["evidence_snapshot"], "decision": decision_id,
                    "validation": check.id, "atom": atom, "verified_proposal": proposal}
        db.add(DecisionCanonEvent(id=uid(), project_id=project, scene_id=scene["id"], revision_id=scene["revision_id"],
            commit_id=commit.id, original_fact_id=fact_id, decision_id=decision_id, validation_id=check.id,
            actor_entity_id=actor, action=atom["action"], at=101, calendar_id="story", layer="reality",
            atom_hash=manifest_hash(atom), evidence=evidence, evidence_hash=manifest_hash(evidence)))
    exported = client.get(f"/api/v1/projects/{project}/archive-export")
    assert exported.status_code == 200, exported.text
    # Known-effect events cannot yet be exported without losing the two raw
    # provider responses; reject even if the stored JSON was otherwise valid.
    with factory.begin() as db:
        stored = db.scalar(select(DecisionCanonEvent).where(DecisionCanonEvent.project_id == project))
        original_evidence = copy.deepcopy(stored.evidence)
        changed = copy.deepcopy(stored.evidence)
        changed["atom"]["consequences"] = "known"
        stored.evidence, stored.evidence_hash = changed, manifest_hash(changed)
    blocked = client.get(f"/api/v1/projects/{project}/archive-export")
    assert blocked.status_code == 409, blocked.text
    with factory.begin() as db:
        stored = db.scalar(select(DecisionCanonEvent).where(DecisionCanonEvent.project_id == project))
        stored.evidence, stored.evidence_hash = original_evidence, manifest_hash(original_evidence)
    original_zip = zipfile.ZipFile(io.BytesIO(exported.content))
    contents = {name: original_zip.read(name) for name in original_zip.namelist()}
    manifest, project_data = json.loads(contents["manifest.json"]), json.loads(contents["project.json"])
    event = project_data["archived_decision_events"][0]
    report = next(v for v in project_data["validations"] if v["id"] == event["validation_id"])
    report["coverage"]["verified_decision_events"] = []
    payload = json.dumps(project_data, ensure_ascii=False).encode()
    manifest["sha256"] = hashlib.sha256(payload).hexdigest()
    manifest["content_sha256"] = archive_full.content_hash(archive_full.Archive.model_validate(project_data))
    contents["project.json"], contents["manifest.json"] = payload, json.dumps(manifest, ensure_ascii=False).encode()
    altered = io.BytesIO()
    with zipfile.ZipFile(altered, "w", zipfile.ZIP_DEFLATED) as z:
        for name, value in contents.items(): z.writestr(name, value)
    rejected = client.post("/api/v1/archives/import", files={"file": ("bad.zip", altered.getvalue(), "application/zip")})
    assert rejected.status_code == 422, rejected.text
    assert "сохранённым отчётом" in rejected.json()["detail"]
    restored = client.post("/api/v1/archives/import", files={"file": ("project.zip", exported.content, "application/zip")})
    assert restored.status_code == 201, restored.text
    with factory() as db:
        events = db.scalars(select(ArchivedDecisionEvent).where(ArchivedDecisionEvent.project_id == restored.json()["id"])).all()
        assert len(events) == 1 and events[0].actor_entity_id != actor
        assert events[0].original["event"]["actor_entity_id"] == actor


def test_revoked_identity_keeps_chain_and_local_reference(fixture):
    from bookfactory.archived_decisions import ArchivedDecision
    from bookfactory.transfers import export_project_drafts
    from fastapi import HTTPException
    from sqlalchemy import select

    client, factory, project, scene, actor, run, fact, path = fixture
    created = client.post(path, json={
        **preflight(client, path), "kind": "resolve_entity", "target": "subject",
        "entity_id": actor, "reason": "Имя в тексте",
    })
    assert created.status_code == 201, created.text
    revoked = client.post(path, json={
        **preflight(client, path), "kind": "resolve_entity", "target": "subject",
        "active": False, "expected_version": 1, "reason": "Нужна проверка",
    })
    assert revoked.status_code == 201, revoked.text
    archive = client.get(f"/api/v1/projects/{project}/archive-export")
    assert archive.status_code == 200, archive.text
    restored = client.post("/api/v1/archives/import", files={"file": ("book.zip", archive.content)})
    assert restored.status_code == 201, restored.text
    pid = restored.json()["id"]
    with factory() as db:
        rows = db.scalars(select(ArchivedDecision).where(ArchivedDecision.project_id == pid)).all()
        first, second = sorted((r.provenance for r in rows), key=lambda p: p["decision"]["version"])
        assert first["local_identity"]["entity_id"] != actor
        assert first["local_identity"]["original"] == actor
        assert second["decision"]["supersedes_id"] == first["decision"]["id"]
        assert not second["decision"]["active"]
        with pytest.raises(HTTPException) as blocked:
            export_project_drafts(pid, db)
        assert blocked.value.status_code == 409

    from bookfactory.archive_full import Archive, validate_archive

    with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
        data = Archive.model_validate_json(z.read("project.json"))
    data.archived_decisions = [r for r in data.archived_decisions if not r.provenance["decision"]["active"]]
    with pytest.raises(ValueError, match="chain"):
        validate_archive(data)
