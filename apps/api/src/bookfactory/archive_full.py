"""Portable archive for all data types currently implemented by this application."""

import hashlib
import io
import json
import zipfile
from datetime import datetime

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import DateTime, ForeignKey, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base, get_db
from .literature import (
    Book,
    Fact,
    PlanningDocument,
    Project,
    Revision,
    Scene,
    Validation,
    WizardConfig,
    digest,
    manifest_hash,
    now,
    project,
    uid,
)
from .branches import Branch, BranchHead, CanonCommit, main_branch
from .releases import BookRelease
from .transfers import MAX_ARCHIVE, MAX_UNPACKED, file_response, safe_zip

router = APIRouter()


class RestoreAttestation(Base):
    __tablename__ = "literature_restore_attestations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    content_sha256: Mapped[str] = mapped_column(String(64))
    actor: Mapped[str] = mapped_column(String(50), default="owner")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class RestoreConfirmation(BaseModel):
    content_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirm: bool


class BookRecord(BaseModel):
    id: str
    title: str = Field(min_length=1, max_length=300)
    description: str
    order: int


class SceneRecord(BaseModel):
    id: str
    book_id: str
    title: str = Field(min_length=1, max_length=300)
    order: int
    revision_id: str | None
    accepted_revision_id: str | None


class RevisionRecord(BaseModel):
    id: str
    scene_id: str
    parent_id: str | None
    text: str
    sha256: str
    source: str
    provider: str | None = None
    document: dict | None = None
    source_file_id: str | None = None
    created_at: datetime


class FactRecord(BaseModel):
    id: str
    subject: str = Field(min_length=1, max_length=300)
    predicate: str = Field(min_length=1, max_length=300)
    value: str
    source_type: str
    status: str
    source_revision_id: str | None = None
    quote: str | None = None
    quote_sha256: str | None = None
    start_offset: int | None = None
    end_offset: int | None = None
    modality: str = "narrated_observation"
    holder: str | None = None
    basis_event_id: str | None = None


class DocumentRecord(BaseModel):
    id: str
    kind: str
    title: str = Field(min_length=1, max_length=300)
    content: str
    sha256: str
    parent_id: str | None
    approved_at: datetime | None
    created_at: datetime


class ValidationRecord(BaseModel):
    id: str
    scene_id: str
    revision_id: str
    status: str
    coverage: dict
    issues: list
    created_at: datetime


class BranchRecord(BaseModel):
    id: str
    title: str = Field(min_length=1, max_length=300)
    is_main: bool
    archived: bool
    parent_id: str | None
    parent_snapshot: dict
    canon_head_id: str | None = None
    created_at: datetime


class BranchHeadRecord(BaseModel):
    branch_id: str
    scene_id: str
    draft_revision_id: str | None
    accepted_revision_id: str | None


class CommitRecord(BaseModel):
    id: str
    branch_id: str
    parent_id: str | None
    scene_id: str
    revision_id: str
    validation_id: str
    snapshot: dict
    fact_ids: list[str] = Field(default_factory=list)
    created_at: datetime


class ReleaseRecord(BaseModel):
    id: str
    book_id: str
    canon_commit_id: str
    manifest: dict
    manifest_sha256: str
    created_at: datetime


class ChapterRecord(BaseModel):
    id: str
    book_id: str
    title: str = Field(min_length=1, max_length=300)
    order: int
    created_at: datetime


class ChapterSceneRecord(BaseModel):
    chapter_id: str
    scene_id: str
    order: int


class AuditRecord(BaseModel):
    id: str
    book_id: str
    status: str
    binding: dict
    manifest: dict
    manifest_sha256: str
    report: dict
    created_at: datetime


class EntityRecord(BaseModel):
    id: str
    name: str = Field(min_length=1, max_length=300)
    kind: str
    description: str
    aliases: list[str] = Field(default_factory=list, max_length=100)


class EventRecord(BaseModel):
    timing: dict | None = None
    id: str
    entity_id: str
    predicate: str
    value: str
    at: int | None
    reading_order: int | None
    layer: str
    holder_id: str | None
    source: str
    basis_id: str | None


class ScopeRecord(BaseModel):
    calendar_id: str | None = None
    scene_id: str
    at: int | None
    reading_order: int | None
    layer: str
    pov_id: str | None
    plan_id: str | None = None


class AssertionAnchorRecord(BaseModel):
    id: str
    scene_id: str
    revision_id: str
    fact_id: str
    fingerprint: str
    at: int
    calendar_id: str = Field(min_length=1, max_length=80)
    layer: str
    justification: str = Field(min_length=1, max_length=8000)
    version: int = Field(ge=1)


class ProtectedRecord(BaseModel):
    id: str
    scene_id: str
    revision_id: str
    quote: str
    sha256: str
    start_offset: int
    active: bool


class ChangeRecord(BaseModel):
    id: str
    old_id: str | None
    proposed_id: str | None
    new_fact: dict
    reason: str
    base_hash: str
    impact: dict
    status: str
    created_at: int
    decided_at: int | None
    result_id: str | None


class AttestationRecord(BaseModel):
    id: str
    content_sha256: str
    actor: str
    created_at: datetime


class FileRecord(BaseModel):
    id: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size: int = Field(ge=0, le=250 * 1024 * 1024)
    name: str = Field(min_length=1, max_length=300)
    media_type: str = Field(min_length=1, max_length=120)
    kind: str = Field(min_length=1, max_length=24)
    quality: str | None = None
    created_at: int


class StyleRecord(BaseModel):
    id: str
    scope: str
    target_id: str
    parent_id: str | None
    title: str = Field(min_length=1, max_length=250)
    fields: dict
    locks: list
    samples: list
    created_at: int
    approved_at: int | None


class StorylineRecord(BaseModel):
    id: str
    entity_id: str
    due_book_id: str
    description: str = ""


class RevalidationRecord(BaseModel):
    id: str
    change_id: str | None = None
    trigger_id: str | None = Field(default=None, max_length=100)
    trigger_kind: str | None = Field(default=None, max_length=40)
    scene_id: str
    revision_id: str
    status: str
    reason: str | None = None
    created_at: int


class HistoryRecord(BaseModel):
    id: str
    kind: str
    data: dict


class HistoricalBookRecord(BaseModel):
    id: str
    book_id: str
    source_file_id: str
    manifest: dict
    manifest_sha256: str
    status: str
    created_at: int


class Archive(BaseModel):
    source_project_id: str | None = None
    title: str = Field(min_length=1, max_length=300)
    description: str
    wizard_config: WizardConfig = Field(default_factory=WizardConfig)
    books: list[BookRecord] = Field(max_length=5000)
    scenes: list[SceneRecord] = Field(max_length=50000)
    revisions: list[RevisionRecord] = Field(max_length=100000)
    facts: list[FactRecord] = Field(max_length=50000)
    documents: list[DocumentRecord] = Field(max_length=50000)
    validations: list[ValidationRecord] = Field(max_length=100000)
    branches: list[BranchRecord] = Field(default_factory=list, max_length=5000)
    branch_heads: list[BranchHeadRecord] = Field(default_factory=list, max_length=200000)
    canon_commits: list[CommitRecord] = Field(default_factory=list, max_length=100000)
    releases: list[ReleaseRecord] = Field(default_factory=list, max_length=100000)
    chapters: list[ChapterRecord] = Field(default_factory=list, max_length=50000)
    chapter_scenes: list[ChapterSceneRecord] = Field(default_factory=list, max_length=50000)
    audits: list[AuditRecord] = Field(default_factory=list, max_length=100000)
    entities: list[EntityRecord] = Field(default_factory=list, max_length=50000)
    world_events: list[EventRecord] = Field(default_factory=list, max_length=100000)
    scene_scopes: list[ScopeRecord] = Field(default_factory=list, max_length=50000)
    assertion_time_anchors: list[AssertionAnchorRecord] = Field(default_factory=list, max_length=100000)
    protected_spans: list[ProtectedRecord] = Field(default_factory=list, max_length=100000)
    canon_changes: list[ChangeRecord] = Field(default_factory=list, max_length=100000)
    attestations: list[AttestationRecord] = Field(default_factory=list, max_length=50000)
    files: list[FileRecord] = Field(default_factory=list, max_length=50000)
    style_cards: list[StyleRecord] = Field(default_factory=list, max_length=50000)
    storyline_deadlines: list[StorylineRecord] = Field(default_factory=list, max_length=50000)
    revalidations: list[RevalidationRecord] = Field(default_factory=list, max_length=100000)
    history: list[HistoryRecord] = Field(default_factory=list, max_length=100000)
    historical_books: list[HistoricalBookRecord] = Field(default_factory=list, max_length=50000)


def values(obj, names):
    return {name: getattr(obj, name) for name in names}


def remap_refs(value, ids, field=""):
    # Text can itself look like a UUID; only fields that actually carry
    # references and snapshot dictionary keys are eligible for remapping.
    if isinstance(value, str):
        return (
            ids.get(value, value)
            if field == "id" or field.endswith("_id") or field.endswith("_ids")
            else value
        )
    if isinstance(value, list):
        return [remap_refs(item, ids, field) for item in value]
    if isinstance(value, dict):
        return {ids.get(key, key): remap_refs(item, ids, key) for key, item in value.items()}
    return value


def content_hash(data: Archive) -> str:
    """Hash the normalized literary graph using content-derived labels, not UUIDs.

    Processing/session records are excluded; textual revisions, formatting, world,
    facts, planning, chapters and editorial branch heads are included.
    """
    labels = {}
    if data.source_project_id:
        labels[data.source_project_id] = "project"

    def label(records, prefix, key):
        for obj in records:
            material = json.dumps(
                key(obj), ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str
            )
            labels[obj.id] = prefix + hashlib.sha256(material.encode("utf-8")).hexdigest()

    def ref(value):
        return labels.get(value, value) if value else value

    label(data.books, "b:", lambda x: (x.order, x.title, x.description))
    label(data.scenes, "s:", lambda x: (ref(x.book_id), x.order, x.title))
    label(
        data.revisions,
        "r:",
        lambda x: (
            ref(x.scene_id),
            x.created_at.isoformat(),
            x.sha256,
            x.source,
            x.provider,
            x.document,
        ),
    )
    label(data.documents, "d:", lambda x: (x.created_at.isoformat(), x.kind, x.title, x.sha256))
    label(
        data.entities,
        "e:",
        lambda x: (x.kind, x.name, x.description, tuple(x.aliases))
        if x.aliases else (x.kind, x.name, x.description),
    )
    label(
        data.world_events,
        "w:",
        lambda x: (
            ref(x.entity_id),
            x.predicate,
            x.value,
            x.at,
            x.reading_order,
            x.layer,
            ref(x.holder_id),
            x.source,
        ),
    )
    label(
        data.facts,
        "f:",
        lambda x: (
            (
                x.subject,
                x.predicate,
                x.value,
                x.source_type,
                x.status,
                ref(x.source_revision_id),
                x.quote,
                x.start_offset,
                x.modality,
                x.holder,
                ref(x.basis_event_id),
            )
            if x.holder or x.basis_event_id
            else (
                x.subject,
                x.predicate,
                x.value,
                x.source_type,
                x.status,
                ref(x.source_revision_id),
                x.quote,
                x.start_offset,
                x.modality,
            )
        ),
    )
    label(data.branches, "v:", lambda x: (x.title, x.is_main, x.created_at.isoformat()))
    label(data.chapters, "c:", lambda x: (ref(x.book_id), x.order, x.title))
    label(
        data.protected_spans,
        "p:",
        lambda x: (
            ref(x.scene_id),
            ref(x.revision_id),
            x.quote,
            x.sha256,
            x.start_offset,
            x.active,
        ),
    )
    # Canon heads are represented by their accepted scene/revision contents, not their random commit ID.
    label(
        data.canon_commits,
        "k:",
        lambda x: (ref(x.branch_id), ref(x.scene_id), ref(x.revision_id), x.created_at.isoformat()),
    )
    label(
        data.files, "file:", lambda x: (x.sha256, x.size, x.name, x.media_type, x.kind, x.quality)
    )
    label(
        data.style_cards,
        "style:",
        lambda x: (x.scope, ref(x.target_id), x.created_at, x.title, x.fields, x.locks, x.samples),
    )
    label(
        data.storyline_deadlines,
        "deadline:",
        lambda x: (ref(x.entity_id), ref(x.due_book_id), x.description),
    )
    fields = {
        "books": data.books,
        "scenes": data.scenes,
        "revisions": data.revisions,
        "facts": data.facts,
        "documents": data.documents,
        "entities": data.entities,
        "world_events": data.world_events,
        "scene_scopes": data.scene_scopes,
        "chapters": data.chapters,
        "chapter_scenes": data.chapter_scenes,
        "branches": data.branches,
        "branch_heads": data.branch_heads,
        "protected_spans": data.protected_spans,
        "files": data.files,
        "style_cards": data.style_cards,
    }
    if data.storyline_deadlines:
        fields["storyline_deadlines"] = data.storyline_deadlines
    if data.assertion_time_anchors:
        # The fingerprint contains revision IDs, which change at import.  It is
        # verified separately and derived again after remapping.
        label(data.assertion_time_anchors, "anchor:", lambda x: (ref(x.scene_id), ref(x.revision_id), ref(x.fact_id), x.at, x.calendar_id, x.layer))
        fields["assertion_time_anchors"] = data.assertion_time_anchors
    normalized = {
        "title": data.title,
        "description": data.description,
        "wizard_config": data.wizard_config.model_dump(mode="json"),
    }
    for name, records in fields.items():
        rows = []
        for item in records:
            row = item.model_dump(mode="json")
            if name == "entities" and not row.get("aliases"):
                row.pop("aliases", None)
            if name == "world_events" and row.get("timing") is None:
                row.pop("timing", None)
            if name == "scene_scopes" and row.get("calendar_id") is None:
                row.pop("calendar_id", None)
            if name == "assertion_time_anchors":
                row.pop("fingerprint", None)
            if name == "facts":
                # Preserve the hash of older archives which lack these fields.
                row = {
                    k: v
                    for k, v in row.items()
                    if k not in {"holder", "basis_event_id"} or v is not None
                }
            rows.append(remap_refs(row, labels))
        normalized[name] = sorted(
            rows,
            key=lambda x: json.dumps(x, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        )
    payload = json.dumps(
        normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


@router.get("/projects/{project_id}/archive-export")
def export_archive(
    project_id: str, db: Session = Depends(get_db), include_history_payload: bool = False
):
    from .semantic import Entity, WorldEvent, SceneScope
    from .assertion_anchors import AssertionTimeAnchor
    from .campaigns import Chapter, ChapterScene
    from .book_audits import BookAudit
    from .editor import ProtectedSpan, text_doc
    from .changes import CanonChange
    from .files import FileObject, storage_path
    from .style import StyleCard
    from .storylines import StorylineDeadline
    from .revalidation import Revalidation
    from .history import ArchiveHistory, history_from_live, safe_data
    from .historical_books import HistoricalBookSource

    p = project(db, project_id)
    books = db.scalars(
        select(Book).where(Book.project_id == project_id).order_by(Book.order, Book.id)
    ).all()
    scenes = db.scalars(
        select(Scene)
        .where(Scene.project_id == project_id)
        .order_by(Scene.book_id, Scene.order, Scene.id)
    ).all()
    scene_ids = [s.id for s in scenes]
    revisions = db.scalars(
        select(Revision)
        .where(Revision.scene_id.in_(scene_ids))
        .order_by(Revision.created_at, Revision.id)
    ).all()
    facts = db.scalars(select(Fact).where(Fact.project_id == project_id).order_by(Fact.id)).all()
    docs = db.scalars(
        select(PlanningDocument)
        .where(PlanningDocument.project_id == project_id)
        .order_by(PlanningDocument.created_at, PlanningDocument.id)
    ).all()
    validations = db.scalars(
        select(Validation)
        .where(Validation.project_id == project_id)
        .order_by(Validation.created_at, Validation.id)
    ).all()
    branches = db.scalars(
        select(Branch).where(Branch.project_id == project_id).order_by(Branch.created_at, Branch.id)
    ).all()
    branch_ids = [b.id for b in branches]
    heads = db.scalars(select(BranchHead).where(BranchHead.branch_id.in_(branch_ids))).all()
    commits = db.scalars(
        select(CanonCommit)
        .where(CanonCommit.project_id == project_id)
        .order_by(CanonCommit.created_at, CanonCommit.id)
    ).all()
    releases = db.scalars(
        select(BookRelease)
        .where(BookRelease.project_id == project_id)
        .order_by(BookRelease.created_at, BookRelease.id)
    ).all()
    chapters = db.scalars(
        select(Chapter).where(Chapter.project_id == project_id).order_by(Chapter.order, Chapter.id)
    ).all()
    chapter_links = db.scalars(
        select(ChapterScene).where(ChapterScene.chapter_id.in_([x.id for x in chapters]))
    ).all()
    audits = db.scalars(
        select(BookAudit).where(BookAudit.project_id == project_id, BookAudit.report.is_not(None))
    ).all()
    entities = db.scalars(select(Entity).where(Entity.project_id == project_id)).all()
    events = db.scalars(select(WorldEvent).where(WorldEvent.project_id == project_id)).all()
    scopes = db.scalars(select(SceneScope).where(SceneScope.project_id == project_id)).all()
    anchors = db.scalars(select(AssertionTimeAnchor).where(AssertionTimeAnchor.project_id == project_id)).all()
    protected = db.scalars(
        select(ProtectedSpan).where(ProtectedSpan.project_id == project_id)
    ).all()
    changes = db.scalars(select(CanonChange).where(CanonChange.project_id == project_id)).all()
    attestations = db.scalars(
        select(RestoreAttestation).where(RestoreAttestation.project_id == project_id)
    ).all()
    files = db.scalars(select(FileObject).where(FileObject.project_id == project_id)).all()
    styles = db.scalars(select(StyleCard).where(StyleCard.project_id == project_id)).all()
    deadlines = db.scalars(
        select(StorylineDeadline).where(StorylineDeadline.project_id == project_id)
    ).all()
    revalidations = db.scalars(
        select(Revalidation).where(Revalidation.project_id == project_id)
    ).all()
    history = [
        {"id": x.id, "kind": x.kind, "data": safe_data(x.kind, x.data, include_history_payload)}
        for x in db.scalars(
            select(ArchiveHistory).where(ArchiveHistory.project_id == project_id)
        ).all()
    ]
    history += history_from_live(db, project_id, include_history_payload)
    historical_books = db.scalars(
        select(HistoricalBookSource).where(HistoricalBookSource.project_id == project_id)
    ).all()
    data = Archive(
        source_project_id=p.id,
        title=p.title,
        description=p.description,
        wizard_config=p.wizard_config,
        books=[values(x, ("id", "title", "description", "order")) for x in books],
        scenes=[
            values(x, ("id", "book_id", "title", "order", "revision_id", "accepted_revision_id"))
            for x in scenes
        ],
        revisions=[
            {
                **values(
                    x,
                    (
                        "id",
                        "scene_id",
                        "parent_id",
                        "text",
                        "sha256",
                        "source",
                        "provider",
                        "source_file_id",
                        "created_at",
                    ),
                ),
                "document": x.document or text_doc(x.text, x.id),
            }
            for x in revisions
        ],
        facts=[
            values(
                x,
                (
                    "id",
                    "subject",
                    "predicate",
                    "value",
                    "source_type",
                    "status",
                    "source_revision_id",
                    "quote",
                    "quote_sha256",
                    "start_offset",
                    "end_offset",
                    "modality",
                    "holder",
                    "basis_event_id",
                ),
            )
            for x in facts
        ],
        documents=[
            values(
                x,
                (
                    "id",
                    "kind",
                    "title",
                    "content",
                    "sha256",
                    "parent_id",
                    "approved_at",
                    "created_at",
                ),
            )
            for x in docs
        ],
        validations=[
            values(
                x, ("id", "scene_id", "revision_id", "status", "coverage", "issues", "created_at")
            )
            for x in validations
        ],
        branches=[
            values(
                x,
                (
                    "id",
                    "title",
                    "is_main",
                    "archived",
                    "parent_id",
                    "parent_snapshot",
                    "canon_head_id",
                    "created_at",
                ),
            )
            for x in branches
        ],
        branch_heads=[
            values(x, ("branch_id", "scene_id", "draft_revision_id", "accepted_revision_id"))
            for x in heads
        ],
        canon_commits=[
            values(
                x,
                (
                    "id",
                    "branch_id",
                    "parent_id",
                    "scene_id",
                    "revision_id",
                    "validation_id",
                    "snapshot",
                    "fact_ids",
                    "created_at",
                ),
            )
            for x in commits
        ],
        releases=[
            values(
                x, ("id", "book_id", "canon_commit_id", "manifest", "manifest_sha256", "created_at")
            )
            for x in releases
        ],
        chapters=[values(x, ("id", "book_id", "title", "order", "created_at")) for x in chapters],
        chapter_scenes=[values(x, ("chapter_id", "scene_id", "order")) for x in chapter_links],
        audits=[
            {
                **values(
                    x,
                    (
                        "id",
                        "book_id",
                        "status",
                        "manifest",
                        "manifest_sha256",
                        "report",
                        "created_at",
                    ),
                ),
                "binding": {
                    k: v
                    for k, v in x.binding.items()
                    if k in ("provider", "model", "family", "routing_version", "preset")
                },
            }
            for x in audits
        ],
        entities=[values(x, ("id", "name", "kind", "description", "aliases")) for x in entities],
        world_events=[
            values(
                x,
                (
                    "id",
                    "entity_id",
                    "predicate",
                    "value",
                    "at",
                    "reading_order",
                    "layer",
                    "holder_id",
                    "source",
                    "basis_id",
                    "timing",
                ),
            )
            for x in events
        ],
        scene_scopes=[
            values(
                x, ("scene_id", "at", "reading_order", "layer", "pov_id", "plan_id", "calendar_id")
            )
            for x in scopes
        ],
        assertion_time_anchors=[values(x, ("id", "scene_id", "revision_id", "fact_id", "fingerprint", "at", "calendar_id", "layer", "justification", "version")) for x in anchors],
        protected_spans=[
            values(
                x, ("id", "scene_id", "revision_id", "quote", "sha256", "start_offset", "active")
            )
            for x in protected
        ],
        canon_changes=[
            values(
                x,
                (
                    "id",
                    "old_id",
                    "proposed_id",
                    "new_fact",
                    "reason",
                    "base_hash",
                    "impact",
                    "status",
                    "created_at",
                    "decided_at",
                    "result_id",
                ),
            )
            for x in changes
        ],
        attestations=[
            values(x, ("id", "content_sha256", "actor", "created_at")) for x in attestations
        ],
        files=[
            values(
                x, ("id", "sha256", "size", "name", "media_type", "kind", "quality", "created_at")
            )
            for x in files
        ],
        style_cards=[
            values(
                x,
                (
                    "id",
                    "scope",
                    "target_id",
                    "parent_id",
                    "title",
                    "fields",
                    "locks",
                    "samples",
                    "created_at",
                    "approved_at",
                ),
            )
            for x in styles
        ],
        storyline_deadlines=[
            values(x, ("id", "entity_id", "due_book_id", "description")) for x in deadlines
        ],
        revalidations=[
            values(
                x, ("id", "change_id", "trigger_id", "trigger_kind", "scene_id", "revision_id", "status", "reason", "created_at")
            )
            for x in revalidations
        ],
        history=history,
        historical_books=[
            values(
                x,
                (
                    "id",
                    "book_id",
                    "source_file_id",
                    "manifest",
                    "manifest_sha256",
                    "status",
                    "created_at",
                ),
            )
            for x in historical_books
        ],
    )
    payload = data.model_dump_json().encode("utf-8")
    manifest = {
        "format": "bookfactory-implemented-data",
        "version": 2,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "content_sha256": content_hash(data),
        "files": ["project.json"],
        "limitations": [
            "Архив содержит данные реализованных модулей; задания не переносятся.",
            "Нормализованный хеш покрывает тексты, форматирование, мир, планы, факты, главы и ветки; отчёты и релизы проверяются отдельными хешами архива.",
            "После импорта история помечена как непроверенная.",
        ],
    }
    sizes = {f.sha256: f.size for f in files}
    manifest["blobs"] = sizes
    if sum(sizes.values()) + len(payload) > MAX_UNPACKED:
        raise HTTPException(413, "Архив превышает лимит распакованного размера")
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        z.writestr("project.json", payload)
        z.writestr(
            "README_IMPORT.md",
            "Импорт создаёт новый проект. Архив не содержит ключей; переносит только типы данных, реализованные в этой версии.",
        )
        for checksum in sorted({f.sha256 for f in files}):
            path = storage_path(checksum)
            same = [f for f in files if f.sha256 == checksum]
            if not path.is_file() or any(f.size != path.stat().st_size for f in same):
                raise HTTPException(503, "Исходный файл отсутствует в хранилище")
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != checksum:
                    raise HTTPException(503, "Файл не прошёл проверку целостности")
            z.write(path, "blobs/" + checksum)
    if out.tell() > MAX_ARCHIVE:
        raise HTTPException(413, "Архив превышает лимит размера")
    return file_response(out.getvalue(), "application/zip", "zip")


def validate_archive(data: Archive):
    groups = (
        data.books,
        data.scenes,
        data.revisions,
        data.facts,
        data.documents,
        data.validations,
        data.branches,
        data.entities,
        data.world_events,
        data.assertion_time_anchors,
        data.canon_commits,
        data.releases,
        data.chapters,
        data.audits,
        data.protected_spans,
        data.canon_changes,
        data.attestations,
        data.files,
        data.style_cards,
        data.storyline_deadlines,
        data.revalidations,
        data.history,
        data.historical_books,
    )
    ids = [x.id for group in groups for x in group]
    if len(ids) != len(set(ids)):
        raise ValueError("Повторяющийся ID")
    if data.source_project_id and data.source_project_id in ids:
        raise ValueError("ID проекта совпадает с ID объекта")
    books = {x.id for x in data.books}
    scenes = {x.id: x for x in data.scenes}
    revs = {x.id: x for x in data.revisions}
    docs = {x.id: x for x in data.documents}
    branches = {x.id: x for x in data.branches}
    entities = {x.id: x for x in data.entities}
    events = {x.id: x for x in data.world_events}
    commits = {x.id: x for x in data.canon_commits}
    reports = {x.id: x for x in data.validations}
    chapters = {x.id: x for x in data.chapters}
    audits = {x.id: x for x in data.audits}
    files = {x.id: x for x in data.files}
    styles = {x.id: x for x in data.style_cards}
    fact_ids = {x.id for x in data.facts}
    facts_by_id = {x.id: x for x in data.facts}
    for historical in data.historical_books:
        if (
            historical.book_id not in books
            or historical.source_file_id not in files
            or historical.status not in {"pending", "author_recognized_unverified"}
            or manifest_hash(historical.manifest) != historical.manifest_sha256
        ):
            raise ValueError("Некорректный исторический источник")
        if (
            historical.manifest.get("book_id") != historical.book_id
            or historical.manifest.get("source_file_id") != historical.source_file_id
            or historical.manifest.get("source_sha256") != files[historical.source_file_id].sha256
        ):
            raise ValueError("Оригинал исторического источника не совпадает")
        for item in historical.manifest.get("scenes", []):
            revision = revs.get(item.get("revision_id"))
            if (
                not revision
                or revision.scene_id != item.get("scene_id")
                or revision.source_file_id != historical.source_file_id
                or revision.sha256 != item.get("sha256")
                or revision.text != item.get("text")
            ):
                raise ValueError("Повреждена редакция исторического источника")
    for deadline in data.storyline_deadlines:
        if (
            deadline.entity_id not in entities
            or entities[deadline.entity_id].kind != "thread"
            or deadline.due_book_id not in books
        ):
            raise ValueError("Некорректный срок сюжетной линии")
    change_ids = {x.id for x in data.canon_changes}
    revalidation_keys = set()
    for task in data.revalidations:
        if (
            not (
                (task.change_id in change_ids and task.trigger_id is None and task.trigger_kind is None)
                or (task.change_id is None and task.trigger_id and task.trigger_kind)
            )
            or task.scene_id not in scenes
            or task.revision_id not in revs
            or revs[task.revision_id].scene_id != task.scene_id
        ):
            raise ValueError("Некорректная очередь перепроверки")
        key = (task.change_id or task.trigger_id, task.scene_id)
        if key in revalidation_keys:
            raise ValueError("Повторяющаяся задача перепроверки")
        revalidation_keys.add(key)
    allowed_history = {
        "run": {
            "origin_ref",
            "scene_id",
            "branch_id",
            "operation",
            "status",
            "created_at",
            "stage",
            "providers",
            "steps",
            "content",
        },
        "campaign": {
            "origin_ref",
            "run_ref",
            "audit_ref",
            "chapter_id",
            "branch_id",
            "scene_ids",
            "operation",
            "status",
            "cursor",
            "created_at",
            "content",
        },
        "chapter_audit": {
            "origin_ref",
            "chapter_id",
            "branch_id",
            "status",
            "created_at",
            "manifest_sha256",
            "provider",
            "model",
            "content",
        },
    }
    for history in data.history:
        if history.kind not in allowed_history or set(history.data) - allowed_history[history.kind]:
            raise ValueError("Некорректная историческая запись")
    if sum(1 for b in data.branches if b.is_main) > 1:
        raise ValueError("Несколько основных веток")
    for s in data.scenes:
        if s.book_id not in books:
            raise ValueError("Книга сцены не найдена")
        for rid in (s.revision_id, s.accepted_revision_id):
            if rid is not None and (rid not in revs or revs[rid].scene_id != s.id):
                raise ValueError("Ссылка сцены на ревизию неверна")
    for r in data.revisions:
        if r.scene_id not in scenes or digest(r.text) != r.sha256:
            raise ValueError("Ревизия или её хеш неверны")
        if r.source not in ("human", "ai", "import", "restore"):
            raise ValueError("Неизвестный источник ревизии")
        if r.parent_id and (
            r.parent_id not in revs
            or revs[r.parent_id].scene_id != r.scene_id
            or r.parent_id == r.id
        ):
            raise ValueError("Родитель ревизии неверен")
        if r.source_file_id is not None and r.source_file_id not in files:
            raise ValueError("Исходный файл ревизии отсутствует")
        if r.document is not None:
            from .editor import validate_document

            try:
                clean = validate_document(r.document, r.text)
            except HTTPException as exc:
                raise ValueError("Некорректное форматирование ревизии") from exc
            if clean != r.document:
                raise ValueError("Архив содержит несохранённые атрибуты документа")
    for d in data.documents:
        if d.kind not in ("plan", "style", "concept", "summary") or digest(d.content) != d.sha256:
            raise ValueError("Документ или его хеш неверны")
        if d.parent_id and (
            d.parent_id not in docs or docs[d.parent_id].kind != d.kind or d.parent_id == d.id
        ):
            raise ValueError("Родитель документа неверен")
    for report in data.validations:
        if (
            report.scene_id not in scenes
            or report.revision_id not in revs
            or revs[report.revision_id].scene_id != report.scene_id
        ):
            raise ValueError("Отчёт относится к другой сцене")
    for branch in data.branches:
        if branch.parent_id and branch.parent_id not in branches:
            raise ValueError("Родитель ветки не найден")
        if branch.canon_head_id and branch.canon_head_id not in commits:
            raise ValueError("Снимок канона не найден")
        for sid, refs in branch.parent_snapshot.items():
            if sid not in scenes or not isinstance(refs, dict):
                raise ValueError("Некорректный снимок ветки")
            for name in ("draft_revision_id", "accepted_revision_id"):
                rid = refs.get(name)
                if rid is not None and (rid not in revs or revs[rid].scene_id != sid):
                    raise ValueError("Некорректная ревизия снимка")
    seen_heads = set()
    for h in data.branch_heads:
        if (
            h.branch_id not in branches
            or h.scene_id not in scenes
            or (h.branch_id, h.scene_id) in seen_heads
        ):
            raise ValueError("Некорректная ссылка ветки")
        seen_heads.add((h.branch_id, h.scene_id))
        for rid in (h.draft_revision_id, h.accepted_revision_id):
            if rid is not None and (rid not in revs or revs[rid].scene_id != h.scene_id):
                raise ValueError("Некорректная ревизия ветки")
        if branches[h.branch_id].is_main and (
            h.draft_revision_id != scenes[h.scene_id].revision_id
            or h.accepted_revision_id != scenes[h.scene_id].accepted_revision_id
        ):
            raise ValueError("Основная ветка не совпадает с рукописью")
    layers = {"reality", "dream", "memory", "plan"}
    kinds = {"character", "place", "item", "secret", "thread", "rule", "organization", "other"}
    predicates = {
        "status",
        "health",
        "location",
        "owner",
        "holder",
        "lost",
        "holds_clue",
        "knows",
        "inferred",
        "revealed",
        "belief",
        "opened",
        "resolved",
        "exception",
        "ability",
    }
    if any(x.kind not in kinds for x in data.entities):
        raise ValueError("Некорректный тип сущности")
    from .semantic import entity_index, entity_name_key

    aliases_index = entity_index(data.entities)
    for entity in data.entities:
        keys = [entity_name_key(x) for x in entity.aliases]
        if (
            any(not key or len(alias) > 300 for key, alias in zip(keys, entity.aliases))
            or len(keys) != len(set(keys))
            or entity_name_key(entity.name) in keys
            or any(len(aliases_index[key]) != 1 for key in keys)
        ):
            raise ValueError("Некорректные или неоднозначные псевдонимы")
    from .story_time import validate_archive

    validate_archive(events)
    for event in data.world_events:
        if (
            event.predicate not in predicates
            or event.layer not in layers
            or not event.source.strip()
            or not event.value.strip()
        ):
            raise ValueError("Некорректное событие")
        if (
            event.entity_id not in entities
            or event.holder_id is not None
            and event.holder_id not in entities
            or event.basis_id is not None
            and event.basis_id not in events
        ):
            raise ValueError("Ссылка события на другой проект")
        if event.holder_id and entities[event.holder_id].kind != "character":
            raise ValueError("Носитель знания не персонаж")
        if event.predicate in {"knows", "inferred", "holds_clue", "belief"} and not event.holder_id:
            raise ValueError("Не указан носитель знания")
        if event.predicate == "revealed" and event.reading_order is None:
            raise ValueError("Не указан порядок раскрытия")
        if event.predicate == "inferred":
            basis = events.get(event.basis_id)
            if (
                not basis
                or basis.holder_id != event.holder_id
                or basis.predicate not in {"holds_clue", "knows", "inferred"}
                or basis.layer != "reality"
                or basis.at is None
                or event.at is None
                or basis.at > event.at
            ):
                raise ValueError("Некорректное основание вывода")
    scope_ids = set()
    for scope in data.scene_scopes:
        if (
            scope.layer not in layers
            or scope.scene_id not in scenes
            or scope.scene_id in scope_ids
            or scope.pov_id is not None
            and (scope.pov_id not in entities or entities[scope.pov_id].kind != "character")
        ):
            raise ValueError("Некорректная область сцены")
        if scope.plan_id is not None and (
            scope.plan_id not in docs
            or docs[scope.plan_id].kind != "plan"
            or docs[scope.plan_id].approved_at is None
        ):
            raise ValueError("Некорректный план сцены")
        scope_ids.add(scope.scene_id)
    from .assertion_anchors import assertion_fingerprint

    anchor_keys = set()
    for anchor in data.assertion_time_anchors:
        fact = facts_by_id.get(anchor.fact_id)
        revision = revs.get(anchor.revision_id)
        if (
            anchor.scene_id not in scenes
            or not revision
            or revision.scene_id != anchor.scene_id
            or not fact
            or fact.source_revision_id != anchor.revision_id
            or anchor.layer not in layers
            or not anchor.calendar_id.strip()
            or not anchor.justification.strip()
            or not -(2**63) <= anchor.at <= 2**63 - 1
        ):
            raise ValueError("Некорректная временная привязка")
        try:
            actual = assertion_fingerprint(fact, revision)
        except HTTPException as exc:
            raise ValueError("Некорректное доказательство временной привязки") from exc
        key = (anchor.revision_id, anchor.fingerprint)
        if anchor.fingerprint != actual or key in anchor_keys:
            raise ValueError("Некорректный или повторяющийся отпечаток временной привязки")
        anchor_keys.add(key)
    for span in data.protected_spans:
        if (
            span.scene_id not in scenes
            or span.revision_id not in revs
            or revs[span.revision_id].scene_id != span.scene_id
            or not span.quote
        ):
            raise ValueError("Некорректный защищённый фрагмент")
        text = revs[span.revision_id].text
        if (
            span.start_offset < 0
            or text[span.start_offset : span.start_offset + len(span.quote)] != span.quote
            or hashlib.sha256(span.quote.encode("utf-8")).hexdigest() != span.sha256
        ):
            raise ValueError("Повреждён защищённый фрагмент")
    for commit in data.canon_commits:
        if (
            commit.branch_id not in branches
            or commit.scene_id not in scenes
            or commit.revision_id not in revs
            or revs[commit.revision_id].scene_id != commit.scene_id
            or commit.validation_id not in reports
            or reports[commit.validation_id].revision_id != commit.revision_id
            or (commit.parent_id and commit.parent_id not in commits)
        ):
            raise ValueError("Некорректный commit канона")
        if any(fact_id not in fact_ids for fact_id in commit.fact_ids):
            raise ValueError("Не найдено утверждение канона")
        for sid, refs in commit.snapshot.items():
            if sid not in scenes or not isinstance(refs, dict):
                raise ValueError("Некорректный снимок канона")
            for name in ("draft_revision_id", "accepted_revision_id"):
                rid = refs.get(name)
                if rid is not None and (rid not in revs or revs[rid].scene_id != sid):
                    raise ValueError("Некорректная ревизия канона")
    for release in data.releases:
        if (
            release.book_id not in books
            or release.canon_commit_id not in commits
            or manifest_hash(release.manifest) != release.manifest_sha256
        ):
            raise ValueError("Некорректный релиз")
        if (
            release.manifest.get("book_id") != release.book_id
            or release.manifest.get("canon_commit_id") != release.canon_commit_id
        ):
            raise ValueError("Некорректный manifest релиза")
        if release.manifest.get("book_audit_id") and (
            release.manifest["book_audit_id"] not in audits
            or audits[release.manifest["book_audit_id"]].book_id != release.book_id
        ):
            raise ValueError("Не найден аудит релиза")
        for item in release.manifest.get("scenes", []):
            if (
                not isinstance(item, dict)
                or item.get("scene_id") not in scenes
                or item.get("revision_id") not in revs
                or scenes[item["scene_id"]].book_id != release.book_id
                or revs[item["revision_id"]].scene_id != item["scene_id"]
                or revs[item["revision_id"]].text != item.get("text")
                or revs[item["revision_id"]].sha256 != item.get("sha256")
            ):
                raise ValueError("Некорректная ревизия релиза")
            if item.get("document") is not None and (
                item["document"] != revs[item["revision_id"]].document
                or manifest_hash(item["document"]) != item.get("document_sha256")
            ):
                raise ValueError("Некорректное форматирование релиза")
    for chapter in data.chapters:
        if chapter.book_id not in books:
            raise ValueError("Книга главы не найдена")
    linked_scenes = set()
    for link in data.chapter_scenes:
        if (
            link.chapter_id not in chapters
            or link.scene_id not in scenes
            or scenes[link.scene_id].book_id != chapters[link.chapter_id].book_id
            or link.scene_id in linked_scenes
        ):
            raise ValueError("Некорректная привязка сцены к главе")
        linked_scenes.add(link.scene_id)
    for audit in data.audits:
        if (
            audit.book_id not in books
            or audit.manifest.get("book_id") != audit.book_id
            or manifest_hash(audit.manifest) != audit.manifest_sha256
        ):
            raise ValueError("Некорректный аудит")
    for f in data.facts:
        if f.basis_event_id is not None and f.basis_event_id not in events:
            raise ValueError("Источник знания отсутствует в проекте")
        if f.status not in (
            "proposal",
            "accepted",
            "rejected",
            "superseded",
        ) or f.source_type not in ("author_declaration", "model_extraction"):
            raise ValueError("Источник или статус факта не поддерживается")
        if f.source_type == "model_extraction":
            if (
                f.source_revision_id not in revs
                or not f.quote
                or f.start_offset is None
                or f.end_offset is None
            ):
                raise ValueError("Отсутствует источник извлечения")
            text = revs[f.source_revision_id].text
            if (
                f.start_offset < 0
                or f.end_offset > len(text)
                or f.end_offset <= f.start_offset
                or text[f.start_offset : f.end_offset] != f.quote
                or hashlib.sha256(f.quote.encode("utf-8")).hexdigest() != f.quote_sha256
            ):
                raise ValueError("Некорректное доказательство")
    for change in data.canon_changes:
        if any(
            ref is not None and ref not in fact_ids
            for ref in (change.old_id, change.proposed_id, change.result_id)
        ):
            raise ValueError("Не найдено утверждение изменения канона")
    from .style import FIELDS

    for card in data.style_cards:
        if (
            card.scope not in {"author", "series", "book", "scene", "voice"}
            or not card.fields
            or set(card.fields) - FIELDS
            or set(card.locks) - set(card.fields)
        ):
            raise ValueError("Некорректный профиль стиля")
        if not all(isinstance(v, str) and len(v) <= 3000 for v in card.fields.values()):
            raise ValueError("Некорректные поля стиля")
        valid = (
            card.target_id == data.source_project_id
            if card.scope in {"author", "series"}
            else card.target_id in books
            if card.scope == "book"
            else card.target_id in scenes
            if card.scope == "scene"
            else card.target_id in entities and entities[card.target_id].kind == "character"
        )
        if not valid:
            raise ValueError("Область стиля отсутствует")
        if card.parent_id and (
            card.parent_id not in styles
            or (styles[card.parent_id].scope, styles[card.parent_id].target_id)
            != (card.scope, card.target_id)
        ):
            raise ValueError("Некорректный родитель стиля")
        from .style import Sample

        if len(card.samples) > 20:
            raise ValueError("Превышен лимит образцов стиля")
        for sample in card.samples:
            Sample.model_validate(sample)
    # Detect longer cycles; imported history must remain a directed acyclic graph.
    for records in (revs, docs, branches, commits, styles):
        done = set()
        for item in records.values():
            path = set()
            cur = item
            while cur and cur.id not in done:
                if cur.id in path:
                    raise ValueError("Цикл в истории")
                path.add(cur.id)
                cur = records.get(cur.parent_id) if cur.parent_id else None
            done.update(path)


@router.post("/archives/import", status_code=201)
async def import_archive(file: UploadFile = File(...), db: Session = Depends(get_db)):
    from .semantic import Entity, WorldEvent, SceneScope
    from .assertion_anchors import AssertionTimeAnchor, assertion_fingerprint
    from .campaigns import Chapter, ChapterScene
    from .book_audits import BookAudit
    from .editor import ProtectedSpan
    from .changes import CanonChange
    from .files import FileObject, store_bytes
    from .style import StyleCard
    from .storylines import StorylineDeadline
    from .revalidation import Revalidation
    from .history import ArchiveHistory, safe_data
    from .historical_books import HistoricalBookSource

    raw = await file.read(MAX_ARCHIVE + 1)
    if len(raw) > MAX_ARCHIVE:
        raise HTTPException(413, "Архив превышает лимит")
    z = safe_zip(raw, MAX_UNPACKED, 50000)
    try:
        if {"manifest.json", "project.json"} - set(z.namelist()):
            raise ValueError("Нет обязательных файлов")
        if (
            z.getinfo("manifest.json").file_size > 1024 * 1024
            or z.getinfo("project.json").file_size > 250 * 1024 * 1024
        ):
            raise ValueError("Слишком большой файл описания")
        manifest = json.loads(z.read("manifest.json"))
        payload = z.read("project.json")
        if (
            not isinstance(manifest, dict)
            or manifest.get("format") != "bookfactory-implemented-data"
            or manifest.get("version") != 2
        ):
            raise ValueError("Неподдерживаемый формат")
        if manifest.get("sha256") != hashlib.sha256(payload).hexdigest():
            raise ValueError("Контрольная сумма не совпадает")
        data = Archive.model_validate_json(payload)
        validate_archive(data)
        expected_content_hash = manifest.get("content_sha256")
        if expected_content_hash and content_hash(data) != expected_content_hash:
            raise ValueError("Нормализованный хеш содержимого не совпадает")
        blob_sizes = {}
        for item in data.files:
            if item.sha256 in blob_sizes and blob_sizes[item.sha256] != item.size:
                raise ValueError("Размеры одного файла не совпадают")
            blob_sizes[item.sha256] = item.size
        if manifest.get("blobs", {}) != blob_sizes:
            raise ValueError("Список файлов архива не совпадает с manifest")
        for checksum, size in blob_sizes.items():
            filename = "blobs/" + checksum
            if filename not in z.namelist() or z.getinfo(filename).file_size != size:
                raise ValueError("Исходный файл отсутствует или повреждён")
            raw_file = z.read(filename)
            if len(raw_file) != size or hashlib.sha256(raw_file).hexdigest() != checksum:
                raise ValueError("Контрольная сумма файла не совпадает")
        for checksum in blob_sizes:
            store_bytes(z.read("blobs/" + checksum), checksum)
        ids = {
            obj.id: uid()
            for group in (
                data.books,
                data.scenes,
                data.revisions,
                data.facts,
                data.documents,
                data.validations,
                data.branches,
                data.entities,
                data.world_events,
                data.assertion_time_anchors,
                data.canon_commits,
                data.releases,
                data.chapters,
                data.audits,
                data.protected_spans,
                data.canon_changes,
                data.attestations,
                data.files,
                data.style_cards,
                data.storyline_deadlines,
                data.revalidations,
                data.history,
                data.historical_books,
            )
            for obj in group
        }
        p = Project(
            id=uid(),
            title=data.title,
            description=data.description,
            wizard_config=data.wizard_config.model_dump(),
            status="active",
            restored_unverified=True,
        )
        if data.source_project_id:
            ids[data.source_project_id] = p.id
        db.add(p)
        db.flush()
        for x in data.files:
            db.add(
                FileObject(
                    id=ids[x.id],
                    project_id=p.id,
                    sha256=x.sha256,
                    size=x.size,
                    name=x.name,
                    media_type=x.media_type,
                    kind=x.kind,
                    quality=x.quality,
                    created_at=x.created_at,
                )
            )
        db.flush()
        for x in data.books:
            db.add(
                Book(
                    id=ids[x.id],
                    project_id=p.id,
                    title=x.title,
                    description=x.description,
                    order=x.order,
                )
            )
        db.flush()
        for x in data.scenes:
            db.add(
                Scene(
                    id=ids[x.id],
                    project_id=p.id,
                    book_id=ids[x.book_id],
                    title=x.title,
                    order=x.order,
                    revision_id=ids.get(x.revision_id),
                    accepted_revision_id=ids.get(x.accepted_revision_id),
                )
            )
        db.flush()
        for x in data.revisions:
            db.add(
                Revision(
                    id=ids[x.id],
                    scene_id=ids[x.scene_id],
                    parent_id=ids.get(x.parent_id),
                    text=x.text,
                    sha256=x.sha256,
                    source=x.source,
                    provider=x.provider,
                    document=x.document,
                    source_file_id=ids.get(x.source_file_id),
                    created_at=x.created_at,
                )
            )
        for x in data.facts:
            db.add(
                Fact(
                    id=ids[x.id],
                    project_id=p.id,
                    subject=x.subject,
                    predicate=x.predicate,
                    value=x.value,
                    source_type=x.source_type,
                    status=x.status,
                    source_revision_id=ids.get(x.source_revision_id),
                    quote=x.quote,
                    quote_sha256=x.quote_sha256,
                    start_offset=x.start_offset,
                    end_offset=x.end_offset,
                    modality=x.modality,
                    holder=x.holder,
                    basis_event_id=ids.get(x.basis_event_id),
                )
            )
        for x in data.documents:
            db.add(
                PlanningDocument(
                    id=ids[x.id],
                    project_id=p.id,
                    kind=x.kind,
                    title=x.title,
                    content=x.content,
                    sha256=x.sha256,
                    parent_id=ids.get(x.parent_id),
                    approved_at=x.approved_at,
                    created_at=x.created_at,
                )
            )
        db.flush()
        for x in data.validations:
            db.add(
                Validation(
                    id=ids[x.id],
                    project_id=p.id,
                    scene_id=ids[x.scene_id],
                    revision_id=ids[x.revision_id],
                    status=x.status,
                    coverage=remap_refs(x.coverage, ids),
                    issues=remap_refs(x.issues, ids),
                    created_at=x.created_at,
                )
            )
        for x in data.branches:
            db.add(
                Branch(
                    id=ids[x.id],
                    project_id=p.id,
                    title=x.title,
                    is_main=x.is_main,
                    archived=x.archived,
                    parent_id=ids.get(x.parent_id),
                    parent_snapshot=remap_refs(x.parent_snapshot, ids),
                    canon_head_id=ids.get(x.canon_head_id),
                    created_at=x.created_at,
                )
            )
        db.flush()
        for h in data.branch_heads:
            db.add(
                BranchHead(
                    branch_id=ids[h.branch_id],
                    scene_id=ids[h.scene_id],
                    draft_revision_id=ids.get(h.draft_revision_id),
                    accepted_revision_id=ids.get(h.accepted_revision_id),
                )
            )
        db.flush()
        for x in data.canon_commits:
            db.add(
                CanonCommit(
                    id=ids[x.id],
                    project_id=p.id,
                    branch_id=ids[x.branch_id],
                    parent_id=ids.get(x.parent_id),
                    scene_id=ids[x.scene_id],
                    revision_id=ids[x.revision_id],
                    validation_id=ids[x.validation_id],
                    snapshot=remap_refs(x.snapshot, ids),
                    fact_ids=[ids[f] for f in x.fact_ids],
                    created_at=x.created_at,
                )
            )
        db.flush()
        for x in data.chapters:
            db.add(
                Chapter(
                    id=ids[x.id],
                    project_id=p.id,
                    book_id=ids[x.book_id],
                    title=x.title,
                    order=x.order,
                    created_at=x.created_at,
                )
            )
        db.flush()
        for x in data.chapter_scenes:
            db.add(
                ChapterScene(chapter_id=ids[x.chapter_id], scene_id=ids[x.scene_id], order=x.order)
            )
        audit_by_id = {x.id: x for x in data.audits}
        release_by_id = {x.id: x for x in data.releases}
        historical_by_id = {x.id: x for x in data.historical_books}

        def map_historical(historical_id):
            original = historical_by_id[historical_id]
            return remap_refs(original.manifest, ids)

        mapped_audits, mapped_releases, visiting = {}, {}, set()

        def map_audit(audit_id):
            if audit_id in mapped_audits:
                return mapped_audits[audit_id]
            marker = ("audit", audit_id)
            if marker in visiting:
                raise ValueError("Цикл в зависимостях аудита")
            visiting.add(marker)
            original = audit_by_id[audit_id]
            content = remap_refs(original.manifest, ids)
            for entry in content.get("scenes", []):
                if isinstance(entry.get("source"), dict):
                    entry["source_hash"] = manifest_hash(entry["source"])
            for old, entry in zip(
                original.manifest.get("previous_releases", []), content.get("previous_releases", [])
            ):
                if old.get("historical_source_id"):
                    previous = historical_by_id.get(old["historical_source_id"])
                    if (
                        not previous
                        or previous.book_id != old.get("book_id")
                        or previous.manifest_sha256 != old.get("sha256")
                        or previous.manifest != old.get("manifest")
                    ):
                        raise ValueError("Некорректная историческая зависимость аудита")
                    entry["manifest"] = map_historical(previous.id)
                    entry["sha256"] = manifest_hash(entry["manifest"])
                    continue
                old_release = release_by_id.get(old.get("release_id"))
                if (
                    old_release is None
                    or old.get("book_id") != old_release.book_id
                    or old.get("sha256") != old_release.manifest_sha256
                    or old.get("manifest") != old_release.manifest
                ):
                    raise ValueError("Некорректная зависимость аудита")
                mapped = map_release(old_release.id)
                entry["manifest"] = mapped
                entry["sha256"] = manifest_hash(mapped)
            new_hash = manifest_hash(content)
            report = remap_refs(original.report, ids)
            report["manifest_sha256"] = new_hash
            report["restored_unverified"] = True
            mapped_audits[audit_id] = (content, new_hash, report)
            visiting.remove(marker)
            return mapped_audits[audit_id]

        def map_release(release_id):
            if release_id in mapped_releases:
                return mapped_releases[release_id]
            marker = ("release", release_id)
            if marker in visiting:
                raise ValueError("Цикл в зависимостях релиза")
            visiting.add(marker)
            original = release_by_id[release_id]
            content = remap_refs(original.manifest, ids)
            for old, entry in zip(
                original.manifest.get("previous_releases", []), content.get("previous_releases", [])
            ):
                if old.get("historical_source_id"):
                    previous = historical_by_id.get(old["historical_source_id"])
                    if (
                        not previous
                        or previous.book_id != old.get("book_id")
                        or previous.manifest_sha256 != old.get("sha256")
                    ):
                        raise ValueError("Некорректная историческая зависимость релиза")
                    entry["sha256"] = manifest_hash(map_historical(previous.id))
                    continue
                previous = release_by_id.get(old.get("release_id"))
                if (
                    previous is None
                    or old.get("book_id") != previous.book_id
                    or old.get("sha256") != previous.manifest_sha256
                ):
                    raise ValueError("Некорректная зависимость релиза")
                entry["sha256"] = manifest_hash(map_release(previous.id))
            audit_id = original.manifest.get("book_audit_id")
            if audit_id:
                _, content["audit_manifest_sha256"], content["audit_report"] = map_audit(audit_id)
            mapped_releases[release_id] = content
            visiting.remove(marker)
            return content

        for x in data.historical_books:
            content = map_historical(x.id)
            db.add(
                HistoricalBookSource(
                    id=ids[x.id],
                    project_id=p.id,
                    book_id=ids[x.book_id],
                    source_file_id=ids[x.source_file_id],
                    manifest=content,
                    manifest_sha256=manifest_hash(content),
                    status=x.status,
                    created_at=x.created_at,
                )
            )
        db.flush()
        for x in data.audits:
            content, new_hash, report = map_audit(x.id)
            db.add(
                BookAudit(
                    id=ids[x.id],
                    project_id=p.id,
                    book_id=ids[x.book_id],
                    status="restored_unverified",
                    binding=x.binding,
                    manifest=content,
                    manifest_sha256=new_hash,
                    report=report,
                    created_at=x.created_at,
                    fence=0,
                    lease=0,
                    due=0,
                )
            )
        db.flush()
        for x in data.releases:
            content = map_release(x.id)
            db.add(
                BookRelease(
                    id=ids[x.id],
                    project_id=p.id,
                    book_id=ids[x.book_id],
                    canon_commit_id=ids[x.canon_commit_id],
                    manifest=content,
                    manifest_sha256=manifest_hash(content),
                    created_at=x.created_at,
                )
            )
        db.flush()
        if not any(x.is_main for x in data.branches):
            main_branch(db, p.id)
        for x in data.entities:
            db.add(
                Entity(
                    id=ids[x.id],
                    project_id=p.id,
                    name=x.name,
                    kind=x.kind,
                    description=x.description,
                    aliases=x.aliases,
                )
            )
        db.flush()
        for x in data.storyline_deadlines:
            db.add(
                StorylineDeadline(
                    id=ids[x.id],
                    project_id=p.id,
                    entity_id=ids[x.entity_id],
                    due_book_id=ids[x.due_book_id],
                    description=x.description,
                )
            )
        imported_styles = []
        for x in data.style_cards:
            card = StyleCard(
                id=ids[x.id],
                project_id=p.id,
                scope=x.scope,
                target_id=ids.get(x.target_id, x.target_id),
                parent_id=None,
                title=x.title,
                fields=x.fields,
                locks=x.locks,
                samples=x.samples,
                created_at=x.created_at,
                approved_at=x.approved_at,
            )
            db.add(card)
            imported_styles.append((card, x))
        db.flush()
        for card, original in imported_styles:
            card.parent_id = ids.get(original.parent_id)
        imported_events = []
        for x in data.world_events:
            event = WorldEvent(
                id=ids[x.id],
                project_id=p.id,
                entity_id=ids[x.entity_id],
                predicate=x.predicate,
                value=x.value,
                at=x.at,
                reading_order=x.reading_order,
                layer=x.layer,
                holder_id=ids.get(x.holder_id),
                source=x.source,
                basis_id=None,
                timing=remap_refs(x.timing, ids),
            )
            db.add(event)
            imported_events.append((event, x))
        db.flush()
        for event, original in imported_events:
            event.basis_id = ids.get(original.basis_id)
        for x in data.assertion_time_anchors:
            fact = db.get(Fact, ids[x.fact_id])
            revision = db.get(Revision, ids[x.revision_id])
            db.add(AssertionTimeAnchor(
                id=ids[x.id], project_id=p.id, scene_id=ids[x.scene_id],
                revision_id=revision.id, fact_id=fact.id,
                fingerprint=assertion_fingerprint(fact, revision), at=x.at,
                calendar_id=x.calendar_id, layer=x.layer, justification=x.justification,
                version=x.version,
            ))
        for x in data.scene_scopes:
            db.add(
                SceneScope(
                    project_id=p.id,
                    scene_id=ids[x.scene_id],
                    at=x.at,
                    reading_order=x.reading_order,
                    calendar_id=x.calendar_id,
                    layer=x.layer,
                    pov_id=ids.get(x.pov_id),
                    plan_id=ids.get(x.plan_id),
                )
            )
        for x in data.protected_spans:
            db.add(
                ProtectedSpan(
                    id=ids[x.id],
                    project_id=p.id,
                    scene_id=ids[x.scene_id],
                    revision_id=ids[x.revision_id],
                    quote=x.quote,
                    sha256=x.sha256,
                    start_offset=x.start_offset,
                    active=x.active,
                )
            )
        for x in data.canon_changes:
            impact = remap_refs(x.impact, ids)
            impact["archive_original_status"] = x.status
            db.add(
                CanonChange(
                    id=ids[x.id],
                    project_id=p.id,
                    old_id=ids.get(x.old_id),
                    proposed_id=ids.get(x.proposed_id),
                    new_fact=x.new_fact,
                    reason=x.reason,
                    base_hash=x.base_hash,
                    impact=impact,
                    status="stale_import" if x.status == "proposed" else x.status,
                    created_at=x.created_at,
                    decided_at=x.decided_at,
                    result_id=ids.get(x.result_id),
                )
            )
        db.flush()
        for x in data.revalidations:
            db.add(
                Revalidation(
                    id=ids[x.id],
                    project_id=p.id,
                    change_id=ids.get(x.change_id),
                    trigger_id=x.trigger_id,
                    trigger_kind=x.trigger_kind,
                    scene_id=ids[x.scene_id],
                    revision_id=ids[x.revision_id],
                    status="pending",
                    reason="После восстановления нужна новая проверка",
                    attempts=0,
                    created_at=x.created_at,
                )
            )
        for x in data.history:
            db.add(
                ArchiveHistory(
                    id=ids[x.id],
                    project_id=p.id,
                    kind=x.kind,
                    data=remap_refs(safe_data(x.kind, x.data, True), ids),
                )
            )
        for x in data.attestations:
            db.add(
                RestoreAttestation(
                    id=ids[x.id],
                    project_id=p.id,
                    content_sha256=x.content_sha256,
                    actor=x.actor,
                    created_at=x.created_at,
                )
            )
        db.flush()
        if expected_content_hash:
            restored_zip = export_archive(p.id, db).body
            restored_manifest = json.loads(
                zipfile.ZipFile(io.BytesIO(restored_zip)).read("manifest.json")
            )
            if restored_manifest.get("content_sha256") != expected_content_hash:
                raise ValueError("Контрольный хеш после восстановления не совпадает")
        db.commit()
        return {
            "id": p.id,
            "title": p.title,
            "status": p.status,
            "restored_unverified": True,
            "content_sha256": expected_content_hash,
            "content_hash_verified": bool(expected_content_hash),
            "warnings": [
                "Восстановлены данные реализованных модулей; импортированный канон требует проверки."
            ],
        }
    except (
        ValueError,
        KeyError,
        TypeError,
        UnicodeDecodeError,
        zipfile.BadZipFile,
        ValidationError,
    ) as exc:
        db.rollback()
        raise HTTPException(422, f"Архив не импортирован: {exc}") from exc


def project_content_digest(db: Session, project_id: str) -> str:
    raw = export_archive(project_id, db).body
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        return json.loads(z.read("manifest.json"))["content_sha256"]


@router.get("/projects/{project_id}/restoration")
def restoration_status(project_id: str, db: Session = Depends(get_db)):
    obj = project(db, project_id)
    return {
        "restored_unverified": obj.restored_unverified,
        "content_sha256": project_content_digest(db, project_id),
        "scope": "тексты, форматирование, мир, планы, факты, главы и ветки",
        "warning": "Подтверждение закрепляет текущий импортированный материал как авторскую основу; AI-проверки и старые аудиты остаются непроверенными.",
    }


@router.post("/projects/{project_id}/restoration/attest")
def attest_restoration(project_id: str, body: RestoreConfirmation, db: Session = Depends(get_db)):
    obj = project(db, project_id, True)
    if not obj.restored_unverified:
        raise HTTPException(409, "Проект не ожидает подтверждения импорта")
    if body.confirm is not True:
        raise HTTPException(422, "Требуется подтверждение авторской основы")
    actual = project_content_digest(db, project_id)
    if actual != body.content_sha256:
        raise HTTPException(409, "Материал изменился, повторно проверьте импорт")
    attestation = RestoreAttestation(
        id=uid(), project_id=project_id, content_sha256=actual, actor="owner"
    )
    db.add(attestation)
    obj.restored_unverified = False
    db.commit()
    return {
        "restored_unverified": False,
        "content_sha256": actual,
        "attestation_id": attestation.id,
        "notice": "Ранее импортированные отчёты и AI-аудиты не считаются заново проверенными.",
    }
