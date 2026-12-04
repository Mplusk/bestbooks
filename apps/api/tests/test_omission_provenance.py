"""Synthetic persistence tests; no real providers and no canon writes."""

import pytest
from fastapi import HTTPException
from sqlalchemy import update

from test_extraction_decisions import fixture  # noqa: F401
from bookfactory import archive_full, jobs, literature, omission_proposals, omission_provenance


def test_evidence_is_append_only_and_corruption_is_detected(fixture, monkeypatch):
    _, factory, project, scene, _, _, _, _ = fixture
    payload = {"kind": "reviewed_omission_evidence_v1", "project_id": project,
               "scene_id": scene["id"], "revision_id": scene["revision_id"],
               "proposal_id": "proposal", "review_report_id": "report"}
    # This isolates storage and the fail-closed read path, not provider proof.
    monkeypatch.setattr(omission_provenance, "verified_payload", lambda *a: dict(payload))
    with factory.begin() as db:
        proposal = omission_proposals.OmissionProposal(id="proposal", project_id=project, scene_id=scene["id"],
            revision_id=scene["revision_id"], validation_id="report", snapshot_hash="a" * 64,
            omission_hash="b" * 64, version=1, payload={}, evidence={}, evidence_hash="c" * 64)
        report = literature.Validation(id="report", project_id=project, scene_id=scene["id"],
            revision_id=scene["revision_id"], status="INCONCLUSIVE", issues=[], coverage={})
        db.add_all([report, proposal]); db.flush()
        proof = omission_provenance.stage(db, project, scene["id"], "proposal", "report")
        proof_id = proof.id
        assert omission_provenance.read(db, project, scene["id"], proof_id)["status"] == "reviewed_not_canonical"
        with pytest.raises(HTTPException):
            omission_provenance.stage(db, project, scene["id"], "proposal", "report")
        with pytest.raises(HTTPException):
            archive_full.export_archive(project, db)
        # A corrupt record must never be treated as evidence, even if a SQL
        # operation bypasses the ORM's append-only update protection.
        db.execute(update(omission_provenance.OmissionProvenance).where(
            omission_provenance.OmissionProvenance.id == proof_id).values(evidence_hash="0" * 64))
        db.expire(proof)
        with pytest.raises(HTTPException):
            omission_provenance.read(db, project, scene["id"], proof_id)
        assert not db.get(literature.Scene, scene["id"]).accepted_revision_id


def test_existing_proof_cannot_be_updated(fixture, monkeypatch):
    _, factory, project, scene, _, _, _, _ = fixture
    monkeypatch.setattr(omission_provenance, "verified_payload", lambda *a: {
        "revision_id": scene["revision_id"], "proposal_id": "p", "review_report_id": "r"})
    with factory.begin() as db:
        db.add(literature.Validation(id="r", project_id=project, scene_id=scene["id"],
            revision_id=scene["revision_id"], status="INCONCLUSIVE", issues=[], coverage={}))
        db.add(omission_proposals.OmissionProposal(id="p", project_id=project, scene_id=scene["id"],
            revision_id=scene["revision_id"], validation_id="r", snapshot_hash="a" * 64,
            omission_hash="b" * 64, version=1, payload={}, evidence={}, evidence_hash="c" * 64))
        db.flush()
        row = omission_provenance.stage(db, project, scene["id"], "p", "r")
        with pytest.raises(ValueError):
            with db.begin_nested():
                row.evidence_hash = "f" * 64
                db.flush()


def test_reviewed_evidence_requires_unchanged_sources_and_proposal(monkeypatch):
    from types import SimpleNamespace
    from bookfactory import branches, corrected_span_coverage, correction_snapshot_review, jobs
    from bookfactory.literature import manifest_hash

    source = {"scene_revision_id": "revision", "text": "Точный текст"}
    item = {"source_omission_hash": "omission", "quote": "Точный текст"}
    original_snapshot = {"snapshot_hash": "parent"}
    proposal = SimpleNamespace(id="proposal", project_id="project", scene_id="scene",
        revision_id="revision", validation_id="original", omission_hash="omission",
        version=2, evidence_hash="evidence")
    versions = [{"proposal_id": "proposal", "version": 2, "evidence_hash": "evidence"}]
    derivative = {"snapshot_hash": "derived", "effective_facts": [item]}
    original = SimpleNamespace(id="original", project_id="project", scene_id="scene", revision_id="revision",
        coverage={"source_manifest_hash": manifest_hash(source), "extraction_snapshot_v1": original_snapshot})
    run = SimpleNamespace(project_id="project", scene_id="scene", source={**source,
        "correction_snapshot": derivative, "corrected_span_method": "method", "omission_proposal_versions": versions})
    coverage = {"kind": "correction_candidate_validation_v1", "original_validation_id": "original",
        "snapshot_hash": "parent", "derivative_snapshot_hash": "derived", "snapshot_review_run_id": "parent-run",
        "derivative_review_run_id": "derived-run", "source_manifest_hash": manifest_hash(source),
        "base_canon_head_id": "head", "corrected_span_coverage": {"proof": "synthetic"}}
    coverage["evidence_hash"] = manifest_hash(coverage)
    report = SimpleNamespace(id="report", project_id="project", scene_id="scene", revision_id="revision",
                             status="INCONCLUSIVE", coverage=coverage)
    revision = SimpleNamespace(id="revision", scene_id="scene")
    class DB:
        def get(self, cls, key):
            return {(omission_proposals.OmissionProposal, "proposal"): proposal,
                    (literature.Validation, "report"): report, (literature.Validation, "original"): original,
                    (literature.Revision, "revision"): revision, (jobs.Run, "derived-run"): run}.get((cls, key))
    monkeypatch.setattr(omission_provenance, "project", lambda *a: None)
    monkeypatch.setattr(branches, "main_branch", lambda *a: SimpleNamespace(canon_head_id="head"))
    monkeypatch.setattr(jobs, "scene_context", lambda *a: dict(source))
    monkeypatch.setattr(correction_snapshot_review, "require", lambda *a: "parent")
    monkeypatch.setattr(omission_provenance, "latest_for_snapshot", lambda *a: ([{}], versions))
    monkeypatch.setattr(corrected_span_coverage, "build_effective_snapshot", lambda *a: derivative)
    monkeypatch.setattr(corrected_span_coverage, "verify", lambda *a: {"proof": "synthetic"})
    evidence = omission_provenance.verified_payload(DB(), "project", "scene", "proposal", "report")
    assert evidence["effective_fact_hash"] == manifest_hash(item)
    run.source["text"] = "Подмена контекста"
    with pytest.raises(HTTPException):
        omission_provenance.verified_payload(DB(), "project", "scene", "proposal", "report")
    run.source["text"] = source["text"]
    proposal.version = 3
    with pytest.raises(HTTPException):
        omission_provenance.verified_payload(DB(), "project", "scene", "proposal", "report")


def test_portable_proof_validates_original_links_and_rejects_tampering():
    import copy
    from bookfactory.literature import manifest_hash
    record = {"id": "proposal", "project_id": "p", "scene_id": "s", "revision_id": "r",
              "validation_id": "v", "version": 2, "evidence_hash": "a" * 64, "omission_hash": "omission",
              "payload": {"subject_entity_id": "e", "predicate": "location", "value": "полка", "quote": "Письмо"}}
    snapshot = {"snapshot_hash": "parent"}
    cov = {"kind": "correction_candidate_validation_v1", "original_validation_id": "v", "snapshot_hash": "parent",
           "derivative_snapshot_hash": "derivative", "snapshot_review_run_id": "a", "derivative_review_run_id": "b",
           "source_manifest_hash": "source", "base_canon_head_id": "head"}
    cov["evidence_hash"] = manifest_hash(cov)
    fact = {**record["payload"], "source_omission_hash": "omission"}
    evidence = {"kind": "reviewed_omission_evidence_v1", "project_id": "p", "scene_id": "s", "revision_id": "r",
        "proposal_id": "proposal", "proposal_version": 2, "proposal_evidence_hash": "a" * 64,
        "original_validation_id": "v", "review_report_id": "report", "snapshot_hash": "parent",
        "derivative_hash": "derivative", "parent_review_run_id": "a", "derivative_review_run_id": "b",
        "source_manifest_hash": "source", "base_canon_head_id": "head", "effective_fact": fact,
        "effective_fact_hash": manifest_hash(fact)}
    report = {"id": "report", "project_id": "p", "scene_id": "s", "revision_id": "r",
              "status": "INCONCLUSIVE", "coverage": cov}
    proof = {"evidence": evidence, "evidence_hash": manifest_hash(evidence), "review_report": report}
    assert omission_provenance.validate_portable_proofs(record, snapshot, [proof])
    bad = copy.deepcopy(proof)
    bad["evidence"]["effective_fact"]["value"] = "ящик"
    bad["evidence"]["effective_fact_hash"] = manifest_hash(bad["evidence"]["effective_fact"])
    bad["evidence_hash"] = manifest_hash(bad["evidence"])
    with pytest.raises(ValueError):
        omission_provenance.validate_portable_proofs(record, snapshot, [bad])
    bad = copy.deepcopy(proof)
    bad["review_report"]["coverage"]["derivative_snapshot_hash"] = "other"
    bad["review_report"]["coverage"]["evidence_hash"] = manifest_hash({
        k: v for k, v in bad["review_report"]["coverage"].items() if k != "evidence_hash"})
    with pytest.raises(ValueError):
        omission_provenance.validate_portable_proofs(record, snapshot, [bad])
