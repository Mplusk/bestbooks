"""Bound, non-accepting reports for reviewed correction candidates.

This is deliberately separate from the original final_validation record.
It cannot authorize canon changes; the caller owns the database transaction.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .literature import Revision, Scene, Validation, manifest_hash, project, uid, validation_json
from .branches import Branch
from .jobs import Run, scene_context
from .db import get_db

router = APIRouter(tags=["Итоговая проверка исправлений"])


class ReportInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision_id: str = Field(min_length=1, max_length=36)
    expected_canon_head_id: str | None = Field(default=None, max_length=36)
    original_validation_id: str = Field(min_length=1, max_length=36)
    snapshot_review_run_id: str = Field(min_length=1, max_length=36)
    derivative_review_run_id: str = Field(min_length=1, max_length=36)
    intention_review_run_ids: list[str] = Field(default_factory=list, max_length=100)


def stage(db, project_id, scene_id, expected_revision_id, expected_canon_head_id,
          original_validation_id, snapshot_review_run_id, *, derivative_review_run_id=None,
          intention_review_run_ids=None):
    """Record verified review references without altering the source report.

    An absent corrected-span contract remains INCONCLUSIVE. Even when that
    contract is verified, typing, formal effects and application provenance
    are not implemented end-to-end and therefore the report cannot be PASS.
    """
    from .correction_snapshot_review import require

    project(db, project_id, writable=True)
    branch = db.scalar(select(Branch).where(Branch.project_id == project_id,
        Branch.is_main.is_(True)).with_for_update())
    scene = db.scalar(select(Scene).where(Scene.id == scene_id,
        Scene.project_id == project_id).with_for_update())
    report = db.get(Validation, original_validation_id)
    revision = db.get(Revision, expected_revision_id)
    run = db.get(Run, snapshot_review_run_id)
    if (not branch or branch.archived or not scene or scene.revision_id != expected_revision_id
        or branch.canon_head_id != expected_canon_head_id or not revision
        or revision.scene_id != scene_id or not report or report.project_id != project_id
        or report.scene_id != scene_id or report.revision_id != revision.id
        or not isinstance(report.coverage, dict)
        or report.coverage.get("branch_id") is not None
        or report.coverage.get("base_canon_head_id") != expected_canon_head_id
        or not run or run.project_id != project_id or run.scene_id != scene_id):
        raise HTTPException(409, "Исходная проверка, сцена или канон изменились")
    current_source = scene_context(db, project_id, scene_id)
    source_hash = manifest_hash(current_source)
    if report.coverage.get("source_manifest_hash") != source_hash:
        raise HTTPException(409, "Контекст исходной проверки изменился")
    snapshot_hash = require(db, project_id, scene_id, revision, report, snapshot_review_run_id)
    snapshot = report.coverage["extraction_snapshot_v1"]
    incomplete = ["corrected_fact_typing_and_provenance", "formal_event_effects",
                  "atomic_canon_acceptance_contract"]
    span_result = None
    derivative_hash = None
    omission_formal = []
    omission_formal_issues = []
    intention_reviews = []
    intention_review_run_ids = [] if intention_review_run_ids is None else intention_review_run_ids
    if (not isinstance(intention_review_run_ids, list) or len(intention_review_run_ids) > 100
        or any(not isinstance(item, str) or not item or len(item) > 36 for item in intention_review_run_ids)
        or len(set(intention_review_run_ids)) != len(intention_review_run_ids)):
        raise HTTPException(422, "Проверьте список проверок намерения")
    if derivative_review_run_id is not None:
        from .corrected_span_coverage import METHOD, build_effective_snapshot, verify
        from .omission_proposals import latest_for_snapshot

        derivative_run = db.get(Run, derivative_review_run_id)
        if (not derivative_run or derivative_run.project_id != project_id
            or derivative_run.scene_id != scene_id or not isinstance(derivative_run.source, dict)
            or derivative_run.source.get("corrected_span_method") != METHOD):
            raise HTTPException(409, "Нет проверки исправленного извлечения")
        derivative = derivative_run.source.get("correction_snapshot")
        derived_source = {k: v for k, v in derivative_run.source.items()
                          if k not in {"correction_snapshot", "corrected_span_method", "omission_proposal_versions"}}
        if not isinstance(derivative, dict) or derived_source != current_source:
            raise HTTPException(409, "Контекст исправленного извлечения изменился")
        proposals, versions = latest_for_snapshot(db, project_id, scene_id, snapshot)
        if derivative_run.source.get("omission_proposal_versions") != versions:
            raise HTTPException(409, "Предложения для пропусков изменились после проверки")
        try:
            expected = build_effective_snapshot(snapshot, revision, proposals)
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(409, "Не подтверждена связь снимков исправлений") from exc
        if derivative != expected or derivative.get("parent_snapshot_hash") != snapshot_hash:
            raise HTTPException(409, "Не подтверждена связь снимков исправлений")
        span_result = verify(derivative_run, derivative, revision)
        derivative_hash = derivative["snapshot_hash"]
        from .omission_formal import assess as assess_omissions
        from .semantic import Entity, WorldEvent

        entities = db.scalars(select(Entity).where(Entity.project_id == project_id)).all()
        events = db.scalars(select(WorldEvent).where(WorldEvent.project_id == project_id)).all()
        omission_formal, formal_missing, omission_formal_issues = assess_omissions(
            db, project_id, derivative.get("effective_facts"),
            current_source.get("world", {}).get("frame"), entities, events,
        )
        incomplete.extend(formal_missing)
        # A generic fact assessment does not prove a character's identity,
        # private intention, or whether the action was already completed.
        # Rebuild and verify each separate review against this exact run.
        from .intention_review import verify as verify_intention
        from .intention_source import build as build_intention_source

        facts = derivative.get("effective_facts")
        expected_intentions = {manifest_hash(f) for f in facts or []
                               if isinstance(f, dict) and f.get("predicate") == "intention"}
        reviewed = set()
        for intention_id in intention_review_run_ids:
            intention_run = db.get(Run, intention_id)
            if (not intention_run or intention_run.project_id != project_id
                or intention_run.scene_id != scene_id or not isinstance(intention_run.source, dict)):
                raise HTTPException(409, "Нет проверки намерения на текущей сцене")
            context = intention_run.source.get("intention_review_context")
            if (not isinstance(context, dict) or context.get("validation_id") != report.id
                or context.get("parent_review_run_id") != run.id
                or context.get("derivative_run_id") != derivative_review_run_id):
                raise HTTPException(409, "Проверка намерения относится к другому снимку")
            current_intention_source, args = build_intention_source(db, project_id, scene_id, context)
            if current_intention_source != intention_run.source:
                raise HTTPException(409, "Данные проверки намерения изменились")
            checked = verify_intention(intention_run, *args)
            fact_hash = checked.get("fact_hash") if isinstance(checked, dict) else None
            if fact_hash not in expected_intentions or fact_hash in reviewed:
                raise HTTPException(409, "Проверка намерения не соответствует исправленному факту")
            reviewed.add(fact_hash)
            intention_reviews.append({"run_id": intention_id, **checked})
        if expected_intentions != reviewed:
            incomplete.append("intention_review_unverified")
    else:
        if intention_review_run_ids:
            raise HTTPException(409, "Для проверки намерения нужен исправленный снимок")
        incomplete.append("corrected_extraction_span_coverage")
    # Project row is locked above; serialized writers cannot create two
    # reports for the same pair of verified runs concurrently.
    prior = db.scalars(select(Validation).where(Validation.project_id == project_id,
        Validation.scene_id == scene_id, Validation.revision_id == revision.id)).all()
    if any(isinstance(item.coverage, dict)
        and item.coverage.get("kind") == "correction_candidate_validation_v1"
        and item.coverage.get("original_validation_id") == report.id
        and item.coverage.get("snapshot_review_run_id") == run.id
        and item.coverage.get("derivative_review_run_id") == derivative_review_run_id
        and sorted(row.get("run_id") for row in item.coverage.get("intention_reviews", [])
                   if isinstance(row, dict) and isinstance(row.get("run_id"), str)) == sorted(intention_review_run_ids)
        for item in prior):
        raise HTTPException(409, "Отчёт по этим проверкам уже сохранён")
    coverage = {"kind": "correction_candidate_validation_v1", "original_validation_id": report.id,
        "snapshot_hash": snapshot_hash, "snapshot_review_run_id": run.id,
        "derivative_snapshot_hash": derivative_hash, "derivative_review_run_id": derivative_review_run_id,
        "source_manifest_hash": source_hash, "base_canon_head_id": branch.canon_head_id,
        "revision_id": revision.id, "corrected_span_coverage": span_result,
        "omission_formal_checks": omission_formal,
        **({"intention_reviews": intention_reviews} if intention_reviews else {}),
        "not_run": sorted(incomplete),
        "limitations": ["Проверка кандидата не разрешает изменение канона или выпуск книги."]}
    coverage["evidence_hash"] = manifest_hash(coverage)
    row = Validation(id=uid(), project_id=project_id, scene_id=scene_id,
        revision_id=revision.id, status="INCONCLUSIVE", issues=omission_formal_issues, coverage=coverage)
    db.add(row)
    db.flush()
    return row


@router.post("/projects/{project_id}/scenes/{scene_id}/correction-validation-reports", status_code=201)
def create_report(project_id: str, scene_id: str, body: ReportInput,
                  db: Annotated[Session, Depends(get_db)]):
    row = stage(db, project_id, scene_id, body.expected_revision_id,
                body.expected_canon_head_id, body.original_validation_id,
                body.snapshot_review_run_id, derivative_review_run_id=body.derivative_review_run_id,
                intention_review_run_ids=body.intention_review_run_ids)
    db.commit()
    db.refresh(row)
    return validation_json(row)
