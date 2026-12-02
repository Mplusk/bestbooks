"""Select canon that an author may use at this story and reading position."""

from sqlalchemy import func, select

from .branches import BranchHead, get_branch, main_branch
from .literature import Fact, Validation
from .semantic import Entity, SceneScope


def visible_facts(db, project_id, scene_id, branch_id=None):
    branch = get_branch(db, project_id, branch_id) if branch_id else main_branch(db, project_id)
    frame = db.get(SceneScope, scene_id)
    # Subject names are only a display convention. Never resolve an ambiguous
    # name into a secret or character just because a writer used it in prose.
    hidden = {
        name.casefold()
        for name in db.scalars(
            select(Entity.name).where(Entity.project_id == project_id, Entity.kind == "secret")
        )
    }
    pov = db.get(Entity, frame.pov_id) if frame and frame.pov_id else None
    knowable = {"knows", "belief", "inferred", "holds_clue"}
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
    for fact in sorted(candidates, key=lambda f: f.id):
        predicate = fact.predicate.casefold()
        holder = (fact.holder or "").casefold()
        if predicate == "revealed":
            continue
        if predicate in knowable and (not pov or holder != pov.name.casefold()):
            continue
        if fact.subject.casefold() in hidden and (
            predicate not in knowable or not pov or holder != pov.name.casefold()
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
