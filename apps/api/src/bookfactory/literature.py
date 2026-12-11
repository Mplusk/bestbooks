"""Author-facing manuscript API. Accepted text never follows draft edits automatically."""

from __future__ import annotations

import hashlib
import json
import unicodedata
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text, select, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base, get_db
from .editor import text_doc, validate_document
from .formal_predicates import FORMAL_PREDICATES

router = APIRouter(tags=["literature"])


def uid() -> str:
    return str(uuid4())


def now() -> datetime:
    return datetime.now(timezone.utc)


def normalized(text: str) -> str:
    return unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))


def digest(text: str) -> str:
    return hashlib.sha256(normalized(text).encode("utf-8")).hexdigest()


def manifest_hash(source: dict) -> str:
    return hashlib.sha256(
        json.dumps(source, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()


class Project(Base):
    __tablename__ = "literature_projects"
    editorial_epoch: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="")
    wizard_config: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="active")
    restored_unverified: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Book(Base):
    __tablename__ = "literature_books"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str] = mapped_column(Text, default="")
    order: Mapped[int] = mapped_column(Integer, default=0)


class Scene(Base):
    __tablename__ = "literature_scenes"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    book_id: Mapped[str] = mapped_column(ForeignKey("literature_books.id"), index=True)
    title: Mapped[str] = mapped_column(String(300))
    order: Mapped[int] = mapped_column(Integer, default=0)
    revision_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    accepted_revision_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class Revision(Base):
    source_file_id: Mapped[str | None] = mapped_column(ForeignKey("file_objects.id"), nullable=True)
    document: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    __tablename__ = "literature_revisions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"), index=True)
    parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    text: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(20), default="human")
    provider: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Fact(Base):
    __tablename__ = "literature_facts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    subject: Mapped[str] = mapped_column(String(300))
    predicate: Mapped[str] = mapped_column(String(300))
    value: Mapped[str] = mapped_column(Text)
    source_type: Mapped[str] = mapped_column(String(30), default="author_declaration")
    status: Mapped[str] = mapped_column(String(30), default="proposal")
    source_revision_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    quote: Mapped[str | None] = mapped_column(Text, nullable=True)
    quote_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    start_offset: Mapped[int | None] = mapped_column(Integer, nullable=True)
    end_offset: Mapped[int | None] = mapped_column(Integer, nullable=True)
    modality: Mapped[str] = mapped_column(String(50), default="narrated_observation")
    holder: Mapped[str | None] = mapped_column(String(300), nullable=True)
    basis_event_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class PlanningDocument(Base):
    __tablename__ = "literature_planning_documents"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(300))
    content: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    origin: Mapped[str] = mapped_column(String(16), nullable=False, default="unknown", server_default="unknown")
    review_evidence: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    parent_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Validation(Base):
    __tablename__ = "literature_validations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"), index=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"))
    status: Mapped[str] = mapped_column(String(20))
    coverage: Mapped[dict] = mapped_column(JSON)
    issues: Mapped[list] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class WizardConfig(BaseModel):
    model_config = {"extra": "forbid"}
    genre: str = Field(default="", max_length=500)
    subgenre: str = Field(default="", max_length=500)
    audience: str = Field(default="", max_length=500)
    structure: str = Field(default="", max_length=2000)
    pov: str = Field(default="", max_length=500)
    mode: str = Field(default="", max_length=100)


class ProjectCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = ""
    wizard_config: WizardConfig = Field(default_factory=WizardConfig)


class ProjectUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    description: str | None = None
    wizard_config: WizardConfig | None = None


class BookCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = ""
    order: int = 0


class SceneCreate(BaseModel):
    source_file_id: str | None = None
    title: str = Field(min_length=1, max_length=300)
    text: str = ""
    order: int = 0


class SceneUpdate(BaseModel):
    document: dict | None = None
    text: str
    title: str | None = Field(default=None, min_length=1, max_length=300)
    expected_revision_id: str


class Restore(BaseModel):
    revision_id: str
    expected_revision_id: str


class FactCreate(BaseModel):
    subject: str = Field(min_length=1, max_length=300)
    predicate: str = Field(min_length=1, max_length=300)
    value: str = Field(min_length=1)
    source_type: str = "author_declaration"


class Accept(BaseModel):
    expected_revision_id: str
    check_id: str
    expected_canon_head_id: str | None = None
    warnings_acknowledged: StrictBool = False


class PlanningCreate(BaseModel):
    kind: str
    title: str = Field(min_length=1, max_length=300)
    content: str = Field(min_length=1)
    parent_id: str | None = None


def project(db: Session, project_id: str, writable: bool = False, lock: bool = False) -> Project:
    statement = select(Project).where(Project.id == project_id)
    if writable or lock:
        statement = statement.with_for_update()
    obj = db.scalar(statement)
    if obj is None:
        raise HTTPException(404, "Проект не найден")
    if writable and obj.status != "active":
        raise HTTPException(409, "Проект архивирован")
    return obj


def book(db: Session, project_id: str, book_id: str) -> Book:
    obj = db.get(Book, book_id)
    if obj is None or obj.project_id != project_id:
        raise HTTPException(404, "Книга не найдена")
    return obj


def scene(db: Session, project_id: str, scene_id: str) -> Scene:
    obj = db.get(Scene, scene_id)
    if obj is None or obj.project_id != project_id:
        raise HTTPException(404, "Сцена не найдена")
    return obj


class ProjectView(BaseModel):
    id: str
    title: str
    description: str
    wizard_config: dict
    status: str
    created_at: datetime
    restored_unverified: bool


class BookView(BaseModel):
    id: str
    project_id: str
    title: str
    description: str
    order: int


class RevisionView(BaseModel):
    id: str
    scene_id: str
    parent_id: str | None
    text: str
    sha256: str
    document: dict
    source: str
    provider: str | None
    created_at: datetime


def project_json(obj: Project) -> dict:
    return {
        "id": obj.id,
        "title": obj.title,
        "description": obj.description,
        "wizard_config": obj.wizard_config,
        "status": obj.status,
        "created_at": obj.created_at,
        "restored_unverified": obj.restored_unverified,
    }


def book_json(obj: Book) -> dict:
    return {
        "id": obj.id,
        "project_id": obj.project_id,
        "title": obj.title,
        "description": obj.description,
        "order": obj.order,
    }


def revision_json(obj: Revision) -> dict:
    return {
        "id": obj.id,
        "scene_id": obj.scene_id,
        "parent_id": obj.parent_id,
        "text": obj.text,
        "sha256": obj.sha256,
        "document": obj.document or text_doc(obj.text, obj.id),
        "source": obj.source,
        "provider": obj.provider,
        "created_at": obj.created_at,
    }


def scene_json(db: Session, obj: Scene) -> dict:
    revision = db.get(Revision, obj.revision_id) if obj.revision_id else None
    owner = db.get(Project, obj.project_id)
    status = (
        "accepted" if obj.accepted_revision_id == obj.revision_id and obj.revision_id else "draft"
    )
    if owner and owner.restored_unverified and status == "accepted":
        status = "historical_unverified"
    return {
        "id": obj.id,
        "project_id": obj.project_id,
        "book_id": obj.book_id,
        "title": obj.title,
        "order": obj.order,
        "text": revision.text if revision else "",
        "document": (revision.document or text_doc(revision.text, revision.id))
        if revision
        else None,
        "revision_id": obj.revision_id,
        "accepted_revision_id": obj.accepted_revision_id,
        "status": status,
    }


def validation_json(obj: Validation) -> dict:
    return {
        "id": obj.id,
        "scene_id": obj.scene_id,
        "revision_id": obj.revision_id,
        "status": obj.status,
        "coverage": obj.coverage,
        "issues": obj.issues,
        "created_at": obj.created_at,
    }


def document_json(obj: PlanningDocument) -> dict:
    return {
        "id": obj.id,
        "project_id": obj.project_id,
        "kind": obj.kind,
        "title": obj.title,
        "content": obj.content,
        "sha256": obj.sha256,
        "origin": obj.origin,
        "parent_id": obj.parent_id,
        "approved_at": obj.approved_at,
        "created_at": obj.created_at,
    }


@router.get("/projects", response_model=list[ProjectView])
def list_projects(db: Session = Depends(get_db)):
    return [
        project_json(x)
        for x in db.scalars(select(Project).order_by(Project.created_at.desc())).all()
    ]


@router.post("/projects", response_model=ProjectView, status_code=201)
def create_project(body: ProjectCreate, db: Session = Depends(get_db)):
    obj = Project(
        title=body.title,
        description=body.description,
        wizard_config=body.wizard_config.model_dump(),
    )
    db.add(obj)
    db.flush()
    from .branches import main_branch

    main_branch(db, obj.id)
    db.commit()
    db.refresh(obj)
    return project_json(obj)


@router.get("/projects/{project_id}", response_model=ProjectView)
def get_project(project_id: str, db: Session = Depends(get_db)):
    return project_json(project(db, project_id))


@router.patch("/projects/{project_id}", response_model=ProjectView)
def update_project(project_id: str, body: ProjectUpdate, db: Session = Depends(get_db)):
    obj = project(db, project_id, True)
    for key, value in body.model_dump(exclude_unset=True).items():
        if value is not None:
            setattr(obj, key, value)
    db.commit()
    db.refresh(obj)
    return project_json(obj)


@router.post("/projects/{project_id}/archive", response_model=ProjectView)
def archive_project(project_id: str, db: Session = Depends(get_db)):
    obj = project(db, project_id, lock=True)
    if obj.status != "archived":
        from .archive_work import withdraw

        withdraw(db, project_id)
        obj.editorial_epoch += 1
    obj.status = "archived"
    db.commit()
    return project_json(obj)


@router.post("/projects/{project_id}/unarchive", response_model=ProjectView)
def unarchive_project(project_id: str, db: Session = Depends(get_db)):
    obj = project(db, project_id, lock=True)
    if obj.restored_unverified:
        from .archive_evidence import require_promotable
        require_promotable(db, project_id)
    obj.status = "active"
    db.commit()
    return project_json(obj)


@router.get("/projects/{project_id}/books", response_model=list[BookView])
def list_books(project_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    return [
        book_json(x)
        for x in db.scalars(
            select(Book).where(Book.project_id == project_id).order_by(Book.order, Book.id)
        ).all()
    ]


@router.post("/projects/{project_id}/books", response_model=BookView, status_code=201)
def create_book(project_id: str, body: BookCreate, db: Session = Depends(get_db)):
    project(db, project_id, True)
    obj = Book(project_id=project_id, **body.model_dump())
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return book_json(obj)


@router.get("/projects/{project_id}/books/{book_id}/scenes")
def list_scenes(project_id: str, book_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    book(db, project_id, book_id)
    return [
        scene_json(db, x)
        for x in db.scalars(
            select(Scene)
            .where(Scene.project_id == project_id, Scene.book_id == book_id)
            .order_by(Scene.order, Scene.id)
        ).all()
    ]


@router.post("/projects/{project_id}/books/{book_id}/scenes", status_code=201)
def create_scene(project_id: str, book_id: str, body: SceneCreate, db: Session = Depends(get_db)):
    project(db, project_id, True)
    book(db, project_id, book_id)
    from .branches import BranchHead, main_branch

    main = main_branch(db, project_id)
    obj = Scene(
        id=uid(), project_id=project_id, book_id=book_id, title=body.title, order=body.order
    )
    rev = Revision(
        id=uid(), scene_id=obj.id, text=body.text, sha256=digest(body.text), source="human"
    )
    if body.source_file_id:
        from .files import scoped_file

        ref = scoped_file(db, project_id, body.source_file_id)
        if ref.kind != "import_source":
            raise HTTPException(422, "Требуется исходный файл импорта")
        rev.source_file_id = ref.id
        rev.source = "import"
    obj.revision_id = rev.id
    db.add(obj)
    db.flush()
    db.add(rev)
    db.add(BranchHead(branch_id=main.id, scene_id=obj.id, draft_revision_id=rev.id))
    db.commit()
    return scene_json(db, obj)


@router.get("/projects/{project_id}/scenes/{scene_id}")
def get_scene(project_id: str, scene_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    return scene_json(db, scene(db, project_id, scene_id))


def save_revision(
    db: Session,
    obj: Scene,
    expected: str,
    text: str,
    source: str,
    title: str | None = None,
    provider: str | None = None,
    inherit_provider: bool = True,
    document: dict | None = None,
):
    parent = db.get(Revision, expected)
    rev = Revision(
        id=uid(),
        scene_id=obj.id,
        parent_id=expected,
        text=text,
        sha256=digest(text),
        source=source,
        provider=(parent.provider if parent else None) if inherit_provider else provider,
    )
    if document is not None:
        rev.document = validate_document(document, text)
    values = {"revision_id": rev.id}
    if title is not None:
        values["title"] = title
    result = db.execute(
        update(Scene)
        .where(
            Scene.id == obj.id, Scene.project_id == obj.project_id, Scene.revision_id == expected
        )
        .values(**values)
    )
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "STALE_REVISION")
    from .branches import BranchHead, main_branch

    main = main_branch(db, obj.project_id)
    head = db.get(BranchHead, (main.id, obj.id))
    if head is None:
        raise HTTPException(409, "Основная ветка не содержит сцену")
    head.draft_revision_id = rev.id
    db.add(rev)
    db.commit()
    db.refresh(obj)
    return scene_json(db, obj)


@router.put("/projects/{project_id}/scenes/{scene_id}")
def update_scene(project_id: str, scene_id: str, body: SceneUpdate, db: Session = Depends(get_db)):
    project(db, project_id, True)
    obj = scene(db, project_id, scene_id)
    parent = db.get(Revision, body.expected_revision_id)
    # An unchanged human PUT is not a new edit. Keep the existing revision and
    # its validation, but never suppress a provenance transition or a document
    # change. Restore and branch routes continue to create their own revisions.
    if (parent and parent.scene_id == scene_id and parent.source == "human"
        and parent.source_file_id is None and parent.text == body.text
        and parent.document == body.document
        and (body.title is None or body.title == obj.title)):
        if body.document is not None and validate_document(body.document, body.text) != parent.document:
            raise HTTPException(409, "Сохранённый документ ревизии повреждён")
        locked = db.scalar(select(Scene).where(Scene.id == scene_id, Scene.project_id == project_id)
                           .with_for_update().execution_options(populate_existing=True))
        if not locked or locked.revision_id != body.expected_revision_id:
            raise HTTPException(409, "STALE_REVISION")
        from .branches import BranchHead, main_branch
        main = main_branch(db, project_id)
        head = db.scalar(select(BranchHead).where(BranchHead.branch_id == main.id, BranchHead.scene_id == scene_id)
                         .with_for_update().execution_options(populate_existing=True))
        if not head or head.draft_revision_id != body.expected_revision_id:
            raise HTTPException(409, "STALE_REVISION")
        if parent.sha256 != digest(body.text):
            raise HTTPException(409, "Контрольная сумма исходной ревизии повреждена")
        if body.title is None or body.title == locked.title:
            result = scene_json(db, locked)
            db.commit()
            return result
        obj = locked
    return save_revision(
        db, obj, body.expected_revision_id, body.text, "human", body.title, document=body.document
    )


@router.get("/projects/{project_id}/scenes/{scene_id}/revisions", response_model=list[RevisionView])
def list_revisions(project_id: str, scene_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    scene(db, project_id, scene_id)
    return [
        revision_json(x)
        for x in db.scalars(
            select(Revision)
            .where(Revision.scene_id == scene_id)
            .order_by(Revision.created_at.desc())
        ).all()
    ]


@router.post("/projects/{project_id}/scenes/{scene_id}/restore")
def restore_revision(project_id: str, scene_id: str, body: Restore, db: Session = Depends(get_db)):
    project(db, project_id, True)
    obj = scene(db, project_id, scene_id)
    rev = db.get(Revision, body.revision_id)
    if rev is None or rev.scene_id != scene_id:
        raise HTTPException(404, "Ревизия не найдена")
    return save_revision(
        db,
        obj,
        body.expected_revision_id,
        rev.text,
        "restore",
        provider=rev.provider,
        inherit_provider=False,
        document=rev.document,
    )


@router.get("/projects/{project_id}/facts")
def list_facts(project_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    return [
        {
            "id": x.id,
            "project_id": x.project_id,
            "subject": x.subject,
            "predicate": x.predicate,
            "value": x.value,
            "source_type": x.source_type,
            "status": x.status,
            "modality": x.modality,
            "holder": x.holder,
            "basis_event_id": x.basis_event_id,
            "source_revision_id": x.source_revision_id,
            "quote": x.quote,
            "quote_sha256": x.quote_sha256,
            "start_offset": x.start_offset,
            "end_offset": x.end_offset,
        }
        for x in db.scalars(select(Fact).where(Fact.project_id == project_id)).all()
    ]


@router.post("/projects/{project_id}/facts", status_code=201)
def create_fact(project_id: str, body: FactCreate, db: Session = Depends(get_db)):
    project(db, project_id, True)
    if body.source_type != "author_declaration":
        raise HTTPException(422, "Недопустимый источник")
    obj = Fact(project_id=project_id, **body.model_dump())
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return {
        "id": obj.id,
        "project_id": obj.project_id,
        "subject": obj.subject,
        "predicate": obj.predicate,
        "value": obj.value,
        "source_type": obj.source_type,
        "status": obj.status,
    }


@router.get("/projects/{project_id}/documents")
def list_documents(project_id: str, kind: str | None = None, db: Session = Depends(get_db)):
    project(db, project_id)
    stmt = select(PlanningDocument).where(PlanningDocument.project_id == project_id)
    if kind:
        stmt = stmt.where(PlanningDocument.kind == kind)
    docs = db.scalars(stmt.order_by(PlanningDocument.created_at.desc())).all()
    legacy = {d.id for d in docs if d.origin == "unknown" and d.approved_at is None}
    known_ai = set()
    if legacy:
        from .jobs import Run
        runs = db.scalars(select(Run).where(Run.project_id == project_id)).all()
        known_ai = {step.get("document_id") for run in runs for step in (run.steps or [])
                    if isinstance(step, dict) and step.get("document_id") in legacy}
    return [{**document_json(doc), "origin": "ai_unverified" if doc.id in known_ai or (doc.origin == "ai" and not doc.review_evidence) else doc.origin} for doc in docs]


@router.post("/projects/{project_id}/documents", status_code=201)
def create_document(project_id: str, body: PlanningCreate, db: Session = Depends(get_db)):
    project(db, project_id, True)
    if body.kind not in ("plan", "style"):
        raise HTTPException(422, "Допустимы plan и style")
    if body.parent_id:
        parent = db.get(PlanningDocument, body.parent_id)
        if parent is None or parent.project_id != project_id or parent.kind != body.kind:
            raise HTTPException(404, "Исходный документ не найден")
    obj = PlanningDocument(
        project_id=project_id,
        kind=body.kind,
        title=body.title,
        content=body.content,
        sha256=digest(body.content),
        origin="manual",
        parent_id=body.parent_id,
    )
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return document_json(obj)


@router.post("/projects/{project_id}/documents/{document_id}/approve")
def approve_document(project_id: str, document_id: str, db: Session = Depends(get_db)):
    project(db, project_id, True, lock=True)
    obj = db.get(PlanningDocument, document_id)
    if obj is None or obj.project_id != project_id:
        raise HTTPException(404, "Документ не найден")
    if obj.approved_at is None:
        if obj.origin == "ai":
            from .planning import verify_document_review
            verify_document_review(db, obj)
        elif obj.origin == "unknown":
            from .jobs import Run
            old_runs = db.scalars(select(Run).where(Run.project_id == project_id)).all()
            if any(step.get("document_id") == obj.id for run in old_runs for step in (run.steps or []) if isinstance(step, dict)):
                raise HTTPException(409, "Документ создан ИИ без подтверждённой независимой проверки. Создайте новое предложение с проверкой.")
        obj.approved_at = now()
    db.commit()
    db.refresh(obj)
    return document_json(obj)


@router.post("/projects/{project_id}/scenes/{scene_id}/checks", status_code=201)
def check_scene(project_id: str, scene_id: str, db: Session = Depends(get_db)):
    project(db, project_id, True)
    obj = scene(db, project_id, scene_id)
    rev = db.get(Revision, obj.revision_id)
    if rev is None:
        raise HTTPException(409, "Ревизия отсутствует")
    empty = not rev.text.strip()
    issues = (
        [{"category": "MISSING_COVERAGE", "severity": "blocker", "description": "Текст сцены пуст"}]
        if empty
        else []
    )
    coverage = {
        "checked_characters": len(rev.text),
        "completed": ["nonempty_text"],
        "not_run": ["canon", "semantic", "style", "plan"],
        "reason": "Обязательные содержательные проверки ещё не выполнены",
    }
    report = Validation(
        project_id=project_id,
        scene_id=scene_id,
        revision_id=rev.id,
        status="FAIL" if empty else "INCONCLUSIVE",
        coverage=coverage,
        issues=issues,
    )
    db.add(report)
    db.commit()
    db.refresh(report)
    return validation_json(report)


@router.get("/projects/{project_id}/scenes/{scene_id}/checks")
def list_checks(project_id: str, scene_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    scene(db, project_id, scene_id)
    return [
        validation_json(x)
        for x in db.scalars(
            select(Validation)
            .where(Validation.project_id == project_id, Validation.scene_id == scene_id)
            .order_by(Validation.created_at.desc())
        ).all()
    ]


@router.post("/projects/{project_id}/scenes/{scene_id}/accept")
def accept_scene(project_id: str, scene_id: str, body: Accept, db: Session = Depends(get_db)):
    project(db, project_id, True)
    obj = scene(db, project_id, scene_id)
    from .extraction_decisions import latest_scene_decisions
    from .scoped_identity import require_links

    decisions = latest_scene_decisions(db, project_id, scene_id, obj.revision_id)
    report = db.get(Validation, body.check_id)
    if decisions and (not report or not report.coverage.get("identity_links")):
        raise HTTPException(409, "Принятие с авторскими решениями требует проверки связей")
    if (
        obj.revision_id != body.expected_revision_id
        or report is None
        or report.scene_id != scene_id
        or report.project_id != project_id
        or report.revision_id != obj.revision_id
    ):
        raise HTTPException(409, "STALE_VALIDATION")
    if (
        report.status != "PASS"
        or report.coverage.get("branch_id")
        or report.coverage.get("kind") != "final_validation"
        or report.coverage.get("not_run")
    ):
        raise HTTPException(409, "Обязательные проверки не завершены")
    from .review_triage import verified_warnings
    try:
        revision = db.get(Revision, report.revision_id)
        if not revision:
            raise ValueError("missing revision")
        warnings = verified_warnings(report.coverage, report.issues, revision.text)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise HTTPException(409, "Не подтверждён список предупреждений") from exc
    if warnings and not body.warnings_acknowledged:
        raise HTTPException(409, "Перед принятием рассмотрите предупреждения")
    require_current_scene_review_method(db, project_id, scene_id, report)
    if report.coverage.get("story_events"):
        # Verify the exact portable replay before changing any fact or head.
        from .portable_story_event import capture
        revision = db.get(Revision, report.revision_id)
        try:
            if not revision:
                raise ValueError("missing revision")
            capture(db, report, revision.text)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise HTTPException(409, "Не подтверждены переносимые доказательства сюжетного события") from exc
    from .lqe_independent import require_latest_for_acceptance
    require_latest_for_acceptance(db, project_id, scene_id, obj.revision_id, report.created_at)
    from .branches import BranchHead, CanonCommit, main_branch
    from .jobs import scene_context

    main = main_branch(db, project_id)
    if (
        main.canon_head_id != body.expected_canon_head_id
        or report.coverage.get("base_canon_head_id") != main.canon_head_id
    ):
        raise HTTPException(409, "STALE_VALIDATION")
    # Reacceptance currently builds a canon commit from new proposals only,
    # which can omit previously accepted facts. A fresh review remains valid;
    # applying it requires a separate canon-preserving workflow.
    if obj.accepted_revision_id == obj.revision_id:
        raise HTTPException(409, "Эта версия сцены уже принята. Повторное принятие пока недоступно; новая проверка не изменяет канон")
    current = scene_context(db, project_id, scene_id)
    if report.coverage.get("source_manifest_hash") != manifest_hash(current):
        raise HTTPException(409, "STALE_VALIDATION")
    if any(i.get("severity") in ("major", "blocker") for i in report.issues):
        raise HTTPException(409, "Остаются существенные замечания")
    allowed = set(report.coverage.get("canon_fact_ids", []))
    proposed = db.scalars(
        select(Fact).where(
            Fact.project_id == project_id,
            Fact.status == "proposal",
            Fact.source_revision_id == obj.revision_id,
            Fact.modality == "narrated_observation",
            Fact.id.in_(allowed),
        )
    ).all()
    if {f.id for f in proposed} != allowed:
        raise HTTPException(409, "Предложения канона требуют рассмотрения")

    from .temporal_facts import assert_no_temporal_conflicts, fact_identity_factory

    comparison_key, dedup_key, _ = fact_identity_factory(db, project_id)
    assert_no_temporal_conflicts(db, project_id, proposed)

    # Revision replacement cannot silently retain an effect which disappeared
    # from the scene. Require a reviewed canon change for removed/altered effects.
    carried = None
    if obj.accepted_revision_id and obj.accepted_revision_id != obj.revision_id:
        previous = db.scalars(
            select(Fact).where(
                Fact.project_id == project_id,
                Fact.status == "accepted",
                Fact.source_revision_id == obj.accepted_revision_id,
            )
        ).all()
        from .canon_fact_link import visible_carry_facts
        previous.extend(visible_carry_facts(db, project_id, main, [obj.accepted_revision_id]))
        remaining = {comparison_key(f) for f in proposed}
        if any(comparison_key(f) not in remaining for f in previous):
            raise HTTPException(
                409,
                "Изменённые или удалённые факты принятой сцены требуют отдельного изменения канона",
            )
        if previous:
            from .canon_fact_link import CanonFactLink, acceptance_facts
            try:
                # Create the narrow correspondence in the same transaction;
                # an acceptance failure must never leave a partial link.
                existing = db.scalar(select(CanonFactLink.id).where(
                    CanonFactLink.project_id == project_id, CanonFactLink.scene_id == scene_id,
                    CanonFactLink.before_revision_id == obj.accepted_revision_id,
                    CanonFactLink.after_revision_id == obj.revision_id,
                    CanonFactLink.after_report_id == report.id).limit(1))
                if not existing:
                    cursor, visited, source_commit = main.canon_head_id, set(), None
                    while cursor:
                        if cursor in visited:
                            raise ValueError('Повреждена история канона')
                        visited.add(cursor)
                        node = db.get(CanonCommit, cursor)
                        if not node or node.project_id != project_id or node.branch_id != main.id:
                            raise ValueError('Повреждена история канона')
                        if node.scene_id == scene_id:
                            source_commit = node
                            break
                        cursor = node.parent_id
                    if not source_commit or source_commit.revision_id != obj.accepted_revision_id:
                        raise ValueError('Не найдена исходная принятая ревизия')
                    from .semantic_diff_guard import record_checked_correspondence
                    record_checked_correspondence(db, project_id, scene_id, obj.accepted_revision_id,
                        obj.revision_id, source_commit.validation_id, report.id, commit=False)
                carried = acceptance_facts(db, project_id, scene_id,
                    db.get(Revision, obj.accepted_revision_id), revision, report, main,
                    [fact.id for fact in previous])
            except (ValueError, KeyError, TypeError, AttributeError, HTTPException) as exc:
                # The automatic link may already have been flushed; no caller
                # may observe it after a failed acceptance, even if it catches
                # this exception and keeps the session alive.
                db.rollback()
                raise HTTPException(409, "Принятые факты сохранены: перенос доказательств на новую ревизию пока не подтверждён") from exc
    unique = {}
    if carried is None:
        for fact in sorted(proposed, key=lambda f: f.id):
            if dedup_key(fact) in unique:
                fact.status = "superseded"
            else:
                unique[dedup_key(fact)] = fact
                fact.status = "accepted"
        proposed = list(unique.values())
    require_links(db, project_id, decisions, report.coverage, proposed)
    head = db.get(BranchHead, (main.id, scene_id))
    if head is None or head.draft_revision_id != obj.revision_id:
        raise HTTPException(409, "STALE_VALIDATION")
    head.accepted_revision_id = obj.revision_id
    obj.accepted_revision_id = obj.revision_id
    db.flush()
    heads = db.scalars(select(BranchHead).where(BranchHead.branch_id == main.id)).all()
    snapshot = {
        h.scene_id: {
            "draft_revision_id": h.draft_revision_id,
            "accepted_revision_id": h.accepted_revision_id,
        }
        for h in heads
    }
    if warnings:
        snapshot[scene_id]["acknowledged_warning_digest"] = manifest_hash(warnings)
    commit = CanonCommit(
        id=uid(),
        project_id=project_id,
        branch_id=main.id,
        parent_id=main.canon_head_id,
        scene_id=scene_id,
        revision_id=obj.revision_id,
        validation_id=report.id,
        snapshot=snapshot,
        fact_ids=[f.id for f in (carried[1] if carried is not None else proposed)],
    )
    db.add(commit)
    main.canon_head_id = commit.id
    from .revalidation import enqueue_snapshot_change
    enqueue_snapshot_change(db, project_id, "commit:" + commit.id, "canon_commit")
    db.commit()
    db.refresh(obj)
    return scene_json(db, obj)


@router.get("/projects/{project_id}/search")
def search(
    project_id: str, q: str = Query(min_length=1, max_length=200), db: Session = Depends(get_db)
):
    project(db, project_id)
    scenes = db.scalars(select(Scene).where(Scene.project_id == project_id)).all()
    needle = normalized(q).casefold()
    result = []
    for obj in scenes:
        rev = db.get(Revision, obj.revision_id) if obj.revision_id else None
        if rev and needle in normalized(rev.text).casefold():
            result.append(scene_json(db, obj))
    return result


@router.post("/demo/seed", status_code=201)
def create_demo(db: Session = Depends(get_db)):
    import os

    if os.getenv("BOOKFACTORY_DEMO_ENABLED", "false").lower() not in ("true", "1"):
        raise HTTPException(403, "Демонстрационные данные отключены")
    from .seed import load_fixture, seed_demo

    try:
        ids = seed_demo(db, load_fixture())
        db.commit()
    except (OSError, ValueError) as exc:
        db.rollback()
        raise HTTPException(503, "Демонстрационные данные недоступны") from exc
    return {
        "project_ids": ids,
        "notice": "Демонстрационные тексты являются черновиками; автоматическая литературная проверка не выполнялась.",
    }


def scoped_revision(db, project_id, obj, branch_id=None):
    if branch_id is None:
        return obj.revision_id
    from .branches import BranchHead, get_branch

    branch = get_branch(db, project_id, branch_id, writable=True)
    head = db.get(BranchHead, (branch.id, obj.id))
    if head is None or not head.draft_revision_id:
        raise HTTPException(409, "Сцена отсутствует в снимке ветки")
    return head.draft_revision_id


def build_scene_context(
    db: Session, project_id: str, scene_id: str, branch_id: str | None = None, *, revision_override: str | None = None
) -> dict:
    """Return scoped source text and accepted facts; unapproved proposals are not canon."""
    obj = scene(db, project_id, scene_id)
    proj = project(db, project_id, True)
    rev_id = revision_override if revision_override is not None else scoped_revision(db, project_id, obj, branch_id)
    rev = db.get(Revision, rev_id) if rev_id else None
    if rev is None or rev.scene_id != scene_id:
        raise HTTPException(409, "Ревизия отсутствует")
    from .context_facts import visible_facts

    facts = [] if proj.restored_unverified else visible_facts(db, project_id, scene_id, branch_id)
    style = db.scalar(
        select(PlanningDocument)
        .where(
            PlanningDocument.project_id == project_id,
            PlanningDocument.kind == "style",
            PlanningDocument.approved_at.is_not(None),
        )
        .order_by(PlanningDocument.approved_at.desc())
    )
    scope = {"editorial_epoch": proj.editorial_epoch} if proj.editorial_epoch else {}
    if branch_id:
        from .branches import get_branch

        branch = get_branch(db, project_id, branch_id, writable=True)
        if not branch.is_main:
            scope.update(branch_id=branch.id, base_canon_head_id=branch.canon_head_id)
    return {
        **scope,
        "project_id": project_id,
        "project_title": proj.title,
        "project_description": proj.description,
        "wizard_config": proj.wizard_config,
        "scene_id": scene_id,
        "scene_revision_id": rev.id,
        "scene_title": obj.title,
        "text": rev.text,
        "provider": rev.provider,
        "canon": facts,
        "plan": None,
        "style": document_json(style) if style else None,
        "limitations": ["Канон восстановленного проекта ещё не подтверждён"]
        if proj.restored_unverified
        else [],
    }


def save_ai_draft(
    db: Session,
    project_id: str,
    scene_id: str,
    expected_revision_id: str,
    text: str,
    provider: str | None,
    branch_id: str | None = None,
    *, revision_source: str = "ai", document: dict | None = None,
) -> str:
    """Store a draft in the caller's transaction; accepted head stays unchanged."""
    project(db, project_id, True)
    obj = scene(db, project_id, scene_id)
    revision = Revision(
        id=uid(),
        scene_id=scene_id,
        parent_id=expected_revision_id,
        text=text,
        sha256=digest(text),
        source=revision_source,
        document=validate_document(document, text) if document else None,
        provider=provider,
    )
    if branch_id:
        from .branches import BranchHead, get_branch

        branch = get_branch(db, project_id, branch_id, writable=True)
        if not branch.is_main:
            result = db.execute(
                update(BranchHead)
                .where(
                    BranchHead.branch_id == branch.id,
                    BranchHead.scene_id == scene_id,
                    BranchHead.draft_revision_id == expected_revision_id,
                )
                .values(draft_revision_id=revision.id)
            )
            if result.rowcount != 1:
                raise HTTPException(409, "STALE_REVISION")
            db.add(revision)
            db.flush()
            return revision.id
    result = db.execute(
        update(Scene)
        .where(
            Scene.id == scene_id,
            Scene.project_id == project_id,
            Scene.revision_id == expected_revision_id,
        )
        .values(revision_id=revision.id)
    )
    if result.rowcount != 1:
        raise HTTPException(409, "STALE_REVISION")
    from .branches import BranchHead, main_branch

    main = main_branch(db, project_id)
    head = db.get(BranchHead, (main.id, scene_id))
    if head is None:
        raise HTTPException(409, "Основная ветка не содержит сцену")
    head.draft_revision_id = revision.id
    db.add(revision)
    db.flush()
    return revision.id


def save_alternate(db, project_id, scene_id, expected_revision_id, text, provider, branch_id=None):
    """Keep the completed AI alternative accessible without moving either head."""
    project(db, project_id, True)
    obj = scene(db, project_id, scene_id)
    old = db.get(Revision, expected_revision_id)
    if (
        not old
        or old.scene_id != scene_id
        or scoped_revision(db, project_id, obj, branch_id) == expected_revision_id
    ):
        return None
    revision = Revision(
        id=uid(),
        scene_id=scene_id,
        parent_id=expected_revision_id,
        text=text,
        sha256=digest(text),
        source="ai_variant",
        provider=provider,
    )
    db.add(revision)
    db.flush()
    return revision.id


def save_ai_review(
    db: Session,
    project_id: str,
    scene_id: str,
    revision_id: str,
    role: str,
    report: dict,
    branch_id: str | None = None,
) -> str:
    """Persist a review without treating model output as verified canon or final acceptance."""
    project(db, project_id, True)
    obj = scene(db, project_id, scene_id)
    revision = db.get(Revision, revision_id)
    if not revision or revision.scene_id != scene_id:
        raise HTTPException(404, "Ревизия не найдена")
    if scoped_revision(db, project_id, obj, branch_id) != revision_id:
        raise HTTPException(409, "STALE_VALIDATION")
    findings = report.get("findings", [])
    if not isinstance(findings, list):
        raise HTTPException(422, "Некорректный отчёт")
    issues = []
    for finding in findings:
        if not isinstance(finding, dict):
            raise HTTPException(422, "Некорректное замечание")
        quote = finding.get("quote", "")
        verified = bool(quote and quote in revision.text)
        issues.append(
            {**finding, "evidence_status": "verified_quote" if verified else "INVALID_EVIDENCE"}
        )
    validation = Validation(
        id=uid(),
        project_id=project_id,
        scene_id=scene_id,
        revision_id=revision_id,
        status="INCONCLUSIVE",
        issues=issues,
        coverage={
            "role": role,
            "branch_id": branch_id,
            "summary": str(report.get("summary", "")),
            "reason": "Обязательные стадии и проверка evidence не завершены",
        },
    )
    db.add(validation)
    db.flush()
    return validation.id


def save_ai_extractions(
    db: Session,
    project_id: str,
    scene_id: str,
    revision_id: str,
    proposals: list[dict],
    branch_id: str | None = None,
    *,
    visible_basis_event_ids: frozenset[str] | None = None,
) -> dict:
    """Store separately scoped, quote-backed proposals, never accepted canon."""
    project(db, project_id, True)
    obj = scene(db, project_id, scene_id)
    revision = db.get(Revision, revision_id)
    if not revision or revision.scene_id != scene_id:
        raise HTTPException(404, "Ревизия не найдена")
    if scoped_revision(db, project_id, obj, branch_id) != revision_id:
        raise HTTPException(409, "STALE_VALIDATION")
    if not isinstance(proposals, list) or len(proposals) > 5000:
        raise HTTPException(422, "Некорректный список извлечений")
    allowed = {
        "author_declaration",
        "narrated_observation",
        "character_statement",
        "inference",
        "uncertain_memory",
        "hypothetical",
        "belief",
        "dialogue",
        "plan",
    }
    saved = []
    rejected = []
    for index, item in enumerate(proposals):
        if not isinstance(item, dict):
            rejected.append({"index": index, "reason": "INVALID_PROPOSAL"})
            continue
        subject, predicate, value, quote = (
            item.get(k) for k in ("subject", "predicate", "value", "quote")
        )
        modality = item.get("modality", "narrated_observation")
        holder, basis_event_id = item.get("holder"), item.get("basis_event_id")
        if (
            not all(isinstance(v, str) and v.strip() for v in (subject, predicate, value, quote))
            or len(subject) > 300
            or len(predicate) > 300
            or modality not in allowed
        ):
            rejected.append({"index": index, "reason": "INVALID_PROPOSAL"})
            continue
        if (
            holder is not None
            and (not isinstance(holder, str) or not holder.strip() or len(holder) > 300)
        ) or (
            basis_event_id is not None
            and (
                not isinstance(basis_event_id, str)
                or not basis_event_id.strip()
                or len(basis_event_id) > 36
            )
        ):
            rejected.append({"index": index, "reason": "INVALID_KNOWLEDGE_PROVENANCE"})
            continue
        if basis_event_id:
            from .semantic import WorldEvent

            basis = db.get(WorldEvent, basis_event_id)
            if (not basis or basis.project_id != project_id
                or visible_basis_event_ids is not None and basis_event_id not in visible_basis_event_ids):
                rejected.append({"index": index, "reason": "UNKNOWN_KNOWLEDGE_SOURCE"})
                continue
        start = revision.text.find(quote)
        if start < 0 or revision.text.find(quote, start + 1) >= 0:
            rejected.append({"index": index, "reason": "INVALID_OR_AMBIGUOUS_EVIDENCE"})
            continue
        fact = Fact(
            id=uid(),
            project_id=project_id,
            subject=subject,
            predicate=predicate,
            value=value,
            source_type="model_extraction",
            status="proposal",
            source_revision_id=revision_id,
            quote=quote,
            quote_sha256=hashlib.sha256(quote.encode("utf-8")).hexdigest(),
            start_offset=start,
            end_offset=start + len(quote),
            modality=modality,
            holder=holder,
            basis_event_id=basis_event_id,
        )
        db.add(fact)
        saved.append(fact.id)
    db.flush()
    return {
        "ids": saved,
        "rejected": rejected,
        "status": "INCONCLUSIVE" if rejected else "PROPOSED",
    }


def require_current_scene_review_method(db, project_id, scene_id, report, *, require_span=False):
    """A marker alone or an archive without original calls is not provenance."""
    from .jobs import Run, valid_reused_extraction
    from .lqe_independent import model_name
    if (report.coverage.get("independent_review") != "PASS"
        or report.coverage.get("scene_review_method") != "two-actual-reviewers-v1"):
        raise HTTPException(409, "Для принятия нужна новая независимая проверка другой моделью")
    runs = db.scalars(select(Run).where(Run.project_id == project_id, Run.scene_id == scene_id)).all()
    matches = [(run, step) for run in runs for step in (run.steps or [])
               if isinstance(step, dict) and step.get("role") == "final_validate"
               and isinstance(step.get("output"), dict) and step["output"].get("id") == report.id]
    if len(matches) != 1:
        raise HTTPException(409, "Для принятия нужна новая независимая проверка другой моделью")
    run, step = matches[0]
    output = step["output"]
    if (step.get("status") != "PASS" or output.get("status") != "PASS"
        or output.get("scene_id") != scene_id or output.get("revision_id") != report.revision_id or output.get("coverage") != report.coverage
        or output.get("issues") != report.issues or not isinstance(run.source, dict)
        or run.kind not in {"write", "review"} or run.source.get("scene_revision_id") != report.revision_id):
        raise HTTPException(409, "Повреждено происхождение итоговой проверки")
    wanted = manifest_hash(run.source)
    if report.coverage.get("source_manifest_hash") != wanted:
        raise HTTPException(409, "Повреждено происхождение итоговой проверки")
    selected = {}
    from .review_reuse import valid_materialized
    for role in ("extractor", "continuity_reviewer", "style_reviewer"):
        candidates = [s for s in run.steps if isinstance(s, dict) and s.get("role") == role
                      and s.get("target_revision_id") == report.revision_id
                      and ((s.get("status") == "succeeded" and s.get("source_manifest_hash") == wanted)
                           or (role == "extractor" and s.get("status") == "reused"
                               and valid_reused_extraction(db, run, s))
                           or (role in {"continuity_reviewer", "style_reviewer"} and s.get("status") == "reused"
                               and valid_materialized(db, run, role, s)))]
        if not candidates:
            raise HTTPException(409, "Не подтверждены исходные вызовы проверки")
        selected[role] = candidates[-1]
    rev = db.get(Revision, report.revision_id)
    if (not rev or rev.scene_id != scene_id or not independent_scene_review(db, run, rev, selected, run.steps)
        or not all(model_name(selected[r].get("actual_model")) for r in selected)):
        raise HTTPException(409, "Не подтверждена независимость фактических моделей")
    if run.routing.get("triage_method") == "triage-v1":
        from .review_triage import reviewer_issues_match
        if not reviewer_issues_match(report.issues, selected, rev.text):
            raise HTTPException(409, "Не подтверждено происхождение замечаний проверяющих")
    from .extraction_quotes import verify as verify_selected_quotes, verify_input
    extractor_step = selected["extractor"]
    extractor_run = db.get(Run, extractor_step.get("origin_run_id")) if extractor_step.get("status") == "reused" else run
    if (not verify_selected_quotes(rev.text, extractor_step)
        or not extractor_run or not verify_input(extractor_run, extractor_step)):
        raise HTTPException(409, "Не подтверждено происхождение выбранных цитат")
    from .anchor_review import assess as assess_anchors
    try:
        anchor_incomplete, anchor_issues = assess_anchors(
            run.source.get("accepted_scene_anchor_evidence", []), selected, rev.text, "PASS"
        )
    except (AttributeError, TypeError, ValueError):
        raise HTTPException(409, "Не подтверждена проверка привязок")
    if anchor_incomplete or anchor_issues:
        raise HTTPException(409, "Не подтверждена полная проверка привязок")
    verify_reviewed_proposals(db, project_id, rev, selected["extractor"], report.coverage.get("canon_fact_ids"))
    story_quotes = verify_story_events(db, project_id, report, run, selected)
    from .fact_span_coverage import METHOD, assess, manifest
    method = run.routing.get("extraction_span_method")
    span_summary = report.coverage.get("extraction_span_coverage")
    if require_span or method or span_summary:
        if method != METHOD or not isinstance(span_summary, dict):
            raise HTTPException(409, "Не подтверждена проверка полноты извлечения")
        try:
            incomplete, omissions, current_summary = assess(
                rev.text, selected["extractor"].get("output", {}).get("facts", []),
                selected, manifest(rev.text), story_quotes,
            )
        except (TypeError, ValueError):
            raise HTTPException(409, "Не подтверждена проверка полноты извлечения")
        if span_summary != current_summary:
            raise HTTPException(409, "Не подтверждена проверка полноты извлечения")
        if incomplete or omissions:
            policy_values = (
                (run.routing.get("configuration") or {}).get("policies", {}).get("values", {})
                if isinstance(run.routing, dict)
                else {}
            )
            sparse_autopilot = bool(
                isinstance(policy_values, dict)
                and policy_values.get("mode") == "autopilot"
                and policy_values.get("lqe_allow_sparse_canon")
                and policy_values.get("autopilot_ignore_minor_warnings")
            )
            continuity_out = selected["continuity_reviewer"].get("output", {})
            plan_ok = (continuity_out.get("plan_compliance") or {}).get("status") == "PASS"
            cov_ok = (continuity_out.get("extraction_coverage") or {}).get("status") == "PASS"
            has_facts = bool(selected["extractor"].get("output", {}).get("facts"))
            expected_deferred = []
            if not cov_ok and has_facts:
                expected_deferred.append({"code": "independent_extraction_coverage"})
            expected_deferred.extend({"code": code} for code in sorted(set(incomplete)))
            expected_deferred.extend(omissions)
            if not (
                sparse_autopilot
                and plan_ok
                and (cov_ok or has_facts)
                and report.coverage.get("sparse_autopilot_proposals") is True
                and (report.coverage.get("deferred_span_notes") or []) == expected_deferred
            ):
                raise HTTPException(409, "Не подтверждена проверка полноты извлечения")
    if require_span:
        from .decision_review import decision_review_provenance

        if not decision_review_provenance(run.source, run.steps, selected, run.id, report.coverage):
            raise HTTPException(409, "Не подтверждена независимая проверка исправленных фактов")


def verify_story_events(db, project_id, report, run, selected):
    from .semantic import Entity
    from .story_event_review import PREDICATE, assess_story_event

    allowed = report.coverage.get("canon_fact_ids", [])
    facts = db.scalars(select(Fact).where(Fact.project_id == project_id, Fact.id.in_(allowed))).all()
    facts = [fact for fact in facts if fact.predicate.strip().casefold() == PREDICATE]
    saved = report.coverage.get("story_events", [])
    if not facts and not saved:
        return []
    if (not isinstance(saved, list) or len(saved) != len(facts)
        or report.coverage.get("story_event_run_id") != run.id):
        raise HTTPException(409, "Не подтверждено происхождение сюжетных событий")
    frame = run.source.get("world", {}).get("frame")
    by_fact = {item.get("fact_id"): item for item in saved if isinstance(item, dict)}
    if len(by_fact) != len(saved):
        raise HTTPException(409, "Повтор доказательств сюжетного события")
    quotes = []
    for fact in facts:
        evidence = by_fact.get(fact.id) or {}
        actor = db.get(Entity, evidence.get("actor_id"))
        if not actor:
            raise HTTPException(409, "Не подтверждён участник сюжетного события")
        missing, issues, current = assess_story_event(fact, actor, frame, run.source, selected, run)
        if missing or issues or current != evidence:
            raise HTTPException(409, "Повреждено подтверждение сюжетного события")
        quotes.append(fact.quote)
    return quotes


def verify_reviewed_proposals(db, project_id, revision, extractor, allowed):
    """Reconstruct the extraction to prevent substitution after review."""
    if not isinstance(extractor, dict):
        raise HTTPException(409, "Не подтверждены проверенные предложения")
    data = extractor.get("extraction")
    result = extractor.get("output")
    if not isinstance(data, dict) or not isinstance(result, dict):
        raise HTTPException(409, "Не подтверждены проверенные предложения")
    ids = data.get("ids")
    output = result.get("facts")
    if (not isinstance(allowed, list) or not isinstance(ids, list)
        or not isinstance(output, list) or data.get("rejected")
        or any(not isinstance(x, str) or not x for x in ids + allowed)
        or len(ids) != len(output) or len(set(ids)) != len(ids)
        or len(set(allowed)) != len(allowed) or not set(allowed).issubset(ids)):
        raise HTTPException(409, "Не подтверждены проверенные предложения")
    for identifier, item in zip(ids, output):
        fact = db.get(Fact, identifier)
        if (not fact or fact.project_id != project_id or fact.source_revision_id != revision.id
            or not isinstance(item, dict)
            or any(item.get(k) != getattr(fact, k) for k in (
                "subject", "predicate", "value", "quote", "modality", "holder", "basis_event_id"))
            or not fact.quote or fact.quote_sha256 != digest(fact.quote)
            or type(fact.start_offset) is not int or type(fact.end_offset) is not int
            or fact.start_offset < 0 or fact.end_offset != fact.start_offset + len(fact.quote)
            or revision.text[fact.start_offset:fact.end_offset] != fact.quote
            or revision.text.count(fact.quote) != 1):
            raise HTTPException(409, "Проверенное предложение изменилось")


def independent_scene_review(db, run, revision, selected, steps):
    """Require two distinct actual reviewers and independence from each producer."""
    from .jobs import Run

    reviewers = []
    for role in ("continuity_reviewer", "style_reviewer"):
        step = selected.get(role) or {}
        if step.get('status') == 'reused':
            from .review_reuse import reviewer_identity
            reviewer = reviewer_identity(db, run, role, step)
        else:
            reviewer = scene_step_identity(run, role, step)
        if not reviewer:
            return False
        reviewers.append(reviewer)
    raw_producer = selected.get("extractor") or {}
    producer_run = db.get(Run, raw_producer.get("origin_run_id")) if raw_producer.get("status") == "reused" else run
    producer = scene_step_identity(producer_run, "extractor", raw_producer)
    if not producer:
        return False
    if not distinct_scene_reviewers(*reviewers):
        return False
    if not any(distinct_scene_reviewers(producer, reviewer) for reviewer in reviewers):
        return False
    from .lqe_edits import unsafe_legacy_revision
    if revision.source in {"ai", "reviewed_edit"} and unsafe_legacy_revision(db, run.project_id, run.scene_id, revision.id):
        return False
    if revision.source != "ai":
        return True
    # The writer records the exact resulting revision. Edits record that revision
    # on the comparison step, with the producing editor immediately beforehand.
    runs = [run, *db.scalars(select(Run).where(Run.project_id == run.project_id, Run.scene_id == run.scene_id)).all()]
    candidates = [
        author for candidate in runs
        for author in revision_author_calls(candidate, revision.id, steps if candidate is run else None)
    ]
    return bool(candidates and all(candidate and any(distinct_scene_reviewers(candidate, reviewer) for reviewer in reviewers)
                                   for candidate in candidates))


def revision_author_calls(run, revision_id, steps=None):
    steps = (run.steps or []) if steps is None else steps
    editor = None
    for step in steps:
        if not isinstance(step, dict):
            continue
        role = step.get("role")
        if role == "editor" and step.get("status") == "succeeded":
            editor = step
        if step.get("result_revision_id") != revision_id:
            continue
        if role == "writer":
            yield scene_step_identity(run, role, step)
        elif role in {"regression_previous", "regression_original"} and editor:
            yield scene_step_identity(run, "editor", editor)


def scene_step_identity(run, role, step):
    """Verify the actual call against its own frozen route, including fallback."""
    from .lqe_independent import model_name
    if run is None or not isinstance(step, dict):
        return None
    if step.get("status") != "succeeded" and not (role == "extractor" and step.get("status") == "reused"):
        return None
    routing = getattr(run, "routing", None)
    if not isinstance(routing, dict):
        return None
    bindings = routing.get("bindings", {})
    route = bindings.get(role) if isinstance(bindings, dict) else None
    if not isinstance(route, dict):
        return None
    index = step.get("fallback_index")
    choices = route.get("fallbacks") or []
    if index is not None:
        if type(index) is not int or not isinstance(choices, list) or index < 0 or index >= len(choices):
            return None
        route = choices[index]
    if (step.get("transport") != "provider" or not isinstance(route, dict) or not route.get("provider") or not route.get("model")
        or step.get("provider") != route.get("provider") or step.get("model") != route.get("model")
        or not model_name(step.get("actual_model"))):
        return None
    result = dict(step)
    if route.get("resolved_model"):
        if model_name(route["resolved_model"]) != model_name(step.get("actual_model")):
            return None
        result["resolved_model"] = route["resolved_model"]
    return result


def distinct_scene_reviewers(first, second):
    from .planning import different_models
    from .lqe_independent import model_name
    first_name, second_name = model_name(first.get("actual_model")), model_name(second.get("actual_model"))
    def known_names(step):
        return {model_name(step.get(k)) for k in ("actual_model", "model", "resolved_model")} - {""}
    return bool(first.get("transport") == second.get("transport") == "provider"
                and first_name and second_name and different_models(first, second)
                and not (known_names(first) & known_names(second)))


def final_validate(
    db: Session, project_id: str, scene_id: str, revision_id: str, source: dict, steps: list[dict], run=None
) -> dict:
    """Record exact coverage; incomplete formal checks cannot yield an accepting PASS."""
    from .branches import main_branch
    from .jobs import scene_context, valid_reused_extraction, relevant_extraction_decisions
    from .semantic import Entity, WorldEvent, project_state, entity_index, entity_name_key
    from .formal_rules import evaluate_rules, known_health_conflict

    project(db, project_id, True)
    obj = scene(db, project_id, scene_id)
    rev = db.get(Revision, revision_id)
    if not rev or rev.scene_id != scene_id:
        raise HTTPException(404, "Ревизия не найдена")
    branch_id = source.get("branch_id")
    current = (
        scene_context(db, project_id, scene_id, branch_id)
        if branch_id
        else scene_context(db, project_id, scene_id)
    )
    wanted_hash = manifest_hash(source)
    issues = []
    incomplete = []
    covered = []
    stale = current["scene_revision_id"] != revision_id or manifest_hash(current) != wanted_hash
    if not source.get("plan") or not source.get("style"):
        incomplete.append("approved_plan_and_style")
    scoped = source.get("world", {}).get("frame")
    from .assertion_anchors import AssertionTimeAnchor, assertion_fingerprint

    has_scene_anchors = bool(db.scalar(select(AssertionTimeAnchor.id).where(
        AssertionTimeAnchor.project_id == project_id,
        AssertionTimeAnchor.scene_id == scene_id,
        AssertionTimeAnchor.revision_id == revision_id,
    ).limit(1)))
    if branch_id and has_scene_anchors:
        incomplete.append("branch_time_anchor_scope")
    roles = ("extractor", "continuity_reviewer", "style_reviewer")
    selected = {}
    from .review_reuse import valid_materialized
    for role in roles:
        candidates = [
            s
            for s in steps
            if s.get("role") == role
            and s.get("target_revision_id") == revision_id
            and (
                (s.get("status") == "succeeded" and s.get("source_manifest_hash") == wanted_hash)
                or (
                    role == "extractor" and s.get("status") == "reused" and run is not None
                    and valid_reused_extraction(db, run, s)
                )
                or (
                    role in {"continuity_reviewer", "style_reviewer"} and s.get("status") == "reused" and run is not None
                    and valid_materialized(db, run, role, s)
                )
            )
        ]
        if not candidates:
            incomplete.append(role)
            continue
        selected[role] = candidates[-1]
        covered.append(role)
    independent_review = None
    if run is not None:
        independent_review = "PASS" if independent_scene_review(db, run, rev, selected, steps) else "INCONCLUSIVE"
        if independent_review != "PASS":
            incomplete.append("independent_review")
    prior_anchors = source.get("accepted_scene_anchor_evidence", [])
    if prior_anchors:
        # Context alone is not evidence that either model read it. Both actual,
        # distinct reviewers must assess each exact version-bound anchor.
        from .anchor_review import assess
        anchor_incomplete, anchor_issues = assess(prior_anchors, selected, rev.text, independent_review)
        incomplete.extend(anchor_incomplete)
        issues.extend(anchor_issues)
    extracted = selected.get("extractor", {})
    evidence = extracted.get("extraction", {})
    all_decisions = source.get("extraction_decisions", [])
    approved_decision_ids, decision_proposals, applicable = [], [], []
    if all_decisions:
        from .decision_review import effective_proposals

        applicable = relevant_extraction_decisions(source, steps, run.id) if run is not None else []
        if run is None or len(applicable) != len(all_decisions):
            incomplete.append("decision_scope_unresolved")
        approved_decision_ids, decision_proposals, review_incomplete, review_issues = effective_proposals(
            db, project_id, rev, applicable, selected
        )
        incomplete.extend(review_incomplete)
        issues.extend(review_issues)
        if any(d.get("kind") != "resolve_entity" for d in all_decisions):
            incomplete.append("decision_canon_not_supported")
    if extracted and (
        evidence.get("rejected")
        or len(evidence.get("ids", [])) != len(extracted.get("output", {}).get("facts", []))
    ):
        incomplete.append("extraction_evidence")
    for role in ("continuity_reviewer", "style_reviewer"):
        record = selected.get(role)
        if not record:
            continue
        for finding in record.get("output", {}).get("findings", []):
            quote = finding.get("quote", "")
            position = rev.text.find(quote) if quote else -1
            valid = position >= 0 and rev.text.find(quote, position + 1) < 0
            if not valid:
                incomplete.append(role + "_evidence")
            issues.append(
                {**finding, "evidence_status": "verified_quote" if valid else "INVALID_EVIDENCE",
                 **({"reviewer_role": role} if run is not None and run.routing.get("triage_method") == "triage-v1" else {})}
            )
    continuity = selected.get("continuity_reviewer", {}).get("output", {})
    for protected in source.get("protected", []):
        quote = protected.get("quote", "")
        if (
            not quote
            or rev.text.count(quote) != 1
            or hashlib.sha256(quote.encode("utf-8")).hexdigest() != protected.get("sha256")
        ):
            issues.append(
                {
                    "category": "PROTECTED_SPAN",
                    "severity": "blocker",
                    "description": "Защищённый фрагмент изменён или неоднозначен",
                }
            )
    plan = continuity.get("plan_compliance", {})
    if (
        plan.get("status") != "PASS"
        or not plan.get("reason")
        or not plan.get("quote")
        or rev.text.count(plan.get("quote", "")) != 1
    ):
        incomplete.append("scene_contract")
    policy_values = (
        (run.routing.get("configuration") or {}).get("policies", {}).get("values", {})
        if run is not None and isinstance(run.routing, dict)
        else {}
    )
    sparse_autopilot = bool(
        isinstance(policy_values, dict)
        and policy_values.get("mode") == "autopilot"
        and policy_values.get("lqe_allow_sparse_canon")
        and policy_values.get("autopilot_ignore_minor_warnings")
    )
    deferred_span_notes = []
    has_extracted_facts = bool(extracted and extracted.get("output", {}).get("facts"))
    extraction_coverage = continuity.get("extraction_coverage", {})
    if extraction_coverage.get("status") != "PASS" or not extraction_coverage.get("reason"):
        if sparse_autopilot and plan.get("status") == "PASS" and has_extracted_facts:
            deferred_span_notes.append({"code": "independent_extraction_coverage"})
        else:
            incomplete.append("independent_extraction_coverage")
    entities = db.scalars(select(Entity).where(Entity.project_id == project_id)).all()
    events = db.scalars(select(WorldEvent).where(WorldEvent.project_id == project_id)).all()
    verified_decision_proposals, verified_decision_events = [], []
    if decision_proposals:
        from .decision_review import formal_event_checks, formal_proposal_checks

        verified_decision_proposals, formal_incomplete, formal_issues = formal_proposal_checks(
            db, project_id, [p for p in decision_proposals if p["kind"] != "resolve_entity"],
            scoped, entities, events
        )
        incomplete.extend(formal_incomplete)
        issues.extend(formal_issues)
        verified_decision_events, event_incomplete = formal_event_checks(
            decision_proposals, scoped, entities, events, project_id=project_id, revision=rev
        )
        incomplete.extend(event_incomplete)
    # Uncompiled rules are never silently treated as satisfied, including empty scenes.
    _, rule_incomplete = evaluate_rules(
        entities,
        events,
        "",
        "",
        "",
        scoped.get("at") if scoped else None,
        scoped.get("layer", "reality") if scoped else "reality",
    )
    incomplete.extend(rule_incomplete)
    entity_names = entity_index(entities)
    accepted_candidates = []
    blocked_facts = []
    deferred_proposals = []
    existing_accepted_keys = set()
    seen_story_keys = set()
    story_dedup_key = None
    if sparse_autopilot:
        from .temporal_facts import fact_identity_factory

        _, story_dedup_key, _ = fact_identity_factory(db, project_id)
        existing_accepted_keys = {
            story_dedup_key(item)
            for item in db.scalars(
                select(Fact).where(Fact.project_id == project_id, Fact.status == "accepted")
            ).all()
        }

    def defer_proposal(fact, reason):
        deferred_proposals.append(
            {
                "fact_id": fact.id,
                "subject": fact.subject,
                "predicate": fact.predicate,
                "quote": fact.quote,
                "reason": reason,
            }
        )

    def blocked(fact, reason):
        # Diagnostics refer only to the immutable extracted evidence; they do
        # not change the proposal, review outcome, or canon.
        blocked_facts.append({"fact_id": fact.id, "subject": fact.subject,
                              "predicate": fact.predicate, "quote": fact.quote,
                              "reason": reason})
    candidate_ids = evidence.get("ids", []) if extracted else []
    proposals = {
        f.id: f
        for f in db.scalars(
            select(Fact).where(Fact.project_id == project_id, Fact.id.in_(candidate_ids))
        ).all()
    }
    if len(set(candidate_ids)) != len(candidate_ids) or len(proposals) != len(candidate_ids):
        incomplete.append("extraction_evidence")
    extracted_facts = extracted.get("output", {}).get("facts", [])
    from .story_event_review import PREDICATE as story_event, assess_story_event

    story_events = []
    expected_story_events = sorted((f.subject, f.quote or "", f.value) for f in proposals.values()
                                   if f.predicate.strip().casefold() == story_event)
    if len(set(expected_story_events)) != len(expected_story_events):
        if not sparse_autopilot:
            incomplete.append("duplicate_story_event")
    for role in ("continuity_reviewer", "style_reviewer"):
        rows = selected.get(role, {}).get("output", {}).get("story_event_assessments", [])
        if (not isinstance(rows, list) or any(not isinstance(row, dict) or
            any(not isinstance(row.get(k), str) for k in ("subject", "quote", "value")) for row in rows)
            or sorted((row["subject"], row["quote"], row["value"]) for row in rows) != expected_story_events):
            if not sparse_autopilot:
                incomplete.append(role + "_story_event_coverage")
    for fact in proposals.values():
        if fact.predicate.strip().casefold() != story_event:
            continue
        frozen_world = run.routing.get("story_event_world_snapshot") if run else None
        if not isinstance(frozen_world, dict) or manifest_hash(frozen_world) != source.get("world", {}).get("source_hash"):
            if sparse_autopilot:
                defer_proposal(fact, "story_event_world_snapshot")
            else:
                incomplete.append("story_event_world_snapshot")
                blocked(fact, "story_event_world_snapshot")
            continue
        subjects = list(entity_names.get(entity_name_key(fact.subject), {}).values())
        if (len(subjects) != 1 or not scoped or scoped.get("at") is None
            or scoped.get("reading_order") is None or has_scene_anchors
            or any(e.kind == "rule" for e in entities)):
            if sparse_autopilot:
                defer_proposal(fact, "story_event_scope")
            else:
                incomplete.append("story_event_scope")
                blocked(fact, "story_event_scope")
            continue
        actor = subjects[0]
        names = {entity_name_key(name) for name in [actor.name, *(actor.aliases or [])]}
        state = project_state(
            [event for event in events if event.entity_id == actor.id and event.predicate == "status"],
            scoped.get("at") if scoped else None, scoped.get("layer", "reality") if scoped else "reality",
            scoped.get("reading_order") if scoped else None, scoped.get("calendar_id", "story") if scoped else "story",
        )
        statuses = [item["value"] for item in state["items"]]
        statuses.extend(item["value"] for item in source.get("canon", [])
                        if entity_name_key(item["subject"]) in names and item["predicate"].strip().casefold() == "status")
        if state["uncertain"] or any(value.strip().casefold() not in
                                     {"жив", "жива", "живой", "живая", "alive"} for value in statuses):
            if sparse_autopilot:
                defer_proposal(fact, "story_event_actor_status")
            else:
                incomplete.append("story_event_actor_status")
                blocked(fact, "story_event_actor_status")
            continue
        missing, problems, verified = assess_story_event(fact, actor, scoped, source, selected, run)
        if sparse_autopilot:
            if problems:
                defer_proposal(fact, "story_event_review_failed")
            elif missing:
                for reason in missing:
                    defer_proposal(fact, reason)
        else:
            issues.extend(problems)
            if problems:
                blocked(fact, "story_event_review_failed")
            if missing:
                incomplete.extend(missing)
                for reason in missing:
                    blocked(fact, reason)
        if verified:
            if sparse_autopilot and story_dedup_key is not None:
                key = story_dedup_key(fact)
                if key in existing_accepted_keys or key in seen_story_keys:
                    defer_proposal(fact, "duplicate_or_existing_story_event")
                    continue
                seen_story_keys.add(key)
            story_events.append(verified)
    fact_states = []
    state_method = run.routing.get('fact_state_review_method') if run else None
    if state_method and not sparse_autopilot:
        from .fact_state_review import METHOD as STATE_METHOD, STATE_PREDICATES, assess as assess_state, item as state_item
        state_facts = [f for f in proposals.values() if f.modality == 'narrated_observation'
                       and f.predicate.strip().casefold() in STATE_PREDICATES]
        if state_method != STATE_METHOD:
            incomplete.append('fact_state_method')
        else:
            try:
                from .extraction_quotes import METHOD as QUOTE_METHOD, verify as verify_quotes, verify_input
                extraction=selected.get('extractor') or {}
                if (extraction.get('extractor_input_version')!=2 or extraction.get('quote_selection_method')!=QUOTE_METHOD
                    or not verify_quotes(source.get('text'),extraction) or not verify_input(run,extraction)):
                    raise ValueError('Не подтверждён исходный ввод извлечения')
                expected_states=[state_item({k:getattr(f,k,None) for k in
                    ('subject','predicate','value','quote','modality','holder','basis_event_id')})['item_hash']
                    for f in state_facts]
                if len(set(expected_states)) != len(expected_states):
                    raise ValueError('Повторяющееся предложение состояния')
                for role in ('continuity_reviewer','style_reviewer'):
                    assessments=(selected.get(role,{}).get('output') or {}).get('fact_state_assessments')
                    if (not isinstance(assessments,list) or any(not isinstance(x,dict) for x in assessments)
                        or sorted(x.get('item_hash','') for x in assessments) != sorted(expected_states)):
                        raise ValueError('Не все состояния проверены обеими моделями')
                for fact in state_facts:
                    try:
                        fact_states.append(assess_state(fact,source,selected,run,
                            run.routing.get('story_event_world_snapshot')))
                    except (ValueError,TypeError,KeyError,AttributeError) as exc:
                        incomplete.append('fact_state_review')
                        blocked(fact, 'fact_state_review: ' + str(exc)[:240])
            except (ValueError,TypeError,KeyError,AttributeError):
                incomplete.append('fact_state_coverage')
    span_summary = None
    if run is not None and run.routing.get("extraction_span_method"):
        from .fact_span_coverage import METHOD, assess, manifest

        try:
            if run.routing["extraction_span_method"] != METHOD or source.get("text") != rev.text:
                raise ValueError("unsupported coverage method or revision")
            quotes = [proposals[event["fact_id"]].quote for event in story_events]
            missing, omissions, span_summary = assess(rev.text, extracted_facts, selected, manifest(rev.text), quotes)
            if (
                sparse_autopilot
                and plan.get("status") == "PASS"
                and (extraction_coverage.get("status") == "PASS" or bool(extracted_facts))
            ):
                if missing:
                    deferred_span_notes.extend({"code": code} for code in sorted(set(missing)))
                if omissions:
                    deferred_span_notes.extend(omissions)
            else:
                incomplete.extend(missing)
                issues.extend(omissions)
        except (TypeError, ValueError):
            incomplete.append("extraction_span_manifest_invalid")
    from .scene_occurrences import PREDICATE as occurrence, assess_occurrence

    observations = []
    expected_occurrences = sorted(
        (f.subject, f.quote or "") for f in proposals.values()
        if f.predicate.strip().casefold() == occurrence
    )
    if len(set(expected_occurrences)) != len(expected_occurrences):
        if not sparse_autopilot:
            incomplete.append("duplicate_occurrence")
    for role in ("continuity_reviewer", "style_reviewer"):
        rows = selected.get(role, {}).get("output", {}).get("occurrence_assessments", [])
        if not isinstance(rows, list) or any(
            not isinstance(row, dict) or not isinstance(row.get("subject"), str)
            or not isinstance(row.get("quote"), str) for row in rows
        ) or sorted((row["subject"], row["quote"]) for row in rows) != expected_occurrences:
            if not sparse_autopilot:
                incomplete.append(role + "_occurrence_coverage")
    for fact_id, item in zip(candidate_ids, extracted_facts):
        fact = proposals.get(fact_id)
        if (
            not isinstance(item, dict)
            or fact is None
            or any(
                item.get(k) != getattr(fact, k)
                for k in (
                    "subject",
                    "predicate",
                    "value",
                    "quote",
                    "modality",
                    "holder",
                    "basis_event_id",
                )
            )
        ):
            incomplete.append("extraction_evidence")
    for fact_id in candidate_ids:
        fact = proposals.get(fact_id)
        if fact is None:
            continue
        if (
            fact.source_revision_id != revision_id
            or fact.quote is None
            or fact.start_offset is None
            or fact.end_offset is None
            or rev.text[fact.start_offset : fact.end_offset] != fact.quote
            or hashlib.sha256(fact.quote.encode("utf-8")).hexdigest() != fact.quote_sha256
        ):
            incomplete.append("extraction_evidence")
            continue
        if fact.modality != "narrated_observation":
            if fact.predicate.strip().casefold() == occurrence and not sparse_autopilot:
                incomplete.append("occurrence_scope")
            continue  # Speech, beliefs, hypothetical events and plans are not facts of the world.
        fact_scope = dict(scoped) if scoped else None
        fingerprint = assertion_fingerprint(fact, rev)
        anchor = db.scalar(select(AssertionTimeAnchor).where(
            AssertionTimeAnchor.project_id == project_id,
            AssertionTimeAnchor.scene_id == scene_id,
            AssertionTimeAnchor.revision_id == revision_id,
            AssertionTimeAnchor.fingerprint == fingerprint,
        ))
        if anchor and branch_id:
            # Main-branch author declarations do not establish the clock of an
            # alternate branch, even when both branches share the revision.
            incomplete.append("branch_time_anchor_scope")
            anchor = None
        if anchor:
            if fact_scope is None:
                fact_scope = {}
            fact_scope.update(at=anchor.at, calendar_id=anchor.calendar_id, layer=anchor.layer)
        subjects = list(entity_names.get(entity_name_key(fact.subject), {}).values())
        if len(subjects) != 1:
            if sparse_autopilot:
                defer_proposal(fact, "ambiguous_or_unknown_entity")
            else:
                incomplete.append("ambiguous_or_unknown_entity")
                blocked(fact, "ambiguous_or_unknown_entity")
            continue
        predicate = fact.predicate.strip().casefold()
        if state_method and not sparse_autopilot:
            from .fact_state_review import STATE_PREDICATES
            if predicate in STATE_PREDICATES and not any(state['fact_id']==fact.id for state in fact_states):
                blocked(fact, 'fact_state_review_unverified')
                continue
        if predicate == story_event:
            if any(event["fact_id"] == fact.id for event in story_events):
                accepted_candidates.append(fact.id)
            continue
        if predicate == occurrence:
            if sparse_autopilot:
                defer_proposal(fact, "sparse_autopilot_occurrence_proposal")
                continue
            if has_scene_anchors and anchor is None:
                incomplete.append("fact_time_anchor_missing")
                blocked(fact, "fact_time_anchor_missing")
                continue
            missing, problems, observation = assess_occurrence(
                fact, subjects[0], fact_scope, entities, events, source, selected
            )
            issues.extend(problems)
            if problems:
                blocked(fact, "occurrence_review_failed")
            incomplete.extend(missing)
            for reason in missing:
                blocked(fact, reason)
            if observation:
                observations.append(observation)
                accepted_candidates.append(fact.id)
            continue
        if predicate not in FORMAL_PREDICATES:
            if sparse_autopilot:
                defer_proposal(fact, "unsupported_formal_predicate")
            else:
                incomplete.append("unsupported_formal_predicate")
                blocked(fact, "unsupported_formal_predicate")
            continue
        if anchor and any(e.kind == "rule" for e in entities) and (
            anchor.calendar_id != "story" or any(getattr(e, "timing", None) for e in events)
        ):
            # The current rule evaluator only compares integer story ticks; it
            # cannot prove rule applicability in another calendar/interval.
            incomplete.append("calendar_rule_scope")
            continue
        if has_scene_anchors and predicate != "decorative_detail" and anchor is None:
            incomplete.append("fact_time_anchor_missing")
            blocked(fact, "fact_time_anchor_missing")
            continue
        violations, rule_incomplete = evaluate_rules(
            entities,
            events,
            subjects[0].name,
            predicate,
            fact.value,
            fact_scope.get("at") if fact_scope else None,
            fact_scope.get("layer", "reality") if fact_scope else "reality",
        )
        incomplete.extend(rule_incomplete)
        if violations:
            issues.append(
                {
                    "category": "FORMAL_RULE",
                    "severity": "major",
                    "description": "Утверждение нарушает зарегистрированное правило мира",
                    "quote": fact.quote,
                    "fact_id": fact.id,
                    "source_ids": violations,
                }
            )
            continue
        if predicate in {"belief", "revealed"}:
            if sparse_autopilot:
                defer_proposal(fact, "knowledge_holder_or_reader_scope")
            else:
                incomplete.append("knowledge_holder_or_reader_scope")
            continue
        if not fact_scope or fact_scope.get("at") is None:
            incomplete.append("scene_time_scope")
            continue
        if predicate == "decorative_detail":
            if sparse_autopilot:
                defer_proposal(fact, "sparse_autopilot_decorative_proposal")
                continue
            if source.get("minor_details", "allow_after_review") == "propose":
                incomplete.append("author_decision_on_new_detail")
                continue
            assessments = [
                v
                for v in continuity.get("creative_details", [])
                if isinstance(v, dict) and v.get("quote") == fact.quote
            ]
            if (
                subjects[0].kind != "place"
                or len(fact.value) > 300
                or len(assessments) != 1
                or assessments[0].get("status") != "PASS"
                or not assessments[0].get("reason")
            ):
                incomplete.append("creative_detail_review")
                continue
            accepted_candidates.append(fact.id)
            continue
        if predicate in {"knows", "holds_clue", "inferred"}:
            if sparse_autopilot:
                defer_proposal(fact, "sparse_autopilot_knowledge_proposal")
                continue
            holders = list(entity_names.get(entity_name_key(fact.holder or ""), {}).values())
            if len(holders) != 1 or holders[0].kind != "character":
                incomplete.append("knowledge_holder_ambiguous_or_missing")
                continue
            knowledge_events = [
                e
                for e in events
                if e.entity_id == subjects[0].id
                and e.holder_id == holders[0].id
                and e.layer == fact_scope.get("layer", "reality")
                and e.predicate
                in ({"knows", "inferred"} if predicate in {"knows", "inferred"} else {"holds_clue"})
            ]
            state = project_state(
                knowledge_events,
                fact_scope["at"],
                fact_scope.get("layer", "reality"),
                fact_scope.get("reading_order"),
                fact_scope.get("calendar_id") or "story",
            )
            if state["uncertain"]:
                incomplete.append("knowledge_time_or_state_uncertain")
                continue
            matching = [
                e
                for e in state["items"]
                if normalized(e["value"]).casefold().strip()
                == normalized(fact.value).casefold().strip()
            ]
            if len(matching) != 1 or not matching[0].get("source"):
                incomplete.append("knowledge_source_missing")
                continue
            entry = matching[0]
            if predicate == "inferred" or entry["predicate"] == "inferred":
                basis = next((e for e in events if e.id == entry.get("basis_id")), None)
                if (
                    not basis
                    or fact.basis_event_id != basis.id
                    or basis.project_id != project_id
                    or basis.holder_id != holders[0].id
                    or basis.predicate not in {"holds_clue", "knows", "inferred"}
                    or basis.layer != "reality"
                    or basis.at is None
                    or entry.get("at") is None
                    or basis.at > entry["at"]
                    or not basis.source
                ):
                    incomplete.append("knowledge_inference_basis_missing")
                    continue
            elif fact.basis_event_id:
                incomplete.append("unexpected_knowledge_basis")
                continue
            accepted_candidates.append(fact.id)
            continue
        # Unrelated uncertain properties must not contaminate this predicate. Loss
        # and holder share a physical-possession timeline; ownership stays separate.
        relevant_predicates = {"holder", "lost"} if predicate in {"holder", "lost"} else {predicate}
        relevant = [
            e
            for e in events
            if e.entity_id == subjects[0].id
            and e.layer == fact_scope.get("layer", "reality")
            and e.predicate in relevant_predicates
        ]
        state = project_state(
            relevant,
            fact_scope["at"],
            fact_scope.get("layer", "reality"),
            fact_scope.get("reading_order"),
            fact_scope.get("calendar_id") or "story",
        )
        if state["uncertain"]:
            incomplete.append("world_state_conflicts_or_unknown_time")
            continue
        matching = [e for e in state["items"] if e["predicate"] == predicate]
        if not matching:
            lost = [
                e
                for e in state["items"]
                if e["predicate"] == "lost"
                and normalized(e["value"]).casefold().strip()
                in {
                    "lost",
                    "true",
                    "1",
                    "да",
                    "утерян",
                    "утеряна",
                    "потерян",
                    "потеряна",
                    "потеряно",
                }
            ]
            if predicate == "holder" and subjects[0].kind == "item" and lost:
                issues.append(
                    {
                        "category": "FORMAL_CANON",
                        "severity": "major",
                        "description": "Предмет используется после зарегистрированной потери без события возвращения",
                        "quote": fact.quote,
                        "fact_id": fact.id,
                        "source_ids": [e["id"] for e in lost],
                    }
                )
                continue
            future = [e for e in relevant if e.at is not None and e.at > fact_scope["at"]]
            if future:
                issues.append(
                    {
                        "category": "FUTURE_IMPACT",
                        "severity": "info",
                        "description": "У нового факта есть более поздние события; требуется анализ изменения канона",
                        "quote": fact.quote,
                        "fact_id": fact.id,
                        "source_ids": [e.id for e in future],
                    }
                )
                incomplete.append("future_impact_change_request")
                continue
            declarations = db.scalars(
                select(Fact).where(
                    Fact.project_id == project_id,
                    Fact.status == "accepted",
                    Fact.source_type == "author_declaration",
                    Fact.modality == "author_declaration",
                )
            ).all()
            declarations = [
                d
                for d in declarations
                if list(entity_names.get(entity_name_key(d.subject), {}).keys()) == [subjects[0].id]
                and normalized(d.predicate).casefold().strip() == predicate
            ]
            declared_values = {normalized(d.value).casefold().strip() for d in declarations}
            if declared_values == {normalized(fact.value).casefold().strip()}:
                if sparse_autopilot:
                    defer_proposal(fact, "sparse_autopilot_state_proposal")
                else:
                    accepted_candidates.append(fact.id)
                continue
            # Only a fully reviewed state without a conflicting declaration may
            # enter the candidate set.  Previous and future world events were
            # checked above; conflicting known states follow the normal path.
            if not declared_values and any(item['fact_id'] == fact.id for item in fact_states):
                accepted_candidates.append(fact.id)
                continue
            # Open-world default: an unclassified fact is a proposal, not automatically true.
            if sparse_autopilot:
                defer_proposal(fact, "new_fact_requires_review")
            else:
                incomplete.append("new_fact_requires_review")
                blocked(fact, "new_fact_requires_review")
            continue
        known_values = {normalized(e["value"]).casefold().strip() for e in matching}
        if len(known_values) > 1:
            incomplete.append("conflicting_recorded_values")
            continue
        value = normalized(fact.value).casefold().strip()
        if value not in known_values:
            prior = next(iter(known_values))
            future = [e for e in relevant if e.at is not None and e.at > fact_scope["at"]]
            if future:
                issues.append(
                    {
                        "category": "FUTURE_IMPACT",
                        "severity": "info",
                        "description": "Изменение прошлого затрагивает более поздние события; требуется анализ канона",
                        "quote": fact.quote,
                        "fact_id": fact.id,
                        "source_ids": [e.id for e in future],
                    }
                )
                incomplete.append("future_impact_change_request")
            alive = {"жив", "жива", "живой", "живая", "alive"}
            dead = {"мертв", "мёртв", "мертва", "мёртвый", "мёртвая", "погиб", "погибла", "dead"}
            definite = predicate == "status" and (
                (value in alive and prior in dead) or (value in dead and prior in alive)
            )
            definite = definite or (predicate == "health" and known_health_conflict(value, prior))
            definite = definite or (
                predicate in {"holder", "owner"}
                and subjects[0].kind == "item"
                and value != "неизвестно"
                and prior != "неизвестно"
            )
            if definite:
                issues.append(
                    {
                        "category": "FORMAL_CANON",
                        "severity": "major",
                        "description": "Утверждение противоречит зарегистрированному состоянию",
                        "quote": fact.quote,
                        "fact_id": fact.id,
                        "source_ids": [e["id"] for e in matching],
                    }
                )
            elif sparse_autopilot:
                defer_proposal(fact, "unresolved_value_difference")
            else:
                incomplete.append("unresolved_value_difference")
            continue
        if sparse_autopilot:
            defer_proposal(fact, "sparse_autopilot_state_proposal")
        else:
            accepted_candidates.append(fact.id)
    identity_links = []
    if all_decisions:
        from .scoped_identity import links

        identity_links = links(db, project_id, all_decisions, proposals.values())
        if (not identity_links or has_scene_anchors or branch_id
            or sorted(approved_decision_ids) != sorted(d["id"] for d in all_decisions)
            or any(link["fact_id"] not in accepted_candidates for link in identity_links)):
            incomplete.append("identity_resolution_unverified")
    if extracted and not evidence.get("rejected") and len(proposals) == len(candidate_ids):
        covered.append("registered_formal_state")
    if not rev.text.strip():
        issues.append(
            {"category": "MISSING_COVERAGE", "severity": "blocker", "description": "Пустая сцена"}
        )
    # Freeze proposed corrections and separately reported omissions as
    # evidence, never as accepted facts. A later workflow must independently
    # review this exact hash before using it for canon.
    candidate_snapshot = None
    has_candidates = any(d.get("kind") in {"correct_assertion", "classify_event"}
                         for d in applicable) or any(
        i.get("category") == "EXTRACTION_OMISSION" for i in issues)
    if run is not None and extracted and has_candidates:
        from .correction_snapshot import build

        try:
            candidate_snapshot = build(project_id, scene_id, run.id, rev, wanted_hash, extracted, applicable, issues)
        except (ValueError, TypeError, KeyError):
            incomplete.append("candidate_snapshot_invalid")
    triage = None
    if run is not None:
        triage_method = run.routing.get("triage_method")
        if triage_method == "triage-v1":
            from .review_triage import build as build_triage
            triage = build_triage(
                issues,
                incomplete,
                blocked_facts,
                rev.text,
                autopilot_ignore_minor=sparse_autopilot,
            )
        elif triage_method is not None:
            incomplete.append("unsupported_triage_method")
    status = (
        "STALE"
        if stale
        else "FAIL"
        if (any(i.get("severity") in ("major", "blocker") for i in issues)
            or triage and any(item["source"] == "issue" for item in triage["hard_blockers"]))
        else "INCONCLUSIVE"
        if incomplete
        else "PASS"
    )
    if triage is not None:
        from .review_triage import status as triage_status
        status = triage_status(stale, triage)
    from .branches import get_branch

    target = (
        get_branch(db, project_id, branch_id, writable=True)
        if branch_id
        else main_branch(db, project_id)
    )
    coverage = {
        "kind": "final_validation",
        "approved_decision_ids": approved_decision_ids,
        "identity_links": identity_links,
        "decision_proposals": decision_proposals,
        "verified_decision_proposals": verified_decision_proposals,
        "verified_decision_events": verified_decision_events,
        "source_manifest_hash": wanted_hash,
        "branch_id": branch_id,
        "base_canon_head_id": target.canon_head_id,
        "revision_id": revision_id,
        "completed": covered,
        "not_run": sorted(set(incomplete)),
        "blocked_facts": blocked_facts,
        "checked_characters": len(rev.text),
        "canon_fact_ids": accepted_candidates,
        "source_manifest": source,
        "limitations": [
            "Проверка опирается на зарегистрированные данные и вероятностные отзывы моделей; она не гарантирует литературное качество или отсутствие пропусков."
        ],
    }
    if triage is not None:
        coverage["triage"] = triage
    if independent_review is not None:
        coverage["independent_review"] = independent_review
        coverage["scene_review_method"] = "two-actual-reviewers-v1"
    if span_summary is not None:
        coverage["extraction_span_coverage"] = span_summary
    if sparse_autopilot:
        coverage["sparse_autopilot_proposals"] = True
        if deferred_proposals:
            coverage["deferred_proposals"] = deferred_proposals
        if deferred_span_notes:
            coverage["deferred_span_notes"] = deferred_span_notes
    if candidate_snapshot is not None:
        coverage["extraction_snapshot_v1"] = candidate_snapshot
    if all_decisions:
        coverage["decision_reviews"] = {
            role: (selected.get(role, {}).get("output") or {}).get("decision_assessments", [])
            for role in ("continuity_reviewer", "style_reviewer")
        }
        first = selected.get("continuity_reviewer", {})
        second = selected.get("style_reviewer", {})
        if (first.get("provider"), first.get("actual_model") or first.get("model")) == (
            second.get("provider"), second.get("actual_model") or second.get("model")
        ):
            coverage["limitations"].append(
                "Роли рецензентов использовали одну модель; статистическая независимость не подтверждена."
            )
    report = Validation(
        id=uid(),
        project_id=project_id,
        scene_id=scene_id,
        revision_id=revision_id,
        status=status,
        coverage=coverage,
        issues=issues,
    )
    if observations:
        coverage["scene_occurrences"] = observations
        coverage["limitations"].append(
            "Бытовые действия подтверждены цитатами. Их смысл и отсутствие значимых последствий "
            "оценены вероятностно двумя ролями, которые могут использовать одну модель. "
            "Они не устанавливают длительное состояние мира."
        )
    if story_events:
        coverage["story_events"] = story_events
        coverage["story_event_run_id"] = run.id
    if fact_states:
        coverage['fact_states'] = fact_states
        coverage['fact_state_run_id'] = run.id
    db.add(report)
    db.flush()
    return validation_json(report)


from .branches import router as branches_router

router.include_router(branches_router)
from .releases import router as releases_router

router.include_router(releases_router)
from .transfers import (
    router as transfers_router,
)  # imported after models to avoid circular initialization

router.include_router(transfers_router)
