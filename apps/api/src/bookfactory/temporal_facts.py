"""Conservative identities and conflicts for canon facts with story clocks."""

from fastapi import HTTPException
from sqlalchemy import select

from .assertion_anchors import AssertionTimeAnchor, assertion_fingerprint
from .literature import Fact, Revision, normalized
from .semantic import Entity, entity_index, entity_name_key


def temporal_marker(db, project_id, fact):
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
