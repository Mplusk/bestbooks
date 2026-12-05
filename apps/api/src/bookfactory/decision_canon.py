"""Provenance links for future independently validated canon corrections.

This table alone does not authorise accepting a decision or create a canon fact.
"""

import hashlib

from fastapi import HTTPException
from sqlalchemy import JSON, BigInteger, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


def require_correction_audit_support(db, project_id, revision_ids=None, *, include_omissions=True):
    """Block consumers that do not yet include correction provenance."""
    from sqlalchemy import select
    from .literature import Fact

    if revision_ids is not None and not revision_ids:
        return
    query = select(Fact.id).where(
        Fact.project_id == project_id, Fact.status == "accepted",
        Fact.source_type.in_(("author_correction", "omission_correction") if include_omissions else ("author_correction",)),
    )
    if revision_ids is not None:
        query = query.where(Fact.source_revision_id.in_(revision_ids))
    if db.scalar(query.limit(1)):
        raise HTTPException(409, "Проверка происхождения исправленных фактов для этой операции пока не поддерживается")


class DecisionCanonProvenance(Base):
    __tablename__ = "decision_canon_provenance"
    __table_args__ = (UniqueConstraint("commit_id", "accepted_fact_id", name="uq_decision_canon_fact"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"))
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"))
    commit_id: Mapped[str] = mapped_column(ForeignKey("literature_canon_commits.id"), index=True)
    original_fact_id: Mapped[str] = mapped_column(ForeignKey("literature_facts.id"))
    decision_id: Mapped[str] = mapped_column(ForeignKey("extraction_decisions.id"))
    validation_id: Mapped[str] = mapped_column(ForeignKey("literature_validations.id"))
    accepted_fact_id: Mapped[str] = mapped_column(ForeignKey("literature_facts.id"))
    evidence: Mapped[dict] = mapped_column(JSON)
    evidence_hash: Mapped[str] = mapped_column(String(64))


class DecisionCanonEvent(Base):
    """Immutable canonical action provenance; creation remains behind guard."""

    __tablename__ = "decision_canon_events"
    __table_args__ = (UniqueConstraint("commit_id", "decision_id", "atom_hash", name="uq_decision_canon_event"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"))
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"))
    commit_id: Mapped[str] = mapped_column(ForeignKey("literature_canon_commits.id"), index=True)
    original_fact_id: Mapped[str] = mapped_column(ForeignKey("literature_facts.id"))
    decision_id: Mapped[str] = mapped_column(ForeignKey("extraction_decisions.id"))
    validation_id: Mapped[str] = mapped_column(ForeignKey("literature_validations.id"))
    actor_entity_id: Mapped[str] = mapped_column(ForeignKey("world_entities.id"))
    action: Mapped[str] = mapped_column(Text)
    at: Mapped[int] = mapped_column(BigInteger)
    calendar_id: Mapped[str] = mapped_column(String(80))
    layer: Mapped[str] = mapped_column(String(24))
    atom_hash: Mapped[str] = mapped_column(String(64))
    evidence: Mapped[dict] = mapped_column(JSON)
    evidence_hash: Mapped[str] = mapped_column(String(64))


def stage_correction_provenance(db, project_id, commit_id, original_fact_id,
                                decision_id, validation_id, accepted_fact_id, *, snapshot_review_run_id=None,
                                pending=False):
    """Stage one proven correction in the caller's transaction; never commit.

    This deliberately supports only explicit corrected assertions. Other
    decisions need their own semantics and must remain blocked.
    """
    from .branches import CanonCommit, main_branch
    from .extraction_decisions import (
        ExtractionDecision,
        _checked_decision,
        latest_decisions,
    )
    from .jobs import scene_context
    from .literature import Fact, Revision, Validation, manifest_hash, require_current_scene_review_method, uid
    from .semantic import Entity, WorldEvent

    commit = db.get(CanonCommit, commit_id)
    original = db.get(Fact, original_fact_id)
    decision = db.get(ExtractionDecision, decision_id)
    validation = db.get(Validation, validation_id)
    accepted = db.get(Fact, accepted_fact_id)
    if not all((commit, original, decision, validation, accepted)):
        raise HTTPException(409, "Отсутствует источник исправления")
    revision = db.get(Revision, commit.revision_id)
    coverage = validation.coverage if isinstance(validation.coverage, dict) else {}
    if (not revision or any(x.project_id != project_id for x in
            (commit, original, decision, validation, accepted))
        or commit.scene_id != decision.scene_id or revision.scene_id != commit.scene_id
        or validation.scene_id != commit.scene_id or validation.revision_id != revision.id
        or decision.revision_id != revision.id or original.source_revision_id != revision.id
        or accepted.source_revision_id != revision.id or decision.fact_id != original.id
        or commit.validation_id != validation.id or accepted.id not in (commit.fact_ids or [])
        or validation.status != "PASS" or coverage.get("kind") != "final_validation"
        or coverage.get("not_run") != [] or decision.id not in coverage.get("approved_decision_ids", [])
        or accepted.id not in coverage.get("canon_fact_ids", [])
        or decision.kind != "correct_assertion" or not decision.active
        or accepted.source_type != "author_correction" or accepted.status != ("proposal" if pending else "accepted")
        or accepted.modality != "narrated_observation"
        or any(i.get("severity") in {"major", "blocker"} for i in validation.issues)):
        raise HTTPException(409, "Исправление не подтверждено актуальной проверкой")
    # A stored PASS alone does not establish that the independently routed
    # reviewers actually ran against this revision using provider transport.
    require_current_scene_review_method(db, project_id, commit.scene_id, validation, require_span=True)
    from .correction_snapshot_review import require as require_snapshot_review
    require_snapshot_review(db, project_id, commit.scene_id, revision, validation, snapshot_review_run_id)
    _checked_decision(db, decision)
    main = main_branch(db, project_id)
    if (commit.branch_id != main.id or commit.parent_id != main.canon_head_id
        or coverage.get("branch_id") is not None
        or coverage.get("base_canon_head_id") != main.canon_head_id
        or coverage.get("source_manifest_hash") != manifest_hash(scene_context(db, project_id, commit.scene_id))
        or decision.id not in {d["id"] for d in latest_decisions(
            db, project_id, commit.scene_id, revision.id, decision.run_id)}):
        raise HTTPException(409, "Решение или контекст проверки устарели")
    quote = accepted.quote
    start, end = accepted.start_offset, accepted.end_offset
    if (not quote or start is None or end is None or start < 0 or end <= start or end > len(revision.text)
        or revision.text[start:end] != quote or revision.text.count(quote) != 1
        or hashlib.sha256(quote.encode("utf-8")).hexdigest() != accepted.quote_sha256):
        raise HTTPException(409, "Некорректная цитата исправленного факта")
    matches = []
    for atom in decision.payload.get("corrections", []):
        entity = db.get(Entity, atom.get("subject_entity_id"))
        holder = db.get(Entity, atom.get("holder_entity_id")) if atom.get("holder_entity_id") else None
        basis = db.get(WorldEvent, atom.get("basis_event_id")) if atom.get("basis_event_id") else None
        if (entity and entity.project_id == project_id and
            (not atom.get("holder_entity_id") or (holder and holder.project_id == project_id
             and holder.kind == "character")) and
            (not atom.get("basis_event_id") or (basis and basis.project_id == project_id)) and
            accepted.subject == entity.name and accepted.predicate == atom.get("predicate") and
            accepted.value == atom.get("value") and accepted.quote == atom.get("quote") and
            accepted.holder == (holder.name if holder else None) and
            accepted.basis_event_id == atom.get("basis_event_id")):
            matches.append(atom)
    if len(matches) != 1:
        raise HTTPException(409, "Исправленный факт не соответствует решению")
    # A model's review of the author's decision is not a temporal or formal
    # state check. Require a separate successful check of this exact proposal.
    proposal_matches = [p for p in coverage.get("decision_proposals", [])
        if isinstance(p, dict) and p.get("decision_id") == decision.id
        and p.get("original_fact_id") == original.id and p.get("kind") == "correct_assertion"
        and p.get("entity_id") == matches[0].get("subject_entity_id")
        and p.get("predicate") == accepted.predicate and p.get("value") == accepted.value
        and p.get("quote") == accepted.quote and p.get("time_status") == "author_declared"
        and p.get("holder_entity_id") == matches[0].get("holder_entity_id")
        and p.get("basis_event_id") == matches[0].get("basis_event_id")
        and p.get("timing") == matches[0].get("timing")]
    if len(proposal_matches) != 1:
        raise HTTPException(409, "Время исправленного факта не подтверждено")
    proposal = proposal_matches[0]
    checks = coverage.get("verified_decision_proposals", [])
    if (not isinstance(checks, list) or sum(1 for c in checks if isinstance(c, dict)
            and c.get("proposal_hash") == manifest_hash(proposal) and c.get("status") == "PASS") != 1):
        raise HTTPException(409, "Формальная проверка исправленного факта не завершена")
    evidence = {"original": decision.evidence_snapshot, "decision": decision.id,
                "validation": validation.id, "correction": matches[0],
                "quote_sha256": accepted.quote_sha256, "start": start, "end": end,
                "verified_proposal": proposal}
    row = DecisionCanonProvenance(id=uid(), project_id=project_id, scene_id=commit.scene_id,
        revision_id=revision.id, commit_id=commit.id, original_fact_id=original.id,
        decision_id=decision.id, validation_id=validation.id, accepted_fact_id=accepted.id,
        evidence=evidence, evidence_hash=manifest_hash(evidence))
    db.add(row)
    db.flush()
    return row


def stage_event_provenance(db, project_id, commit_id, original_fact_id,
                           decision_id, validation_id, atom_hash, *, snapshot_review_run_id=None,
                           derivative_review_run_id=None, effect_review_run_id=None):
    """Stage a reviewed, formally verified action without committing.

    This cannot currently succeed until final validation implements the
    verified_decision_events contract; the acceptance guard remains mandatory.
    """
    from .branches import CanonCommit, main_branch
    from .extraction_decisions import (
        ExtractionDecision,
        _checked_decision,
        latest_decisions,
    )
    from .jobs import scene_context
    from .literature import Fact, Revision, Validation, manifest_hash, require_current_scene_review_method, uid
    from .semantic import Entity

    commit = db.get(CanonCommit, commit_id)
    original = db.get(Fact, original_fact_id)
    decision = db.get(ExtractionDecision, decision_id)
    validation = db.get(Validation, validation_id)
    if not all((commit, original, decision, validation)):
        raise HTTPException(409, "Отсутствует источник события")
    revision = db.get(Revision, commit.revision_id)
    coverage = validation.coverage if isinstance(validation.coverage, dict) else {}
    if (not revision or any(x.project_id != project_id for x in (commit, original, decision, validation))
        or revision.scene_id != commit.scene_id or decision.scene_id != commit.scene_id
        or decision.revision_id != revision.id or original.source_revision_id != revision.id
        or validation.scene_id != commit.scene_id or validation.revision_id != revision.id
        or decision.fact_id != original.id or decision.kind != "classify_event" or not decision.active
        or validation.id != commit.validation_id or validation.status != "PASS"
        or coverage.get("kind") != "final_validation" or coverage.get("not_run") != []
        or decision.id not in coverage.get("approved_decision_ids", [])
        or any(i.get("severity") in {"major", "blocker"} for i in validation.issues)):
        raise HTTPException(409, "Событие не подтверждено актуальной проверкой")
    require_current_scene_review_method(db, project_id, commit.scene_id, validation, require_span=True)
    from .correction_snapshot_review import require as require_snapshot_review
    require_snapshot_review(db, project_id, commit.scene_id, revision, validation, snapshot_review_run_id)
    _checked_decision(db, decision)
    main = main_branch(db, project_id)
    if (commit.branch_id != main.id or commit.parent_id != main.canon_head_id
        or coverage.get("branch_id") is not None
        or coverage.get("base_canon_head_id") != main.canon_head_id
        or coverage.get("source_manifest_hash") != manifest_hash(scene_context(db, project_id, commit.scene_id))
        or decision.id not in {d["id"] for d in latest_decisions(
            db, project_id, commit.scene_id, revision.id, decision.run_id)}):
        raise HTTPException(409, "Решение или контекст проверки устарели")
    atoms = [a for a in decision.payload.get("atoms", []) if isinstance(a, dict) and manifest_hash(a) == atom_hash]
    if len(atoms) != 1:
        raise HTTPException(409, "Атом действия не соответствует решению")
    atom = atoms[0]
    actor = db.get(Entity, atom.get("actor_entity_id"))
    quote, timing = atom.get("quote"), atom.get("timing")
    if (not actor or actor.project_id != project_id or actor.kind != "character" or not isinstance(quote, str) or not quote
        or revision.text.count(quote) != 1 or quote not in (original.quote or "")
        or not isinstance(atom.get("action"), str) or not atom["action"].strip()
        or atom.get("consequences") not in {"none", "known"}
        or not isinstance(atom.get("consequences_reason"), str) or not atom["consequences_reason"].strip()
        or not isinstance(timing, dict)):
        raise HTTPException(409, "Актор, действие или доказательство события не подтверждены")
    try:
        tick = int(timing["at"])
        time_quote, start, end = timing["quote"], timing["start_offset"], timing["end_offset"]
        if (not isinstance(timing["at"], str) or str(tick) != timing["at"] or not -(2**63) <= tick <= 2**63 - 1
            or timing["layer"] not in {"reality", "dream", "memory", "plan"}
            or not isinstance(timing["calendar_id"], str) or not timing["calendar_id"].strip()
            or not isinstance(timing["justification"], str) or not timing["justification"].strip()
            or not isinstance(time_quote, str) or not time_quote or type(start) is not int or type(end) is not int
            or start < 0 or end > len(revision.text) or end <= start or revision.text[start:end] != time_quote
            or revision.text.count(time_quote) != 1
            or hashlib.sha256(time_quote.encode("utf-8")).hexdigest() != timing["quote_sha256"]):
            raise ValueError("bad time evidence")
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise HTTPException(409, "Время события не подтверждено") from exc
    proposals = [p for p in coverage.get("decision_proposals", []) if isinstance(p, dict)
        and p.get("decision_id") == decision.id and p.get("original_fact_id") == original.id
        and p.get("kind") == "classify_event" and p.get("atom_hash") == atom_hash
        and p.get("entity_id") == actor.id and p.get("quote") == quote
        and p.get("action") == atom["action"] and p.get("consequences") == atom["consequences"]
        and p.get("consequences_reason") == atom["consequences_reason"]
        and p.get("time_status") == "author_declared" and p.get("timing") == timing
        and (atom["consequences"] != "known" or p.get("contract") == atom.get("contract"))]
    checks = coverage.get("verified_decision_events", [])
    if len(proposals) != 1 or not isinstance(checks, list) or sum(1 for c in checks if isinstance(c, dict)
        and c.get("proposal_hash") == manifest_hash(proposals[0]) and c.get("status") == "PASS") != 1:
        raise HTTPException(409, "Формальная проверка события не завершена")
    effect_evidence = None
    if atom["consequences"] == "known":
        from sqlalchemy import select
        from .corrected_span_coverage import build_effective_snapshot
        from .event_effect_review import verify as verify_effect
        from .jobs import Run
        from .omission_proposals import latest_for_snapshot
        from .semantic import WorldEvent

        derivative = db.get(Run, derivative_review_run_id) if derivative_review_run_id else None
        effect_run = db.get(Run, effect_review_run_id) if effect_review_run_id else None
        parent = coverage.get("extraction_snapshot_v1")
        if not derivative or not effect_run or not isinstance(parent, dict):
            raise HTTPException(409, "Не подтверждена независимая проверка последствий события")
        proposals_for_omissions, versions = latest_for_snapshot(db, project_id, commit.scene_id, parent)
        try:
            expected_snapshot = build_effective_snapshot(parent, revision, proposals_for_omissions)
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(409, "Снимок последствий события устарел") from exc
        if (not isinstance(derivative.source, dict)
            or derivative.source.get("correction_snapshot") != expected_snapshot
            or derivative.source.get("omission_proposal_versions") != versions):
            raise HTTPException(409, "Снимок последствий события устарел")
        source = scene_context(db, project_id, commit.scene_id)
        scoped = source.get("world", {}).get("frame")
        entities = db.scalars(select(Entity).where(Entity.project_id == project_id)).all()
        events = db.scalars(select(WorldEvent).where(WorldEvent.project_id == project_id)).all()
        effect_evidence = verify_effect(db, project_id, revision, derivative, effect_run,
                                        proposals[0], scoped, entities, events)
        # Portable archives and canon readers do not yet preserve the complete
        # provider responses for this new contract. Do not stage the event
        # until the evidence can survive and be revalidated after recovery.
        raise HTTPException(409, "Сохранение доказательств последствий события пока не поддерживается")
    evidence = {"original": decision.evidence_snapshot, "decision": decision.id,
                "validation": validation.id, "atom": atom, "verified_proposal": proposals[0]}
    if effect_evidence is not None:
        evidence.update(effect_review_run_id=effect_review_run_id,
                        derivative_review_run_id=derivative_review_run_id, effect_review=effect_evidence)
    row = DecisionCanonEvent(id=uid(), project_id=project_id, scene_id=commit.scene_id,
        revision_id=revision.id, commit_id=commit.id, original_fact_id=original.id,
        decision_id=decision.id, validation_id=validation.id, actor_entity_id=actor.id,
        action=atom["action"], at=tick, calendar_id=timing["calendar_id"], layer=timing["layer"],
        atom_hash=atom_hash, evidence=evidence, evidence_hash=manifest_hash(evidence))
    db.add(row)
    db.flush()
    return row
