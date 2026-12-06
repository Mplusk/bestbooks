"""Bounded, read-only view of saved scene review triage.

This is not a publication gate and never confirms model semantics or freshness
of canon/other scene context. No owner decision is created by reading it.
"""

import json

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import jobs, literature, review_triage
from .db import get_db

router = APIRouter(tags=["Разбор замечаний книги"])
MAX_SCENES = 20
MAX_ITEMS = 100
MAX_RECENT_RUNS = 10
MAX_ENTRIES = 100
MAX_STEPS = 100
MAX_TEXT_CHARS = 100_000
MAX_SAVED_JSON_CHARS = 2_000_000


def _bounded_json(value):
    try:
        return len(json.dumps(value, ensure_ascii=False)) <= MAX_SAVED_JSON_CHARS
    except (TypeError, ValueError, OverflowError, RecursionError):
        return False


def _saved_report(db, project_id, scene, revision):
    report = db.scalar(select(literature.Validation).where(
        literature.Validation.project_id == project_id,
        literature.Validation.scene_id == scene.id,
        literature.Validation.revision_id == revision.id,
        literature.Validation.coverage["kind"].as_string() == "final_validation",
        literature.Validation.coverage["branch_id"].as_string().is_(None),
    ).order_by(literature.Validation.created_at.desc(), literature.Validation.id.desc()).limit(1))
    if not report:
        return None
    coverage, issues = report.coverage, report.issues
    if (not isinstance(coverage, dict) or not isinstance(issues, list) or len(issues) > MAX_ENTRIES
        or not all(isinstance(i, dict) for i in issues) or not _bounded_json([coverage, issues])):
        return None
    source, triage = coverage.get("source_manifest"), coverage.get("triage")
    incomplete, blocked = coverage.get("not_run"), coverage.get("blocked_facts")
    if (coverage.get("kind") != "final_validation" or coverage.get("branch_id") is not None
        or coverage.get("revision_id") != revision.id or not isinstance(source, dict)
        or source.get("project_id") != project_id or source.get("scene_id") != scene.id
        or source.get("scene_revision_id") != revision.id or source.get("text") != revision.text
        or coverage.get("source_manifest_hash") != literature.manifest_hash(source)
        or not isinstance(triage, dict) or triage.get("version") != review_triage.METHOD
        or not isinstance(incomplete, list) or len(incomplete) > MAX_ENTRIES
        or not all(isinstance(item, str) for item in incomplete)
        or not isinstance(blocked, list) or len(blocked) > MAX_ENTRIES
        or not all(isinstance(item, dict) for item in blocked)):
        return None
    try:
        rebuilt = review_triage.build(issues, incomplete, blocked, revision.text)
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if rebuilt != triage or report.status != review_triage.status(False, rebuilt):
        return None
    # Bind the saved report to the exact completed review step. Do not scan
    # unlimited history; a missing older match remains explicitly unverified.
    recent = db.scalars(select(jobs.Run).where(jobs.Run.project_id == project_id,
        jobs.Run.scene_id == scene.id, jobs.Run.kind.in_(("review", "write")))
        .order_by(jobs.Run.created_at.desc(), jobs.Run.id.desc()).limit(MAX_RECENT_RUNS)).all()
    for run in recent:
        run_source = run.source if isinstance(run.source, dict) else {}
        if (run_source != source or run_source.get("branch_id") is not None
            or not isinstance(run.steps, list) or len(run.steps) > MAX_STEPS or not _bounded_json(run.steps)):
            continue
        matches = [step for step in run.steps if isinstance(step, dict)
                   and step.get("role") == "final_validate" and isinstance(step.get("output"), dict)
                   and step["output"].get("id") == report.id and step.get("status") == report.status
                   and step["output"].get("status") == report.status
                   and step["output"].get("coverage") == coverage and step["output"].get("issues") == issues]
        if len(matches) == 1:
            return report, run, rebuilt
    return None


def _item(item, text, level):
    quote = item.get("quote")
    unique = isinstance(quote, str) and bool(quote) and text.count(quote) == 1
    def short(value, length):
        return value[:length] if isinstance(value, str) else None
    return {"level": level, "source": short(item.get("source"), 50),
            "code": short(item.get("code") or item.get("category"), 120),
            "description": short(item.get("description") or item.get("message") or item.get("triage_reason"), 1000),
            "quote": short(quote, 500), "quote_truncated": isinstance(quote, str) and len(quote) > 500,
            "quote_state": "exact_unique" if unique else "unverified"}


@router.get("/projects/{project_id}/books/{book_id}/triage")
def book_triage(project_id: str, book_id: str, after: str | None = Query(default=None, max_length=36),
                limit: int = Query(default=10, ge=1, le=MAX_SCENES), db: Session = Depends(get_db)):
    literature.project(db, project_id)
    literature.book(db, project_id, book_id)
    query = select(literature.Scene).where(literature.Scene.project_id == project_id,
                                           literature.Scene.book_id == book_id)
    if after is not None:
        query = query.where(literature.Scene.id > after)
    scenes = db.scalars(query.order_by(literature.Scene.id).limit(limit + 1)).all()
    more = len(scenes) > limit
    scenes = scenes[:limit]
    cards = []
    for scene in scenes:
        revision = db.get(literature.Revision, scene.revision_id) if scene.revision_id else None
        view = {"scene_id": scene.id, "title": scene.title, "revision_id": scene.revision_id,
                "report_id": None, "run_id": None, "report_state": "missing_or_unverified",
                "items": [], "items_truncated": False}
        if (revision and revision.scene_id == scene.id and isinstance(revision.text, str)
            and len(revision.text) <= MAX_TEXT_CHARS and revision.sha256 == literature.digest(revision.text)):
            result = _saved_report(db, project_id, scene, revision)
            if result:
                report, run, triage = result
                combined = [(_item(item, revision.text, level)) for level, key in
                            (("hard", "hard_blockers"), ("soft", "soft_warnings")) for item in triage[key]]
                view.update(report_id=report.id, run_id=run.id, report_state="saved_snapshot_consistent",
                            items=combined[:MAX_ITEMS], items_truncated=len(combined) > MAX_ITEMS)
        cards.append(view)
    # Scene heads can change between the page and report queries at READ
    # COMMITTED. Remove evidence if the head moved during this request.
    current = {row.id: row.revision_id for row in db.scalars(select(literature.Scene).where(
        literature.Scene.project_id == project_id, literature.Scene.book_id == book_id,
        literature.Scene.id.in_([card["scene_id"] for card in cards]))
        .execution_options(populate_existing=True)).all()}
    for card in cards:
        if card["scene_id"] not in current or current[card["scene_id"]] != card["revision_id"]:
            card.update(report_id=None, run_id=None, report_state="scene_changed_during_read", items=[], items_truncated=False)
    return {"project_id": project_id, "book_id": book_id, "scenes": cards,
            "next_after": scenes[-1].id if more and scenes else None,
            "complete": False, "context_freshness": "not_checked",
            "limitations": ["Показаны только сохранённые отчёты текущих ревизий; актуальность канона и качество выводов моделей не проверены.",
                            "Проверяются не более десяти последних задач каждой сцены; старые отчёты могут не отображаться.",
                            "Слишком большие тексты и отчёты не обрабатываются этим обзором и остаются непроверенными.",
                            "Это обзор, а не допуск к публикации или решение о каноне."]}
