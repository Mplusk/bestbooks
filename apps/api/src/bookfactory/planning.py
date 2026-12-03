"""Plan proposals are project documents and require separate author approval."""

from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel
from sqlalchemy import select
from .literature import Book, Fact, PlanningDocument, digest, document_json, project, uid


def planning_facts(db, project_id, facts):
    """Distinguish point-in-time observations from enduring declarations."""
    from fastapi import HTTPException
    from .assertion_anchors import AssertionTimeAnchor, assertion_fingerprint
    from .literature import Revision

    anchors = db.scalars(select(AssertionTimeAnchor).where(
        AssertionTimeAnchor.project_id == project_id
    )).all()
    by_key = {(a.revision_id, a.fingerprint): a for a in anchors}
    anchored_revisions = {a.revision_id for a in anchors}
    output = []
    for fact in facts:
        if fact.project_id != project_id:
            raise HTTPException(409, "Факт относится к другому проекту")
        row = {"subject": fact.subject, "predicate": fact.predicate, "value": fact.value}
        if fact.source_revision_id in anchored_revisions and fact.source_type == "model_extraction":
            revision = db.get(Revision, fact.source_revision_id)
            if not revision:
                raise HTTPException(409, "Отсутствует ревизия временного факта")
            if fact.modality == "narrated_observation":
                fingerprint = assertion_fingerprint(fact, revision)
                anchor = by_key.get((revision.id, fingerprint))
                if not anchor:
                    if fact.predicate.strip().casefold() == "decorative_detail":
                        row.update({"source_revision_id": revision.id, "quote": fact.quote,
                                    "time_unknown": True})
                        output.append(row)
                        continue
                    raise HTTPException(409, "Нет временной привязки наблюдения")
                origin = db.get(Fact, anchor.fact_id)
                if (not origin or origin.project_id != project_id
                    or revision.scene_id != anchor.scene_id
                    or assertion_fingerprint(origin, revision) != fingerprint):
                    raise HTTPException(409, "Повреждено основание временной привязки")
                row.update({"source_revision_id": revision.id, "quote": fact.quote,
                            "fingerprint": fingerprint, "story_time": {
                                "at": str(anchor.at), "calendar_id": anchor.calendar_id,
                                "layer": anchor.layer, "justification": anchor.justification,
                            }})
        output.append(row)
    return output


class BookOutline(BaseModel):
    title: str
    dramatic_question: str
    character_arc: str
    chapters: list[str]


class SeriesOutline(BaseModel):
    title: str
    logline: str
    promise: str
    conflict: str
    synopsis: str
    books: list[BookOutline]
    open_questions: list[str]


def outline_context(db, project_id):
    p = project(db, project_id, True)
    books = db.scalars(select(Book).where(Book.project_id == p.id).order_by(Book.order, Book.id))
    plans = db.scalars(
        select(PlanningDocument)
        .where(PlanningDocument.project_id == p.id, PlanningDocument.approved_at.is_not(None))
        .order_by(PlanningDocument.id)
    )
    facts = db.scalars(
        select(Fact).where(Fact.project_id == p.id, Fact.status == "accepted").order_by(Fact.id)
    )
    canon = planning_facts(db, project_id, facts) if not p.restored_unverified else []
    return jsonable_encoder(
        {
            "scope": "series",
            "project_id": p.id,
            "title": p.title,
            "description": p.description,
            "wizard_config": p.wizard_config,
            "editorial_epoch": p.editorial_epoch,
            "scene_revision_id": None,
            "books": [{"id": b.id, "title": b.title, "description": b.description} for b in books],
            "canon": canon,
            **({"temporal_context_note": "Указанное story_time — только подтверждённый момент наблюдения, а не бессрочное состояние; time_unknown означает, что момент не установлен. Хронологию нельзя выводить из порядка текста; неизвестные связи требуют уточнения."} if any("story_time" in f or "time_unknown" in f for f in canon) else {}),
            "approved_documents": [document_json(d) for d in plans],
        }
    )


def save_proposal(db, run, record):
    output = record["output"]
    if isinstance(output, dict):
        plan = SeriesOutline.model_validate(output)
        sections = [plan.logline, plan.promise, plan.conflict, plan.synopsis]
        for n, b in enumerate(plan.books, 1):
            sections.extend(
                [
                    f"Книга {n}. {b.title}",
                    b.dramatic_question,
                    b.character_arc,
                    *[f"• {c}" for c in b.chapters],
                ]
            )
        if plan.open_questions:
            sections.extend(["Открытые вопросы", *plan.open_questions])
        title, body = plan.title, "\n\n".join(sections)
    else:
        title = run.source.get("scene_title", "Редакционная записка")
        body = output
    if not body.strip():
        raise ValueError("empty_plan")
    kind = {"concept": "concept", "summarize": "summary"}.get(run.kind, "plan")
    doc = PlanningDocument(
        id=uid(),
        project_id=run.project_id,
        kind=kind,
        title=title[:300],
        content=body,
        sha256=digest(body),
    )
    db.add(doc)
    db.flush()
    return doc.id
