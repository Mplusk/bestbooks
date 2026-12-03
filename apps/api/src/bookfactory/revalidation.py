"""Durable, explicit revalidation of scenes affected by reviewed canon changes."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import CheckConstraint, ForeignKey, Integer, String, Text, UniqueConstraint, select
from sqlalchemy.orm import Mapped, Session, mapped_column
from .db import Base, get_db
from .literature import Scene, project, uid
from .providers import now

router = APIRouter(tags=["revalidation"])


class Revalidation(Base):
    __tablename__ = "canon_revalidations"
    __table_args__ = (
        UniqueConstraint("change_id", "scene_id"),
        UniqueConstraint("trigger_id", "scene_id", name="uq_revalidation_trigger_scene"),
        CheckConstraint(
            "(change_id IS NOT NULL AND trigger_id IS NULL AND trigger_kind IS NULL) OR "
            "(change_id IS NULL AND trigger_id IS NOT NULL AND trigger_kind IS NOT NULL)",
            name="ck_revalidation_origin",
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    change_id: Mapped[str | None] = mapped_column(ForeignKey("canon_change_requests.id"), index=True)
    trigger_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    trigger_kind: Mapped[str | None] = mapped_column(String(40), nullable=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"), index=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"))
    status: Mapped[str] = mapped_column(String(32), default="pending")
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    run_id: Mapped[str | None] = mapped_column(ForeignKey("editorial_runs.id"), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[int] = mapped_column(Integer, default=now)


def enqueue_change(db, change):
    # One task per affected current scene, regardless of how many old reports exist.
    scenes = {row["scene_id"]: row for row in change.impact.get("revalidate", [])}
    for scene_id in scenes:
        scene = db.get(Scene, scene_id)
        if scene and scene.project_id == change.project_id and scene.revision_id:
            db.add(
                Revalidation(
                    project_id=change.project_id,
                    change_id=change.id,
                    scene_id=scene.id,
                    revision_id=scene.revision_id,
                    status="pending",
                    attempts=0,
                )
            )


def enqueue_snapshot_change(db, project_id, trigger_id, trigger_kind):
    """Record conservative, idempotent work inside the originating transaction.

    Accepted scenes may depend on the presence or absence of world information.
    A fresh review does not itself mutate the world and therefore cannot recurse.
    """
    if not trigger_id or len(trigger_id) > 100 or not trigger_kind or len(trigger_kind) > 40:
        raise ValueError("Invalid revalidation trigger")
    project(db, project_id, True, lock=True)
    db.flush()
    scenes = db.scalars(
        select(Scene).where(Scene.project_id == project_id, Scene.accepted_revision_id.is_not(None))
    ).all()
    existing = set(db.scalars(
        select(Revalidation.scene_id).where(
            Revalidation.project_id == project_id, Revalidation.trigger_id == trigger_id
        )
    ).all())
    for scene in scenes:
        if scene.id not in existing:
            db.add(Revalidation(
                id=uid(), project_id=project_id, change_id=None,
                trigger_id=trigger_id, trigger_kind=trigger_kind,
                scene_id=scene.id, revision_id=scene.accepted_revision_id,
                status="pending", attempts=0,
            ))
    db.flush()


def refresh(db, row):
    from .jobs import Run

    scene = db.get(Scene, row.scene_id)
    if not scene or scene.project_id != row.project_id or scene.revision_id != row.revision_id:
        row.status = "superseded"
        row.reason = "Редакция изменилась; создайте новый анализ влияния"
        return row
    if row.run_id and row.status in {"queued", "running"}:
        run = db.get(Run, row.run_id)
        if not run:
            row.status = "paused_review"
            row.reason = "Запуск не найден"
        elif run.status == "succeeded":
            reports = [x for x in run.steps if x.get("role") == "final_validate"]
            from .jobs import scene_context
            from .literature import Validation, manifest_hash

            evidence = reports[-1].get("output", {}) if reports else {}
            report = db.get(Validation, evidence.get("id")) if isinstance(evidence, dict) and evidence.get("id") else None
            source_hash = manifest_hash(run.source)

            if (
                reports
                and reports[-1].get("status") == "PASS"
                and report is not None
                and report.project_id == row.project_id
                and report.scene_id == row.scene_id
                and report.revision_id == row.revision_id
                and report.status == "PASS"
                and report.coverage.get("kind") == "final_validation"
                and not report.coverage.get("branch_id")
                and not report.coverage.get("not_run")
                and not any(i.get("severity") in {"major", "blocker"} for i in report.issues)
                and report.coverage.get("source_manifest_hash") == source_hash
                and run.source.get("scene_revision_id") == row.revision_id
                and source_hash == manifest_hash(scene_context(db, row.project_id, row.scene_id))
            ):
                row.status = "succeeded"
                row.reason = None
            else:
                row.status = "paused_review"
                row.reason = "Проверка не подтвердила канон; рассмотрите замечания"
        elif run.status in {
            "paused_stale",
            "paused_provider",
            "paused_review",
            "unknown_remote_outcome",
            "failed",
            "cancelled",
        }:
            row.status = "paused_provider" if run.status == "paused_provider" else "paused_review"
            row.reason = run.error or "Проверка остановлена; откройте результат задания"
        else:
            row.status = "running" if run.status == "running" else "queued"
    return row


def encode(row):
    return {
        name: getattr(row, name)
        for name in (
            "id",
            "change_id",
            "trigger_id",
            "trigger_kind",
            "scene_id",
            "revision_id",
            "status",
            "reason",
            "run_id",
            "attempts",
            "created_at",
        )
    }


@router.get("/projects/{project_id}/revalidations")
def list_tasks(project_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    rows = db.scalars(
        select(Revalidation)
        .where(Revalidation.project_id == project_id)
        .order_by(Revalidation.created_at, Revalidation.id)
    ).all()
    result = [encode(refresh(db, row)) for row in rows]
    db.commit()
    return result


@router.post("/projects/{project_id}/revalidations/{id}/run")
def run_task(project_id: str, id: str, db: Session = Depends(get_db)):
    from .jobs import Run, TaskInput, start
    from .assertion_anchors import AssertionTimeAnchor

    project(db, project_id, True)
    row = db.scalar(
        select(Revalidation)
        .where(Revalidation.id == id, Revalidation.project_id == project_id)
        .with_for_update()
    )
    if not row:
        raise HTTPException(404, "Проверка не найдена")
    refresh(db, row)
    if row.status in {"queued", "running", "succeeded"}:
        db.commit()
        return encode(row)
    scene = db.get(Scene, row.scene_id)
    if not scene or scene.project_id != project_id or scene.revision_id != row.revision_id:
        row.status = "superseded"
        row.reason = "Редакция изменилась; создайте новый анализ влияния"
        db.commit()
        return encode(row)
    concurrent = db.scalars(select(Revalidation).where(
        Revalidation.project_id == project_id, Revalidation.scene_id == row.scene_id,
        Revalidation.id != row.id, Revalidation.status.in_(["queued", "running"]),
    )).all()
    if any(refresh(db, other).status in {"queued", "running"} for other in concurrent):
        row.status = "paused_review"
        row.reason = "Для этой сцены уже выполняется перепроверка; повторите после её завершения"
        db.commit()
        return encode(row)
    row.attempts += 1
    try:
        anchored = db.scalar(select(AssertionTimeAnchor.id).where(
            AssertionTimeAnchor.project_id == project_id,
            AssertionTimeAnchor.scene_id == row.scene_id,
            AssertionTimeAnchor.revision_id == row.revision_id,
        ).limit(1))
        candidates = db.scalars(select(Run).where(
            Run.project_id == project_id, Run.scene_id == row.scene_id, Run.kind == "review"
        ).order_by(Run.created_at.desc(), Run.id.desc())).all() if anchored else []
        job = None
        for original in candidates:
            if original.source.get("scene_revision_id") != row.revision_id:
                continue
            try:
                job = start(
                    db,
                    TaskInput(project_id=project_id, scene_id=row.scene_id, kind="review",
                              reuse_extraction_run_id=original.id),
                    key=f"revalidation:{row.id}:{row.attempts}", commit=False,
                )
                break
            except HTTPException as exc:
                if exc.status_code != 409 or exc.detail != "Исходное извлечение или его вход изменились":
                    raise
        if anchored and job is None:
            row.status = "paused_review"
            row.reason = "Нет совместимого проверенного извлечения для временных привязок; требуется новое рассмотрение"
            row.run_id = None
            db.commit()
            return encode(row)
        if job is None:
            job = start(
                db,
                TaskInput(project_id=project_id, scene_id=row.scene_id, kind="review"),
                key=f"revalidation:{row.id}:{row.attempts}", commit=False,
            )
    except HTTPException as exc:
        row.status = "paused_provider"
        row.reason = str(exc.detail)
        row.run_id = None
        db.commit()
        return encode(row)
    row.run_id = job.id
    row.status = "queued"
    row.reason = None
    db.commit()
    return encode(row)
