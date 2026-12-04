"""Append-only evidence of a reviewed omission, never an accepted fact."""

from fastapi import HTTPException
from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint, event, select
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .literature import Revision, Validation, manifest_hash, project, uid
from .omission_proposals import OmissionProposal, latest_for_snapshot


class OmissionProvenance(Base):
    __tablename__ = "omission_review_provenance"
    __table_args__ = (UniqueConstraint("proposal_id", "review_report_id", name="uq_omission_review_proof"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"))
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"))
    proposal_id: Mapped[str] = mapped_column(ForeignKey("omission_proposals.id"))
    review_report_id: Mapped[str] = mapped_column(ForeignKey("literature_validations.id"))
    evidence: Mapped[dict] = mapped_column(JSON)
    evidence_hash: Mapped[str] = mapped_column(String(64))


@event.listens_for(OmissionProvenance, "before_update")
@event.listens_for(OmissionProvenance, "before_delete")
def _immutable_update(*_):
    raise ValueError("Доказательство пропуска неизменяемо")


def verified_payload(db, project_id, scene_id, proposal_id, report_id):
    """Recompute every reference; a stored status or hash alone proves nothing."""
    from .branches import main_branch
    from .corrected_span_coverage import build_effective_snapshot, verify
    from .correction_snapshot_review import require
    from .jobs import Run, scene_context

    def reject():
        raise HTTPException(409, "Не подтверждено происхождение пропущенного факта")

    project(db, project_id, True)
    proposal = db.get(OmissionProposal, proposal_id)
    report = db.get(Validation, report_id)
    if (not proposal or not report or proposal.project_id != project_id or proposal.scene_id != scene_id
        or report.project_id != project_id or report.scene_id != scene_id
        or report.revision_id != proposal.revision_id or report.status != "INCONCLUSIVE"
        or not isinstance(report.coverage, dict)
        or report.coverage.get("kind") != "correction_candidate_validation_v1"):
        reject()
    cov = report.coverage
    if manifest_hash({k: v for k, v in cov.items() if k != "evidence_hash"}) != cov.get("evidence_hash"):
        reject()
    revision = db.get(Revision, proposal.revision_id)
    original = db.get(Validation, cov.get("original_validation_id"))
    derivative_run = db.get(Run, cov.get("derivative_review_run_id"))
    if (not revision or revision.scene_id != scene_id or not original
        or original.id != proposal.validation_id or original.project_id != project_id
        or original.scene_id != scene_id or original.revision_id != revision.id
        or not isinstance(original.coverage, dict) or not derivative_run
        or derivative_run.project_id != project_id or derivative_run.scene_id != scene_id
        or not isinstance(derivative_run.source, dict)
        or main_branch(db, project_id).canon_head_id != cov.get("base_canon_head_id")):
        reject()
    snapshot = original.coverage.get("extraction_snapshot_v1")
    current_source = scene_context(db, project_id, scene_id)
    if (not isinstance(snapshot, dict) or cov.get("source_manifest_hash") != manifest_hash(current_source)
        or original.coverage.get("source_manifest_hash") != cov.get("source_manifest_hash")
        or {k: v for k, v in derivative_run.source.items()
            if k not in {"correction_snapshot", "corrected_span_method", "omission_proposal_versions"}}
            != current_source):
        reject()
    require(db, project_id, scene_id, revision, original, cov.get("snapshot_review_run_id"))
    proposals, versions = latest_for_snapshot(db, project_id, scene_id, snapshot)
    if (sum(v.get("proposal_id") == proposal_id and v.get("version") == proposal.version
            and v.get("evidence_hash") == proposal.evidence_hash for v in versions) != 1
        or derivative_run.source.get("omission_proposal_versions") != versions):
        reject()
    try:
        derivative = build_effective_snapshot(snapshot, revision, proposals)
    except (ValueError, KeyError, TypeError):
        reject()
    if (derivative_run.source.get("correction_snapshot") != derivative
        or cov.get("derivative_snapshot_hash") != derivative.get("snapshot_hash")
        or cov.get("snapshot_hash") != snapshot.get("snapshot_hash")):
        reject()
    coverage = verify(derivative_run, derivative, revision)
    if coverage != cov.get("corrected_span_coverage"):
        reject()
    matches = [f for f in derivative.get("effective_facts", []) if isinstance(f, dict)
               and (f.get("source_omission_hash") == proposal.omission_hash
                    or proposal.omission_hash in f.get("supporting_omission_hashes", []))]
    if len(matches) != 1:
        reject()
    return {"kind": "reviewed_omission_evidence_v1", "project_id": project_id,
            "scene_id": scene_id, "revision_id": revision.id, "proposal_id": proposal.id,
            "proposal_version": proposal.version, "proposal_evidence_hash": proposal.evidence_hash,
            "original_validation_id": original.id, "review_report_id": report.id,
            "snapshot_hash": snapshot["snapshot_hash"], "derivative_hash": derivative["snapshot_hash"],
            "parent_review_run_id": cov["snapshot_review_run_id"],
            "derivative_review_run_id": cov["derivative_review_run_id"],
            "effective_fact": matches[0], "effective_fact_hash": manifest_hash(matches[0]),
            "source_manifest_hash": cov["source_manifest_hash"], "base_canon_head_id": cov["base_canon_head_id"]}


def stage(db, project_id, scene_id, proposal_id, report_id):
    """Save one frozen review proof within the caller's transaction."""
    evidence = verified_payload(db, project_id, scene_id, proposal_id, report_id)
    if db.scalar(select(OmissionProvenance.id).where(
        OmissionProvenance.proposal_id == proposal_id,
        OmissionProvenance.review_report_id == report_id).limit(1)):
        raise HTTPException(409, "Доказательство уже сохранено")
    row = OmissionProvenance(id=uid(), project_id=project_id, scene_id=scene_id,
        revision_id=evidence["revision_id"], proposal_id=proposal_id, review_report_id=report_id,
        evidence=evidence, evidence_hash=manifest_hash(evidence))
    db.add(row)
    db.flush()
    return row


def read(db, project_id, scene_id, proof_id):
    row = db.get(OmissionProvenance, proof_id)
    if (not row or row.project_id != project_id or row.scene_id != scene_id
        or not isinstance(row.evidence, dict) or manifest_hash(row.evidence) != row.evidence_hash):
        raise HTTPException(409, "Доказательство пропуска отсутствует или повреждено")
    evidence = verified_payload(db, project_id, scene_id, row.proposal_id, row.review_report_id)
    if evidence != row.evidence or row.revision_id != evidence["revision_id"]:
        raise HTTPException(409, "Доказательство пропуска устарело")
    return {"id": row.id, "status": "reviewed_not_canonical", "evidence": evidence}


def validate_portable_proofs(record, snapshot, proofs):
    """Check preserved original identifiers; imported evidence is historical only."""
    if not isinstance(proofs, list):
        raise ValueError("Повреждена история проверки пропуска")
    seen = set()
    for item in proofs:
        if not isinstance(item, dict) or set(item) != {"evidence", "evidence_hash", "review_report"}:
            raise ValueError("Повреждена история проверки пропуска")
        evidence, report = item["evidence"], item["review_report"]
        if not isinstance(evidence, dict) or not isinstance(report, dict) or not isinstance(report.get("coverage"), dict):
            raise ValueError("Повреждена история проверки пропуска")
        cov = report["coverage"]
        if (manifest_hash(evidence) != item["evidence_hash"]
            or evidence.get("kind") != "reviewed_omission_evidence_v1"
            or any(evidence.get(k) != record.get(k) for k in ("project_id", "scene_id", "revision_id"))
            or evidence.get("proposal_id") != record.get("id")
            or evidence.get("proposal_version") != record.get("version")
            or evidence.get("proposal_evidence_hash") != record.get("evidence_hash")
            or evidence.get("original_validation_id") != record.get("validation_id")
            or evidence.get("snapshot_hash") != snapshot.get("snapshot_hash")
            or report.get("id") != evidence.get("review_report_id")
            or report.get("status") != "INCONCLUSIVE"
            or any(report.get(k) != record.get(k) for k in ("project_id", "scene_id", "revision_id"))
            or cov.get("kind") != "correction_candidate_validation_v1"
            or manifest_hash({k: v for k, v in cov.items() if k != "evidence_hash"}) != cov.get("evidence_hash")
            or cov.get("original_validation_id") != evidence.get("original_validation_id")
            or cov.get("snapshot_hash") != evidence.get("snapshot_hash")
            or cov.get("derivative_snapshot_hash") != evidence.get("derivative_hash")
            or cov.get("snapshot_review_run_id") != evidence.get("parent_review_run_id")
            or cov.get("derivative_review_run_id") != evidence.get("derivative_review_run_id")
            or cov.get("source_manifest_hash") != evidence.get("source_manifest_hash")
            or cov.get("base_canon_head_id") != evidence.get("base_canon_head_id")
            or not isinstance(evidence.get("effective_fact"), dict)
            or manifest_hash(evidence["effective_fact"]) != evidence.get("effective_fact_hash")
            or any(evidence["effective_fact"].get(k) != record.get("payload", {}).get(k)
                   for k in ("subject_entity_id", "predicate", "value", "quote"))
            or (record.get("omission_hash") != evidence["effective_fact"].get("source_omission_hash")
                and record.get("omission_hash") not in evidence["effective_fact"].get("supporting_omission_hashes", []))
            or report["id"] in seen):
            raise ValueError("Повреждена история проверки пропуска")
        seen.add(report["id"])
    return True
