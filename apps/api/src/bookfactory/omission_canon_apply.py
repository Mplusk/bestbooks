"""Prepared transaction for private intention admission; not exposed to HTTP.

Production admission remains blocked until portable canonical evidence and
audit/release support are implemented. The private function lets isolated
tests exercise the transaction without adding a bypass to public APIs.
"""
import hashlib

from fastapi import HTTPException
from sqlalchemy import select

from .branches import Branch, BranchHead, CanonCommit
from .literature import Fact, Revision, Scene, Validation, manifest_hash, normalized, project, uid
from .omission_canon import OmissionCanonProvenance, historical_intention_marker, verify_acceptance
from .omission_provenance import OmissionProvenance
from .semantic import Entity


def apply(*_args, **_kwargs):
    raise HTTPException(409, "Приём намерений недоступен до завершения архивирования и аудита доказательств")


def stage_scoped_report(db, project_id, scene_id, expected_revision_id, expected_head_id, approvals):
    """Stage a narrow report for exact intentions, never a scene or book PASS.

    The producer does not commit: caller owns the transaction. Every selected
    proof is reconstructed from actual frozen review runs immediately before
    this report is stored. The public canonical write remains guarded.
    """
    from .jobs import scene_context

    project(db, project_id, True)
    branch = db.scalar(select(Branch).where(Branch.project_id == project_id, Branch.is_main.is_(True)).with_for_update())
    scene = db.scalar(select(Scene).where(Scene.project_id == project_id, Scene.id == scene_id).with_for_update())
    if not branch or branch.archived or not scene or branch.canon_head_id != expected_head_id:
        raise HTTPException(409, "Канон или сцена изменились")
    checked = verify_acceptance(db, project_id, scene_id, expected_revision_id, expected_head_id, approvals)
    source_hash = manifest_hash(scene_context(db, project_id, scene_id))
    operation_key = manifest_hash({"revision_id": expected_revision_id, "base_canon_head_id": expected_head_id,
        "items": sorted(({key: item[key] for key in ("proof_id", "fact_id", "intention_review_run_id")}
                         for item in checked), key=lambda item: item["proof_id"])})
    previous = db.scalars(select(Validation).where(Validation.project_id == project_id,
        Validation.scene_id == scene_id, Validation.revision_id == expected_revision_id)).all()
    if any(isinstance(item.coverage, dict) and item.coverage.get("kind") == "omission_acceptance_v1"
           and item.coverage.get("operation_key") == operation_key for item in previous):
        raise HTTPException(409, "Отчёт по этим намерениям уже существует")
    coverage = {"kind": "omission_acceptance_v1", "not_run": [], "revision_id": expected_revision_id,
                "base_canon_head_id": expected_head_id, "source_manifest_hash": source_hash, "operation_key": operation_key,
                "approved_omission_proof_ids": [item["proof_id"] for item in checked],
                "canon_fact_ids": [item["fact_id"] for item in checked], "approved_omissions": checked,
                "limitations": ["Проверены только перечисленные намерения; это не допуск сцены или книги."]}
    coverage["evidence_hash"] = manifest_hash(coverage)
    report = Validation(id=uid(), project_id=project_id, scene_id=scene_id, revision_id=expected_revision_id,
                        status="PASS", issues=[], coverage=coverage)
    db.add(report)
    db.flush()
    return report


def _stage_report_and_intentions(db, project_id, scene_id, expected_revision_id, expected_head_id, approvals):
    """Keep the scoped report and canon append in the same savepoint.

    This remains private and cannot be reached through production routes until
    canonical proof archive and release gates are complete.
    """
    with db.begin_nested():
        report = stage_scoped_report(db, project_id, scene_id, expected_revision_id, expected_head_id, approvals)
        commit_id = _stage_verified_intentions(db, project_id, scene_id, expected_revision_id, expected_head_id, report.id)
        return report.id, commit_id


def _stage_verified_intentions(db, project_id, scene_id, expected_revision_id, expected_head_id, report_id):
    """Stage all scoped approved intentions in one caller-owned transaction.

    Not called by the public application. Locks, verified evidence, canonical
    commit, links and reader checks share one rollback-capable savepoint.
    """
    from .branches import chain_to_scene
    from .revalidation import enqueue_snapshot_change

    def reject():
        raise HTTPException(409, "Не подтверждены все условия приёма намерений")

    with db.begin_nested():
        project(db, project_id, True)
        from .canon_fact_link import require_no_active_carry
        require_no_active_carry(db, project_id, expected_revision_id)
        branch = db.scalar(select(Branch).where(Branch.project_id == project_id, Branch.is_main.is_(True)).with_for_update())
        scene = db.scalar(select(Scene).where(Scene.project_id == project_id, Scene.id == scene_id).with_for_update())
        report = db.get(Validation, report_id)
        revision = db.get(Revision, expected_revision_id)
        if (not branch or branch.archived or not scene or branch.canon_head_id != expected_head_id
            or not revision or revision.scene_id != scene_id or not report
            or report.project_id != project_id or report.scene_id != scene_id or report.revision_id != revision.id
            or report.status != "PASS" or not isinstance(report.coverage, dict)):
            reject()
        cov = report.coverage
        if (cov.get("kind") != "omission_acceptance_v1" or cov.get("not_run") != []
            or cov.get("base_canon_head_id") != expected_head_id
            or manifest_hash({k: v for k, v in cov.items() if k != "evidence_hash"}) != cov.get("evidence_hash")
            or not isinstance(report.issues, list)
            or any(not isinstance(i, dict) or i.get("severity") in {"major", "blocker"} for i in report.issues)):
            reject()
        approved = cov.get("approved_omissions")
        if not isinstance(approved, list) or not approved or any(not isinstance(i, dict) for i in approved):
            reject()
        requested = [{key: item.get(key) for key in ("proof_id", "fact_id", "intention_review_run_id")} for item in approved]
        checked = verify_acceptance(db, project_id, scene_id, expected_revision_id, expected_head_id, requested)
        if (checked != approved or cov.get("approved_omission_proof_ids") != [x["proof_id"] for x in checked]
            or cov.get("canon_fact_ids") != [x["fact_id"] for x in checked]):
            reject()
        old = list(db.scalars(select(Fact).where(Fact.project_id == project_id,
            Fact.source_revision_id == revision.id, Fact.status == "accepted").with_for_update()))
        old_ids = [f.id for f in old]
        if any(not chain_to_scene(db, branch, scene_id, revision.id, f.id) for f in old):
            reject()
        cursor, seen, original = branch.canon_head_id, set(), None
        while cursor and cursor not in seen:
            seen.add(cursor); node = db.get(CanonCommit, cursor)
            if not node or node.project_id != project_id or node.branch_id != branch.id:
                reject()
            if node.scene_id == scene_id:
                original = node; break
            cursor = node.parent_id
        if (not original or original.revision_id != revision.id or not isinstance(original.fact_ids, list)
            or len(original.fact_ids) != len(set(original.fact_ids)) or set(original.fact_ids) != set(old_ids)):
            reject()
        rows = []
        prior_keys = {(normalized(f.subject).casefold().strip(), f.predicate.casefold().strip(),
                       normalized(f.value).casefold().strip()) for f in old}
        new_keys = set()
        for item in checked:
            proof = db.get(OmissionProvenance, item["proof_id"])
            atom = proof.evidence.get("effective_fact") if proof and isinstance(proof.evidence, dict) else None
            actor = db.get(Entity, item["actor_entity_id"])
            quote = atom.get("quote") if isinstance(atom, dict) else None
            if (not actor or actor.project_id != project_id or actor.kind != "character"
                or not isinstance(quote, str) or not quote or revision.text.count(quote) != 1
                or not isinstance(atom.get("value"), str) or not atom["value"].strip()):
                reject()
            key = (normalized(actor.name).casefold().strip(), "intention", normalized(atom["value"]).casefold().strip())
            if key in prior_keys or key in new_keys:
                reject()
            new_keys.add(key)
            start = revision.text.index(quote)
            fact = Fact(id=item["fact_id"], project_id=project_id, subject=actor.name, predicate="intention",
                value=atom["value"], source_type="omission_correction", status="proposal", source_revision_id=revision.id,
                quote=quote, quote_sha256=hashlib.sha256(quote.encode()).hexdigest(), start_offset=start,
                end_offset=start + len(quote), modality="narrated_intention", holder=actor.name, basis_event_id=None)
            db.add(fact); rows.append((item, proof, fact, atom))
        db.flush()
        heads = db.scalars(select(BranchHead).where(BranchHead.branch_id == branch.id).with_for_update()).all()
        snapshot = {h.scene_id: {"draft_revision_id": h.draft_revision_id,
                                 "accepted_revision_id": h.accepted_revision_id} for h in heads}
        commit = CanonCommit(id=uid(), project_id=project_id, branch_id=branch.id, parent_id=branch.canon_head_id,
            scene_id=scene_id, revision_id=revision.id, validation_id=report.id,
            snapshot=snapshot, fact_ids=sorted(old_ids + [r[2].id for r in rows]))
        db.add(commit); db.flush()
        for item, proof, fact, atom in rows:
            evidence = {"proof_id": proof.id, "reviewed_evidence_hash": proof.evidence_hash,
                        "fact_id": fact.id, "commit_id": commit.id, "report_id": report.id,
                        "proof_bundle": item["proof_bundle"], "intention_review_run_id": item["intention_review_run_id"],
                        "intention_review_run": item["intention_review_run"]}
            db.add(OmissionCanonProvenance(id=uid(), project_id=project_id, scene_id=scene_id,
                revision_id=revision.id, commit_id=commit.id, proof_id=proof.id, fact_id=fact.id,
                evidence=evidence, evidence_hash=manifest_hash(evidence)))
            fact.status = "accepted"
        branch.canon_head_id = commit.id
        db.flush()
        for _, _, fact, _ in rows:
            historical_intention_marker(db, project_id, fact)
        enqueue_snapshot_change(db, project_id, "commit:" + commit.id, "canon_commit")
        db.flush()
        return commit.id
