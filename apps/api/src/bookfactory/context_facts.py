"""Select canon that an author may use at this story and reading position."""

from sqlalchemy import func, select

from .branches import BranchHead, get_branch, main_branch
from .literature import Fact, Validation
from .semantic import Entity, SceneScope, entity_index, entity_name_key


def visible_facts(db, project_id, scene_id, branch_id=None):
    from .omission_canon import require_historical_support
    verified_omissions = require_historical_support(db, project_id)
    branch = get_branch(db, project_id, branch_id) if branch_id else main_branch(db, project_id)
    if branch.is_main:
        # A missing/damaged carry must not disappear merely because the scene
        # being validated cannot see the earlier scene (or is itself that
        # scene). In particular, a book-wide audit must fail closed.
        from .canon_fact_link import visible_carry_facts
        accepted = db.scalars(select(BranchHead.accepted_revision_id).where(
            BranchHead.branch_id == branch.id, BranchHead.accepted_revision_id.is_not(None))).all()
        visible_carry_facts(db, project_id, branch, accepted)
    frame = db.get(SceneScope, scene_id)
    # Subject names are only a display convention. Never resolve an ambiguous
    # name into a secret or character just because a writer used it in prose.
    entities = db.scalars(select(Entity).where(Entity.project_id == project_id)).all()
    names = entity_index(entities)
    hidden = {
        entity_name_key(name)
        for entity in entities if entity.kind == "secret"
        for name in [entity.name, *(entity.aliases or [])]
    }
    pov = db.get(Entity, frame.pov_id) if frame and frame.pov_id else None
    # A decision is private to the deciding character until a separately
    # evidenced disclosure exists. Never treat its proposal as common knowledge.
    knowable = {"knows", "belief", "inferred", "holds_clue", "intention"}
    candidates = list(
        db.scalars(
            select(Fact).where(
                Fact.project_id == project_id,
                Fact.status == "accepted",
                Fact.source_revision_id.is_(None),
            )
        )
    )
    if frame and frame.reading_order is not None and frame.at is not None:
        previous = (
            select(BranchHead.accepted_revision_id)
            .join(SceneScope, SceneScope.scene_id == BranchHead.scene_id)
            .where(
                BranchHead.branch_id == branch.id,
                SceneScope.project_id == project_id,
                SceneScope.scene_id != scene_id,
                SceneScope.layer == frame.layer,
                SceneScope.at <= frame.at,
                func.coalesce(SceneScope.calendar_id, "story") == (frame.calendar_id or "story"),
                SceneScope.reading_order < frame.reading_order,
                BranchHead.accepted_revision_id.is_not(None),
            )
        )
        valid_revisions = list(db.scalars(previous))
        if valid_revisions:
            candidates.extend(
                db.scalars(
                    select(Fact).where(
                        Fact.project_id == project_id,
                        Fact.status == "accepted",
                        Fact.source_revision_id.in_(valid_revisions),
                    )
                )
            )
            from .canon_fact_link import visible_carry_facts
            candidates.extend(visible_carry_facts(db, project_id, branch, valid_revisions))
            if not branch.is_main:
                # A work branch may use proposals that the previous scene's
                # local acceptance verified. They remain proposals in main.
                reports = db.scalars(
                    select(Validation)
                    .where(
                        Validation.project_id == project_id,
                        Validation.status == "PASS",
                        Validation.revision_id.in_(valid_revisions),
                    )
                    .order_by(Validation.created_at.desc(), Validation.id)
                )
                approved = set()
                visited = set()
                for report in reports:
                    proof = report.coverage
                    if (
                        proof.get("branch_id") == branch.id
                        and proof.get("kind") == "final_validation"
                        and report.revision_id not in visited
                    ):
                        approved.update(proof.get("canon_fact_ids", []))
                        visited.add(report.revision_id)
                if approved:
                    candidates.extend(
                        db.scalars(
                            select(Fact).where(
                                Fact.project_id == project_id,
                                Fact.id.in_(approved),
                                Fact.status == "proposal",
                                Fact.source_revision_id.in_(valid_revisions),
                            )
                        )
                    )
    result = []
    # Even imported projects may contain accepted anchored assertions.  Never
    # reveal one before its own story time, in another calendar/layer, or in a
    # branch for which its author has not confirmed the time.
    from .assertion_anchors import AssertionTimeAnchor, assertion_fingerprint
    from .literature import Revision
    from fastapi import HTTPException

    anchors = db.scalars(select(AssertionTimeAnchor).where(
        AssertionTimeAnchor.project_id == project_id
    )).all()
    anchor_map = {(a.revision_id, a.fingerprint): a for a in anchors}
    anchored_revisions = {a.revision_id for a in anchors}
    for fact in sorted(candidates, key=lambda f: f.id):
        if fact.source_type == "omission_correction":
            calendar, layer, tick, _, actor_id = verified_omissions[fact.id]
            if (not branch.is_main or not frame or frame.at is None or tick > frame.at
                or layer != frame.layer or calendar != (frame.calendar_id or "story")
                or not pov or pov.id != actor_id):
                continue
        if fact.source_type == "author_correction":
            from .temporal_facts import correction_marker

            # A missing or damaged proof must stop validation rather than
            # silently remove canon and risk an incorrect passing report.
            calendar, layer, tick, _ = correction_marker(db, project_id, fact)
            if (not branch.is_main or not frame or frame.at is None or tick > frame.at
                or layer != frame.layer or calendar != (frame.calendar_id or "story")):
                continue
        if fact.source_revision_id in anchored_revisions and fact.source_type == "model_extraction":
            revision = db.get(Revision, fact.source_revision_id)
            try:
                fingerprint = assertion_fingerprint(fact, revision) if revision else None
            except HTTPException:
                # Speech and beliefs are not eligible for anchors; their usual
                # visibility rules below still apply. Corrupt observations hide.
                if fact.modality == "narrated_observation":
                    continue
                fingerprint = None
            anchor = anchor_map.get((fact.source_revision_id, fingerprint))
            if fact.modality == "narrated_observation" and anchor is None:
                # Imported/legacy accepted data may lack anchors even if the
                # normal acceptance gate would reject it. Its time is unknown.
                continue
            if anchor and (not branch.is_main or not frame or frame.at is None
                or anchor.at > frame.at or anchor.layer != frame.layer
                or anchor.calendar_id != (frame.calendar_id or "story")):
                continue
        predicate = fact.predicate.casefold()
        holder = entity_name_key(fact.holder or "")
        holder_entities = names.get(holder, {})
        holder_is_pov = bool(pov and len(holder_entities) == 1 and pov.id in holder_entities)
        if predicate == "revealed":
            continue
        if predicate in knowable and not holder_is_pov:
            continue
        if entity_name_key(fact.subject) in hidden and (
            predicate not in knowable or not holder_is_pov
        ):
            continue
        result.append(
            {
                "id": fact.id,
                "subject": fact.subject,
                "predicate": fact.predicate,
                "value": fact.value,
                "source_revision_id": fact.source_revision_id,
            }
        )
    return result
