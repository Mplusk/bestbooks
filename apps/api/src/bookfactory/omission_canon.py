"""Canonical links for independently reviewed omitted facts.

This link is not an acceptance route. It stages within the caller's existing
transaction and refuses anything that lacks the complete independent proof.
"""
import hashlib

from fastapi import HTTPException
from sqlalchemy import JSON, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class OmissionCanonProvenance(Base):
    __tablename__ = "omission_canon_provenance"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"))
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"))
    commit_id: Mapped[str] = mapped_column(ForeignKey("literature_canon_commits.id"))
    proof_id: Mapped[str] = mapped_column(ForeignKey("omission_review_provenance.id"), unique=True)
    fact_id: Mapped[str] = mapped_column(ForeignKey("literature_facts.id"), unique=True)
    evidence: Mapped[dict] = mapped_column(JSON)
    evidence_hash: Mapped[str] = mapped_column(String(64))


def require_historical_support(db, project_id):
    """Validate every accepted omission before building dependent context."""
    from sqlalchemy import select
    from .literature import Fact
    facts = list(db.scalars(select(Fact).where(Fact.project_id == project_id,
        Fact.status == "accepted", Fact.source_type == "omission_correction").limit(501)))
    if len(facts) > 500:
        raise HTTPException(409, "Слишком много канонических пропусков для проверки")
    return {fact.id: historical_intention_marker(db, project_id, fact) for fact in facts}


def verify_acceptance(db, project_id, scene_id, expected_revision_id, expected_canon_head_id, approvals):
    """Rebuild each intended admission from live evidence, with no writes.

    A prospective PASS must call this while holding the project lock. Only
    narrated actor-only intentions are supported; a general fact or event is
    not silently treated as an intention. Returned bundles are immutable
    snapshots of the actual provider records, never synthetic completions.
    """
    from .branches import BranchHead, main_branch
    from .intention_review import verify as verify_intention
    from .intention_source import build as intention_source
    from .jobs import Run
    from .literature import Fact, Revision, Scene, Validation, manifest_hash
    from .omission_proposals import OmissionProposal, encode
    from .omission_provenance import OmissionProvenance, read
    from .portable_review_bundle import capture, capture_intention

    def reject():
        raise HTTPException(409, "Не подтверждены актуальные доказательства допуска намерения")

    branch = main_branch(db, project_id)
    scene = db.get(Scene, scene_id)
    revision = db.get(Revision, expected_revision_id)
    head = db.get(BranchHead, (branch.id, scene_id))
    if (not scene or scene.project_id != project_id or scene.revision_id != expected_revision_id
        or not revision or revision.scene_id != scene_id or not head
        or head.accepted_revision_id != expected_revision_id or head.draft_revision_id != expected_revision_id
        or scene.accepted_revision_id != expected_revision_id or branch.canon_head_id != expected_canon_head_id
        or not isinstance(approvals, list) or not approvals or len(approvals) > 100):
        reject()
    seen_proofs, seen_facts, seen_runs, results = set(), set(), set(), []
    for item in approvals:
        if not isinstance(item, dict) or set(item) != {"proof_id", "fact_id", "intention_review_run_id"}:
            reject()
        proof_id, fact_id, run_id = item["proof_id"], item["fact_id"], item["intention_review_run_id"]
        if (not all(isinstance(v, str) and v and len(v) <= 36 for v in (proof_id, fact_id, run_id))
            or proof_id in seen_proofs or fact_id in seen_facts or run_id in seen_runs or db.get(Fact, fact_id)):
            reject()
        seen_proofs.add(proof_id); seen_facts.add(fact_id); seen_runs.add(run_id)
        proof = db.get(OmissionProvenance, proof_id)
        run = db.get(Run, run_id)
        if (not proof or proof.project_id != project_id or proof.scene_id != scene_id
            or proof.revision_id != revision.id or not run or run.project_id != project_id
            or run.scene_id != scene_id or not isinstance(run.source, dict)):
            reject()
        reviewed = read(db, project_id, scene_id, proof_id).get("evidence")
        context = run.source.get("intention_review_context")
        if not isinstance(reviewed, dict) or not isinstance(context, dict) or context.get("proposal_id") != proof.proposal_id:
            reject()
        actual_source, (current_revision, fact) = intention_source(db, project_id, scene_id, context)
        if (actual_source != run.source or current_revision.id != revision.id
            or fact != reviewed.get("effective_fact") or manifest_hash(fact) != reviewed.get("effective_fact_hash")):
            reject()
        verdict = verify_intention(run, revision, fact)
        if verdict.get("fact_hash") != manifest_hash(fact):
            reject()
        proposal = db.get(OmissionProposal, proof.proposal_id)
        original = db.get(Validation, reviewed.get("original_validation_id"))
        if not proposal or not original or not isinstance(original.coverage, dict):
            reject()
        snap = original.coverage.get("extraction_snapshot_v1")
        original_data = {key: getattr(original, key) for key in ("id", "project_id", "scene_id", "revision_id", "status", "coverage", "issues")}
        try:
            bundle = capture(db, proof, encode(proposal), snap, original_data, revision)
            intention_run = capture_intention(db, run_id, bundle, revision.text)
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(409, "Не подтверждены переносимые ответы моделей") from exc
        intention = fact.get("intention") or {}
        results.append({"proof_id": proof_id, "fact_id": fact_id, "effective_fact_hash": manifest_hash(fact),
                        "intention_review_run_id": run_id, "intention_review_source_hash": manifest_hash(run.source),
                        "actor_entity_id": intention.get("actor_entity_id"), "object_entity_id": intention.get("object_entity_id"),
                        "recipient_entity_id": intention.get("recipient_entity_id"), "proof_bundle": bundle,
                        "intention_review_run": intention_run})
    return results


def historical_intention_marker(db, project_id, fact):
    """Revalidate an actor-only intention using its frozen pre-commit evidence.

    This does not read current scene context or compare the current branch head
    to the old head; subsequent valid commits may advance it. The entire chain
    must however still preserve the source commit, scene and fact.
    """
    from sqlalchemy import select
    from .anchor_local_certificate import chain_to_scene
    from .branches import CanonCommit, main_branch
    from .intentions import validate_entities
    from .literature import Revision, Validation, manifest_hash
    from .omission_provenance import OmissionProvenance
    from .portable_review_bundle import verify as verify_bundle, verify_intention
    from .semantic import Entity

    def reject():
        raise HTTPException(409, "Историческое доказательство намерения не подтверждено")

    links = db.scalars(select(OmissionCanonProvenance).where(
        OmissionCanonProvenance.fact_id == fact.id)).all()
    if (len(links) != 1 or fact.project_id != project_id or fact.status != "accepted"
        or fact.source_type != "omission_correction" or fact.predicate != "intention"
        or fact.modality != "narrated_intention" or not fact.holder or fact.basis_event_id is not None):
        reject()
    link = links[0]
    proof = db.get(OmissionProvenance, link.proof_id)
    commit = db.get(CanonCommit, link.commit_id)
    revision = db.get(Revision, link.revision_id)
    report = db.get(Validation, commit.validation_id) if commit else None
    evidence = link.evidence
    if (not proof or not commit or not revision or not report or not isinstance(evidence, dict)
        or any(row.project_id != project_id for row in (link, proof, commit, report))
        or any(row.scene_id != link.scene_id or row.revision_id != revision.id for row in (proof, commit, report))
        or revision.scene_id != link.scene_id or fact.source_revision_id != revision.id
        or commit.branch_id != main_branch(db, project_id).id
        or fact.id not in (commit.fact_ids or []) or report.status != "PASS"
        or not isinstance(report.coverage, dict) or report.coverage.get("kind") != "omission_acceptance_v1"
        or report.coverage.get("not_run") != [] or evidence.get("proof_id") != proof.id
        or report.coverage.get("base_canon_head_id") != commit.parent_id
        or manifest_hash({k: v for k, v in report.coverage.items() if k != "evidence_hash"}) != report.coverage.get("evidence_hash")
        or not isinstance(report.issues, list)
        or any(not isinstance(issue, dict) or issue.get("severity") in {"major", "blocker"} for issue in report.issues)
        or evidence.get("fact_id") != fact.id or evidence.get("commit_id") != commit.id
        or evidence.get("report_id") != report.id
        or evidence.get("reviewed_evidence_hash") != proof.evidence_hash
        or not isinstance(proof.evidence, dict) or manifest_hash(proof.evidence) != proof.evidence_hash
        or proof.evidence.get("base_canon_head_id") != commit.parent_id
        or proof.evidence.get("source_manifest_hash") != report.coverage.get("source_manifest_hash")
        or manifest_hash(evidence) != link.evidence_hash
        or not isinstance(report.coverage.get("approved_omission_proof_ids"), list)
        or proof.id not in report.coverage["approved_omission_proof_ids"]
        or not isinstance(report.coverage.get("canon_fact_ids"), list)
        or fact.id not in report.coverage["canon_fact_ids"]):
        reject()
    bundle = evidence.get("proof_bundle")
    atom = proof.evidence.get("effective_fact")
    if (not isinstance(bundle, dict) or bundle.get("proof_id") != proof.id
        or not isinstance(atom, dict) or manifest_hash(atom) != proof.evidence.get("effective_fact_hash")
        or not isinstance(bundle.get("proof"), dict) or not isinstance(bundle.get("record"), dict)
        or bundle.get("proof", {}).get("evidence") != proof.evidence
        or bundle.get("record", {}).get("id") != proof.proposal_id):
        reject()
    try:
        verify_bundle(bundle, revision.text)
        intent = validate_entities(db, project_id, atom.get("subject_entity_id"),
                                   atom.get("intention"), atom.get("quote"), revision.text)
        actor = db.get(Entity, intent["actor_entity_id"])
        review_id = evidence.get("intention_review_run_id")
        run_data = evidence.get("intention_review_run")
        if (not actor or not isinstance(run_data, dict) or run_data.get("id") != review_id
            or run_data.get("project_id") != project_id
            or verify_intention(bundle, run_data, revision.text).get("fact_hash") != manifest_hash(atom)):
            reject()
        approvals = report.coverage.get("approved_omissions")
        approved_proofs = report.coverage["approved_omission_proof_ids"]
        approved_facts = report.coverage["canon_fact_ids"]
        if (not isinstance(approvals, list) or not approvals
            or any(not isinstance(item, dict) for item in approvals)
            or any(not isinstance(x, str) or not x for x in approved_proofs + approved_facts)
            or len(approved_proofs) != len(set(approved_proofs))
            or len(approved_facts) != len(set(approved_facts))
            or len(approvals) != len(approved_proofs) or len(approvals) != len(approved_facts)
            or {item.get("proof_id") for item in approvals} != set(approved_proofs)
            or {item.get("fact_id") for item in approvals} != set(approved_facts)
            or sum(isinstance(item, dict)
            and item.get("proof_id") == proof.id and item.get("fact_id") == fact.id
            and item.get("intention_review_run_id") == review_id
            and item.get("intention_review_source_hash") == manifest_hash(run_data.get("source"))
            and item.get("actor_entity_id") == intent["actor_entity_id"]
            and item.get("object_entity_id") == intent["object_entity_id"]
            and item.get("recipient_entity_id") == intent["recipient_entity_id"]
            and item.get("proof_bundle") == bundle
            and item.get("intention_review_run") == run_data
            and item.get("effective_fact_hash") == manifest_hash(atom) for item in approvals) != 1):
            reject()
        timing = atom["timing"]
        tick = int(timing["at"])
        q, start, end = timing["quote"], timing["start_offset"], timing["end_offset"]
        if (not isinstance(timing["at"], str) or str(tick) != timing["at"]
            or not -(2**63) <= tick <= 2**63 - 1
            or timing["layer"] not in {"reality", "dream", "memory", "plan"}
            or not isinstance(timing["calendar_id"], str) or not timing["calendar_id"].strip()
            or not isinstance(timing["justification"], str) or not timing["justification"].strip()
            or not isinstance(q, str) or not q or type(start) is not int or type(end) is not int
            or start < 0 or end <= start or end > len(revision.text) or revision.text[start:end] != q
            or revision.text.count(q) != 1 or hashlib.sha256(q.encode()).hexdigest() != timing["quote_sha256"]
            or fact.subject != actor.name or fact.holder != actor.name or fact.value != atom.get("value")
            or fact.quote != atom.get("quote") or revision.text.count(fact.quote) != 1
            or fact.start_offset != revision.text.index(fact.quote)
            or fact.end_offset != fact.start_offset + len(fact.quote)
            or hashlib.sha256(fact.quote.encode()).hexdigest() != fact.quote_sha256
            or not chain_to_scene(db, main_branch(db, project_id), link.scene_id, revision.id,
                                  fact.id, required_head=commit.id)):
            reject()
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError):
        reject()
    return timing["calendar_id"], timing["layer"], tick, link.evidence_hash, actor.id


def stage(db, project_id, scene_id, commit_id, proof_id, fact_id):
    """Stage a link only to a fully validated, exact, pending fact."""
    from .branches import CanonCommit, main_branch
    from .literature import Fact, Revision, Validation, manifest_hash
    from .omission_provenance import OmissionProvenance, read
    from .semantic import Entity

    def reject():
        raise HTTPException(409, "Нет полного подтверждения пропущенного факта")

    commit = db.get(CanonCommit, commit_id)
    fact = db.get(Fact, fact_id)
    proof = db.get(OmissionProvenance, proof_id)
    if not commit or not fact or not proof:
        reject()
    revision = db.get(Revision, commit.revision_id)
    report = db.get(Validation, commit.validation_id)
    branch = main_branch(db, project_id)
    if (not revision or revision.scene_id != scene_id or not report
        or any(x.project_id != project_id for x in (commit, fact, proof, report))
        or commit.scene_id != scene_id or proof.scene_id != scene_id or report.scene_id != scene_id
        or proof.revision_id != revision.id or report.revision_id != revision.id
        or fact.source_revision_id != revision.id or fact.status != "proposal"
        or fact.source_type != "omission_correction" or fact.modality != "narrated_observation"
        or commit.branch_id != branch.id or commit.parent_id != branch.canon_head_id
        or not isinstance(commit.fact_ids, list) or fact.id not in commit.fact_ids or report.status != "PASS"
        or not isinstance(report.coverage, dict) or report.coverage.get("not_run") != []
        or report.coverage.get("base_canon_head_id") != branch.canon_head_id
        or not isinstance(report.coverage.get("approved_omission_proof_ids"), list)
        or proof.id not in report.coverage["approved_omission_proof_ids"]
        or not isinstance(report.coverage.get("canon_fact_ids"), list)
        or fact.id not in report.coverage["canon_fact_ids"]):
        reject()
    reviewed = read(db, project_id, scene_id, proof_id)["evidence"]
    atom = reviewed.get("effective_fact")
    if not isinstance(atom, dict) or manifest_hash(atom) != reviewed.get("effective_fact_hash"):
        reject()
    entity = db.get(Entity, atom.get("subject_entity_id"))
    quote = atom.get("quote")
    if (not entity or entity.project_id != project_id or fact.subject != entity.name
        or fact.predicate != atom.get("predicate") or fact.value != atom.get("value")
        or not isinstance(quote, str) or not quote or fact.quote != quote
        or revision.text.count(quote) != 1 or fact.start_offset != revision.text.index(quote)
        or fact.end_offset != fact.start_offset + len(quote)
        or fact.quote_sha256 != hashlib.sha256(quote.encode()).hexdigest()
        or fact.holder is not None or fact.basis_event_id is not None):
        reject()
    # A stored PASS and two textual reviews do not prove modality and effects.
    # Reuse this exact-fact check once a formal admission verifier exists.
    raise HTTPException(409, "Формальная проверка последствий пропущенного факта не завершена")
