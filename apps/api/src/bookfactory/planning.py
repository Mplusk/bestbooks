"""Plan proposals are project documents and require separate author approval."""

from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel
from sqlalchemy import select
from .literature import Book, Fact, PlanningDocument, digest, document_json, project, uid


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
            "canon": [
                {"subject": f.subject, "predicate": f.predicate, "value": f.value} for f in facts
            ]
            if not p.restored_unverified
            else [],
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
