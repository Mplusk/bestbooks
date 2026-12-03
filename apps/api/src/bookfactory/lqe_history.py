"""Version-bound author decisions. No decision can turn an incomplete check into PASS."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, ForeignKey, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import jobs, lqe_edits, settings
from . import literature as lit
from .campaigns import ChapterScene
from .db import Base, get_db

router = APIRouter(tags=["Редакторские решения"])


class Decision(Base):
    __tablename__ = "literary_decisions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lit.uid)
    run_id: Mapped[str] = mapped_column(ForeignKey("editorial_runs.id"), index=True)
    revision_id: Mapped[str] = mapped_column(
        ForeignKey("literature_revisions.id"), index=True
    )
    result_id: Mapped[str | None] = mapped_column(ForeignKey("literature_revisions.id"))
    payload: Mapped[dict] = mapped_column(JSON)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision_id: str
    target: str
    action: Literal["apply", "reject", "false_positive", "confirm", "reopen"]
    reason: str = Field(min_length=1, max_length=2000)
    previous_id: str | None = None


def findings(run, chapter):
    for index, step in enumerate(run.steps):
        quality = step.get("quality")
        if not quality:
            continue
        rev = step["revision_id"]
        for e in quality["evidence"]:
            key = lit.manifest_hash(
                dict(run=run.id, step=index, revision=rev, evidence=e)
            )
            yield dict(
                **e,
                id=key,
                revision_id=rev,
                scene_id=run.scene_id,
                chapter_id=chapter,
                model=step.get("actual_model") or step.get("model"),
                provider=step.get("provider"),
                prompt_hash=step.get("prompt_sha256"),
                created_at=run.created_at,
                source_hash=step.get("source_manifest_hash"),
                confidence=None,
            )


def decisions(db, run_id):
    return [
        dict(id=d.id, revision_id=d.revision_id, result_id=d.result_id, **d.payload)
        for d in db.scalars(select(Decision).where(Decision.run_id == run_id))
    ]


@router.get("/projects/{project_id}/books/{book_id}/lqe/history")
def history(project_id: str, book_id: str, db: Session = Depends(get_db)):
    lit.project(db, project_id)
    lit.book(db, project_id, book_id)
    result = []
    for run, scene, chapter in db.execute(
        select(jobs.Run, lit.Scene, ChapterScene.chapter_id)
        .join(lit.Scene, lit.Scene.id == jobs.Run.scene_id)
        .outerjoin(ChapterScene, ChapterScene.scene_id == lit.Scene.id)
        .where(
            jobs.Run.project_id == project_id,
            lit.Scene.project_id == project_id,
            lit.Scene.book_id == book_id,
            jobs.Run.kind.in_(("quality", "write", "compare")),
        )
        .order_by(jobs.Run.created_at.desc(), jobs.Run.id.desc())
    ):
        rows = decisions(db, run.id)
        result.append(
            dict(
                id=run.id,
                book_id=book_id,
                scene_id=scene.id,
                title=scene.title,
                chapter_id=chapter,
                current=scene.revision_id,
                accepted=scene.accepted_revision_id,
                branch=run.source.get("branch_id"),
                revision_id=run.source["scene_revision_id"],
                created_at=run.created_at,
                status=run.status,
                kind=run.kind,
                comparison=run.routing.get("comparison"),
                decisions=sorted(rows, key=lambda r: r["sequence"]),
                issues=list(findings(run, chapter)),
                scores=[
                    dict(
                        revision_id=s["revision_id"],
                        total=s["quality"]["total"],
                        scores=s["quality"]["scores"],
                        model=s.get("actual_model") or s.get("model"),
                    )
                    for s in run.steps
                    if s.get("quality")
                ],
            )
        )
    return result


@router.post("/projects/{project_id}/scenes/{scene_id}/lqe/{run_id}/decisions")
def decide(
    project_id: str,
    scene_id: str,
    run_id: str,
    body: Input,
    db: Session = Depends(get_db),
):
    run = jobs.locked(db, run_id)
    if not run or run.project_id != project_id or run.scene_id != scene_id:
        raise HTTPException(404, "Проверка не найдена")
    lit.project(db, project_id, True)
    scene = lit.scene(db, project_id, scene_id)
    if (
        run.source.get("branch_id")
        or scene.revision_id != body.revision_id
        or not body.reason.strip()
    ):
        raise HTTPException(
            409, "Нужна текущая версия основной ветки и причина решения"
        )
    entries = decisions(db, run.id)
    last = max(
        (e for e in entries if e["target"] == body.target),
        key=lambda e: e["sequence"],
        default={},
    )
    if last.get("id") != body.previous_id:
        raise HTTPException(409, "Решение уже изменилось")
    result_id = None
    if body.action in ("apply", "reject"):
        if (
            run.kind != "compare"
            or body.target != "comparison"
            or run.source["scene_revision_id"] != body.revision_id
        ):
            raise HTTPException(409, "Сравнение относится к другой версии")
        if body.action == "apply":
            if (
                run.status != "succeeded"
                or not run.steps
                or run.steps[-1].get("regression", {}).get("status") != "PASS"
                or run.source != jobs.scene_context(db, project_id, scene_id)
                or run.routing.get("configuration") != settings.snapshot(db)
            ):
                raise HTTPException(409, "Нужно успешное актуальное сравнение")
            request = lqe_edits.ComparisonRequest.model_validate(
                run.routing["comparison"]
            )
            fresh = lqe_edits.prepare_comparison(db, run, request)
            if fresh["candidate"] != run.steps[0].get("candidate"):
                raise HTTPException(409, "Предложение изменилось")
            result_id = lit.save_ai_draft(
                db,
                project_id,
                scene_id,
                body.revision_id,
                fresh["candidate"],
                run.source.get("provider"),
                revision_source="reviewed_edit",
                document=lqe_edits.edited_document(
                    db.get(lit.Revision, body.revision_id), [request], fresh["candidate"]
                ),
            )
    else:
        issue = next(
            (
                i
                for i in findings(run, None)
                if i["id"] == body.target and i["revision_id"] == body.revision_id
            ),
            None,
        )
        rev = db.get(lit.Revision, body.revision_id)
        if (
            not issue
            or not rev
            or rev.scene_id != scene_id
            or rev.text[issue["start"] : issue["end"]] != issue["quote"]
            or lit.digest(issue["quote"]) != issue["quote_sha256"]
        ):
            raise HTTPException(409, "Нет подтверждённого замечания для этой версии")
    row = Decision(
        id=lit.uid(),
        run_id=run.id,
        revision_id=body.revision_id,
        result_id=result_id,
        payload=dict(
            **body.model_dump(exclude={"revision_id"}),
            sequence=len(entries) + 1,
            at=lit.now().isoformat(),
        ),
    )
    db.add(row)
    db.commit()
    return dict(id=row.id, result_id=result_id)
