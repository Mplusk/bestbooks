"""Author-defined cross-book deadlines for open storylines."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import ForeignKey, String, Text, UniqueConstraint, select
from sqlalchemy.orm import Mapped, Session, mapped_column
from .db import Base, get_db
from .literature import Book, Scene, book, project, uid
from .semantic import Entity, SceneScope, WorldEvent

router = APIRouter(tags=["storyline-deadlines"])


class StorylineDeadline(Base):
    __tablename__ = "storyline_deadlines"
    __table_args__ = (UniqueConstraint("project_id", "entity_id", "due_book_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    entity_id: Mapped[str] = mapped_column(ForeignKey("world_entities.id"), index=True)
    due_book_id: Mapped[str] = mapped_column(ForeignKey("literature_books.id"), index=True)
    description: Mapped[str] = mapped_column(Text, default="")


class Input(BaseModel):
    entity_id: str
    due_book_id: str
    description: str = Field(default="", max_length=4000)


def encode(row):
    return {k: getattr(row, k) for k in ("id", "entity_id", "due_book_id", "description")}


@router.get("/projects/{project_id}/storyline-deadlines")
def list_deadlines(project_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    return [
        encode(r)
        for r in db.scalars(
            select(StorylineDeadline).where(StorylineDeadline.project_id == project_id)
        ).all()
    ]


@router.post("/projects/{project_id}/storyline-deadlines", status_code=201)
def add_deadline(project_id: str, body: Input, db: Session = Depends(get_db)):
    project(db, project_id, True)
    book(db, project_id, body.due_book_id)
    entity = db.get(Entity, body.entity_id)
    if not entity or entity.project_id != project_id or entity.kind != "thread":
        raise HTTPException(422, "Выберите сюжетную линию этого проекта")
    if db.scalar(
        select(StorylineDeadline.id).where(
            StorylineDeadline.project_id == project_id,
            StorylineDeadline.entity_id == body.entity_id,
            StorylineDeadline.due_book_id == body.due_book_id,
        )
    ):
        raise HTTPException(409, "Срок этой линии уже задан")
    row = StorylineDeadline(project_id=project_id, **body.model_dump())
    db.add(row)
    db.commit()
    return encode(row)


@router.delete("/projects/{project_id}/storyline-deadlines/{id}")
def remove_deadline(project_id: str, id: str, db: Session = Depends(get_db)):
    project(db, project_id, True)
    row = db.get(StorylineDeadline, id)
    if not row or row.project_id != project_id:
        raise HTTPException(404, "Срок не найден")
    db.delete(row)
    db.commit()
    return {"deleted": True}


def check_deadlines(db, project_id, book_id):
    current = book(db, project_id, book_id)
    items = []
    for row in db.scalars(
        select(StorylineDeadline).where(StorylineDeadline.project_id == project_id)
    ).all():
        due = book(db, project_id, row.due_book_id)
        status = "PASS"
        reason = "Срок наступит в более поздней книге"
        if current.order >= due.order:
            if db.scalar(
                select(Book.id)
                .where(Book.project_id == project_id, Book.id != due.id, Book.order == due.order)
                .limit(1)
            ):
                status = "INCONCLUSIVE"
                reason = "Порядок книг неоднозначен"
            else:
                scenes = db.scalars(
                    select(Scene).where(Scene.project_id == project_id, Scene.book_id == due.id)
                ).all()
                scopes = [db.get(SceneScope, s.id) for s in scenes]
                if not scenes or any(not s or s.reading_order is None for s in scopes):
                    status = "INCONCLUSIVE"
                    reason = "Укажите читательские позиции всех сцен книги срока"
                else:
                    cutoff = max(s.reading_order for s in scopes)
                    events = db.scalars(
                        select(WorldEvent).where(
                            WorldEvent.project_id == project_id,
                            WorldEvent.entity_id == row.entity_id,
                            WorldEvent.predicate.in_(["opened", "resolved"]),
                            WorldEvent.layer == "reality",
                        )
                    ).all()
                    if any(e.reading_order is None for e in events):
                        status = "INCONCLUSIVE"
                        reason = "У события линии неизвестна читательская позиция"
                    else:
                        prior = [e for e in events if e.reading_order <= cutoff]
                        latest = max((e.reading_order for e in prior), default=None)
                        at_latest = [e for e in prior if e.reading_order == latest]
                        if len({e.predicate for e in at_latest}) > 1:
                            status = "INCONCLUSIVE"
                            reason = "Порядок закрытия и повторного открытия неизвестен"
                        elif not at_latest or at_latest[0].predicate != "resolved":
                            status = "FAIL"
                            reason = "Линия не закрыта к концу книги срока"
                        else:
                            reason = "Линия закрыта до установленного срока"
        items.append(
            {
                "deadline_id": row.id,
                "entity_id": row.entity_id,
                "due_book_id": row.due_book_id,
                "status": status,
                "reason": reason,
            }
        )
    overall = (
        "FAIL"
        if any(x["status"] == "FAIL" for x in items)
        else "INCONCLUSIVE"
        if any(x["status"] == "INCONCLUSIVE" for x in items)
        else "PASS"
    )
    return {"status": overall, "items": items}


@router.get("/projects/{project_id}/books/{book_id}/storyline-check")
def check(project_id: str, book_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    return check_deadlines(db, project_id, book_id)
