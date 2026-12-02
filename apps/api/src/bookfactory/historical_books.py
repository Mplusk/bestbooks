"""Pinned original manuscript snapshots, explicitly distinct from audited releases."""

import hashlib
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import JSON, ForeignKey, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column
from .db import Base, get_db
from .literature import Revision, book, manifest_hash, project, uid
from .files import FileObject, storage_path
from .providers import now

router = APIRouter(tags=["historical-sources"])


class HistoricalBookSource(Base):
    __tablename__ = "historical_book_sources"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    book_id: Mapped[str] = mapped_column(ForeignKey("literature_books.id"), index=True)
    source_file_id: Mapped[str] = mapped_column(ForeignKey("file_objects.id"))
    manifest: Mapped[dict] = mapped_column(JSON)
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(40), default="pending")
    created_at: Mapped[int] = mapped_column(default=now)


class SourceInput(BaseModel):
    source_file_id: str


class Confirm(BaseModel):
    confirm: bool


def encode(x):
    return {
        k: getattr(x, k)
        for k in (
            "id",
            "book_id",
            "source_file_id",
            "manifest",
            "manifest_sha256",
            "status",
            "created_at",
        )
    }


def verified(db, row):
    if manifest_hash(row.manifest) != row.manifest_sha256:
        raise HTTPException(409, "Исторический снимок повреждён")
    file = db.get(FileObject, row.source_file_id)
    if (
        not file
        or file.project_id != row.project_id
        or file.sha256 != row.manifest.get("source_sha256")
    ):
        raise HTTPException(409, "Оригинал снимка отсутствует")
    path = storage_path(file.sha256)
    if not path.is_file() or path.stat().st_size != file.size:
        raise HTTPException(409, "Оригинал отсутствует в хранилище")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != file.sha256:
            raise HTTPException(409, "Оригинал повреждён")
    for item in row.manifest["scenes"]:
        revision = db.get(Revision, item["revision_id"])
        if (
            not revision
            or revision.scene_id != item["scene_id"]
            or revision.source_file_id != row.source_file_id
            or revision.sha256 != item["sha256"]
            or revision.text != item["text"]
        ):
            raise HTTPException(409, "Историческая редакция повреждена")
    return row


@router.get("/projects/{project_id}/books/{book_id}/historical-sources")
def list_sources(project_id: str, book_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    book(db, project_id, book_id)
    return [
        encode(x)
        for x in db.scalars(
            select(HistoricalBookSource)
            .where(
                HistoricalBookSource.project_id == project_id,
                HistoricalBookSource.book_id == book_id,
            )
            .order_by(HistoricalBookSource.created_at.desc())
        ).all()
    ]


@router.post("/projects/{project_id}/books/{book_id}/historical-sources", status_code=201)
def create_source(project_id: str, book_id: str, body: SourceInput, db: Session = Depends(get_db)):
    project(db, project_id, True)
    b = book(db, project_id, book_id)
    file = db.get(FileObject, body.source_file_id)
    if not file or file.project_id != project_id or file.kind != "import_source":
        raise HTTPException(422, "Выберите оригинал, загруженный в этот проект")
    from .transfers import ordered_book_scenes

    scenes, _ = ordered_book_scenes(db, project_id, book_id)
    if not scenes:
        raise HTTPException(409, "В книге нет импортированных сцен")
    revisions = [db.get(Revision, s.revision_id) if s.revision_id else None for s in scenes]
    if any(not r or r.source_file_id != file.id for r in revisions):
        raise HTTPException(409, "Каждая текущая сцена должна происходить из выбранного оригинала")
    manifest = {
        "book_id": b.id,
        "title": b.title,
        "source_file_id": file.id,
        "source_sha256": file.sha256,
        "scenes": [
            {
                "scene_id": s.id,
                "revision_id": r.id,
                "title": s.title,
                "sha256": r.sha256,
                "text": r.text,
            }
            for s, r in zip(scenes, revisions)
        ],
        "quality": "author_source_unverified",
    }
    row = HistoricalBookSource(
        project_id=project_id,
        book_id=book_id,
        source_file_id=file.id,
        manifest=manifest,
        manifest_sha256=manifest_hash(manifest),
        status="pending",
    )
    verified(db, row)
    db.add(row)
    db.commit()
    return encode(row)


@router.post("/projects/{project_id}/books/{book_id}/historical-sources/{id}/recognize")
def recognize(project_id: str, book_id: str, id: str, body: Confirm, db: Session = Depends(get_db)):
    project(db, project_id, True)
    book(db, project_id, book_id)
    row = db.get(HistoricalBookSource, id)
    if not row or row.project_id != project_id or row.book_id != book_id:
        raise HTTPException(404, "Исторический источник не найден")
    if body.confirm is not True:
        raise HTTPException(422, "Требуется явное подтверждение автора")
    verified(db, row)
    row.status = "author_recognized_unverified"
    db.commit()
    return encode(row)
