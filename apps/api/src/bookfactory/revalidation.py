"""Durable, explicit revalidation of scenes affected by reviewed canon changes."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import ForeignKey, Integer, String, Text, UniqueConstraint, select
from sqlalchemy.orm import Mapped, Session, mapped_column
from .db import Base, get_db
from .literature import Scene, project, uid
from .providers import now

router = APIRouter(tags=["revalidation"])


class Revalidation(Base):
    __tablename__ = "canon_revalidations"
    __table_args__ = (UniqueConstraint("change_id", "scene_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    change_id: Mapped[str] = mapped_column(ForeignKey("canon_change_requests.id"), index=True)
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
            from .literature import manifest_hash

            if (
                reports
                and reports[-1].get("status") == "PASS"
                and run.source.get("scene_revision_id") == row.revision_id
                and manifest_hash(run.source)
                == manifest_hash(scene_context(db, row.project_id, row.scene_id))
            ):
                row.status = "succeeded"
                row.reason = None
            else:
                row.status = "paused_review"
                row.reason = "Проверка не подтвердила канон; рассмотрите замечания"
        elif run.status in {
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
    from .jobs import TaskInput, start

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
    row.attempts += 1
    try:
        job = start(
            db,
            TaskInput(project_id=project_id, scene_id=row.scene_id, kind="review"),
            key=f"revalidation:{row.id}:{row.attempts}",
            commit=False,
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
