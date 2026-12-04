"""Conservative identities and conflicts for canon facts with story clocks."""

from fastapi import HTTPException
from sqlalchemy import select

from .assertion_anchors import AssertionTimeAnchor, assertion_fingerprint
from .literature import Fact, Revision, normalized
from .semantic import Entity, entity_index, entity_name_key


def correction_marker(db, project_id, fact):
    """Validate existing correction evidence and return its explicit story time.

    This does not authorise accepting corrections; incomplete evidence fails closed.
    """
    import hashlib
    from .branches import CanonCommit, main_branch
    from .anchor_local_certificate import chain_to_scene
    from .decision_canon import DecisionCanonProvenance
    from .extraction_decisions import ExtractionDecision, _evidence_snapshot
    from .assertion_anchors import extraction_fingerprint
    from .literature import Validation, manifest_hash
    from .semantic import Entity, WorldEvent

    def invalid():
        raise HTTPException(409, "Время исправленного факта не подтверждено")

    rows = db.scalars(select(DecisionCanonProvenance).where(
        DecisionCanonProvenance.accepted_fact_id == fact.id)).all()
    if (len(rows) != 1 or fact.project_id != project_id or fact.status != "accepted"
        or fact.source_type != "author_correction"):
        invalid()
    link = rows[0]
    revision = db.get(Revision, fact.source_revision_id)
    commit = db.get(CanonCommit, link.commit_id)
    report = db.get(Validation, link.validation_id)
    decision = db.get(ExtractionDecision, link.decision_id)
    original = db.get(Fact, link.original_fact_id)
    evidence = link.evidence
    if (not all((revision, commit, report, decision, original)) or not isinstance(evidence, dict)
        or any(row.project_id != project_id for row in (link, commit, report, decision, original))
        or revision.scene_id != link.scene_id or link.revision_id != revision.id
        or any(row.scene_id != link.scene_id or row.revision_id != revision.id for row in (commit, report, decision))
        or commit.branch_id != main_branch(db, project_id).id
        or commit.validation_id != report.id or report.status != "PASS"
        or fact.id not in (commit.fact_ids or []) or decision.fact_id != original.id
        or original.source_revision_id != revision.id or decision.kind != "correct_assertion"
        or _evidence_snapshot(original) != decision.evidence_snapshot
        or extraction_fingerprint(original, revision) != decision.evidence_fingerprint
        or evidence.get("decision") != decision.id or evidence.get("validation") != report.id
        or evidence.get("original") != decision.evidence_snapshot
        or manifest_hash(evidence) != link.evidence_hash
        or fact.modality != "narrated_observation" or not fact.quote
        or type(fact.start_offset) is not int or type(fact.end_offset) is not int
        or fact.start_offset < 0 or fact.end_offset <= fact.start_offset or fact.end_offset > len(revision.text)
        or revision.text[fact.start_offset:fact.end_offset] != fact.quote
        or revision.text.count(fact.quote) != 1
        or hashlib.sha256(fact.quote.encode("utf-8")).hexdigest() != fact.quote_sha256
        or evidence.get("quote_sha256") != fact.quote_sha256
        or evidence.get("start") != fact.start_offset or evidence.get("end") != fact.end_offset):
        invalid()
    # A PASS marker is not evidence: validate the saved extractor and two
    # actually independent provider responses against their frozen routes.
    from .literature import require_current_scene_review_method
    try:
        require_current_scene_review_method(db, project_id, link.scene_id, report, require_span=True)
        branch = main_branch(db, project_id)
        if not chain_to_scene(db, branch, link.scene_id, revision.id, fact.id, required_head=link.commit_id):
            invalid()
    except (AttributeError, KeyError, TypeError, ValueError):
        invalid()
    coverage = report.coverage if isinstance(report.coverage, dict) else {}
    atom, proposal = evidence.get("correction"), evidence.get("verified_proposal")
    if (not isinstance(atom, dict) or not isinstance(proposal, dict)
        or coverage.get("kind") != "final_validation" or coverage.get("not_run") != []
        or coverage.get("branch_id") is not None
        or not isinstance(coverage.get("approved_decision_ids"), list)
        or decision.id not in coverage["approved_decision_ids"]
        or not isinstance(coverage.get("canon_fact_ids"), list) or fact.id not in coverage["canon_fact_ids"]
        or not isinstance(coverage.get("decision_proposals"), list) or proposal not in coverage["decision_proposals"]
        or not isinstance(coverage.get("verified_decision_proposals"), list)
        or sum(isinstance(c, dict) and c.get("proposal_hash") == manifest_hash(proposal)
               and c.get("status") == "PASS" for c in coverage["verified_decision_proposals"]) != 1
        or not isinstance(report.issues, list)
        or any(not isinstance(i, dict) or i.get("severity") in {"major", "blocker"} for i in report.issues)
        or not isinstance(decision.payload, dict) or not isinstance(decision.payload.get("corrections"), list)
        or sum(isinstance(a, dict) and a == atom for a in decision.payload["corrections"]) != 1
        or proposal.get("decision_id") != decision.id or proposal.get("original_fact_id") != original.id
        or proposal.get("kind") != "correct_assertion" or proposal.get("time_status") != "author_declared"
        or proposal.get("atom_hash") != manifest_hash(atom)
        or any(proposal.get(k) != atom.get(k) for k in ("predicate", "value", "quote", "timing"))
        or proposal.get("entity_id") != atom.get("subject_entity_id")
        or proposal.get("holder_entity_id") != atom.get("holder_entity_id")
        or proposal.get("basis_event_id") != atom.get("basis_event_id")):
        invalid()
    entity = db.get(Entity, atom.get("subject_entity_id"))
    holder = db.get(Entity, atom.get("holder_entity_id")) if atom.get("holder_entity_id") else None
    basis = db.get(WorldEvent, atom.get("basis_event_id")) if atom.get("basis_event_id") else None
    if (not entity or entity.project_id != project_id or entity.name != fact.subject
        or (atom.get("holder_entity_id") and (not holder or holder.project_id != project_id or holder.kind != "character"))
        or (atom.get("basis_event_id") and (not basis or basis.project_id != project_id))
        or fact.holder != (holder.name if holder else None) or fact.basis_event_id != atom.get("basis_event_id")
        or fact.predicate != atom.get("predicate") or fact.value != atom.get("value") or fact.quote != atom.get("quote")
        or not original.quote or fact.quote not in original.quote):
        invalid()
    timing = atom.get("timing")
    try:
        if not isinstance(timing, dict):
            invalid()
        tick = int(timing["at"])
        quote, start, end = timing["quote"], timing["start_offset"], timing["end_offset"]
        if (not isinstance(timing["at"], str) or str(tick) != timing["at"] or not -(2**63) <= tick <= 2**63-1
            or timing["layer"] not in {"reality", "dream", "memory", "plan"}
            or not isinstance(timing["calendar_id"], str) or not timing["calendar_id"].strip()
            or not isinstance(timing["justification"], str) or not timing["justification"].strip()
            or not isinstance(quote, str) or not quote or type(start) is not int or type(end) is not int
            or start < 0 or end <= start or end > len(revision.text) or revision.text[start:end] != quote
            or revision.text.count(quote) != 1
            or hashlib.sha256(quote.encode("utf-8")).hexdigest() != timing["quote_sha256"]):
            invalid()
    except (KeyError, TypeError, ValueError, OverflowError):
        invalid()
    return (timing["calendar_id"], timing["layer"], tick, link.evidence_hash)


def temporal_marker(db, project_id, fact):
    if fact.source_type == "omission_correction":
        from .omission_canon import historical_intention_marker
        return historical_intention_marker(db, project_id, fact)[:4]
    if fact.source_type == "author_correction":
        return correction_marker(db, project_id, fact)
    if not fact.source_revision_id or fact.source_type != "model_extraction":
        return None
    revision = db.get(Revision, fact.source_revision_id)
    if not revision or fact.project_id != project_id:
        raise HTTPException(409, "Факт относится к другой ревизии или проекту")
    if fact.modality != "narrated_observation":
        return None
    if not db.scalar(
        select(AssertionTimeAnchor.id)
        .where(
            AssertionTimeAnchor.project_id == project_id,
            AssertionTimeAnchor.revision_id == revision.id,
        )
        .limit(1)
    ):
        return None
    fingerprint = assertion_fingerprint(fact, revision)
    anchor = db.scalar(
        select(AssertionTimeAnchor).where(
            AssertionTimeAnchor.project_id == project_id,
            AssertionTimeAnchor.revision_id == revision.id,
            AssertionTimeAnchor.fingerprint == fingerprint,
        )
    )
    if not anchor:
        return None
    original = db.get(Fact, anchor.fact_id)
    if (
        anchor.scene_id != revision.scene_id
        or not original
        or original.project_id != project_id
        or assertion_fingerprint(original, revision) != fingerprint
        or not anchor.calendar_id.strip()
        or not anchor.justification.strip()
        or anchor.layer not in {"reality", "dream", "memory", "plan"}
    ):
        raise HTTPException(409, "Некорректное основание времени факта")
    return (anchor.calendar_id, anchor.layer, anchor.at, fingerprint)


def fact_identity_factory(db, project_id):
    names = entity_index(
        db.scalars(select(Entity).where(Entity.project_id == project_id)).all()
    )

    def identity(value):
        key = entity_name_key(value or "")
        matches = names.get(key, {})
        if len(matches) > 1:
            raise HTTPException(409, "Неоднозначная сущность")
        return next(iter(matches)) if matches else key

    def semantic_key(fact):
        return (
            identity(fact.subject),
            normalized(fact.predicate).casefold().strip(),
            normalized(fact.value).casefold().strip(),
            fact.modality,
            identity(fact.holder),
            fact.basis_event_id,
        )

    def comparison_key(fact):
        marker = temporal_marker(db, project_id, fact)
        # Compare across revisions by meaning and time, not revision-specific fingerprint.
        return semantic_key(fact) + (
            (marker[:3] if marker else None),
            fact.quote if marker else None,
        )

    def dedup_key(fact):
        marker = temporal_marker(db, project_id, fact)
        # Different quote anchors are distinct evidence even at the same tick.
        return semantic_key(fact) + (marker,)

    def subject_predicate(fact):
        return identity(fact.subject), normalized(fact.predicate).casefold().strip()

    return comparison_key, dedup_key, subject_predicate


def incompatible_values(first_time, first_value, second_time, second_value):
    if (
        normalized(first_value).casefold().strip()
        == normalized(second_value).casefold().strip()
    ):
        return False
    if first_time is None or second_time is None:
        return True
    first_calendar, first_layer, first_tick = first_time[:3]
    second_calendar, second_layer, second_tick = second_time[:3]
    if first_layer != second_layer:
        return False
    # Calendars are not assumed comparable.
    if first_calendar != second_calendar:
        return True
    return first_tick == second_tick


def assert_no_temporal_conflicts(db, project_id, facts):
    _, _, subject_predicate = fact_identity_factory(db, project_id)
    groups = {}
    for fact in facts:
        marker = temporal_marker(db, project_id, fact)
        key = subject_predicate(fact)
        # Knowledge, clues, abilities and decorative details are multi-valued;
        # distinct values are not mutually exclusive simply because they share
        # a subject. Their dedicated validation still applies separately.
        if key[1] not in {
            "status",
            "health",
            "location",
            "owner",
            "holder",
            "lost",
            "opened",
            "resolved",
        }:
            continue
        prior = groups.setdefault(key, [])
        if any(
            incompatible_values(old_time, old_value, marker, fact.value)
            for old_time, old_value in prior
        ):
            raise HTTPException(409, "Утверждения требуют согласования в хронологии")
        prior.append((marker, fact.value))
