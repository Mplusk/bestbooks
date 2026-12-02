"""Immutable content-addressed storage. Files become visible only after a metadata commit."""

import hashlib
import os
import re
import tempfile
from pathlib import Path
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import ForeignKey, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column
from .db import Base, get_db
from .literature import project, book, uid
from .providers import now

router = APIRouter(prefix="/projects/{project_id}/files", tags=["Файлы"])


class FileObject(Base):
    __tablename__ = "file_objects"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    size: Mapped[int] = mapped_column()
    name: Mapped[str] = mapped_column(String(300))
    media_type: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(24))
    quality: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[int] = mapped_column(default=now)


def storage_path(checksum):
    if not re.fullmatch(r"[a-f0-9]{64}", checksum):
        raise ValueError("Invalid content address")
    return Path(os.getenv("BLOB_DIR", "/data/blobs")) / "objects" / checksum[:2] / checksum


def store_bytes(data, checksum):
    path = storage_path(checksum)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".incoming-")
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            with path.open("rb") as file:
                if hashlib.file_digest(file, "sha256").hexdigest() != checksum:
                    raise HTTPException(503, "Хранилище не прошло проверку целостности")
        if os.name != "nt":
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        os.unlink(tmp)


def info(f):
    return {col.name: getattr(f, col.name) for col in f.__table__.columns}


def save(db, project_id, data, name, mime, kind, quality=None):
    checksum = hashlib.sha256(data).hexdigest()
    safe = Path(name.replace("\\", "/")).name[:300]
    safe = "".join(c for c in safe if c.isprintable()) or "bookfactory"
    store_bytes(data, checksum)
    known = db.scalar(
        select(FileObject)
        .where(
            FileObject.project_id == project_id,
            FileObject.sha256 == checksum,
            FileObject.kind == kind,
            FileObject.name == safe,
            FileObject.quality == quality,
        )
        .limit(1)
    )
    if known:
        return known
    f = FileObject(
        project_id=project_id,
        sha256=checksum,
        size=len(data),
        name=safe,
        media_type=mime,
        kind=kind,
        quality=quality,
    )
    db.add(f)
    db.flush()
    return f


@router.get("")
def files(project_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    return [
        info(f)
        for f in db.scalars(
            select(FileObject)
            .where(FileObject.project_id == project_id)
            .order_by(FileObject.created_at.desc())
            .limit(200)
        )
    ]


def scoped_file(db, project_id, id):
    row = db.get(FileObject, id)
    if not row or row.project_id != project_id:
        raise HTTPException(404, "Файл не найден")
    return row


@router.get("/{id}")
def download(project_id: str, id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    f = scoped_file(db, project_id, id)
    path = storage_path(f.sha256)
    if not path.is_file() or path.stat().st_size != f.size:
        raise HTTPException(503, "Файл отсутствует в хранилище")
    return FileResponse(
        path,
        media_type=f.media_type,
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(f.name, safe=""),
            "X-BookFactory-Quality": f.quality or "source",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/preview")
async def preview(project_id: str, file: UploadFile = File(...), db: Session = Depends(get_db)):
    from .transfers import preview_import, MAX_UPLOAD

    project(db, project_id, True)
    result = await preview_import(file)
    await file.seek(0)
    data = await file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise HTTPException(413, "Файл превышает лимит")
    f = save(
        db, project_id, data, file.filename or "source", "application/octet-stream", "import_source"
    )
    db.commit()
    return {**result, "source_file_id": f.id}


class ExportInput(BaseModel):
    book_id: str
    release_id: str | None = None
    format: Literal["txt", "md", "docx", "epub", "pdf"]


@router.post("/exports", status_code=201)
def make_export(project_id: str, body: ExportInput, db: Session = Depends(get_db)):
    from .transfers import export_book
    from .releases import export_release

    b = book(db, project_id, body.book_id)
    if body.release_id:
        result = export_release(project_id, body.book_id, body.release_id, body.format, db)
    else:
        result = export_book(project_id, body.book_id, body.format, db)
    quality = result.headers.get("X-BookFactory-Quality")
    row = save(
        db,
        project_id,
        result.body,
        f"{b.title}.{body.format}",
        result.media_type or "application/octet-stream",
        "export",
        quality,
    )
    db.commit()
    return info(row)
