"""Version-bound author decisions. No decision can turn an incomplete check into PASS."""

from typing import Literal
from hashlib import sha256
import json
from fastapi.responses import Response

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, ForeignKey, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import jobs, lqe_edits, settings
from . import literature as lit
from .campaigns import ChapterScene
from .db import Base, get_db

router = APIRouter(tags=["Редакторские решения"])
STATES = {
    "confirm": "CONFIRMED",
    "start_fix": "FIX_IN_PROGRESS",
    "fixed": "FIXED",
    "dismiss": "REJECTED",
    "false_positive": "FALSE_POSITIVE",
    "accept_as_is": "ACCEPTED_BY_AUTHOR",
    "reopen": "REOPENED",
}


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
    action: Literal[
        "apply",
        "reject",
        "false_positive",
        "confirm",
        "reopen",
        "start_fix",
        "fixed",
        "dismiss",
        "accept_as_is",
    ]
    expected_current_revision: str | None = None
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
            yield {
                **e,
                **dict(
                    id=key,
                    revision_id=rev,
                    scene_id=run.scene_id,
                    chapter_id=chapter,
                    model=step.get("actual_model") or step.get("model"),
                    provider=step.get("provider"),
                    prompt_hash=step.get("prompt_sha256"),
                    created_at=run.created_at,
                    source_hash=step.get("source_manifest_hash"),
                    confidence=e.get("confidence"),
                    category=e.get("category") or e["criterion"],
                    proposed_fix=e.get("proposed_fix"),
                    context_refs=e.get("context_refs", []),
                    step=index + 1,
                ),
            }


def changes(run, rows):
    """Only a persisted result ID proves a version was written. It may still be provisional."""
    edits = []
    for s in run.steps:
        if s.get("role") in ("editor", "author_proposal") and isinstance(
            s.get("output"), dict
        ):
            edits.append(
                dict(
                    before=s.get("revision_id"),
                    after=None,
                    fragments=s["output"].get("edits", []),
                    regressions=[],
                )
            )
        if edits and s.get("regression"):
            report = s["regression"]
            edits[-1]["before"] = (
                report.get("previous_revision_id") or edits[-1]["before"]
            )
            edits[-1]["regressions"].append(report)
            if s.get("result_revision_id"):
                edits[-1]["after"] = s["result_revision_id"]
    if run.kind == "compare" and edits:
        for d in rows:
            if d["target"] == "comparison" and d["action"] == "apply":
                edits[-1]["after"] = d["result_id"]
    return edits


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
        rows = sorted(decisions(db, run.id), key=lambda r: r["sequence"])
        latest = {row["target"]: row for row in rows}
        issues = list(findings(run, chapter))
        for issue in issues:
            decision = latest.get(issue["id"], {})
            issue.update(
                book_id=book_id,
                run_id=run.id,
                status=STATES.get(decision.get("action"), "OPEN"),
                decision_id=decision.get("id"),
            )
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
                decisions=rows,
                issues=issues,
                changes=changes(run, rows),
                error=run.error,
                stages=[
                    {
                        k: s[k]
                        for k in (
                            "role",
                            "status",
                            "reason",
                            "model",
                            "actual_model",
                            "provider",
                            "prompt_sha256",
                            "revision_id",
                            "source_manifest_hash",
                        )
                        if k in s
                    }
                    for s in run.steps
                ],
                scores=[
                    dict(
                        revision_id=s["revision_id"],
                        total=s["quality"]["total"],
                        scores=s["quality"]["scores"],
                        blockers=s["quality"].get("blockers", []),
                        coverage=(s.get("output") or {}).get("coverage", [])
                        if isinstance(s.get("output"), dict)
                        else [],
                        model=s.get("actual_model") or s.get("model"),
                    )
                    for s in run.steps
                    if s.get("quality")
                ],
            )
        )
    # Match scores by exact revision and branch, including separate later checks.
    # Never substitute the previous score for a missing post-edit assessment.
    scores = {}
    for r in result:
        for score in reversed(r["scores"]):
            scores.setdefault(
                (r["branch"], r["scene_id"], score["revision_id"]),
                {**score, "run_id": r["id"]},
            )
    for r in result:
        for edit in r["changes"]:
            for side in ("before", "after"):
                edit[side + "_score"] = scores.get(
                    (r["branch"], r["scene_id"], edit[side])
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
        or scene.revision_id
        != (
            (body.expected_current_revision or body.revision_id)
            if body.action in ("fixed", "reopen")
            else body.revision_id
        )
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
            proposal = next((step for step in run.steps if step.get("role") == "author_proposal"), None)
            if not proposal or lqe_edits.asymmetric_legacy_samples(db, run, proposal, ("regression_previous",)):
                raise HTTPException(409, "Старые образцы раскрывали сторону сравнения; нужна новая проверка")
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
                    db.get(lit.Revision, body.revision_id),
                    [request],
                    fresh["candidate"],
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
            or sha256(issue["quote"].encode()).hexdigest() != issue["quote_sha256"]
        ):
            raise HTTPException(409, "Нет подтверждённого замечания для этой версии")
        if body.action == "fixed" or scene.revision_id != body.revision_id:
            # An author's resolution must identify a later version of this very scene.
            # This annotation has no effect on publication eligibility.
            node = db.get(lit.Revision, scene.revision_id)
            visited = set()
            while (
                node
                and node.scene_id == scene_id
                and node.id not in visited
                and node.id != rev.id
            ):
                visited.add(node.id)
                node = db.get(lit.Revision, node.parent_id) if node.parent_id else None
            if not visited or node != rev:
                raise HTTPException(409, "Укажите последующую версию с исправлением")
            if body.action == "fixed":
                result_id = scene.revision_id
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


def markdown(report):
    # Indent untrusted text as literal blocks, including Markdown links and HTML.
    lines = ["# Литературное качество", ""]

    def block(value):
        raw = (
            value
            if isinstance(value, str)
            else json.dumps(value, ensure_ascii=False, indent=2)
        )
        lines.extend("    " + line for line in raw.splitlines())
        lines.append("")

    block(report["title"])
    from .lqe_documents import summary
    for title, body in summary(report):
        block(title)
        block(body)
    lines.extend(["## Готовность и ограничения", ""])
    block(report["created_at"])
    block(report["publication"])
    block(report["limitations"])
    lines.extend(["## Последняя диагностика оригинальности", ""])
    block(report["originality"])
    lines.extend(["## Внешняя диагностика", ""])
    block(report["external"])
    lines.extend(["## Совпадения по данным Text.ru", ""])
    block(report.get("text_ru"))
    lines.extend(["## Главы", ""])
    block(report["chapters"])
    for row in report["runs"]:
        lines.extend(["## Проверка сцены", ""])
        block(row["title"])
        block(
            {
                k: row[k]
                for k in (
                    "id",
                    "revision_id",
                    "created_at",
                    "status",
                    "error",
                    "stages",
                    "scores",
                )
            }
        )
        lines.extend(["### Замечания", ""])
        for issue in row["issues"]:
            block(issue)
        lines.extend(["### Изменения и проверка регрессии", ""])
        for edit in row["changes"]:
            for side, title in (("before", "До"), ("after", "После")):
                score = edit[side + "_score"]
                lines.extend(
                    [
                        title
                        + " · "
                        + (str(score["total"]) if score else "нет оценки"),
                        "",
                    ]
                )
            block(edit)
        lines.extend(["### Решения автора", ""])
        block(row["decisions"])
    lines.extend(["## Незакрытые замечания по версиям", ""])
    block(report["unresolved"])
    return "\n".join(lines)


@router.get("/projects/{project_id}/books/{book_id}/lqe/report")
def export_report(
    project_id: str,
    book_id: str,
    format: Literal["json", "md", "txt", "docx", "epub", "pdf"] = "json",
    db: Session = Depends(get_db),
):
    from fastapi.encoders import jsonable_encoder
    from . import lqe_chapters, lqe_publication, lqe_originality, lqe_external, lqe_textru
    from .campaigns import Chapter

    book = lit.book(db, project_id, book_id)
    runs = history(project_id, book_id, db)
    try:
        gate = lqe_publication.publication(project_id, book_id, db).model_dump(
            mode="json"
        )
    except HTTPException as exc:
        gate = {"status": "INCONCLUSIVE", "reason": exc.detail}
    chapters = []
    for c in db.scalars(
        select(Chapter)
        .where(Chapter.project_id == project_id, Chapter.book_id == book_id)
        .order_by(Chapter.order, Chapter.id)
    ):
        try:
            row = lqe_chapters.results(project_id, c.id, db)
        except HTTPException as exc:
            row = {"title": c.title, "error": exc.detail}
        chapters.append({"chapter_id": c.id, **row})
    report = jsonable_encoder(
        dict(
            schema="lqe-history-v1",
            project_id=project_id,
            book_id=book_id,
            title=book.title,
            created_at=lit.now(),
            publication=gate,
            originality=lqe_originality.latest(project_id, book_id, db),
            external=lqe_external.inspect(db, project_id, book_id),
            text_ru=lqe_textru.inspect(db, project_id, book_id),
            chapters=chapters,
            runs=runs,
            unresolved=[
                {
                    "id": i["id"],
                    "revision_id": i["revision_id"],
                    "current": not r["branch"] and i["revision_id"] == r["current"],
                }
                for r in runs
                for i in r["issues"]
                if i["status"] in ("OPEN", "CONFIRMED", "REOPENED", "FIX_IN_PROGRESS")
            ],
            limitations=[
                "Решения автора не отменяют обязательные проверки. Статус FIXED отражает решение автора.",
                "Принадлежность сцены главе указана на момент выгрузки. Координаты считаются в кодовых точках Unicode от нуля, конец исключён.",
                "Оценки до и после взяты из последних доступных оценок соответствующих версий в той же ветке. Настройки могли различаться.",
                "Сохранённая версия могла остаться промежуточной. Отдельно указаны текущая и принятая версии.",
                "Если диагностика отсутствует, её результаты неизвестны. NOT_RUN означает, что проверка не запускалась. Отсутствующая уверенность не оценивается.",
            ],
        )
    )
    if format not in ("json", "md"):
        from .lqe_documents import document
        return document(report, format)
    data = (
        markdown(report)
        if format == "md"
        else json.dumps(report, ensure_ascii=False, indent=2)
    )
    return Response(
        data,
        media_type="text/markdown" if format == "md" else "application/json",
        headers={
            "Cache-Control": "private, no-store",
            "Content-Disposition": f'attachment; filename="lqe-report.{format}"',
        },
    )
