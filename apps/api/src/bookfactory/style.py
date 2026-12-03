"""Versioned style cards, grounded samples, character voices and descriptive metrics."""

import re
import statistics
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import JSON, ForeignKey, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column
from .db import Base, get_db
from .literature import book, project, scene, uid
from .semantic import scoped_entity
from .providers import now

router = APIRouter(prefix="/projects/{project_id}/style", tags=["Стиль и голоса"])


class StyleCard(Base):
    __tablename__ = "style_card_revisions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("literature_projects.id"), index=True
    )
    scope: Mapped[str] = mapped_column(String(16))
    target_id: Mapped[str] = mapped_column(String(36), index=True)
    parent_id: Mapped[str | None] = mapped_column(ForeignKey("style_card_revisions.id"))
    title: Mapped[str] = mapped_column(String(250))
    fields: Mapped[dict] = mapped_column(JSON)
    locks: Mapped[list] = mapped_column(JSON)
    samples: Mapped[list] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(default=now)
    approved_at: Mapped[int | None] = mapped_column()


FIELDS = {
    "genre",
    "emotion",
    "humor_kind",
    "complexity",
    "syntax",
    "dialogue_share",
    "detail",
    "phrases",
    "comparisons",
    "openings",
    "endings",
    "requirements",
    "address",
    "voice_changes",
    "language",
    "spelling",
    "tense",
    "person",
    "pov",
    "distance",
    "tone",
    "humor",
    "audience",
    "rhythm",
    "dialogue",
    "imagery",
    "register",
    "thoughts",
    "preferred",
    "avoid",
    "metaphors",
    "vocabulary",
    "speech",
    "exceptions",
}


class Sample(BaseModel):
    purpose: Literal["dialogue", "description", "action", "interior", "other"]
    text: str = Field(min_length=1, max_length=12000)
    source: str = Field(min_length=1, max_length=1000)
    rights_confirmed: bool = False


class CardBody(BaseModel):
    scope: Literal["author", "series", "book", "chapter", "scene", "voice"]
    target_id: str | None = None
    parent_id: str | None = None
    title: str = Field(min_length=1, max_length=250)
    fields: dict[str, str]
    locks: list[str] = Field(default_factory=list)
    samples: list[Sample] = Field(default_factory=list, max_length=20)
    sample_rights_confirmed: bool = False


def json_card(row):
    return {col.name: getattr(row, col.name) for col in row.__table__.columns}


def current(db, p, scope, target):
    return db.scalar(
        select(StyleCard)
        .where(
            StyleCard.project_id == p,
            StyleCard.scope == scope,
            StyleCard.target_id == target,
            StyleCard.approved_at.is_not(None),
        )
        .order_by(
            StyleCard.approved_at.desc(),
            StyleCard.created_at.desc(),
            StyleCard.id.desc(),
        )
        .limit(1)
    )


def chain(db, p, scope, target):
    from .campaigns import ChapterScene, chapter

    ids = [("author", p)]
    if scope != "author":
        ids.append(("series", p))
    if scope == "book":
        ids.append(("book", target))
    if scope == "chapter":
        ids.extend([("book", chapter(db, p, target).book_id), ("chapter", target)])
    if scope == "scene":
        s = scene(db, p, target)
        ids.append(("book", s.book_id))
        cid = db.scalar(
            select(ChapterScene.chapter_id).where(ChapterScene.scene_id == target)
        )
        if cid:
            if chapter(db, p, cid).book_id != s.book_id:
                raise HTTPException(409, "Глава и сцена относятся к разным книгам")
            ids.append(("chapter", cid))
        ids.append(("scene", target))
    if scope == "voice":
        ids.append(("voice", target))
    return ids


def combine(cards):
    fields, locked, refs, samples = {}, {}, [], []
    for row in cards:
        if not row:
            continue
        for key, value in row.fields.items():
            if key in locked and fields.get(key) != value:
                raise HTTPException(409, "Зафиксированное стилевое правило: " + key)
            fields[key] = value
        locked.update({key: row.id for key in row.locks})
        refs.append(row.id)
        samples.extend({**x, "revision_id": row.id} for x in row.samples)
    return {
        "fields": fields,
        "locked": locked,
        "source_revisions": refs,
        "samples": samples,
    }


def scene_style(db, p, id):
    return combine(current(db, p, s, t) for s, t in chain(db, p, "scene", id))


def named_voices(db, p, hints):
    """Only literal unambiguous public names. Never expand an alias to its hidden identity."""
    from .semantic import Entity

    if not hints:
        return {}
    result = {}
    for entity in db.scalars(
        select(Entity)
        .where(
            Entity.project_id == p, Entity.kind == "character", Entity.name.in_(hints)
        )
        .order_by(Entity.id)
    ):
        row = current(db, p, "voice", entity.id)
        if row:
            result[entity.name] = {
                "revision_id": row.id,
                "fields": row.fields,
                "locks": row.locks,
                "samples": row.samples,
            }
    return result


@router.get("/cards")
def cards(project_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    return [
        json_card(c)
        for c in db.scalars(
            select(StyleCard)
            .where(StyleCard.project_id == project_id)
            .order_by(StyleCard.created_at.desc())
            .limit(200)
        )
    ]


@router.post("/cards", status_code=201)
def create_card(project_id: str, body: CardBody, db: Session = Depends(get_db)):
    project(db, project_id, True)
    if body.samples and (
        not body.sample_rights_confirmed
        or any(not s.text.strip() or not s.source.strip() for s in body.samples)
    ):
        raise HTTPException(422, "Укажите источник и подтвердите права на все образцы")
    if (
        not body.fields
        or set(body.fields) - FIELDS
        or set(body.locks) - set(body.fields)
        or any(not v.strip() or len(v) > 3000 for v in body.fields.values())
    ):
        raise HTTPException(422, "Проверьте поля и закреплённые правила паспорта")
    target = body.target_id or project_id
    if body.scope in {"author", "series"} and target != project_id:
        raise HTTPException(422, "Паспорт принадлежит текущему миру")
    if body.scope == "scene":
        scene(db, project_id, target)
    if body.scope == "book":
        book(db, project_id, target)
    if body.scope == "chapter":
        chain(db, project_id, "chapter", target)
    if body.scope == "voice":
        scoped_entity(db, project_id, target, "character")
    if body.parent_id:
        prev = db.get(StyleCard, body.parent_id)
        if not prev or (prev.project_id, prev.scope, prev.target_id) != (
            project_id,
            body.scope,
            target,
        ):
            raise HTTPException(409, "Исходный паспорт изменился")
    row = StyleCard(
        project_id=project_id,
        target_id=target,
        **body.model_dump(exclude={"target_id", "sample_rights_confirmed"}),
    )
    row.samples = [{**sample, "rights_confirmed": True} for sample in row.samples]
    db.add(row)
    db.commit()
    return json_card(row)


@router.post("/cards/{id}/approve")
def approve_card(project_id: str, id: str, db: Session = Depends(get_db)):
    project(db, project_id, True, lock=True)
    row = db.get(StyleCard, id)
    if not row or row.project_id != project_id:
        raise HTTPException(404, "Паспорт не найден")
    old = current(db, project_id, row.scope, row.target_id)
    if old and old.id == row.id:
        return json_card(row)
    if old and row.id != old.id and row.parent_id != old.id:
        raise HTTPException(409, "Утверждена другая ревизия. Создайте вариант от неё")
    ancestors = chain(db, project_id, row.scope, row.target_id)[:-1]
    combine([*(current(db, project_id, s, t) for s, t in ancestors), row])
    # A monotonic approval order handles multiple actions within one second.
    row.approved_at = max(
        now(), (old.approved_at + 1) if old and old.id != row.id else 0
    )
    db.flush()
    if row.locks:
        descendants = db.execute(
            select(StyleCard.scope, StyleCard.target_id)
            .where(
                StyleCard.project_id == project_id, StyleCard.approved_at.is_not(None)
            )
            .distinct()
        ).all()
        for scope, target in descendants:
            lineage = chain(db, project_id, scope, target)
            if (row.scope, row.target_id) in lineage[:-1]:
                combine(current(db, project_id, s, t) for s, t in lineage)
    db.commit()
    return json_card(row)


def metrics(text):
    words = re.findall(r"[^\W\d_]+(?:[-’'][^\W\d_]+)*", text, re.UNICODE)
    sentences = [s for s in re.split(r"[.!?…]+", text) if re.search(r"\w", s)]
    lengths = [len(s.split()) for s in sentences]
    lines = [p for p in text.splitlines() if p.strip()]
    return {
        "words": len(words),
        "sentences": len(sentences),
        "paragraphs": len(lines),
        "median_sentence_words": statistics.median(lengths) if lengths else 0,
        "dialogue_paragraphs": sum(
            x.lstrip().startswith(("—", "–", "«")) for x in lines
        ),
    }


def copied_phrases(text, samples, min_words=14):
    tokens = list(re.finditer(r"\w+", text, flags=re.UNICODE))
    index = {}
    for i in range(len(tokens) - min_words + 1):
        key = tuple(t.group().casefold() for t in tokens[i : i + min_words])
        index.setdefault(key, (tokens[i].start(), tokens[i + min_words - 1].end()))
    hits = []
    for sample in samples:
        words = re.findall(r"\w+", sample["text"].casefold())
        for i in range(len(words) - min_words + 1):
            pos = index.get(tuple(words[i : i + min_words]))
            if pos:
                hits.append(
                    {
                        "quote": text[pos[0] : pos[1]],
                        "source": sample["source"],
                        "revision_id": sample["revision_id"],
                    }
                )
                break
    return hits


@router.get("/scenes/{scene_id}")
def describe(project_id: str, scene_id: str, db: Session = Depends(get_db)):
    from .literature import Revision

    s = scene(db, project_id, scene_id)
    value = db.get(Revision, s.revision_id).text
    profile = scene_style(db, project_id, scene_id)
    return {
        "profile": profile,
        "metrics": metrics(value),
        "matches": copied_phrases(value, profile["samples"]),
    }
