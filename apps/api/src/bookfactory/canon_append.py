"""Append verified facts to the canon of an already accepted immutable revision.

Never modifies existing canon: accepted facts stay untouched, the revision is
verified unchanged by its stored hash, and the new commit chains onto the
expected canon head. Any failure aborts the single transaction unchanged.
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import get_db
from . import literature
from .literature import Fact, Revision, Validation, digest, manifest_hash

router = APIRouter(tags=["Дополнение канона"])


class CanonAppend(BaseModel):
    model_config = ConfigDict(extra="forbid")
    check_id: str = Field(min_length=1, max_length=36)
    expected_revision_id: str = Field(min_length=1, max_length=36)
    expected_canon_head_id: str | None = Field(default=None, max_length=36)
    fact_ids: list[str] = Field(min_length=1, max_length=100)
    warnings_acknowledged: StrictBool = False


@router.post("/projects/{project_id}/scenes/{scene_id}/canon-append")
def append_to_canon(project_id: str, scene_id: str, body: CanonAppend, db: Session = Depends(get_db)):
    literature.project(db, project_id, True)
    obj = literature.scene(db, project_id, scene_id)
    from .canon_fact_link import require_no_active_carry
    require_no_active_carry(db, project_id, obj.accepted_revision_id)
    revision = db.get(Revision, obj.revision_id)
    # The accepted revision must be the current one and provably unchanged.
    if (
        revision is None
        or obj.revision_id != body.expected_revision_id
        or obj.accepted_revision_id != obj.revision_id
        or revision.sha256 != digest(revision.text)
    ):
        raise HTTPException(409, "Дополнение возможно только для неизменной принятой версии сцены")
    report = db.get(Validation, body.check_id)
    if (
        report is None
        or report.scene_id != scene_id
        or report.project_id != project_id
        or report.revision_id != obj.revision_id
    ):
        raise HTTPException(409, "STALE_VALIDATION")
    if (
        report.status != "PASS"
        or report.coverage.get("branch_id")
        or report.coverage.get("kind") != "final_validation"
        or report.coverage.get("not_run")
    ):
        raise HTTPException(409, "Обязательные проверки не завершены")
    from .review_triage import verified_warnings
    try:
        warnings = verified_warnings(report.coverage, report.issues, revision.text)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise HTTPException(409, "Не подтверждён список предупреждений") from exc
    if warnings and not body.warnings_acknowledged:
        raise HTTPException(409, "Перед принятием рассмотрите предупреждения")
    literature.require_current_scene_review_method(db, project_id, scene_id, report)
    if report.coverage.get("story_events"):
        from .portable_story_event import capture

        try:
            capture(db, report, revision.text)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise HTTPException(409, "Не подтверждены переносимые доказательства сюжетного события") from exc
    from .lqe_independent import require_latest_for_acceptance

    require_latest_for_acceptance(db, project_id, scene_id, obj.revision_id, report.created_at)
    from .branches import BranchHead, CanonCommit, main_branch
    from .jobs import scene_context

    main = main_branch(db, project_id)
    if (
        main.canon_head_id != body.expected_canon_head_id
        or report.coverage.get("base_canon_head_id") != main.canon_head_id
    ):
        raise HTTPException(409, "STALE_VALIDATION")
    current = scene_context(db, project_id, scene_id)
    if report.coverage.get("source_manifest_hash") != manifest_hash(current):
        raise HTTPException(409, "STALE_VALIDATION")
    if any(i.get("severity") in ("major", "blocker") for i in report.issues):
        raise HTTPException(409, "Остаются существенные замечания")

    allowed = set(report.coverage.get("canon_fact_ids", []))
    facts = []
    for fact_id in dict.fromkeys(body.fact_ids):
        fact = db.get(Fact, fact_id)
        if (
            fact is None
            or fact.project_id != project_id
            or fact.status != "proposal"
            or fact.source_revision_id != obj.revision_id
            or fact.id not in allowed
        ):
            raise HTTPException(409, "Предложения канона требуют рассмотрения")
        # Intentions and other non-observational modalities are hypotheses and
        # never become facts about what happened in canon.
        if fact.modality != "narrated_observation":
            raise HTTPException(409, "Намерения не принимаются в канон как совершившиеся факты")
        # Exact unique quote in the immutable revision text.
        if not fact.quote or revision.text.count(fact.quote) != 1:
            raise HTTPException(409, "Цитата факта не подтверждена текстом принятой версии")
        # Anti-substitution: a recorded quote hash must match the quote itself.
        if fact.quote_sha256 and fact.quote_sha256 != digest(fact.quote):
            raise HTTPException(409, "Отпечаток цитаты не совпадает с цитатой")
        facts.append(fact)

    from .extraction_decisions import latest_scene_decisions
    from .scoped_identity import require_links
    from .temporal_facts import assert_no_temporal_conflicts, fact_identity_factory

    decisions = latest_scene_decisions(db, project_id, scene_id, obj.revision_id)
    if decisions and not report.coverage.get("identity_links"):
        raise HTTPException(409, "Принятие с авторскими решениями требует проверки связей")

    _, dedup_key, _ = fact_identity_factory(db, project_id)

    # Never displace or duplicate existing canon: a fact already accepted in
    # meaning and time is not re-accepted, and duplicates inside the batch lose.
    existing = db.scalars(
        select(Fact).where(
            Fact.project_id == project_id,
            Fact.status == "accepted",
            Fact.source_revision_id == obj.revision_id,
        )
    ).all()
    # Contradictions are checked against the whole resulting canon, not only
    # inside the batch: a new value incompatible with a retained fact is 409.
    assert_no_temporal_conflicts(db, project_id, [*existing, *facts])
    taken = {dedup_key(f) for f in existing}
    existing_by_key = {dedup_key(f): f for f in existing}
    unique = {}
    superseded = []
    for fact in sorted(facts, key=lambda f: f.id):
        key = dedup_key(fact)
        if key in taken or key in unique:
            superseded.append((fact, existing_by_key.get(key) or unique.get(key)))
        else:
            unique[key] = fact
    proposed = list(unique.values())
    if not proposed:
        raise HTTPException(409, "Все выбранные факты уже присутствуют в каноне")
    require_links(db, project_id, decisions, report.coverage, proposed)

    # Never rewrite a completed review. Every retained occurrence must already
    # have its own evidence in the frozen report.
    rows = list(report.coverage.get("scene_occurrences", []))
    if superseded and rows:
        keyed = {r.get("fact_id"): r for r in rows}
        for duplicate, retained in superseded:
            row = keyed.get(duplicate.id)
            if retained is not None and row is not None and retained.id not in keyed:
                raise HTTPException(409, "Нужна проверка сохранённого факта без изменения отчёта")

    head = db.get(BranchHead, (main.id, scene_id))
    if head is None or head.draft_revision_id != obj.revision_id:
        raise HTTPException(409, "STALE_VALIDATION")
    for duplicate, _ in superseded:
        duplicate.status = "superseded"
    for fact in proposed:
        fact.status = "accepted"
    heads = db.scalars(select(BranchHead).where(BranchHead.branch_id == main.id)).all()
    snapshot = {
        h.scene_id: {
            "draft_revision_id": h.draft_revision_id,
            "accepted_revision_id": h.accepted_revision_id,
        }
        for h in heads
    }
    if warnings:
        snapshot[scene_id]["acknowledged_warning_digest"] = manifest_hash(warnings)
    # Keep every previously accepted fact of this revision in the commit so
    # chain_to_scene still verifies them through the new head.
    fact_ids = sorted({f.id for f in existing} | {f.id for f in proposed})
    commit = CanonCommit(
        id=literature.uid(),
        project_id=project_id,
        branch_id=main.id,
        parent_id=main.canon_head_id,
        scene_id=scene_id,
        revision_id=obj.revision_id,
        validation_id=report.id,
        snapshot=snapshot,
        fact_ids=fact_ids,
    )
    db.add(commit)
    main.canon_head_id = commit.id
    from .revalidation import enqueue_snapshot_change

    enqueue_snapshot_change(db, project_id, "commit:" + commit.id, "canon_commit")
    db.commit()
    db.refresh(obj)
    return literature.scene_json(db, obj)
