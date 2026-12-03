"""A blocked edit becomes a reviewable plan, never permission to promote a draft."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import branches, campaigns, jobs, lqe_history
from . import literature as lit
from .db import get_db

router = APIRouter(tags=["План переработки главы"])
Database = Annotated[Session, Depends(get_db)]
PATH = "/projects/{project_id}/chapters/{chapter_id}/revision-plans"
CHECKS = [
    "Разберите цели по одной. Сверьте цитаты с текущим текстом и сохраните защищённые места.",
    "Подготовьте локальные варианты. Проверьте голос, юмор и причинные связи относительно предыдущей и исходной версий.",
    "После каждой принятой правки повторите проверки сцены, переходов главы и допуска книги.",
]


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    snapshot: str = Field(min_length=64, max_length=64)
    action: Literal["approve_plan", "reject_plan"]
    reason: str = Field(min_length=1, max_length=2000)


def chapter(db, p, c, lock=False):
    lit.project(db, p, lock, lock=lock)
    row = db.get(campaigns.Chapter, c, with_for_update=lock)
    if not row or row.project_id != p:
        raise HTTPException(404, "Глава не найдена")
    return row


def plan(db, chapter, run, lock=False):
    if not run.steps or run.status != "paused_review" or run.kind != "write":
        return None
    last = run.steps[-1]
    if last.get("role") != "editor" and not last.get("chapter_limits"):
        # A critic can reject an in-budget proposal. Its copied budget is
        # evidence only and must never create an approvable rewrite plan.
        return None
    report = last.get("regression") or {}
    budget = last.get("chapter_limits") or report.get("chapter_limits") or {}
    reasons = last.get("chapter_limits", {}).get("reasons") or report.get("reasons")
    if budget.get("chapter_id") != chapter.id or not reasons:
        return None
    branch = db.get(branches.Branch, budget["branch_id"], with_for_update=lock)
    if (
        not branch
        or branch.project_id != chapter.project_id
        or (run.source.get("branch_id") or branch.id) != branch.id
        or (not run.source.get("branch_id") and not branch.is_main)
    ):
        return None
    expected = {s["scene_id"]: s["head"] for s in budget["sources"]}
    if expected.get(run.scene_id) != run.source["scene_revision_id"]:
        return None
    # A paused provisional run returns to the last visible head.
    expected[run.scene_id] = run.routing.get("provisional_base", expected[run.scene_id])
    members = db.scalars(
        select(campaigns.ChapterScene.scene_id)
        .where(campaigns.ChapterScene.chapter_id == chapter.id)
        .order_by(campaigns.ChapterScene.order, campaigns.ChapterScene.scene_id)
    ).all()
    current = not branch.archived and members == list(expected)
    title = ""
    for sid, rid in expected.items():
        scene = db.get(lit.Scene, sid, with_for_update=lock)
        rev = db.get(lit.Revision, rid)
        if (
            not scene
            or scene.project_id != chapter.project_id
            or scene.book_id != chapter.book_id
            or not rev
            or rev.scene_id != sid
        ):
            return None
        if sid == run.scene_id:
            title = scene.title
        head = db.get(branches.BranchHead, (branch.id, sid), with_for_update=lock)
        current = current and bool(
            head
            and head.draft_revision_id == rid
            and (not branch.is_main or scene.revision_id == rid)
        )
    rounds = [
        {
            "revision": s["regression"]["previous_revision_id"],
            "targets": s.get("targets", []),
            "edits": s["output"]["edits"],
        }
        for s in run.steps
        if s.get("role") == "editor"
        and s.get("candidate")
        and (s.get("regression") or {}).get("previous_revision_id")
    ]
    if not rounds:
        return None
    data = {
        "project": chapter.project_id,
        "chapter": chapter.id,
        "run": run.id,
        "scene": run.scene_id,
        "title": title,
        "branch": branch.title,
        "budget": budget,
        "reasons": reasons,
        "expected": expected,
        "rounds": rounds,
        "checks": CHECKS,
    }
    snapshot = lit.manifest_hash(
        {k: v for k, v in data.items() if k not in {"title", "branch"}}
    )
    entries = lqe_history.decisions(db, run.id)
    decision = next((d for d in entries if d["target"] == "plan:" + snapshot), None)
    return dict(**data, snapshot=snapshot, current=current, decision=decision)


@router.get(PATH)
def plans(project_id: str, chapter_id: str, db: Database):
    c = chapter(db, project_id, chapter_id)
    runs = db.scalars(
        select(jobs.Run)
        .join(lit.Scene, lit.Scene.id == jobs.Run.scene_id)
        .where(
            jobs.Run.project_id == project_id,
            lit.Scene.book_id == c.book_id,
            jobs.Run.kind == "write",
            jobs.Run.status == "paused_review",
        )
        .order_by(jobs.Run.created_at.desc())
        .execution_options(yield_per=10)
    )
    return [item for run in runs if (item := plan(db, c, run))]


@router.post(PATH + "/{run_id}")
def decide(
    project_id: str,
    chapter_id: str,
    run_id: str,
    body: Choice,
    db: Database,
):
    if not body.reason.strip():
        raise HTTPException(422, "Нужно обоснование решения")
    c = chapter(db, project_id, chapter_id, True)
    run = db.get(jobs.Run, run_id, with_for_update=True)
    if not run or run.project_id != project_id:
        raise HTTPException(404, "Задание не найдено")
    item = plan(db, c, run, True)
    if (
        not item
        or not item["current"]
        or item["decision"]
        or item["snapshot"] != body.snapshot
    ):
        raise HTTPException(
            409, "План устарел или решение уже записано. Обновите список."
        )
    decision = lqe_history.Decision(
        id=lit.uid(),
        run_id=run.id,
        revision_id=item["expected"][run.scene_id],
        payload={
            "target": "plan:" + body.snapshot,
            "action": body.action,
            "reason": body.reason.strip(),
            "sequence": len(lqe_history.decisions(db, run.id)) + 1,
            "at": lit.now().isoformat(),
            "previous_id": None,
            "plan": {k: v for k, v in item.items() if k not in {"current", "decision"}},
        },
    )
    db.add(decision)
    db.commit()
    return {"id": decision.id}
