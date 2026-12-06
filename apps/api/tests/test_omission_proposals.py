"""Synthetic omitted text proposals; no provider calls and no canon writes."""
import copy
import hashlib

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from test_extraction_decisions import fixture  # noqa: F401
from bookfactory import archive_full, jobs, literature, omission_proposals
from bookfactory.correction_snapshot import build


def test_omission_proposal_is_versioned_scoped_and_blocks_lossy_archive(fixture):
    client, factory, project, scene, entity, run_id, _, _ = fixture
    client.app.include_router(omission_proposals.router, prefix="/api/v1")
    client.app.include_router(archive_full.router, prefix="/api/v1")
    with factory.begin() as db:
        run = db.get(jobs.Run, run_id)
        revision = db.get(literature.Revision, scene["revision_id"])
        source = jobs.scene_context(db, project, scene["id"])
        quote = "поставил чайник"
        start = revision.text.index(quote)
        issue = {"category": "EXTRACTION_OMISSION", "quote": quote, "start_offset": start,
                 "end_offset": start + len(quote), "quote_sha256": hashlib.sha256(quote.encode()).hexdigest(),
                 "reviewer_role": "continuity_reviewer", "description": "Пропуск", "suggestion": "Уточнить"}
        snap = build(project, scene["id"], run_id, revision, literature.manifest_hash(source), run.steps[0], [], [issue])
        cov = {"source_manifest_hash": literature.manifest_hash(source), "extraction_snapshot_v1": snap}
        report = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene["id"],
            revision_id=revision.id, status="FAIL", issues=[issue], coverage=cov)
        db.add(report)
        run.steps = [*run.steps, {"role": "final_validate", "output": {"id": report.id, "coverage": cov}}]
        report_id = report.id
    url = f"/api/v1/projects/{project}/scenes/{scene['id']}/validations/{report_id}/omission-proposals"
    body = {"expected_revision_id": scene["revision_id"], "expected_snapshot_hash": snap["snapshot_hash"],
            "omission_hash": literature.manifest_hash(issue), "expected_version": 0,
            "subject_entity_id": entity, "predicate": "location", "value": "стол",
            "timing": {"at": "101", "calendar_id": "story", "layer": "reality",
                       "justification": "Утром", "quote": quote}}
    assert client.post(url, json={**body, "omission_hash": "0" * 64}).status_code == 409
    assert client.post(url, json={**body, "subject_entity_id": "foreign"}).status_code == 422
    first = client.post(url, json=body)
    assert first.status_code == 201, first.text
    assert first.json()["version"] == 1 and first.json()["payload"]["quote"] == quote
    assert client.post(url, json=body).status_code == 409
    second = client.post(url, json={**body, "expected_version": 1})
    assert second.status_code == 201 and second.json()["version"] == 2
    original = second.json()
    with factory() as db:
        text = db.get(literature.Revision, scene["revision_id"]).text
    assert omission_proposals.validate_portable_evidence(original, snap, text)
    corrupted = copy.deepcopy(original)
    corrupted["evidence"]["omission"]["quote"] = "подмена"
    with pytest.raises(ValueError):
        omission_proposals.validate_portable_evidence(corrupted, snap, text)
    corrupted = copy.deepcopy(original)
    corrupted["project_id"] = "чужой проект"
    with pytest.raises(ValueError):
        omission_proposals.validate_portable_evidence(corrupted, snap, text)
    assert client.get(url).json()["items"][0]["version"] == 2
    # Until object and recipient IDs can be safely remapped, an intention
    # must never be silently exported as an ordinary single-entity fact.
    with factory.begin() as db:
        row = db.get(omission_proposals.OmissionProposal, second.json()["id"])
        old_payload = row.payload
        row.payload = {**old_payload, "predicate": "intention"}
        db.flush()
        with pytest.raises(HTTPException) as error:
            archive_full.export_archive(project, db)
        assert error.value.status_code == 409
        row.payload = old_payload
        db.flush()
    with factory() as db:
        assert len(db.scalars(select(omission_proposals.OmissionProposal)).all()) == 2
        proposals, versions = omission_proposals.latest_for_snapshot(db, project, scene["id"], snap)
        assert proposals == [second.json()["payload"]]
        assert versions == [{"omission_hash": body["omission_hash"], "proposal_id": second.json()["id"],
                             "version": 2, "evidence_hash": second.json()["evidence_hash"]}]
        assert not db.scalars(select(literature.Fact).where(literature.Fact.status == "accepted")).all()
    # Even a consistently rehashed database record is not proof: the
    # chronology span must still be a literal quote in the immutable revision.
    with factory.begin() as db:
        row = db.get(omission_proposals.OmissionProposal, second.json()["id"])
        old_payload, old_evidence, old_hash = copy.deepcopy(row.payload), copy.deepcopy(row.evidence), row.evidence_hash
        forged = copy.deepcopy(old_payload)
        forged["timing"]["start_offset"] += 1
        row.payload = forged
        row.evidence = {**old_evidence, "payload": forged}
        row.evidence_hash = literature.manifest_hash(row.evidence)
        db.flush()
        with pytest.raises(HTTPException) as error:
            omission_proposals.latest_for_snapshot(db, project, scene["id"], snap)
        assert error.value.status_code == 409
        row.payload, row.evidence, row.evidence_hash = old_payload, old_evidence, old_hash
        db.flush()
    exported = client.get(f"/api/v1/projects/{project}/archive-export")
    assert exported.status_code == 200, exported.text
    restored = client.post("/api/v1/archives/import", files={"file": ("project.zip", exported.content, "application/zip")})
    assert restored.status_code == 201, restored.text
    assert restored.json()["content_hash_verified"] is True
    reexported = client.get(f"/api/v1/projects/{restored.json()['id']}/archive-export")
    assert reexported.status_code == 200, reexported.text
    restored_again = client.post("/api/v1/archives/import", files={"file": ("again.zip", reexported.content, "application/zip")})
    assert restored_again.status_code == 201, restored_again.text
    assert restored_again.json()["content_hash_verified"] is True
    import io, json, zipfile
    with zipfile.ZipFile(io.BytesIO(exported.content)) as source_zip:
        parts = {name: source_zip.read(name) for name in source_zip.namelist()}
    data = json.loads(parts["project.json"])
    data["archived_omission_proposals"][0]["original"]["record"]["evidence"]["omission"]["quote"] = "подмена"
    parts["project.json"] = json.dumps(data, ensure_ascii=False).encode()
    manifest = json.loads(parts["manifest.json"])
    manifest["sha256"] = hashlib.sha256(parts["project.json"]).hexdigest()
    # Recompute the outer content checksum too: the embedded provenance
    # validator, rather than a stale archive checksum, must detect tampering.
    manifest["content_sha256"] = archive_full.content_hash(archive_full.Archive.model_validate(data))
    parts["manifest.json"] = json.dumps(manifest, ensure_ascii=False).encode()
    altered = io.BytesIO()
    with zipfile.ZipFile(altered, "w", zipfile.ZIP_DEFLATED) as z:
        for name, value in parts.items(): z.writestr(name, value)
    rejected = client.post("/api/v1/archives/import", files={"file": ("bad.zip", altered.getvalue(), "application/zip")})
    assert rejected.status_code == 422, rejected.text
    from bookfactory.archived_omission_proposals import ArchivedOmissionProposal
    with factory() as db:
        rows = db.scalars(select(ArchivedOmissionProposal).where(
            ArchivedOmissionProposal.project_id == restored.json()["id"])).all()
        assert len(rows) == 2
        restored_scene = rows[0].scene_id
        assert {x.original["record"]["id"] for x in rows} == {first.json()["id"], second.json()["id"]}
        assert all(x.scene_id != scene["id"] and x.entity_id != entity for x in rows)
        assert not db.scalars(select(omission_proposals.OmissionProposal).where(
            omission_proposals.OmissionProposal.project_id == restored.json()["id"])).all()
    history = client.get(f"/api/v1/projects/{restored.json()['id']}/scenes/{restored_scene}/omission-proposal-history")
    assert history.status_code == 200 and len(history.json()["items"]) == 2
    assert all(row["read_only"] and row["status"] == "restored_unverified" for row in history.json()["items"])
    with factory.begin() as db:
        row = db.get(omission_proposals.OmissionProposal, second.json()["id"])
        row.evidence_hash = "0" * 64
        db.flush()
        with pytest.raises(HTTPException):
            omission_proposals.latest_for_snapshot(db, project, scene["id"], snap)
    with factory() as db:
        assertion_only = copy.deepcopy(snap)
        assertion_only["omissions"] = []
        assertion_only["decisions"] = [{"kind": "correct_assertion"}]
        assertion_only["snapshot_hash"] = literature.manifest_hash({k: v for k, v in assertion_only.items() if k != "snapshot_hash"})
        assert omission_proposals.latest_for_snapshot(db, project, scene["id"], assertion_only) == ([], [])
