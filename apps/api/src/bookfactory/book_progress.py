"""Read-only progress from the publication gate and current scene evidence."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import campaigns, jobs, literature, lqe_publication
from .branches import Branch
from .db import get_db

router = APIRouter(tags=["Прогресс книги"])


class SceneProgress(BaseModel):
    scene_id: str
    title: str
    revision_id: str | None
    accepted_revision_id: str | None
    column: str
    reason: str
    run_id: str | None = None
    run_status: str | None = None
    check_kind: Literal["review", "quality"] | None = None


class ChapterProgress(BaseModel):
    chapter_id: str
    title: str
    status: str
    reason: str


class BookProgress(BaseModel):
    project_id: str
    book_id: str
    book_title: str
    readiness: str
    blockers: list[str]
    limitations: list[str]
    scenes: list[SceneProgress]
    chapters: list[ChapterProgress]
    audit_current: bool


def _validation(db, project_id, scene):
    """Find current main-branch evidence, without asserting acceptance is automatic."""
    try:
        source = jobs.scene_context(db, project_id, scene.id)
        digest = literature.manifest_hash(source)
        rows = db.scalars(select(literature.Validation).where(
            literature.Validation.project_id == project_id,
            literature.Validation.scene_id == scene.id,
            literature.Validation.revision_id == scene.revision_id,
            literature.Validation.status == "PASS",
        )).all()
        main = db.scalar(select(Branch).where(Branch.project_id == project_id, Branch.is_main.is_(True)))
        if not main:
            return False
        return any((r.coverage or {}).get("kind") == "final_validation"
                   and not (r.coverage or {}).get("not_run")
                   and not (r.coverage or {}).get("branch_id")
                   and not any(i.get("severity") in ("major", "blocker") for i in (r.issues or []))
                   and (scene.accepted_revision_id == scene.revision_id
                        or (r.coverage or {}).get("base_canon_head_id") == main.canon_head_id)
                   and (r.coverage or {}).get("source_manifest_hash") == digest for r in rows)
    except (HTTPException, ValueError, KeyError, TypeError, AttributeError):
        return False


@router.get("/projects/{project_id}/books/{book_id}/progress", response_model=BookProgress)
def progress(project_id: str, book_id: str, db: Session = Depends(get_db)):
    literature.project(db, project_id)
    book = literature.book(db, project_id, book_id)
    try:
        gate = lqe_publication.publication(project_id, book_id, db)
    except Exception:
        # A failed readiness calculation must never turn into a green board.
        # Scope and project existence were checked before calling it.
        gate = None
    scenes = db.scalars(select(literature.Scene).where(
        literature.Scene.project_id == project_id, literature.Scene.book_id == book_id
    ).order_by(literature.Scene.order, literature.Scene.id)).all()
    by_id = {s.scene_id: s for s in gate.scenes} if gate else {}
    result = []
    for s in scenes:
        rev = db.get(literature.Revision, s.revision_id) if s.revision_id else None
        latest = db.scalars(select(jobs.Run).where(
            jobs.Run.project_id == project_id, jobs.Run.scene_id == s.id,
            jobs.Run.kind.in_(("review", "write", "quality")),
        ).order_by(jobs.Run.created_at.desc(), jobs.Run.id.desc())).all()
        run = next((r for r in latest if (r.source or {}).get("scene_revision_id") == s.revision_id
                    and not (r.source or {}).get("branch_id")), None)
        status = run.status if run else None
        evidence = by_id.get(s.id)
        check_kind = None
        if not rev or rev.scene_id != s.id or not rev.text.strip():
            column, reason = "empty", "Добавьте текст сцены."
        elif status in {"queued", "running", "waiting_retry", "pause_requested", "cancel_requested"}:
            column, reason = "in_progress", "Дождитесь завершения текущей задачи."
        elif status == "unknown_remote_outcome":
            column, reason = "action", "Результат запроса неизвестен. Проверьте задачу перед повторным запуском."
        elif status == "paused_review":
            column, reason = "action", "Откройте задачу и разберите её результат и замечания."
        elif status == "paused_provider":
            column, reason = "action", "Задача приостановлена из-за ошибки модели. Проверьте причину в задаче."
        elif status == "paused_user":
            column, reason = "action", "Задача приостановлена. Откройте её, чтобы продолжить."
        elif status == "paused_stale":
            column, reason = "needs_check", "Данные задачи изменились. Проверьте текущую версию сцены."
            check_kind = "quality" if run.kind == "quality" else "review"
        elif status == "failed":
            column, reason = "action", "Задача завершилась ошибкой. Откройте её для подробностей."
        elif not _validation(db, project_id, s):
            column, reason = "needs_check", "Нужна актуальная проверка канона и стиля для текущего текста и контекста."
            check_kind = "review"
        elif s.accepted_revision_id != s.revision_id:
            column, reason = "action", "Просмотрите отчёт и проверьте условия принятия сцены."
        elif gate is None or evidence is None:
            column, reason = "needs_check", "Не удалось подтвердить актуальность проверок."
        elif evidence.blockers:
            column, reason = "needs_check", evidence.blockers[0]
            check_kind = "quality"
        else:
            column, reason = "ready", "Текущая сцена принята и её проверки актуальны."
        result.append(SceneProgress(scene_id=s.id, title=s.title, revision_id=s.revision_id,
            accepted_revision_id=s.accepted_revision_id, column=column, reason=reason,
            run_id=run.id if run else None, run_status=status, check_kind=check_kind))
    chapter_rows = db.scalars(select(campaigns.Chapter).where(
        campaigns.Chapter.project_id == project_id, campaigns.Chapter.book_id == book_id
    ).order_by(campaigns.Chapter.order, campaigns.Chapter.id)).all()
    chapters = [ChapterProgress(chapter_id=c.id, title=c.title,
        status="ready" if gate and c.id in gate.chapters else "needs_check",
        reason="Проверка главы актуальна." if gate and c.id in gate.chapters else "Нужна актуальная литературная проверка главы.") for c in chapter_rows]
    return BookProgress(project_id=project_id, book_id=book_id, book_title=book.title,
        readiness=gate.status if gate else "UNKNOWN",
        blockers=gate.blockers if gate else ["Не удалось получить сводку готовности книги."],
        limitations=gate.limitations if gate else [], scenes=result, chapters=chapters,
        audit_current=bool(gate and gate.book_audit_id))
