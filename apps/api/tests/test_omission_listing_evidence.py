"""HTTP listing checks saved evidence, not LLM truth or canon acceptance."""

import copy
import hashlib

from test_extraction_decisions import fixture  # noqa: F401
from bookfactory import jobs, literature, omission_proposals
from bookfactory.correction_snapshot import build


def saved_proposal(fixture):
    client, factory, project, scene, entity, run_id, _, _ = fixture
    client.app.include_router(omission_proposals.router, prefix="/api/v1")
    with factory.begin() as db:
        run = db.get(jobs.Run, run_id)
        revision = db.get(literature.Revision, scene["revision_id"])
        source = jobs.scene_context(db, project, scene["id"])
        quote = "поставил чайник"
        offset = revision.text.index(quote)
        issue = {"category": "EXTRACTION_OMISSION", "quote": quote, "start_offset": offset,
                 "end_offset": offset + len(quote), "quote_sha256": hashlib.sha256(quote.encode()).hexdigest(),
                 "reviewer_role": "continuity_reviewer", "description": "Пропуск", "suggestion": "Уточнить"}
        snapshot = build(project, scene["id"], run_id, revision, literature.manifest_hash(source), run.steps[0], [], [issue])
        coverage = {"source_manifest_hash": literature.manifest_hash(source), "extraction_snapshot_v1": snapshot}
        report = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene["id"],
            revision_id=revision.id, status="FAIL", issues=[issue], coverage=coverage)
        db.add(report)
        run.steps = [*run.steps, {"role": "final_validate", "output": {"id": report.id, "coverage": coverage}}]
        report_id = report.id
    url = f"/api/v1/projects/{project}/scenes/{scene['id']}/validations/{report_id}/omission-proposals"
    result = client.post(url, json={"expected_revision_id": scene["revision_id"],
        "expected_snapshot_hash": snapshot["snapshot_hash"], "omission_hash": literature.manifest_hash(issue),
        "expected_version": 0, "subject_entity_id": entity, "predicate": "location", "value": "стол",
        "timing": {"at": "101", "calendar_id": "story", "layer": "reality",
                   "justification": "Утром", "quote": quote}})
    assert result.status_code == 201, result.text
    return client, factory, project, scene, url, result.json()


def test_listing_rejects_rehashed_bad_span_without_hiding_proposal(fixture):
    client, factory, _, _, url, proposal = saved_proposal(fixture)
    assert client.get(url).json()["items"][0]["status"] == "pending_review"
    with factory.begin() as db:
        row = db.get(omission_proposals.OmissionProposal, proposal["id"])
        forged = copy.deepcopy(row.payload)
        forged["timing"]["start_offset"] += 1
        row.payload = forged
        row.evidence = {**row.evidence, "payload": forged}
        row.evidence_hash = literature.manifest_hash(row.evidence)
    response = client.get(url)
    assert response.status_code == 409, response.text


def test_historical_evidence_is_checked_against_its_own_revision(fixture):
    client, factory, project, scene, url, proposal = saved_proposal(fixture)
    response = client.put(f"/api/v1/projects/{project}/scenes/{scene['id']}",
                          json={"text": "Другая сцена.", "expected_revision_id": scene["revision_id"]})
    assert response.status_code == 200 and response.json()["revision_id"] != scene["revision_id"]
    listing = client.get(url)
    assert listing.status_code == 200, listing.text
    assert listing.json()["items"][0]["id"] == proposal["id"]
    assert listing.json()["items"][0]["revision_id"] == scene["revision_id"]
    with factory() as db:
        assert db.get(literature.Revision, scene["revision_id"]).text != "Другая сцена."


def test_corrupt_scope_or_legacy_missing_proof_is_not_an_empty_list(fixture):
    client, factory, _, _, url, proposal = saved_proposal(fixture)
    with factory.begin() as db:
        row = db.get(omission_proposals.OmissionProposal, proposal["id"])
        original_scene = row.scene_id
        source_scene = db.get(literature.Scene, original_scene)
        other = literature.Scene(id=literature.uid(), project_id=source_scene.project_id,
                                 book_id=source_scene.book_id, title="Другая сцена")
        db.add(other)
        db.flush()
        row.scene_id = other.id
    assert client.get(url).status_code == 409
    with factory.begin() as db:
        row = db.get(omission_proposals.OmissionProposal, proposal["id"])
        row.scene_id = original_scene
        original_project = row.project_id
        other_project = literature.Project(id=literature.uid(), title="Другая серия")
        db.add(other_project)
        db.flush()
        row.project_id = other_project.id
    assert client.get(url).status_code == 409
    with factory.begin() as db:
        row = db.get(omission_proposals.OmissionProposal, proposal["id"])
        row.project_id = original_project
        report = db.get(literature.Validation, row.validation_id)
        report.coverage = {"source_manifest_hash": "legacy-without-snapshot"}
    assert client.get(url).status_code == 409


def test_corrupt_older_proposal_is_not_hidden_by_valid_newer_version(fixture):
    client, factory, _, scene, url, first = saved_proposal(fixture)
    newer = client.post(url, json={"expected_revision_id": scene["revision_id"],
        "expected_snapshot_hash": first["snapshot_hash"], "omission_hash": first["omission_hash"],
        "expected_version": 1, "subject_entity_id": first["payload"]["subject_entity_id"],
        "predicate": "location", "value": "стол",
        "timing": {"at": "101", "calendar_id": "story", "layer": "reality",
                   "justification": "Утром", "quote": first["payload"]["quote"]}})
    assert newer.status_code == 201, newer.text
    assert client.get(url).json()["items"][0]["id"] == newer.json()["id"]
    with factory.begin() as db:
        older = db.get(omission_proposals.OmissionProposal, first["id"])
        corrupted = copy.deepcopy(older.payload)
        corrupted["timing"]["end_offset"] += 1
        older.payload = corrupted
        older.evidence = {**older.evidence, "payload": corrupted}
        older.evidence_hash = literature.manifest_hash(older.evidence)
    assert client.get(url).status_code == 409


def test_restored_archive_retains_verified_history_without_reactivating_proposal(fixture):
    from sqlalchemy import select
    from bookfactory import archive_full
    from bookfactory.archived_omission_proposals import ArchivedOmissionProposal

    client, factory, project, _, _, proposal = saved_proposal(fixture)
    client.app.include_router(archive_full.router, prefix="/api/v1")
    exported = client.get(f"/api/v1/projects/{project}/archive-export")
    assert exported.status_code == 200, exported.text
    restored = client.post("/api/v1/archives/import", files={"file": ("project.zip", exported.content, "application/zip")})
    assert restored.status_code == 201, restored.text
    project_id = restored.json()["id"]
    with factory() as db:
        records = db.scalars(select(ArchivedOmissionProposal).where(
            ArchivedOmissionProposal.project_id == project_id)).all()
        assert len(records) == 1
        scene_id = records[0].scene_id
    history = client.get(f"/api/v1/projects/{project_id}/scenes/{scene_id}/omission-proposal-history")
    assert history.status_code == 200, history.text
    saved = history.json()["items"][0]
    assert saved["original"]["record"]["id"] == proposal["id"]
    assert saved["status"] == "restored_unverified" and saved["read_only"] is True
