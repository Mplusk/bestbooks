"""Safe, versioned Tiptap documents and author-protected passages."""

import hashlib
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import Boolean, ForeignKey, String, Text, select
from sqlalchemy.orm import Mapped, Session, mapped_column
from .db import Base, get_db

router = APIRouter(tags=["Редактор"])


def text_doc(text, revision_id):
    return {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "attrs": {"blockId": str(uuid5(NAMESPACE_URL, f"{revision_id}/{index}"))},
                "content": [{"type": "text", "text": line}] if line else [],
            }
            for index, line in enumerate(text.split("\n"))
        ],
    }


def validate_document(document, expected_text):
    if not isinstance(document, dict) or document.get("type") != "doc":
        raise HTTPException(422, "Некорректный документ")
    blocks = document.get("content", [])
    if not isinstance(blocks, list) or len(blocks) > 40000 or not blocks:
        raise HTTPException(422, "Некорректное число блоков")
    normalized = []
    lines = []
    used = set()
    for block in blocks:
        if not isinstance(block, dict) or block.get("type") not in {
            "paragraph",
            "heading",
            "horizontalRule",
        }:
            raise HTTPException(422, "Неизвестный тип блока")
        kind = block["type"]
        attrs = block.get("attrs") or {}
        if not isinstance(attrs, dict):
            raise HTTPException(422, "Некорректные атрибуты блока")
        id = attrs.get("blockId") or str(uuid4())
        try:
            id = str(UUID(id))
        except (ValueError, TypeError, AttributeError):
            raise HTTPException(422, "Некорректный ID блока") from None
        if id in used:
            id = str(uuid4())
        used.add(id)
        limited = {"blockId": id}
        if kind == "heading":
            if attrs.get("level") not in {1, 2, 3}:
                raise HTTPException(422, "Некорректный уровень заголовка")
            limited["level"] = attrs["level"]
        clean = []
        parts = []
        nodes = block.get("content") or []
        if (
            not isinstance(nodes, list)
            or len(nodes) > 100000
            or (kind == "horizontalRule" and nodes)
        ):
            raise HTTPException(422, "Некорректное содержимое блока")
        for part in nodes:
            if not isinstance(part, dict):
                raise HTTPException(422, "Некорректный фрагмент")
            if part.get("type") == "hardBreak":
                clean.append({"type": "hardBreak"})
                parts.append("\n")
                continue
            if part.get("type") != "text" or not isinstance(part.get("text"), str):
                raise HTTPException(422, "Некорректный текст")
            marks = part.get("marks") or []
            if not isinstance(marks, list) or any(
                not isinstance(m, dict) or m.get("type") not in {"bold", "italic"} for m in marks
            ):
                raise HTTPException(422, "Неизвестное форматирование")
            node = {"type": "text", "text": part["text"]}
            if marks:
                node["marks"] = [{"type": k} for k in sorted({m["type"] for m in marks})]
            if node["text"]:
                clean.append(node)
            parts.append(part["text"])
        normalized.append(
            {
                "type": kind,
                "attrs": limited,
                **({"content": clean} if kind != "horizontalRule" else {}),
            }
        )
        lines.append("".join(parts))
    if "\n".join(lines) != expected_text:
        raise HTTPException(422, "Текст не совпадает с содержимым блоков")
    return {"type": "doc", "content": normalized}


class ProtectedSpan(Base):
    __tablename__ = "protected_passages"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid4()))
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"), index=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"))
    quote: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    start_offset: Mapped[int] = mapped_column()
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Protect(BaseModel):
    revision_id: str
    quote: str = Field(min_length=1, max_length=25000)


def passages(db, project_id, scene_id):
    rows = db.scalars(
        select(ProtectedSpan)
        .where(
            ProtectedSpan.project_id == project_id,
            ProtectedSpan.scene_id == scene_id,
            ProtectedSpan.active,
        )
        .order_by(ProtectedSpan.id)
    )
    return [
        {
            "id": x.id,
            "quote": x.quote,
            "revision_id": x.revision_id,
            "sha256": x.sha256,
            "start_offset": x.start_offset,
        }
        for x in rows
    ]


@router.get("/projects/{project_id}/scenes/{scene_id}/protected")
def list_spans(project_id: str, scene_id: str, db: Session = Depends(get_db)):
    from .literature import scene

    scene(db, project_id, scene_id)
    return passages(db, project_id, scene_id)


@router.post("/projects/{project_id}/scenes/{scene_id}/protected", status_code=201)
def protect(project_id: str, scene_id: str, body: Protect, db: Session = Depends(get_db)):
    from .literature import project, scene, Revision

    project(db, project_id, True)
    current = scene(db, project_id, scene_id)
    rev = db.get(Revision, current.revision_id)
    if current.revision_id != body.revision_id or rev.text.count(body.quote) != 1:
        raise HTTPException(409, "Нужна однозначная цитата из текущей ревизии")
    item = ProtectedSpan(
        project_id=project_id,
        scene_id=scene_id,
        revision_id=rev.id,
        quote=body.quote,
        sha256=hashlib.sha256(body.quote.encode()).hexdigest(),
        start_offset=rev.text.index(body.quote),
    )
    db.add(item)
    db.commit()
    return {"id": item.id, "quote": item.quote, "revision_id": rev.id}


@router.delete("/projects/{project_id}/scenes/{scene_id}/protected/{id}")
def unprotect(project_id: str, scene_id: str, id: str, db: Session = Depends(get_db)):
    from .literature import project

    project(db, project_id, True)
    item = db.get(ProtectedSpan, id)
    if not item or (item.project_id, item.scene_id) != (project_id, scene_id):
        raise HTTPException(404, "Фрагмент не найден")
    item.active = False
    db.commit()
    return {"ok": True}
