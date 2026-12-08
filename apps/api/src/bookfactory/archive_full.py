"""Portable archive for all data types currently implemented by this application."""

import hashlib
import io
import json
import zipfile
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import DateTime, ForeignKey, String, or_, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base, get_db
from . import archive_evidence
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
    origin: Literal["ai", "manual"] | None = None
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
    auto_state_fact_ids: list[str] | None = None
    created_at: datetime


class CanonFactLinkRecord(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str
    scene_id: str
    before_revision_id: str
    after_revision_id: str
    before_report_id: str
    after_report_id: str
    evidence: dict
    evidence_sha256: str = Field(pattern=r'^[0-9a-f]{64}$')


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
    primary_status: str | None = None
    primary_error: str | None = None
    primary_report: dict | None = None
    verification_binding: dict | None = None
    verification_status: str | None = None
    verification_report: dict | None = None
    archived_original: dict | None = None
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


class ArchivedDecisionRecord(BaseModel):
    id: str
    scene_id: str
    revision_id: str
    fact_id: str
    provenance: dict


class ArchivedCandidateResolutionRecord(BaseModel):
    id: str
    scene_id: str
    revision_id: str
    fact_id: str
    original: dict


class ArchivedOmissionProposalRecord(BaseModel):
    id: str
    scene_id: str
    revision_id: str
    validation_id: str
    entity_id: str
    object_entity_id: str | None = None
    recipient_entity_id: str | None = None
    canonical_refs: list[dict] = Field(default_factory=list, max_length=100)
    original: dict


class ArchivedDecisionCanonRecord(BaseModel):
    id: str
    scene_id: str
    revision_id: str
    commit_id: str
    original_fact_id: str
    decision_id: str
    validation_id: str
    accepted_fact_id: str
    evidence: dict
    evidence_hash: str
    identity_bindings: dict


class ArchivedDecisionEventRecord(BaseModel):
    id: str
    scene_id: str
    revision_id: str
    commit_id: str
    original_fact_id: str
    decision_id: str
    validation_id: str
    actor_entity_id: str
    original: dict
    actor_snapshot: dict


class AnchorDisclosureArchiveRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_table: str
    payload: dict
    archived_at: int
    payload_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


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
    canon_fact_revision_links: list[CanonFactLinkRecord] = Field(default_factory=list, max_length=100000)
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
    archived_decisions: list[ArchivedDecisionRecord] = Field(default_factory=list, max_length=100000)
    archived_candidate_resolutions: list[ArchivedCandidateResolutionRecord] = Field(default_factory=list, max_length=100000)
    archived_omission_proposals: list[ArchivedOmissionProposalRecord] = Field(default_factory=list, max_length=100000)
    archived_decision_canon: list[ArchivedDecisionCanonRecord] = Field(default_factory=list, max_length=100000)
    archived_decision_events: list[ArchivedDecisionEventRecord] = Field(default_factory=list, max_length=100000)
    anchor_disclosure_archive: list[AnchorDisclosureArchiveRecord] = Field(default_factory=list, max_length=100000)
    historical_books: list[HistoricalBookRecord] = Field(default_factory=list, max_length=50000)


def values(obj, names):
    return {name: getattr(obj, name) for name in names}


def remap_refs(value, ids, field=""):
    # Text can itself look like a UUID; only fields that actually carry
    # references and snapshot dictionary keys are eligible for remapping.
    if field in {"archived_style_confirmation", "archived_semantic_auto_carry", "archived_scene_final_checkpoint", "archived_literary_carry", "archived_scene_inplace_resume", "archived_lqe_resume_link", "archived_scene_resume_intent", "archived_story_event_bundle", "archived_fact_state_bundle", "archived_auto_fact_state_origin", "archived_chapter_finding_bundle", "archived_scene_disclosure_bundle", "archived_scene_triage_bundle", "archived_stage_attempt", "archived_semantic_pair", "archived_semantic_guard", "archived_review_reuse", "archived_review_reuse_intent", "archived_batch_warning", "archived_batch_disclosure", "archived_scene_preflight", "archived_scene_pipeline_intent", "archived_scene_stage_evidence", "archived_chapter_audit_evidence", "archived_review_reuse_chain_intent"}:
        # Original run IDs and hashes are evidence, not local references.
        return value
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


def remap_decision_history(provenance, ids):
    # The run and decision are immutable historical evidence. Only the
    # explicit local binding follows regenerated entity IDs.
    if "local_identity" not in provenance:
        return provenance
    return {**provenance, "local_identity": remap_refs(provenance["local_identity"], ids)}


def utc_archive(data: Archive) -> Archive:
    """SQLite returns naive UTC. Normalize typed dates only, never raw evidence."""
    groups = {}
    for name in type(data).model_fields:
        rows = getattr(data, name)
        if not isinstance(rows, list):
            continue
        normalized = []
        for row in rows:
            if not isinstance(row, BaseModel):
                normalized.append(row)
                continue
            dates = {
                key: (value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc))
                for key, value in vars(row).items() if isinstance(value, datetime)
            }
            normalized.append(row.model_copy(update=dates) if dates else row)
        groups[name] = normalized
    return data.model_copy(update=groups)


def content_hash(data: Archive) -> str:
    return _stored_content_hash(utc_archive(data))


def _stored_content_hash(data: Archive) -> str:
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
    if data.canon_fact_revision_links:
        # These proofs require a version 3 archive with original IDs.
        fields['canon_fact_revision_links'] = data.canon_fact_revision_links
    if data.storyline_deadlines:
        fields["storyline_deadlines"] = data.storyline_deadlines
    if data.assertion_time_anchors:
        # The fingerprint contains revision IDs, which change at import.  It is
        # verified separately and derived again after remapping.
        label(data.assertion_time_anchors, "anchor:", lambda x: (ref(x.scene_id), ref(x.revision_id), ref(x.fact_id), x.at, x.calendar_id, x.layer))
        fields["assertion_time_anchors"] = data.assertion_time_anchors
    if data.archived_decisions:
        label(data.archived_decisions, "decision-history:", lambda x: remap_decision_history(x.provenance, labels))
        fields["archived_decisions"] = data.archived_decisions
    if data.archived_candidate_resolutions:
        label(data.archived_candidate_resolutions, "candidate-history:", lambda x: x.original)
        fields["archived_candidate_resolutions"] = data.archived_candidate_resolutions
    if data.archived_decision_canon or data.archived_decision_events or data.archived_omission_proposals:
        label(data.validations, "validation:", lambda x: (
            ref(x.scene_id), ref(x.revision_id), x.status, x.created_at.isoformat()))
    if data.archived_omission_proposals:
        label(data.archived_omission_proposals, "omission-history:", lambda x: x.original)
        fields["archived_omission_proposals"] = data.archived_omission_proposals
    if data.archived_decision_canon:
        label(data.archived_decision_canon, "decision-canon:", lambda x: (
            ref(x.commit_id), ref(x.decision_id), ref(x.accepted_fact_id)))
        fields["archived_decision_canon"] = data.archived_decision_canon
    if data.archived_decision_events:
        label(data.archived_decision_events, "decision-event:", lambda x: x.original)
        fields["archived_decision_events"] = data.archived_decision_events
    normalized = {
        "title": data.title,
        "description": data.description,
        "wizard_config": data.wizard_config.model_dump(mode="json"),
    }
    for name, records in fields.items():
        rows = []
        for item in records:
            row = item.model_dump(mode="json")
            if name in {"archived_decisions", "archived_decision_events", "archived_candidate_resolutions", "archived_omission_proposals"}:
                # Original IDs are evidence, not references in the new project.
                original_field = "provenance" if name == "archived_decisions" else "original"
                provenance = row.pop(original_field)
                if name == "archived_omission_proposals":
                    for optional in ("object_entity_id", "recipient_entity_id"):
                        if row.get(optional) is None:
                            row.pop(optional, None)
                    if not row.get("canonical_refs"):
                        row.pop("canonical_refs", None)
                actor_snapshot = row.pop("actor_snapshot") if name == "archived_decision_events" else None
                row = remap_refs(row, labels)
                row[original_field] = remap_decision_history(provenance, labels) if name == "archived_decisions" else provenance
                if name == "archived_decision_events":
                    row["actor_snapshot"] = actor_snapshot
                rows.append(row)
                continue
            if name == "entities" and not row.get("aliases"):
                row.pop("aliases", None)
            if name == "documents" and row.get("origin") is None:
                row.pop("origin", None)
            if name == "world_events" and row.get("timing") is None:
                row.pop("timing", None)
            if name == "scene_scopes" and row.get("calendar_id") is None:
                row.pop("calendar_id", None)
            if name == "assertion_time_anchors":
                row.pop("fingerprint", None)
            if name == "archived_decision_canon":
                row.pop("evidence_hash", None)
                row["evidence"]["decision"] = ref(row["evidence"].get("decision"))
                row["evidence"]["validation"] = ref(row["evidence"].get("validation"))
                original_proposal = row["identity_bindings"].pop("original_proposal", None)
                row = remap_refs(row, labels)
                row["identity_bindings"]["original_proposal"] = original_proposal
                rows.append(row)
                continue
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


def validate_archived_canonical(db, project_id, row, revision):
    """Recheck original evidence and local identity; never re-activate proof."""
    from .archived_omission_proposals import ArchivedOmissionProposal
    from .portable_review_bundle import verify_canonical
    origin = row.original
    canonical = origin.get("canonical_evidence", []) if isinstance(origin, dict) else None
    if not isinstance(canonical, list) or not isinstance(row.canonical_refs, list) or len(canonical) != len(row.canonical_refs):
        raise ValueError("Неполная история канонических пропусков")
    if canonical:
        archive_evidence.check_restored_chain(db, project_id, row)
    others = db.scalars(select(ArchivedOmissionProposal).where(ArchivedOmissionProposal.project_id == project_id)).all()
    seen = set()
    for saved, refs in zip(canonical, row.canonical_refs):
        if not isinstance(refs, dict) or set(refs) != {"fact_id", "commit_id", "validation_id"}:
            raise ValueError("Некорректные ссылки канонического пропуска")
        fact, commit, report = db.get(Fact, refs["fact_id"]), db.get(CanonCommit, refs["commit_id"]), db.get(Validation, refs["validation_id"])
        verify_canonical(saved, revision.text)
        source, link = saved["fact"], saved["link"]
        if (not fact or not commit or not report or any(x.project_id != project_id for x in (fact, commit, report))
            or commit.scene_id != row.scene_id or commit.revision_id != row.revision_id
            or commit.validation_id != report.id or report.scene_id != row.scene_id or report.revision_id != row.revision_id
            or report.status != saved["acceptance_report"]["status"]
            or fact.source_revision_id != row.revision_id or fact.id not in (commit.fact_ids or [])
            or any(getattr(fact, key) != source.get(key) for key in ("subject", "predicate", "value", "source_type", "status",
                "quote", "quote_sha256", "start_offset", "end_offset", "modality", "holder", "basis_event_id"))
            or not any(bundle == link["evidence"]["proof_bundle"] for bundle in origin.get("review_bundles", []))
            or not any(item.get("proof_id") == link["proof_id"] and item.get("run") == link["evidence"]["intention_review_run"]
                       for item in origin.get("intention_runs", []) if isinstance(item, dict))
            or fact.id in seen
            or sum(1 for other in others for ref in (other.canonical_refs or []) if isinstance(ref, dict) and ref.get("fact_id") == fact.id) != 1):
            raise ValueError("История канонического факта не соответствует локальным данным")
        seen.add(fact.id)


def require_archived_canonical_completeness(db, project_id, scene_id):
    """Fail closed if a retained accepted fact lost its historical link."""
    from .archived_omission_proposals import ArchivedOmissionProposal
    from .omission_canon import OmissionCanonProvenance
    from .literature import Revision
    facts = db.scalars(select(Fact).join(Revision, Revision.id == Fact.source_revision_id).where(
        Fact.project_id == project_id, Fact.status == "accepted", Fact.source_type == "omission_correction",
        Revision.scene_id == scene_id)).all()
    rows = db.scalars(select(ArchivedOmissionProposal).where(
        ArchivedOmissionProposal.project_id == project_id, ArchivedOmissionProposal.scene_id == scene_id)).all()
    for fact in facts:
        live = db.scalars(select(OmissionCanonProvenance).where(
            OmissionCanonProvenance.project_id == project_id, OmissionCanonProvenance.fact_id == fact.id)).all()
        archived = [ref for row in rows for ref in (row.canonical_refs or []) if isinstance(ref, dict) and ref.get("fact_id") == fact.id]
        if len(live) + len(archived) != 1:
            raise ValueError("У принятого намерения отсутствует единственный источник")


def require_no_archived_canonical_export(rows):
    if any(row.get("canonical_refs") or (isinstance(row.get("original"), dict) and row["original"].get("canonical_evidence")) for row in rows):
        raise HTTPException(409, "Экспорт архивных канонических пропусков пока не поддерживается")


@router.get("/projects/{project_id}/archive-export")
def export_archive(
    project_id: str, db: Session = Depends(get_db), include_history_payload: bool = False,
    include_evidence: bool = False,
):
    # Serialize the complete snapshot with project-scoped author writes.
    p = project(db, project_id, lock=True)
    # Until the bounded attempt journal can be restored with its pessimistic
    # limit, silently dropping it would permit extra attempts after import.
    # Include corrupt cross-project references as well as correctly scoped rows.
    from .semantic_auto_carry import SemanticAutoCarryAttempt
    from .semantic_pair_tasks import SemanticPairTask
    from .chapter_audits import ChapterAudit
    from .branches import CanonCommit
    try:
        with db.begin_nested():
            journal_rows=db.scalars(select(SemanticAutoCarryAttempt).where(or_(
                SemanticAutoCarryAttempt.project_id==project_id,
                SemanticAutoCarryAttempt.task_id.in_(select(SemanticPairTask.id).where(SemanticPairTask.project_id==project_id)),
                SemanticAutoCarryAttempt.audit_id.in_(select(ChapterAudit.id).where(ChapterAudit.project_id==project_id)),
                SemanticAutoCarryAttempt.canon_head_id.in_(select(CanonCommit.id).where(CanonCommit.project_id==project_id)),
            )).with_for_update(nowait=True)).all()
    except OperationalError as exc:
        raise HTTPException(409,'Журнал автоматических проверок занят, повторите экспорт позже') from exc
    from .omission_canon import OmissionCanonProvenance
    if not include_evidence and db.scalar(select(OmissionCanonProvenance.id).where(OmissionCanonProvenance.project_id == project_id).limit(1)):
        raise HTTPException(409, "Экспорт происхождения канонических пропусков пока не поддерживается")
    # Include links that reference this project's objects even when a damaged
    # row falsely claims a different project, so that it cannot disappear.
    from .auto_fact_state_origin import AutoFactStateOrigin
    from .branches import CanonCommit
    state_origins=db.scalars(select(AutoFactStateOrigin).where(or_(
        AutoFactStateOrigin.project_id == project_id,
        AutoFactStateOrigin.fact_id.in_(select(Fact.id).where(Fact.project_id == project_id)),
        AutoFactStateOrigin.commit_id.in_(select(CanonCommit.id).where(CanonCommit.project_id == project_id)),
    ))).all()
    include_evidence = include_evidence or db.get(archive_evidence.RestoredEvidence, project_id) is not None
    if journal_rows and not include_evidence:
        raise HTTPException(409,'Для журнала автоматических проверок нужен архив с доказательствами')
    if any(row.project_id!=project_id for row in journal_rows):
        raise HTTPException(409,'Журнал автоматических проверок ссылается на другой проект')
    from .literary_carry_record import LiteraryCarryRecord
    from .campaigns import Chapter
    journal_scopes={}
    for row in journal_rows:
        task=db.get(SemanticPairTask,row.task_id)
        audit=db.get(ChapterAudit,row.audit_id)
        head=db.get(CanonCommit,row.canon_head_id)
        scene=db.get(Scene,task.scene_id) if task else None
        chapter=db.get(Chapter,audit.chapter_id) if audit else None
        record=db.get(LiteraryCarryRecord,row.carry_id) if row.carry_id else None
        if (not task or not audit or not head or not scene or not chapter or task.project_id!=project_id
            or audit.project_id!=project_id or head.project_id!=project_id or scene.project_id!=project_id
            or chapter.project_id!=project_id or audit.branch_id!=head.branch_id or head.scene_id!=scene.id
            or not isinstance(task.snapshot,dict) or task.snapshot.get('after_revision_id')!=head.revision_id
            or (row.carry_id and (not record or record.project_id!=project_id or record.audit_id!=row.audit_id
                                  or record.new_canon_head_id!=row.canon_head_id))):
            raise HTTPException(409,'Нарушена связь журнала автоматических проверок с проектом')
        journal_scopes[row.id]=(scene.id,chapter.id)
    from .batch_disclosure import BatchDisclosureIntent, BatchDisclosureResult, BatchDisclosureTask, BatchDisclosureWire, BatchDisclosureRelease, BatchWriterFence, BatchWriterFenceRelease
    from .jobs import Run
    writer_fences=db.scalars(select(BatchWriterFence).where(or_(
        BatchWriterFence.project_id==project_id,
        BatchWriterFence.run_id.in_(select(Run.id).where(Run.project_id==project_id)),
    ))).all()
    if writer_fences and not include_evidence:
        raise HTTPException(409,'Для истории отправки текста нужен архив с доказательствами')
    disclosure_intents = db.scalars(select(BatchDisclosureIntent).where(or_(
        BatchDisclosureIntent.project_id == project_id,
        BatchDisclosureIntent.run_id.in_(select(Run.id).where(Run.project_id == project_id)),
        BatchDisclosureIntent.source_run_id.in_(select(Run.id).where(Run.project_id == project_id)),
    ))).all()
    disclosure_ids = {row.id for row in disclosure_intents}
    dispatch_tasks = db.scalars(select(BatchDisclosureTask).where(or_(
        BatchDisclosureTask.project_id == project_id,
        BatchDisclosureTask.intent_id.in_(disclosure_ids),
    ))).all()
    task_ids = {row.id for row in dispatch_tasks}
    dispatch_wires = db.scalars(select(BatchDisclosureWire).where(or_(
        BatchDisclosureWire.project_id == project_id,BatchDisclosureWire.task_id.in_(task_ids)))).all()
    dispatch_releases = db.scalars(select(BatchDisclosureRelease).where(or_(
        BatchDisclosureRelease.project_id == project_id,BatchDisclosureRelease.task_id.in_(task_ids)))).all()
    if (dispatch_tasks or dispatch_wires or dispatch_releases) and not include_evidence:
        raise HTTPException(409,'Для истории отправки раскрытия нужен архив с доказательствами')
    if any(row.project_id!=project_id for row in writer_fences):
        raise HTTPException(409,'История отправки текста относится к другому проекту')
    intent_runs={row.run_id for row in disclosure_intents}
    if any(row.run_id not in intent_runs for row in writer_fences):
        raise HTTPException(409,'Не найдено намерение раскрытия для отправки текста')
    if (any(row.project_id != project_id or row.intent_id not in disclosure_ids for row in dispatch_tasks)
        or any(row.project_id != project_id or row.task_id not in task_ids for row in [*dispatch_wires,*dispatch_releases])):
        raise HTTPException(409,'История отправки относится к другому проекту')
    disclosure_results = db.scalars(select(BatchDisclosureResult).where(or_(
        BatchDisclosureResult.project_id == project_id,
        BatchDisclosureResult.intent_id.in_(disclosure_ids),
    ))).all()
    if any(row.project_id != project_id or row.intent_id not in disclosure_ids for row in disclosure_results):
        raise HTTPException(409, 'История раскрытия относится к другому проекту')
    if disclosure_intents and not include_evidence:
        raise HTTPException(409, 'Для истории раскрытия пакетного черновика нужен архив с доказательствами')
    from .batch_draft_archive import require_portable_batch_state
    portable_batches = require_portable_batch_state(db, project_id, include_evidence)
    from .scene_disclosure import SceneDisclosure
    from .jobs import Run
    from .history import ArchiveHistory
    # Do not wait for a worker holding a task/run lock while export holds the
    # project lock: fail and retry, avoiding both torn proofs and lock inversion.
    try:
        with db.begin_nested():
            disclosure_tasks = db.scalars(select(SceneDisclosure).where(
                SceneDisclosure.project_id == project_id).with_for_update(nowait=True)).all()
            disclosure_runs = db.scalars(select(Run).where(
                Run.project_id == project_id, Run.kind == "write").with_for_update(nowait=True)).all()
    except OperationalError as exc:
        raise HTTPException(409, "История раскрытия сейчас изменяется; повторите экспорт") from exc
    archived_disclosures = db.scalars(select(ArchiveHistory).where(
        ArchiveHistory.project_id == project_id, ArchiveHistory.kind == "scene_disclosure")).all()
    disclosure_ids = {row.id for row in disclosure_tasks}
    for run in disclosure_runs:
        context = (run.routing or {}).get("writer_context")
        prior = context.get("previous_scene") if isinstance(context, dict) else None
        proof = prior.get("disclosure_proof") if isinstance(prior, dict) else None
        if proof is not None and (not isinstance(proof, dict) or proof.get("id") not in disclosure_ids):
            raise HTTPException(409, "Нет исходной проверки раскрытия для задачи автора")
    if (disclosure_tasks or archived_disclosures) and not include_evidence:
        raise HTTPException(409, "Для переноса проверки раскрытия нужен архив с доказательствами")
    from .chapter_finding_adjudication import FindingReview
    try:
        # Finding-review workers lock their task before checking the project.
        # Export already holds the project lock, so never wait for the task.
        with db.begin_nested():
            finding_reviews = db.scalars(select(FindingReview).where(
                FindingReview.project_id == project_id).order_by(FindingReview.id)
                .with_for_update(nowait=True)).all()
    except OperationalError as exc:
        raise HTTPException(409, "История замечаний главы изменяется; повторите экспорт") from exc
    from .history import ArchiveHistory
    archived_finding_reviews = db.scalars(select(ArchiveHistory).where(
        ArchiveHistory.project_id == project_id, ArchiveHistory.kind == "chapter_finding_review")).all()
    if (finding_reviews or archived_finding_reviews) and not include_evidence:
        raise HTTPException(409, "Для переноса проверки замечаний нужен архив с доказательствами")
    from .omission_provenance import OmissionProvenance
    # Reviewed proposals and canonical intentions require isolated history.
    if not include_evidence and db.scalar(select(OmissionProvenance.id).where(OmissionProvenance.project_id == project_id).limit(1)):
        raise HTTPException(409, "Экспорт проверенных доказательств пропусков пока не поддерживается")
    from .omission_proposals import OmissionProposal
    from .archived_omission_proposals import ArchivedOmissionProposal
    archived_omission_proposals = [values(x, ("id", "scene_id", "revision_id", "validation_id", "entity_id", "object_entity_id", "recipient_entity_id", "canonical_refs", "original"))
        for x in db.scalars(select(ArchivedOmissionProposal).where(
            ArchivedOmissionProposal.project_id == project_id)).all()]
    if not include_evidence:
        require_no_archived_canonical_export(archived_omission_proposals)
    from .extraction_decisions import ExtractionDecision
    from .archived_decisions import ArchivedDecision, ArchivedDecisionCanon, ArchivedDecisionEvent
    from .decision_canon import DecisionCanonProvenance, DecisionCanonEvent
    from .semantic import Entity, WorldEvent
    omission_rows = db.scalars(select(OmissionProposal).where(OmissionProposal.project_id == project_id)).all()
    proof_rows = db.scalars(select(OmissionProvenance).where(OmissionProvenance.project_id == project_id)).all()
    canon_rows = db.scalars(select(OmissionCanonProvenance).where(OmissionCanonProvenance.project_id == project_id)).all()
    if any(link.proof_id not in {proof.id for proof in proof_rows} for link in canon_rows):
        raise HTTPException(409, "Нет исходного доказательства канона")
    from .jobs import Run
    intent_runs = db.scalars(select(Run).where(Run.project_id == project_id, Run.kind == "intention_review")).all()
    if any(not isinstance(run.source, dict) or not isinstance(run.source.get("intention_review_context"), dict)
           or run.source["intention_review_context"].get("proposal_id") not in {row.id for row in omission_rows}
           or run.status != "succeeded" for run in intent_runs):
        raise HTTPException(409, "Нельзя перенести неполную историю проверок намерения")
    if any(proof.proposal_id not in {row.id for row in omission_rows} for proof in proof_rows):
        raise HTTPException(409, "Не найдено исходное предложение для доказательства")
    for row in omission_rows:
        report = db.get(Validation, row.validation_id)
        revision = db.get(Revision, row.revision_id)
        entity = db.get(Entity, row.payload.get("subject_entity_id")) if isinstance(row.payload, dict) else None
        snapshot = report.coverage.get("extraction_snapshot_v1") if report and isinstance(report.coverage, dict) else None
        if not revision or not report or not entity or entity.project_id != project_id:
            raise HTTPException(409, "Нельзя сохранить неполную историю пропусков")
        from .omission_proposals import encode, validate_portable_evidence
        record = encode(row)
        try:
            validate_portable_evidence(record, snapshot, revision.text)
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(409, "Нельзя сохранить повреждённую историю пропусков") from exc
        source_report = values(report, ("id", "project_id", "scene_id", "revision_id", "status", "coverage", "issues"))
        original = {"record": record, "snapshot": snapshot, "validation": source_report,
                    "entity": {"id": entity.id, "name": entity.name, "kind": entity.kind}}
        object_id = recipient_id = None
        if row.payload.get("predicate") == "intention":
            intent = row.payload.get("intention")
            if not isinstance(intent, dict):
                raise HTTPException(409, "Не подтверждены ссылки намерения")
            from .intentions import validate_entities
            validate_entities(db, project_id, entity.id, intent, row.payload.get("quote"), revision.text)
            obj, recipient = db.get(Entity, intent["object_entity_id"]), db.get(Entity, intent["recipient_entity_id"])
            object_id, recipient_id = obj.id, recipient.id
            original["intention_entities"] = {"object": {"id": obj.id, "name": obj.name, "kind": obj.kind, "aliases": obj.aliases or []},
                                              "recipient": {"id": recipient.id, "name": recipient.name, "kind": recipient.kind, "aliases": recipient.aliases or []}}
        linked_proofs = [proof for proof in proof_rows if proof.proposal_id == row.id]
        canonical_by_proof = {link.proof_id: link for link in canon_rows if link.proof_id in {proof.id for proof in linked_proofs}}
        if linked_proofs:
            from .portable_review_bundle import capture, verify
            try:
                original["review_bundles"] = []
                for proof in linked_proofs:
                    link = canonical_by_proof.get(proof.id)
                    bundle = link.evidence.get("proof_bundle") if link and isinstance(link.evidence, dict) else capture(db, proof, record, snapshot, source_report, revision)
                    verify(bundle, revision.text)
                    original["review_bundles"].append(bundle)
            except (HTTPException, ValueError, KeyError, TypeError, AttributeError) as exc:
                raise HTTPException(409, "Нельзя перенести исходные ответы моделей и доказательства") from exc
        matching_runs = [run for run in intent_runs if run.source["intention_review_context"]["proposal_id"] == row.id]
        if matching_runs:
            from .portable_review_bundle import capture_intention
            captured = []
            try:
                for run in matching_runs:
                    matches = [bundle for bundle in original.get("review_bundles", [])
                               if run.source["intention_review_context"].get("derivative_run_id") == bundle["derivative_run"]["id"]
                               and run.source["intention_review_context"].get("parent_review_run_id") == bundle["parent_run"]["id"]]
                    if len(matches) != 1:
                        raise ValueError("Не подтверждён исходный набор ответов")
                    link = canonical_by_proof.get(matches[0]["proof_id"])
                    if link:
                        from .portable_review_bundle import verify_intention
                        saved_run = link.evidence.get("intention_review_run")
                        if not isinstance(saved_run, dict) or saved_run.get("id") != run.id:
                            raise ValueError("Не подтверждён запуск намерения")
                        verify_intention(matches[0], saved_run, revision.text)
                    else:
                        saved_run = capture_intention(db, run.id, matches[0], revision.text)
                    captured.append({"proof_id": matches[0]["proof_id"], "run": saved_run})
            except (HTTPException, ValueError, KeyError, TypeError, AttributeError) as exc:
                raise HTTPException(409, "Нельзя перенести ответы проверки намерения") from exc
            original["intention_runs"] = captured
        canonical_refs, canonical_evidence = [], []
        for link in (item for item in canon_rows if item.proof_id in {proof.id for proof in linked_proofs}):
            from .omission_canon import historical_intention_marker
            from .portable_review_bundle import verify_canonical
            fact, commit = db.get(Fact, link.fact_id), db.get(CanonCommit, link.commit_id)
            acceptance = db.get(Validation, commit.validation_id) if commit else None
            try:
                if not fact or not commit or not acceptance:
                    raise ValueError("missing canonical evidence")
                historical_intention_marker(db, project_id, fact)
                saved = {"link": values(link, ("id", "project_id", "scene_id", "revision_id", "commit_id", "proof_id", "fact_id", "evidence", "evidence_hash")),
                    "fact": {**values(fact, ("id", "project_id", "subject", "predicate", "value", "source_type", "status", "source_revision_id", "quote", "quote_sha256", "start_offset", "end_offset", "modality", "holder", "basis_event_id")), "source_scene_id": row.scene_id},
                    "commit": values(commit, ("id", "project_id", "branch_id", "parent_id", "scene_id", "revision_id", "validation_id", "snapshot", "fact_ids")),
                    "acceptance_report": values(acceptance, ("id", "project_id", "scene_id", "revision_id", "status", "coverage", "issues"))}
                verify_canonical(saved, revision.text)
            except (HTTPException, ValueError, KeyError, TypeError, AttributeError) as exc:
                raise HTTPException(409, "Не подтверждены переносимые доказательства принятого намерения") from exc
            canonical_evidence.append(saved)
            canonical_refs.append({"fact_id": fact.id, "commit_id": commit.id, "validation_id": acceptance.id})
        if canonical_evidence:
            original["canonical_evidence"] = canonical_evidence
        archived_omission_proposals.append({"id": row.id, "scene_id": row.scene_id, "revision_id": row.revision_id,
            "validation_id": row.validation_id, "entity_id": entity.id, "object_entity_id": object_id,
            "recipient_entity_id": recipient_id, "canonical_refs": canonical_refs, "original": original})
    from .archived_decision_evidence import validate_decision_provenance
    from .extraction_decisions import encode_decision
    from .archived_candidate_resolutions import ArchivedCandidateResolution, export_original
    from .candidate_resolutions import CandidateResolution, _history as candidate_history
    archived_candidate_resolutions = [values(x, ("id", "scene_id", "revision_id", "fact_id", "original"))
        for x in db.scalars(select(ArchivedCandidateResolution).where(
            ArchivedCandidateResolution.project_id == project_id)).all()]
    candidate_rows = db.scalars(select(CandidateResolution).where(
        CandidateResolution.project_id == project_id)).all()
    for key in {(x.scene_id, x.run_id, x.fact_id) for x in candidate_rows}:
        candidate_history(db, project_id, *key)
    archived_candidate_resolutions.extend({"id": x.id, "scene_id": x.scene_id,
        "revision_id": x.revision_id, "fact_id": x.fact_id, "original": export_original(x)}
        for x in candidate_rows)
    archived_decisions = [values(x, ("id", "scene_id", "revision_id", "fact_id", "provenance"))
        for x in db.scalars(select(ArchivedDecision).where(ArchivedDecision.project_id == project_id)).all()]
    from .anchor_disclosure_archive import AnchorDisclosureArchive
    disclosure_archive = [
        {"source_table": x.source_table, "payload": x.payload, "archived_at": x.archived_at,
         "payload_sha256": manifest_hash(x.payload)}
        for x in db.scalars(select(AnchorDisclosureArchive)).all()
        if isinstance(x.payload, dict) and x.payload.get("project_id") == project_id
    ]
    if include_evidence:
        # Live disclosure runs are historical evidence in a portable archive.
        # They must never be restored into executable task tables.
        from .anchor_disclosure import DisclosureTask
        from .anchor_disclosure_continuation import Continuation
        from .anchor_local_certificate import LocalCertificate

        seen = {(row["source_table"], row["payload"].get("id")): row["payload"]
                for row in disclosure_archive}
        for model in (DisclosureTask, Continuation, LocalCertificate):
            records = db.scalars(select(model).where(model.project_id == project_id).order_by(model.id)).all()
            for record in records:
                payload = {column.name: getattr(record, column.name) for column in model.__table__.columns}
                key = (model.__tablename__, record.id)
                if key in seen:
                    if seen[key] != payload:
                        raise HTTPException(409, "Различается исходная и архивная история сверки привязок")
                    continue
                disclosure_archive.append({"source_table": model.__tablename__, "payload": payload,
                                           "archived_at": record.created_at,
                                           "payload_sha256": manifest_hash(payload)})
                seen[key] = payload
    try:
        for item in disclosure_archive:
            archive_evidence.check_sensitive(item["payload"])
    except (ValueError, TypeError, RecursionError) as exc:
        # Proofs are immutable. Never redact data to make an export succeed.
        raise HTTPException(409, "История сверки содержит закрытые данные и не может быть экспортирована") from exc
    for decision in db.scalars(select(ExtractionDecision).where(ExtractionDecision.project_id == project_id)).all():
        from .jobs import Run
        run = db.get(Run, decision.run_id)
        revision = db.get(Revision, decision.revision_id)
        steps = [s for s in (run.steps if run else []) if s.get("role") == "extractor" and s.get("status") == "succeeded"]
        if not run or not revision or len(steps) != 1:
            raise HTTPException(409, "Исходное извлечение авторского решения недоступно")
        provenance = {"decision": encode_decision(decision), "run": {"id": run.id, "kind": run.kind,
            "project_id": run.project_id, "scene_id": run.scene_id, "source": run.source}, "step": {k: steps[0].get(k)
            for k in ("role", "status", "target_revision_id", "source_manifest_hash", "output", "extraction")}}
        try:
            validate_decision_provenance(provenance, text=revision.text)
        except (ValueError, TypeError, KeyError) as exc:
            raise HTTPException(409, "Повреждено происхождение авторского решения") from exc
        if decision.kind == "resolve_entity" and decision.active:
            entity = db.get(Entity, decision.payload["entity_id"])
            if not entity or entity.project_id != project_id:
                raise HTTPException(409, "Сущность решения отсутствует в проекте")
            provenance["local_identity"] = {
                "original": entity.id, "entity_id": entity.id, "name": entity.name, "kind": entity.kind,
            }
        archived_decisions.append({"id": decision.id, "scene_id": decision.scene_id,
            "revision_id": decision.revision_id, "fact_id": decision.fact_id, "provenance": provenance})
    canon_fields = ("id", "scene_id", "revision_id", "commit_id", "original_fact_id",
                    "decision_id", "validation_id", "accepted_fact_id", "evidence", "evidence_hash")
    archived_decision_canon = [values(x, canon_fields) for x in db.scalars(
        select(ArchivedDecisionCanon).where(ArchivedDecisionCanon.project_id == project_id)).all()]
    historical_links = db.scalars(select(ArchivedDecisionCanon).where(ArchivedDecisionCanon.project_id == project_id)).all()
    for row, link in zip(archived_decision_canon, historical_links):
        row["identity_bindings"] = link.identity_bindings
    for link in db.scalars(select(DecisionCanonProvenance).where(DecisionCanonProvenance.project_id == project_id)).all():
        row = values(link, canon_fields)
        atom = link.evidence.get("correction", {})
        row["identity_bindings"] = {key + "_original": atom.get(key + "_id") for key in ("subject_entity", "holder_entity", "basis_event")}
        row["identity_bindings"].update({key + "_id": atom.get(key + "_id") for key in ("subject_entity", "holder_entity", "basis_event")})
        for key in ("subject_entity", "holder_entity"):
            entity = db.get(Entity, atom.get(key + "_id")) if atom.get(key + "_id") else None
            if entity and entity.project_id != project_id:
                raise HTTPException(409, "Сущность решения относится к другому проекту")
            row["identity_bindings"][key + "_snapshot"] = {"name": entity.name, "kind": entity.kind} if entity else None
        basis = db.get(WorldEvent, atom.get("basis_event_id")) if atom.get("basis_event_id") else None
        if basis and basis.project_id != project_id:
            raise HTTPException(409, "Источник знания относится к другому проекту")
        row["identity_bindings"]["basis_event_snapshot"] = values(basis, ("predicate", "value", "at", "reading_order", "layer", "source")) if basis else None
        row["identity_bindings"]["original_proposal"] = link.evidence.get("verified_proposal")
        row["identity_bindings"]["original_proposal_hash"] = manifest_hash(link.evidence.get("verified_proposal"))
        archived_decision_canon.append(row)
    event_refs = ("id", "scene_id", "revision_id", "commit_id", "original_fact_id", "decision_id", "validation_id", "actor_entity_id")
    archived_decision_events = [values(x, (*event_refs, "original", "actor_snapshot")) for x in db.scalars(
        select(ArchivedDecisionEvent).where(ArchivedDecisionEvent.project_id == project_id)).all()]
    for event in db.scalars(select(DecisionCanonEvent).where(DecisionCanonEvent.project_id == project_id)).all():
        # A known-effect review requires its original model responses and
        # complete world-state evidence. The current portable format stores
        # only an event/report summary; exporting it would lose provenance.
        if (isinstance(event.evidence, dict) and isinstance(event.evidence.get("atom"), dict)
            and event.evidence["atom"].get("consequences") == "known"):
            raise HTTPException(409, "Экспорт доказательств последствий события пока не поддерживается")
        actor, validation = db.get(Entity, event.actor_entity_id), db.get(Validation, event.validation_id)
        if not actor or actor.project_id != project_id or not validation or validation.project_id != project_id:
            raise HTTPException(409, "Отсутствует источник архивируемого события")
        original = {"event": values(event, (*event_refs, "project_id", "action", "at", "calendar_id", "layer", "atom_hash", "evidence", "evidence_hash")),
                    "validation": values(validation, ("id", "project_id", "scene_id", "revision_id", "status", "coverage", "issues"))}
        archived_decision_events.append({**values(event, event_refs), "original": original,
            "actor_snapshot": {"original_id": actor.id, "name": actor.name, "kind": actor.kind}})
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
    from .jobs import Run
    known_generated_documents = {step.get("document_id") for run in db.scalars(select(Run).where(Run.project_id == project_id)).all()
                                 for step in (run.steps or []) if isinstance(step, dict) and step.get("document_id")}
    validations = db.scalars(
        select(Validation)
        .where(Validation.project_id == project_id)
        .order_by(Validation.created_at, Validation.id)
    ).all()
    if any((v.coverage or {}).get("story_events") for v in validations) and not include_evidence:
        raise HTTPException(409, "Для сюжетных событий необходим архив с доказательствами")
    from .portable_story_event import capture as capture_story_events
    event_bundles = {}
    for report in validations:
        if not (report.coverage or {}).get("story_events"):
            continue
        revision = db.get(Revision, report.revision_id)
        if not revision or revision.scene_id != report.scene_id:
            raise HTTPException(409, "Не найдена ревизия сюжетных событий")
        try:
            event_bundles[report.id] = capture_story_events(db, report, revision.text)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise HTTPException(409, "Не удалось подтвердить доказательства сюжетных событий") from exc
    if any((v.coverage or {}).get('fact_states') for v in validations) and not include_evidence:
        raise HTTPException(409, 'Для проверенных состояний необходим архив с доказательствами')
    from .portable_fact_state import capture as capture_fact_states
    state_bundles = {}
    for report in validations:
        if not (report.coverage or {}).get('fact_states'):
            continue
        revision=db.get(Revision,report.revision_id)
        if not revision or revision.scene_id!=report.scene_id:
            raise HTTPException(409, 'Не найдена ревизия состояния')
        try:
            state_bundles[report.id]=capture_fact_states(db,report,revision.text)
        except (ValueError,KeyError,TypeError,AttributeError) as exc:
            raise HTTPException(409, 'Не удалось подтвердить доказательства состояний') from exc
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
    from .canon_fact_link import CanonFactLink
    canon_fact_links = db.scalars(select(CanonFactLink).where(CanonFactLink.project_id == project_id)).all()
    if canon_fact_links and not include_evidence:
        raise HTTPException(409, 'Для связей фактов необходим архив с доказательствами')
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
        select(BookAudit).where(BookAudit.project_id == project_id, or_(BookAudit.report.is_not(None), BookAudit.primary_report.is_not(None)))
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
    try:
        history = [
            {"id": x.id, "kind": x.kind, "data": safe_data(x.kind, x.data,
                include_history_payload or (include_evidence and x.kind in {"style_confirmation", "semantic_auto_carry", "scene_final_checkpoint", "literary_carry", "scene_inplace_resume", "lqe_resume_link", "chapter_finding_review", "scene_disclosure", "scene_triage", "stage_attempt", "semantic_pair", "review_reuse", "review_reuse_intent", "chapter_audit_evidence", "semantic_guard", "batch_warning", "batch_disclosure", "scene_preflight", "scene_pipeline_intent", "scene_stage_evidence", "review_reuse_chain_intent", "auto_fact_state_origin", "scene_resume_intent"}))}
            for x in db.scalars(
                select(ArchiveHistory).where(ArchiveHistory.project_id == project_id)
            ).all()
        ]
    except ValueError as exc:
        raise HTTPException(409, 'Нельзя сохранить историю аудиторов без потери данных') from exc
    from .portable_semantic_auto_carry import capture as capture_auto_carry
    try:
        for row in journal_rows:
            history.append({'id':row.id,'kind':'semantic_auto_carry',
                            'data':{'archived_semantic_auto_carry':capture_auto_carry(row,*journal_scopes[row.id])}})
    except (ValueError,TypeError,KeyError,AttributeError) as exc:
        raise HTTPException(409,'Нельзя сохранить журнал автоматических проверок') from exc
    if portable_batches:
        from .portable_batch_warnings import capture
        try:
            with db.begin_nested():
                for campaign in portable_batches:
                    pins = campaign.config_snapshot['batch_pins']
                    if campaign.job_id:
                        current_run = db.scalar(select(Run).where(Run.id == campaign.job_id).with_for_update(nowait=True).execution_options(populate_existing=True))
                        if not current_run: raise ValueError('Незавершённый запуск занят или отсутствует')
                    for pin in pins:
                        if not isinstance(pin,dict): raise ValueError('Некорректный снимок')
                        run = db.scalar(select(Run).where(Run.id == pin.get('run_id')).with_for_update(nowait=True).execution_options(populate_existing=True))
                        report = db.scalar(select(Validation).where(Validation.id == pin.get('report_id')).with_for_update(nowait=True).execution_options(populate_existing=True))
                        head = db.scalar(select(BranchHead).where(BranchHead.branch_id == campaign.branch_id,
                            BranchHead.scene_id == pin.get('scene_id')).with_for_update(nowait=True).execution_options(populate_existing=True))
                        if not run or not report or not head: raise ValueError('Доказательства заняты или отсутствуют')
                    bundle = capture(db, campaign)
                    history.append({'id':campaign.id,'kind':'batch_warning','data':{'archived_batch_warning':bundle}})
        except (OperationalError, ValueError, TypeError, KeyError, AttributeError) as exc:
            raise HTTPException(409, 'Нельзя перенести очередь предупреждений без подтверждённых доказательств') from exc
    if any(h['kind'] == 'semantic_guard' for h in history) and not include_evidence:
        raise HTTPException(409, 'Для истории извлечений необходим архив с доказательствами')
    from .chapter_audit_ledger import ChapterAuditEvidence
    from .chapter_audits import ChapterAudit
    from .portable_chapter_audit import build as build_audit_evidence
    audit_ids = set(db.scalars(select(ChapterAudit.id).where(ChapterAudit.project_id == project_id)).all())
    from .literary_carry_record import LiteraryCarryRecord
    from .portable_literary_carry import capture as capture_literary_carry
    carry_rows=db.scalars(select(LiteraryCarryRecord).where(or_(
        LiteraryCarryRecord.project_id==project_id, LiteraryCarryRecord.audit_id.in_(audit_ids),
        LiteraryCarryRecord.new_canon_head_id.in_([item.id for item in commits])))).all()
    if (carry_rows or any(h['kind']=='literary_carry' for h in history)) and not include_evidence:
        raise HTTPException(409,'Для истории литературного переноса нужен архив с доказательствами')
    try:
        for row in carry_rows:
            if row.project_id!=project_id or row.audit_id not in audit_ids:
                raise ValueError('Несогласованный проект литературного переноса')
            history.append({'id':row.id,'kind':'literary_carry',
                            'data':{'archived_literary_carry':capture_literary_carry(row)}})
    except (ValueError,TypeError,KeyError,AttributeError) as exc:
        raise HTTPException(409,'Нельзя перенести историю литературного доказательства') from exc
    audit_evidence = db.scalars(select(ChapterAuditEvidence).where(or_(
        ChapterAuditEvidence.project_id == project_id, ChapterAuditEvidence.audit_id.in_(audit_ids)
    )).order_by(ChapterAuditEvidence.id)).all()
    previous_audit_evidence = [h for h in history if h['kind'] == 'chapter_audit_evidence']
    if (audit_evidence or previous_audit_evidence) and not include_evidence:
        raise HTTPException(409, 'Для истории аудита главы нужен архив с доказательствами')
    if audit_evidence:
        try:
            with db.begin_nested():
                audit_map = {a.id:a for a in db.scalars(select(ChapterAudit).where(
                    ChapterAudit.id.in_({x.audit_id for x in audit_evidence})).with_for_update(nowait=True)).all()}
                plans = [row for row in audit_evidence if row.kind == 'plan']
                receipts = [row for row in audit_evidence if row.kind == 'receipt']
                consumed=set()
                for plan in plans:
                    matches=[r for r in receipts if r.audit_id==plan.audit_id and r.fence==plan.fence]
                    if plan.project_id != project_id or len(matches)>1 or plan.audit_id not in audit_map:
                        raise ValueError('Несогласованный журнал аудита')
                    found=matches[0] if matches else None
                    if found: consumed.add(found.id)
                    bundle=build_audit_evidence(audit_map[plan.audit_id],plan,found)
                    history.append({'id':plan.id,'kind':'chapter_audit_evidence',
                                    'data':{'archived_chapter_audit_evidence':bundle}})
                if len(plans)+len(receipts)!=len(audit_evidence) or consumed!={r.id for r in receipts}:
                    raise ValueError('Неполная история аудита')
        except (OperationalError, ValueError, TypeError, KeyError, AttributeError) as exc:
            raise HTTPException(409, 'Нельзя перенести историю аудита главы без потерь') from exc
    from .semantic_pair_tasks import SemanticPairTask, SemanticPairRelease
    try:
        with db.begin_nested():
            project_scene_ids = set(db.scalars(select(Scene.id).where(Scene.project_id == project_id)).all())
            semantic_tasks = db.scalars(select(SemanticPairTask).where(or_(
                SemanticPairTask.project_id == project_id, SemanticPairTask.scene_id.in_(project_scene_ids)
            )).order_by(SemanticPairTask.id).with_for_update(nowait=True)).all()
            if any(task.project_id != project_id or task.scene_id not in project_scene_ids for task in semantic_tasks):
                raise ValueError("Сравнение ссылается на другой проект")
            if db.scalar(select(SemanticPairRelease.id).where(or_(SemanticPairRelease.project_id==project_id,
                SemanticPairRelease.task_id.in_([task.id for task in semantic_tasks]))).limit(1)):
                raise ValueError('Перенос операторского подтверждения сравнения пока недоступен')
            if (semantic_tasks or any(h["kind"] == "semantic_pair" for h in history)) and not include_evidence:
                raise HTTPException(409, "Для истории семантических сравнений необходим архив с доказательствами")
            if semantic_tasks:
                from .semantic_pair_archive import capture
                for task in semantic_tasks:
                    bundle = capture(task)
                    archive_evidence.check_sensitive(bundle)
                    history.append({"id": task.id, "kind": "semantic_pair", "data": {"archived_semantic_pair": bundle}})
    except (OperationalError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise HTTPException(409, "Нельзя перенести историю семантических сравнений без потерь") from exc
    # Snapshot all attempts, including preflight-only and unknown outcomes.
    # Lock runs without waiting while the project lock is held to avoid a
    # project/run lock cycle with an executing worker.
    from .stage_checkpoints import StageAttemptPlan, StageAttemptDispatch, StageCheckpoint, StageReuseDecision, StageReuseIntent, StageReuseChainIntent
    project_run_ids = set(db.scalars(select(Run.id).where(Run.project_id == project_id)).all())
    from .scene_resume import SceneResumeIntent
    resume_rows=db.scalars(select(SceneResumeIntent).where(or_(
        SceneResumeIntent.project_id==project_id,SceneResumeIntent.run_id.in_(project_run_ids),
        SceneResumeIntent.origin_run_id.in_(project_run_ids)))).all()
    resume_history=[h for h in history if h['kind']=='scene_resume_intent']
    if (resume_rows or resume_history) and not include_evidence:
        raise HTTPException(409,'Для истории возобновления нужен архив с доказательствами')
    if resume_rows:
        from .portable_scene_resume import build as build_scene_resume
        try:
            with db.begin_nested():
                locked=db.scalars(select(Run).where(Run.project_id==project_id,
                    Run.id.in_({x.run_id for x in resume_rows})).order_by(Run.id).with_for_update(nowait=True)).all()
                if {x.id for x in locked}!={x.run_id for x in resume_rows}:
                    raise ValueError('Не найдены запуски возобновления')
                for row in resume_rows:
                    if row.project_id!=project_id or row.origin_run_id not in project_run_ids:
                        raise ValueError('История относится к другому проекту')
                    history.append({'id':row.id,'kind':'scene_resume_intent',
                                    'data':{'archived_scene_resume_intent':build_scene_resume(db,row)}})
        except (OperationalError,ValueError,TypeError,KeyError,AttributeError) as exc:
            raise HTTPException(409,'Нельзя перенести историю возобновления без потерь') from exc
    plans = db.scalars(select(StageAttemptPlan).where(or_(
        StageAttemptPlan.project_id == project_id, StageAttemptPlan.run_id.in_(project_run_ids)))
        .order_by(StageAttemptPlan.id)).all()
    if any(plan.project_id != project_id for plan in plans):
        raise HTTPException(409, "Нельзя перенести несогласованную историю этапов")
    # Also find evidence whose foreign Run is ours but whose project column is
    # corrupt. Neither orphaned rows nor cross-project rows may silently vanish.
    dispatch_rows = db.scalars(select(StageAttemptDispatch).where(or_(
        StageAttemptDispatch.project_id == project_id, StageAttemptDispatch.run_id.in_(project_run_ids),
        StageAttemptDispatch.plan_id.in_({plan.id for plan in plans})))).all()
    checkpoint_rows = db.scalars(select(StageCheckpoint).where(or_(
        StageCheckpoint.project_id == project_id, StageCheckpoint.run_id.in_(project_run_ids)))).all()
    reuse_rows = db.scalars(select(StageReuseDecision).where(or_(
        StageReuseDecision.project_id == project_id, StageReuseDecision.run_id.in_(project_run_ids)))
        .order_by(StageReuseDecision.id)).all()
    reuse_intents = db.scalars(select(StageReuseIntent).where(or_(
        StageReuseIntent.project_id == project_id, StageReuseIntent.run_id.in_(project_run_ids),
        StageReuseIntent.origin_run_id.in_(project_run_ids))).order_by(StageReuseIntent.id)).all()
    # Include queued attempts and detect even corrupt cross-project references.
    chain_intents = db.scalars(select(StageReuseChainIntent).where(or_(
        StageReuseChainIntent.project_id == project_id, StageReuseChainIntent.run_id.in_(project_run_ids),
        StageReuseChainIntent.parent_intent_id.in_({x.id for x in reuse_intents}),
        StageReuseChainIntent.plan_id.in_({x.id for x in plans})))).all()
    stage_history = [h for h in history if h["kind"] == "stage_attempt"]
    reuse_history = [h for h in history if h["kind"] == "review_reuse"]
    intent_history = [h for h in history if h["kind"] == "review_reuse_intent"]
    chain_history = [h for h in history if h['kind'] == 'review_reuse_chain_intent']
    if (plans or stage_history or dispatch_rows or checkpoint_rows or reuse_rows or reuse_history or reuse_intents or intent_history or chain_intents or chain_history) and not include_evidence:
        raise HTTPException(409, "Для истории этапов необходим архив с доказательствами")
    seen_dispatches, seen_checkpoints = set(), set()
    if plans:
        from .portable_stage_checkpoint import build_attempt
        try:
            with db.begin_nested():
                attempt_runs = {r.id: r for r in db.scalars(select(Run).where(
                    Run.project_id == project_id, Run.id.in_({x.run_id for x in plans})).with_for_update(nowait=True)).all()}
                for plan in plans:
                    run = attempt_runs.get(plan.run_id)
                    dispatch = db.scalar(select(StageAttemptDispatch).where(StageAttemptDispatch.run_id == plan.run_id,
                                                                          StageAttemptDispatch.fence == plan.fence))
                    if dispatch:
                        seen_dispatches.add(dispatch.id)
                    cp = db.scalar(select(StageCheckpoint).where(StageCheckpoint.run_id == plan.run_id,
                                                               StageCheckpoint.stage_index == plan.stage_index))
                    if cp and (cp.commitment or {}).get("plan_id") != plan.id:
                        cp = None  # Another attempt on the same stage completed.
                    if cp:
                        seen_checkpoints.add(cp.id)
                    validation_id = (cp.commitment or {}).get("validation_id") if cp else None
                    if cp and not isinstance(validation_id, str):
                        raise ValueError("У контрольной точки нет отчёта")
                    validation = db.get(Validation, validation_id) if cp else None
                    if not run:
                        raise ValueError("Нет исходного запуска этапа")
                    bundle = build_attempt(run, plan, dispatch, cp, validation)
                    history.append({"id": plan.id, "kind": "stage_attempt", "data": {"archived_stage_attempt": bundle}})
        except (OperationalError, ValueError, TypeError, KeyError, AttributeError) as exc:
            raise HTTPException(409, "Нельзя перенести историю попыток этапов без потерь") from exc
    if seen_dispatches != {x.id for x in dispatch_rows} or seen_checkpoints != {x.id for x in checkpoint_rows}:
        raise HTTPException(409, "Нельзя перенести неполную или несогласованную историю этапов")
    if reuse_rows:
        from .portable_review_reuse import build as build_reuse
        try:
            with db.begin_nested():
                locked = db.scalars(select(Run).where(Run.project_id == project_id,
                    Run.id.in_({x.run_id for x in reuse_rows})).order_by(Run.id).with_for_update(nowait=True)).all()
                if {x.id for x in locked} != {x.run_id for x in reuse_rows}:
                    raise ValueError('Не найдены исходные запуски повторной проверки')
                for row in reuse_rows:
                    if row.project_id != project_id:
                        raise ValueError('История относится к другому проекту')
                    history.append({'id':row.id, 'kind':'review_reuse', 'data':{'archived_review_reuse':build_reuse(db,row)}})
        except (OperationalError, ValueError, TypeError, KeyError, AttributeError) as exc:
            raise HTTPException(409, 'Нельзя перенести происхождение повторной проверки без потерь') from exc
    if reuse_intents:
        from .portable_review_intent import build as build_reuse_intent
        try:
            with db.begin_nested():
                locked = db.scalars(select(Run).where(Run.project_id == project_id,
                    Run.id.in_({x.run_id for x in reuse_intents})).order_by(Run.id).with_for_update(nowait=True)).all()
                if {x.id for x in locked} != {x.run_id for x in reuse_intents}:
                    raise ValueError('Не найдены запуски намерений повторной проверки')
                for row in reuse_intents:
                    if row.project_id != project_id or row.origin_run_id not in project_run_ids:
                        raise ValueError('Намерение относится к другому проекту')
                    history.append({'id':row.id,'kind':'review_reuse_intent',
                                    'data':{'archived_review_reuse_intent':build_reuse_intent(db,row)}})
        except (OperationalError, ValueError, TypeError, KeyError, AttributeError) as exc:
            raise HTTPException(409, 'Нельзя перенести историю намерений повторной проверки без потерь') from exc
    if chain_intents:
        from .portable_review_chain_intent import build as build_chain_intent
        try:
            with db.begin_nested():
                locked = db.scalars(select(Run).where(Run.project_id == project_id,
                    Run.id.in_({x.run_id for x in chain_intents})).order_by(Run.id).with_for_update(nowait=True)).all()
                if {x.id for x in locked} != {x.run_id for x in chain_intents}:
                    raise ValueError('Не найдены запуски намерений цепочки')
                for row in chain_intents:
                    if row.project_id != project_id:
                        raise ValueError('Намерение цепочки относится к другому проекту')
                    history.append({'id':row.id,'kind':'review_reuse_chain_intent',
                                    'data':{'archived_review_reuse_chain_intent':build_chain_intent(db,row)}})
        except (OperationalError,ValueError,TypeError,KeyError,AttributeError) as exc:
            raise HTTPException(409, 'Нельзя перенести намерение цепочки без потерь') from exc
    # Capture local preflight evidence only as inert history, under no-wait
    # Run locks while the project lock is held.
    from .scene_pipeline_preflight import ROLE as PREFLIGHT_ROLE
    potential = db.scalars(select(Run).where(Run.project_id == project_id)).all()
    from .scene_pipeline_intent import ScenePipelineIntent
    all_project_run_ids = {run.id for run in potential}
    from .scene_pipeline_preflight import SceneLocalCheckpoint
    local_checkpoints=db.scalars(select(SceneLocalCheckpoint).where(or_(SceneLocalCheckpoint.project_id==project_id,
        SceneLocalCheckpoint.run_id.in_(all_project_run_ids)))).all()
    if any(point.project_id!=project_id or point.run_id not in all_project_run_ids for point in local_checkpoints):
        raise HTTPException(409,'Контрольная точка локального этапа не связана с проектом')
    # Never silently discard an experimental plan, dispatch, wire event or
    # response receipt while the portable proof package is unfinished.
    from .scene_stage_evidence import SceneStageEvidence, archive_receipt_lock
    if not archive_receipt_lock(db,project_id,wait=False):
        raise HTTPException(409,'Дождитесь сохранения ответа модели перед экспортом')
    stage_evidence = db.scalars(select(SceneStageEvidence).where(or_(SceneStageEvidence.project_id==project_id,
                 SceneStageEvidence.run_id.in_(all_project_run_ids))).order_by(SceneStageEvidence.run_id,
                 SceneStageEvidence.fence,SceneStageEvidence.kind)).all()
    pipeline_intents = db.scalars(select(ScenePipelineIntent).where(or_(ScenePipelineIntent.project_id == project_id,
        ScenePipelineIntent.run_id.in_(all_project_run_ids))).order_by(ScenePipelineIntent.id)).all()
    from sqlalchemy import inspect
    from .lqe_resume_link import LqeResumeLink
    links=[]
    if db.get_bind().dialect.name!='sqlite' or inspect(db.connection()).has_table(LqeResumeLink.__tablename__):
        links=db.scalars(select(LqeResumeLink).where(or_(LqeResumeLink.project_id==project_id,
            LqeResumeLink.origin_run_id.in_(all_project_run_ids),LqeResumeLink.run_id.in_(all_project_run_ids)))).all()
    local_ids = {row.run_id for row in pipeline_intents}
    if any(point.run_id not in local_ids for point in local_checkpoints):
        raise HTTPException(409,'Контрольная точка не связана с конвейером')
    # A missing immutable intent must never silently discard a recorded local node.
    marked_ids = {run.id for run in potential if isinstance(run.routing,dict)
                  and (run.routing.get('scene_pipeline') == 'local-preflight-v1'
                       or any(isinstance(step,dict) and step.get('role') == PREFLIGHT_ROLE for step in (run.steps or [])))}
    if marked_ids != local_ids:
        raise HTTPException(409,'Неполная история сценового конвейера')
    if (stage_evidence or local_checkpoints or local_ids or any(h['kind'] in {'scene_final_checkpoint','scene_preflight','scene_pipeline_intent','scene_stage_evidence'} for h in history)) and not include_evidence:
        raise HTTPException(409, 'Для истории локальных проверок необходим архив с доказательствами')
    if local_ids:
        from .portable_scene_preflight import capture as capture_preflight
        from .portable_scene_pipeline_intent import capture as capture_pipeline_intent
        try:
            with db.begin_nested():
                local_runs = db.scalars(select(Run).where(Run.project_id == project_id,Run.id.in_(local_ids))
                    .order_by(Run.id).with_for_update(nowait=True).execution_options(populate_existing=True)).all()
                if {run.id for run in local_runs} != local_ids:
                    raise ValueError('Не найдены запуски локальной проверки')
                for run in local_runs:
                    matches = [row for row in pipeline_intents if row.run_id == run.id and row.project_id == project_id]
                    if len(matches) != 1:
                        raise ValueError('Не найдено намерение сценового конвейера')
                    linked=[link for link in links if link.run_id==run.id]
                    if bool(run.routing.get('lqe_resume_guard_method')) != (len(linked)==1):
                        raise ValueError('Не найдена связь литературного продолжения')
                    intent = matches[0]
                    initial_revision = db.get(Revision,intent.intent.get('initial_source',{}).get('scene_revision_id')) if isinstance(intent.intent,dict) else None
                    history.append({'id':intent.id,'kind':'scene_pipeline_intent',
                        'data':{'archived_scene_pipeline_intent':capture_pipeline_intent(db,intent,run,initial_revision)}})
                    from .portable_scene_stage import capture as capture_stage, capture_extractor_after_writer, capture_continuity_after_writer, capture_style_after_writer, capture_extractor_after_edit, capture_continuity_after_edit, capture_style_after_edit, capture_quality_after_edit, capture_quality_verifier_after_edit, capture_quality_after_writer, capture_quality_verifier_after_writer, capture_specialist_after_writer, verify_specialists_before_quality
                    from .lqe_specialists import ROLES as SPECIALIST_ROLES
                    run_evidence=[row for row in stage_evidence if row.run_id==run.id]
                    if any(row.project_id!=project_id for row in run_evidence):
                        raise ValueError('История вызова принадлежит другому проекту')
                    writer_bundle=extractor_bundle=continuity_bundle=style_bundle=quality_bundle=editor_bundle=edit_bundle=None
                    specialist_bundles=[]
                    run_bundles=[]
                    for fence in sorted({row.fence for row in run_evidence}):
                        group=[row for row in run_evidence if row.fence==fence]
                        transitions=[row for row in group if row.kind=='transition']
                        target=(db.get(Revision,transitions[0].data.get('after_revision_id'))
                                if len(transitions)==1 and isinstance(transitions[0].data,dict) else None)
                        regression=[row for row in group if row.kind=='regression']
                        editor_rows=([row for row in run_evidence if row.id==regression[0].data.get('editor_id')]
                                     if len(regression)==1 and isinstance(regression[0].data,dict) else [])
                        editor=({'id':editor_rows[0].id,'project_id':editor_rows[0].project_id,'run_id':editor_rows[0].run_id,
                                 'fence':editor_rows[0].fence,'kind':editor_rows[0].kind,'data':editor_rows[0].data,
                                 'data_hash':editor_rows[0].data_hash} if len(editor_rows)==1 else None)
                        starts=[row for row in group if row.kind=='start']
                        accepted_id=(starts[0].data.get('accepted_revision_id') if len(starts)==1
                                     and isinstance(starts[0].data,dict) else None)
                        accepted_revision=db.get(Revision,accepted_id) if isinstance(accepted_id,str) else None
                        portable_intent=capture_pipeline_intent(db,intent,run,initial_revision)
                        stage_source=starts[0].data.get('source') if len(starts)==1 else None
                        if stage_source==intent.intent.get('initial_source'):
                            verified_author=None
                            if len(starts)==1 and starts[0].data.get('role')=='quality_verifier':
                                from .scene_resume import SceneResumeIntent
                                resume=db.scalar(select(SceneResumeIntent).where(SceneResumeIntent.run_id==run.id))
                                if resume is not None and isinstance(resume.intent,dict) and resume.intent.get('version')=='writer-resume-v1':
                                    from .writer_resume import author_identity
                                    verified_author=author_identity(db,db.get(Run,resume.origin_run_id),require_current=False)
                            bundle=capture_stage(group,portable_intent,initial_revision,target,editor,accepted_revision,
                                                 verified_author=verified_author)
                        else:
                            stage_revision=db.get(Revision,stage_source.get('scene_revision_id')) if isinstance(stage_source,dict) else None
                            if not stage_revision:
                                raise ValueError('Не найдена цепочка написания перед извлечением')
                            role=starts[0].data.get('role')
                            second_edit=(role in {'editor','regression_previous','regression_original'}
                                         and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                                         and starts[0].data.get('stage_index',0)>6)
                            second_review=(role in {'extractor','continuity_reviewer','style_reviewer','quality','quality_verifier'}
                                           and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                                           and run.routing.get('sequence',[])[:starts[0].data.get('stage_index',0)].count('editor')==2)
                            if second_edit:
                                from .portable_scene_stage import _capture_writer_quality_bundle
                                from .specialist_source_guard import archive_snapshot
                                from .archive_next_cycle import verify as verify_next_cycle
                                bundle=_capture_writer_quality_bundle(group)
                                fence_history=archive_snapshot(db,bundle)
                                if fence_history is not None: bundle['source_fence_history']=fence_history
                                verify_next_cycle(bundle,portable_intent,stage_revision,target,accepted_revision,history,
                                                  {initial_revision.id:initial_revision})
                            elif second_review:
                                from .portable_scene_stage import _capture_writer_quality_bundle
                                from .archive_next_cycle import verify_after_second_edit
                                bundle=_capture_writer_quality_bundle(group)
                                if role in {'style_reviewer','quality','quality_verifier'}:
                                    from .specialist_source_guard import archive_snapshot
                                    fence_history=archive_snapshot(db,bundle)
                                    if fence_history is not None: bundle['source_fence_history']=fence_history
                                verify_after_second_edit(bundle,portable_intent,stage_revision,accepted_revision,history,
                                                         {revision.id:revision for revision in revisions},
                                                         {report.id:report for report in validations})
                            elif role=='extractor' and edit_bundle is not None and editor_bundle is not None:
                                bundle=capture_extractor_after_edit(group,portable_intent,stage_revision,edit_bundle,editor_bundle,initial_revision,accepted_revision)
                                if extractor_bundle is not None: raise ValueError('Повторная история извлечения')
                                extractor_bundle=bundle
                            elif role=='extractor' and writer_bundle is not None:
                                bundle=capture_extractor_after_writer(group,portable_intent,stage_revision,writer_bundle,initial_revision,accepted_revision)
                                if extractor_bundle is not None: raise ValueError('Повторная история извлечения')
                                extractor_bundle=bundle
                            elif role=='continuity_reviewer' and extractor_bundle is not None and edit_bundle is not None and editor_bundle is not None:
                                bundle=capture_continuity_after_edit(group,portable_intent,stage_revision,extractor_bundle,edit_bundle,editor_bundle,initial_revision,accepted_revision)
                                if continuity_bundle is not None: raise ValueError('Повторная история проверки канона')
                                continuity_bundle=bundle
                            elif role=='continuity_reviewer' and extractor_bundle is not None and writer_bundle is not None:
                                bundle=capture_continuity_after_writer(group,portable_intent,stage_revision,extractor_bundle,writer_bundle,initial_revision,accepted_revision)
                                if continuity_bundle is not None: raise ValueError('Повторная история проверки канона')
                                continuity_bundle=bundle
                            elif role=='style_reviewer' and extractor_bundle is not None and continuity_bundle is not None and edit_bundle is not None and editor_bundle is not None:
                                bundle=capture_style_after_edit(group,portable_intent,stage_revision,continuity_bundle,extractor_bundle,edit_bundle,editor_bundle,initial_revision,accepted_revision)
                                if style_bundle is not None: raise ValueError('Повторная история проверки стиля')
                                style_bundle=bundle
                            elif role=='style_reviewer' and extractor_bundle is not None and continuity_bundle is not None and writer_bundle is not None:
                                bundle=capture_style_after_writer(group,portable_intent,stage_revision,continuity_bundle,extractor_bundle,writer_bundle,initial_revision,accepted_revision)
                                if style_bundle is not None: raise ValueError('Повторная история проверки стиля')
                                style_bundle=bundle
                            elif (role in SPECIALIST_ROLES and run.routing.get('scene_branch_pipeline') and run.routing.get('specialists')
                                  and all(x is not None for x in (style_bundle,continuity_bundle,extractor_bundle,writer_bundle))):
                                bundle=capture_specialist_after_writer(db,group,portable_intent,stage_revision,style_bundle,continuity_bundle,
                                    extractor_bundle,writer_bundle,initial_revision,specialist_bundles,accepted_revision)
                                specialist_bundles.append(bundle)
                            elif role=='quality' and all(x is not None for x in (style_bundle,continuity_bundle,extractor_bundle,edit_bundle,editor_bundle)):
                                bundle=capture_quality_after_edit(group,portable_intent,stage_revision,style_bundle,continuity_bundle,extractor_bundle,edit_bundle,editor_bundle,initial_revision,accepted_revision)
                                if any(row.kind=='quality_result' for row in group):
                                    if quality_bundle is not None: raise ValueError('Повторная история литературной оценки')
                                    quality_bundle=bundle
                            elif role=='quality_verifier' and all(x is not None for x in (quality_bundle,style_bundle,continuity_bundle,extractor_bundle,edit_bundle,editor_bundle)):
                                bundle=capture_quality_verifier_after_edit(group,portable_intent,stage_revision,quality_bundle,style_bundle,continuity_bundle,extractor_bundle,edit_bundle,editor_bundle,initial_revision,accepted_revision)
                            elif role=='quality' and all(x is not None for x in (style_bundle,continuity_bundle,extractor_bundle,writer_bundle)):
                                bundle=capture_quality_after_writer(group,portable_intent,stage_revision,style_bundle,continuity_bundle,extractor_bundle,writer_bundle,initial_revision,accepted_revision)
                                if run.routing.get('scene_branch_pipeline') and run.routing.get('specialists'):
                                    verify_specialists_before_quality(bundle,specialist_bundles,portable_intent,stage_revision,
                                        style_bundle,continuity_bundle,extractor_bundle,writer_bundle,initial_revision,accepted_revision)
                                if any(row.kind=='quality_result' for row in group):
                                    if quality_bundle is not None: raise ValueError('Повторная история литературной оценки')
                                    quality_bundle=bundle
                            elif role=='quality_verifier' and all(x is not None for x in (quality_bundle,style_bundle,continuity_bundle,extractor_bundle,writer_bundle)):
                                bundle=capture_quality_verifier_after_writer(group,portable_intent,stage_revision,quality_bundle,style_bundle,continuity_bundle,extractor_bundle,writer_bundle,initial_revision,accepted_revision)
                                if run.routing.get('scene_branch_pipeline') and run.routing.get('specialists'):
                                    verify_specialists_before_quality(bundle,specialist_bundles,portable_intent,stage_revision,
                                        style_bundle,continuity_bundle,extractor_bundle,writer_bundle,initial_revision,accepted_revision)
                            else:
                                raise ValueError('Нет подтверждённых зависимостей проверки')
                        if (len(transitions)==1 and isinstance(transitions[0].data,dict)
                            and transitions[0].data.get('method') in {'scene-writer-transition-candidate-v1','scene-branch-writer-transition-candidate-v1'}):
                            if writer_bundle is not None: raise ValueError('Повторная история написания')
                            writer_bundle=bundle
                        if any(row.kind=='edit_candidate' for row in group) and stage_source==intent.intent.get('initial_source'):
                            if editor_bundle is not None: raise ValueError('Повторная история правки')
                            editor_bundle=bundle
                        if (len(transitions)==1 and isinstance(transitions[0].data,dict)
                            and transitions[0].data.get('method')=='scene-editor-transition-candidate-v1'):
                            if edit_bundle is None: edit_bundle=bundle
                            elif stage_source==intent.intent.get('initial_source'): raise ValueError('Повторная история сравнения правки')
                        from .specialist_source_guard import archive_snapshot
                        source_fence_history=archive_snapshot(db,bundle)
                        if source_fence_history is not None:
                            bundle['source_fence_history']=source_fence_history
                        run_bundles.append(bundle)
                        history.append({'id':bundle['id'],'kind':'scene_stage_evidence',
                                        'data':{'archived_scene_stage_evidence':bundle}})
                    from .portable_quote_retry import verify_chains
                    verify_chains(run_bundles)
                    for step in run.steps:
                        if isinstance(step,dict) and step.get('role') == PREFLIGHT_ROLE:
                            linked=[link for link in links if link.run_id==run.id]
                            marked=run.routing.get('lqe_resume_guard_method') is not None
                            if linked or marked:
                                if (len(linked)!=1 or not marked or step.get('stage_index')!=0
                                    or not isinstance(linked[0].snapshot,dict)
                                    or linked[0].snapshot.get('prefix',[None])[0]!=step):
                                    raise ValueError('Не найдена связь перенесённой локальной проверки')
                                continue
                            revision = db.get(Revision,step.get('revision_id'))
                            points=[point for point in local_checkpoints if point.run_id==run.id
                                    and point.stage_index==step.get('stage_index')]
                            if len(points)>1: raise ValueError('Повторная контрольная точка локального этапа')
                            initial=intent.intent.get('initial_routing',{}) if isinstance(intent.intent,dict) else {}
                            if initial.get('local_checkpoint_method')=='scene-local-checkpoint-v1' and len(points)!=1:
                                raise ValueError('Не найдена контрольная точка локального этапа')
                            history.append({'id':uid(),'kind':'scene_preflight',
                                            'data':{'archived_scene_preflight':capture_preflight(run,step,revision,intent,
                                                                                               points[0] if points else None)}})
                    from . import scene_final_checkpoint
                    from .portable_scene_final_checkpoint import capture as capture_final_checkpoint
                    final_points=[point for point in local_checkpoints if point.run_id==run.id and isinstance(point.record,dict)
                                  and point.record.get('method')==scene_final_checkpoint.METHOD]
                    final_steps=[step for step in run.steps if isinstance(step,dict) and step.get('role')=='final_validate']
                    if intent.intent.get('final_checkpoint_method') is not None:
                        if intent.intent.get('final_checkpoint_method')!=scene_final_checkpoint.METHOD or len(final_points)!=len(final_steps):
                            raise ValueError('Неполная история итоговой проверки')
                    for point in final_points:
                        report=point.record.get('result',{})
                        bundle=capture_final_checkpoint(point,run,intent,db.get(Revision,point.record.get('revision_id')),
                            db.get(Validation,report.get('id')))
                        history.append({'id':point.id,'kind':'scene_final_checkpoint',
                                        'data':{'archived_scene_final_checkpoint':bundle}})
                    if any(point.run_id==run.id and point not in final_points and not any(isinstance(step,dict) and step.get('role')==PREFLIGHT_ROLE
                            and step.get('stage_index')==point.stage_index for step in run.steps) for point in local_checkpoints):
                        raise ValueError('Контрольная точка потеряла исходный локальный этап')
        except (OperationalError,ValueError,TypeError,KeyError,AttributeError) as exc:
            raise HTTPException(409, 'Нельзя перенести историю локальных проверок без потерь') from exc
    if any(row.project_id!=project_id or row.run_id not in local_ids for row in stage_evidence):
        raise HTTPException(409,'История вызовов сценового конвейера не связана с запуском')
    from .style_confirmation_journal import StyleConfirmationTask, StyleConfirmationEvidence, StyleConfirmationRelease
    style_tasks=db.scalars(select(StyleConfirmationTask).where(or_(StyleConfirmationTask.project_id==project_id,
        StyleConfirmationTask.run_id.in_(all_project_run_ids),
        StyleConfirmationTask.scene_id.in_(select(Scene.id).where(Scene.project_id==project_id))))).all()
    if (style_tasks or any(h['kind']=='style_confirmation' for h in history)) and not include_evidence:
        raise HTTPException(409,'Для независимой проверки стиля нужен архив с доказательствами')
    if style_tasks:
        from .portable_style_confirmation import capture as capture_style_confirmation
        try:
            with db.begin_nested():
                locked=db.scalars(select(StyleConfirmationTask).where(StyleConfirmationTask.id.in_([t.id for t in style_tasks]))
                    .order_by(StyleConfirmationTask.id).with_for_update(nowait=True).execution_options(populate_existing=True)).all()
                if len(locked)!=len(style_tasks): raise ValueError('История проверки стиля занята')
                for task in locked:
                    if task.project_id!=project_id or task.run_id not in all_project_run_ids:
                        raise ValueError('Проверка стиля принадлежит другому проекту')
                    source_run=next((r for r in potential if r.id==task.run_id),None)
                    if not source_run or source_run.scene_id!=task.scene_id:
                        raise ValueError('Не найден исходный запуск проверки стиля')
                    style_steps=[s for s in task.input.get('producer_steps',[]) if isinstance(s,dict) and s.get('role')=='style_reviewer']
                    expected_kind=('style_candidate' if len(style_steps)==1 and style_steps[0].get('status')=='provisional' else 'review_result')
                    matches=[row for row in stage_evidence if row.run_id==task.run_id and row.kind==expected_kind
                             and isinstance(row.data,dict) and len(style_steps)==1 and row.data.get('record')==style_steps[0]]
                    confirmed=[row for row in stage_evidence if row.run_id==task.run_id and row.kind=='review_result'
                               and isinstance(row.data,dict) and row.data.get('method')=='scene-style-confirmed-result-v2'
                               and row.data.get('confirmation',{}).get('id')==task.id]
                    present=(sum(step==style_steps[0] for step in source_run.steps)==1 if len(style_steps)==1 else False)
                    applied=(len(confirmed)==1 and sum(step==confirmed[0].data.get('record') for step in source_run.steps)==1)
                    if len(style_steps)!=1 or len(matches)!=1 or present==applied:
                        raise ValueError('Не найдено исходное свидетельство проверки стиля')
                    if expected_kind=='style_candidate' and (task.input.get('challenge',{}).get('candidate_id')!=matches[0].id
                        or task.input['challenge'].get('candidate_hash')!=matches[0].data_hash):
                        raise ValueError('Не найден точный кандидат проверки стиля')
                    from .style_confirmation_producer_links import verify as verify_producer_links
                    producer_rows=[{'run_id':row.run_id,'fence':row.fence,'kind':row.kind,'data':row.data}
                                   for row in stage_evidence if row.run_id==task.run_id]
                    verify_producer_links(producer_rows,task.input.get('producer_steps'),task.run_id)
                    confirmation_rows=db.scalars(select(StyleConfirmationEvidence).where(StyleConfirmationEvidence.task_id==task.id)).all()
                    confirmation_release=db.scalar(select(StyleConfirmationRelease).where(StyleConfirmationRelease.task_id==task.id))
                    confirmation_revision=db.get(Revision,task.input.get('challenge',{}).get('revision_id'))
                    bundle=capture_style_confirmation(task,confirmation_rows,confirmation_release,confirmation_revision)
                    if applied and confirmed[0].data.get('confirmation')!=bundle:
                        raise ValueError('Применённое подтверждение отличается от журнала')
                    history.append({'id':task.id,'kind':'style_confirmation','data':{'archived_style_confirmation':bundle}})
        except (OperationalError,ValueError,TypeError,KeyError,AttributeError) as exc:
            raise HTTPException(409,'Нельзя перенести историю независимой проверки стиля без потерь') from exc
    from .inplace_resume import InplaceResumeDecision
    from sqlalchemy import inspect
    decisions=[]
    if db.get_bind().dialect.name!='sqlite' or inspect(db.connection()).has_table(InplaceResumeDecision.__tablename__):
        decisions=db.scalars(select(InplaceResumeDecision).where(or_(
            InplaceResumeDecision.project_id==project_id,
            InplaceResumeDecision.run_id.in_(select(Run.id).where(Run.project_id==project_id))))).all()
    if (decisions or any(h['kind']=='scene_inplace_resume' for h in history)) and not include_evidence:
        raise HTTPException(409,'Для истории продолжения нужен экспорт доказательств')
    if decisions:
        from .portable_inplace_resume import capture as capture_inplace
        try:
            for decision in decisions:
                if decision.project_id!=project_id or decision.run_id not in local_ids:
                    raise ValueError('Решение продолжения относится к другому проекту')
                run=db.get(Run,decision.run_id)
                history.append({'id':decision.id,'kind':'scene_inplace_resume',
                    'data':{'archived_scene_inplace_resume':capture_inplace(decision,run)}})
        except (ValueError,TypeError,KeyError,AttributeError) as exc:
            raise HTTPException(409,'Нельзя перенести историю продолжения без потерь') from exc
    if (links or any(h['kind']=='lqe_resume_link' for h in history)) and not include_evidence:
        raise HTTPException(409,'Для литературного продолжения нужен архив с доказательствами')
    for link in links:
        if link.project_id!=project_id or link.origin_run_id not in local_ids or link.run_id not in local_ids:
            raise HTTPException(409,'Литературное продолжение относится к другому проекту')
        history.append({'id':link.id,'kind':'lqe_resume_link','data':{'archived_lqe_resume_link':{
            'id':link.id,'project_id':link.project_id,'scene_id':link.scene_id,
            'origin_run_id':link.origin_run_id,'run_id':link.run_id,'target_stage':link.target_stage,
            'snapshot':link.snapshot,'snapshot_hash':link.snapshot_hash}}})
    # Read run summaries after acquiring the evidence-related Run locks, so
    # summaries and captured provenance cannot describe different versions.
    try:
        history += history_from_live(db, project_id, include_history_payload)
    except ValueError as exc:
        raise HTTPException(409, 'Нельзя сохранить историю аудиторов без потери данных') from exc
    if disclosure_intents:
        from .portable_batch_disclosure import capture as capture_batch_disclosure
        try:
            for existing in disclosure_intents:
                intent = db.scalar(select(BatchDisclosureIntent).where(BatchDisclosureIntent.id == existing.id)
                    .with_for_update(skip_locked=True).execution_options(populate_existing=True))
                if not intent or intent.project_id != project_id:
                    raise ValueError('Намерение занято или относится к другому проекту')
                ids = set(db.scalars(select(BatchDisclosureResult.id).where(BatchDisclosureResult.intent_id == intent.id)))
                results = list(db.scalars(select(BatchDisclosureResult).where(BatchDisclosureResult.intent_id == intent.id)
                    .with_for_update(skip_locked=True).execution_options(populate_existing=True)))
                if ids != {row.id for row in results} or any(row.project_id != project_id for row in results):
                    raise ValueError('Результаты раскрытия заняты или относятся к другому проекту')
                matching = [row for row in dispatch_tasks if row.intent_id == intent.id]
                if len(matching) > 1:
                    raise ValueError('Повторяется задача отправки')
                task = None
                wires = []
                release = None
                if matching:
                    task = db.scalar(select(BatchDisclosureTask).where(BatchDisclosureTask.id == matching[0].id)
                        .with_for_update(skip_locked=True).execution_options(populate_existing=True))
                    if not task or task.project_id != project_id or task.status == 'running':
                        raise ValueError('Отправка занята или ещё выполняется')
                    wires = list(db.scalars(select(BatchDisclosureWire).where(BatchDisclosureWire.task_id == task.id)
                        .with_for_update(skip_locked=True).execution_options(populate_existing=True)))
                    disclosure_release_rows = list(db.scalars(select(BatchDisclosureRelease).where(BatchDisclosureRelease.task_id == task.id)
                        .with_for_update(skip_locked=True).execution_options(populate_existing=True)))
                    if ({row.id for row in wires} != {row.id for row in dispatch_wires if row.task_id == task.id}
                        or {row.id for row in disclosure_release_rows} != {row.id for row in dispatch_releases if row.task_id == task.id}
                        or len(disclosure_release_rows)>1):
                        raise ValueError('История отправки занята или изменилась')
                    release = disclosure_release_rows[0] if disclosure_release_rows else None
                original_fences=[row for row in writer_fences if row.run_id==intent.run_id]
                writer_history=None
                if original_fences:
                    from .portable_batch_writer import capture as capture_batch_writer
                    fence_ids={row.id for row in original_fences}
                    locked_fences=list(db.scalars(select(BatchWriterFence).where(BatchWriterFence.id.in_(fence_ids))
                        .with_for_update(skip_locked=True).execution_options(populate_existing=True)))
                    if {row.id for row in locked_fences}!=fence_ids:
                        raise ValueError('История отправки писателя занята')
                    writer_release_rows=list(db.scalars(select(BatchWriterFenceRelease).where(BatchWriterFenceRelease.fence_id.in_(fence_ids))
                        .with_for_update(skip_locked=True).execution_options(populate_existing=True)))
                    expected_release_ids=set(db.scalars(select(BatchWriterFenceRelease.id)
                        .where(BatchWriterFenceRelease.fence_id.in_(fence_ids))))
                    run=db.scalar(select(Run).where(Run.id==intent.run_id)
                        .with_for_update(skip_locked=True).execution_options(populate_existing=True))
                    if not run or run.project_id!=project_id or expected_release_ids!={row.id for row in writer_release_rows}:
                        raise ValueError('История отправки писателя недоступна')
                    writer_history=capture_batch_writer(run,locked_fences,writer_release_rows)
                bundle = capture_batch_disclosure(intent,results,task,wires,release,writer_history)
                history.append({'id':intent.id,'kind':'batch_disclosure','data':{'archived_batch_disclosure':bundle}})
        except (ValueError,TypeError,KeyError,AttributeError) as exc:
            raise HTTPException(409, 'Нельзя перенести историю раскрытия без подтверждённых данных') from exc
    from .auto_fact_state_origin import archive_record, verify_archived as verify_state_origin
    state_commits=[c for c in commits if c.auto_state_fact_ids is not None]
    prior_origins=[h for h in history if h['kind']=='auto_fact_state_origin']
    if (state_commits or state_origins or prior_origins) and not include_evidence:
        raise HTTPException(409, 'Для автопринятых состояний нужен архив с доказательствами')
    try:
        for row in state_origins:
            if row.project_id!=project_id: raise ValueError('Происхождение другого проекта')
            history.append({'id':row.id,'kind':'auto_fact_state_origin',
                            'data':{'archived_auto_fact_state_origin':archive_record(row)}})
        records=[h['data'].get('archived_auto_fact_state_origin') for h in history
                 if h['kind']=='auto_fact_state_origin']
        bundles=[h['data'].get('archived_chapter_audit_evidence') for h in history
                 if h['kind']=='chapter_audit_evidence']
        expected={(c.id,fid) for c in state_commits for fid in c.auto_state_fact_ids}
        if (any(not isinstance(c.auto_state_fact_ids,list) or not c.auto_state_fact_ids
                or len(c.auto_state_fact_ids)!=len(set(c.auto_state_fact_ids)) for c in state_commits)
            or any(not isinstance(r,dict) for r in records)
            or {(r['commit_id'],r['fact_id']) for r in records}!=expected or len(records)!=len(expected)):
            raise ValueError('Неполная история автопринятия состояний')
        for record in records:
            verify_state_origin(record,project_id,db.get(Fact,record['fact_id']),
                db.get(CanonCommit,record['commit_id']),db.get(Validation,record['validation_id']),bundles)
    except (ValueError,TypeError,KeyError,AttributeError) as exc:
        raise HTTPException(409,'Нельзя перенести происхождение автопринятых состояний') from exc
    triage_reports = {c.validation_id for c in commits if isinstance((db.get(Validation, c.validation_id).coverage or {}).get("triage"), dict)}
    if triage_reports and not include_evidence:
        raise HTTPException(409, "Для переноса разбора замечаний нужен архив с доказательствами")
    archived_triage_ids = {x["data"].get("archived_scene_triage_bundle", {}).get("report_id")
                           for x in history if x["kind"] == "scene_triage"}
    if triage_reports - archived_triage_ids:
        from .portable_triage import capture as capture_triage
        all_runs = db.scalars(select(Run).where(Run.project_id == project_id)).all()
        for report_id in triage_reports - archived_triage_ids:
            report = db.get(Validation, report_id)
            matches = [run for run in all_runs for step in (run.steps or [])
                       if isinstance(step, dict) and step.get("role") == "final_validate"
                       and isinstance(step.get("output"), dict) and step["output"].get("id") == report_id
                       and step["output"].get("coverage") == report.coverage
                       and step["output"].get("issues") == report.issues]
            try:
                if len(matches) != 1:
                    raise ValueError("Нет исходного отчёта проверяющих")
                bundle = capture_triage(report, matches[0])
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                raise HTTPException(409, "Нельзя перенести историю разбора замечаний") from exc
            history.append({"id": uid(), "kind": "scene_triage", "data": {"archived_scene_triage_bundle": bundle}})
    if finding_reviews:
        from .chapter_audits import ChapterAudit
        from .portable_chapter_finding import capture
        revs_by_id = {row.id: row for row in revisions}
        chapters_by_id = {row.id: row for row in db.scalars(select(Chapter).where(Chapter.project_id == project_id)).all()}
        for task in finding_reviews:
            audit = db.get(ChapterAudit, task.audit_id)
            try:
                if not audit:
                    raise ValueError("Нет исходного отчёта главы")
                bundle = capture(task, audit, revs_by_id, chapters_by_id)
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                raise HTTPException(409, "Нельзя перенести неполную проверку замечаний") from exc
            history.append({"id": task.id, "kind": "chapter_finding_review",
                            "data": {"archived_chapter_finding_bundle": bundle}})
    if disclosure_tasks:
        from .portable_scene_disclosure import capture
        for task in disclosure_tasks:
            history.append({"id": task.id, "kind": "scene_disclosure",
                            "data": {"archived_scene_disclosure_bundle": capture(task, disclosure_runs)}})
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
                # The evidence digest distinguishes an absent rich document
                # from a generated fallback, even when the visible text matches.
                "document": x.document if include_evidence else (x.document or text_doc(x.text, x.id)),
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
            {**values(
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
            ), "origin": "ai" if x.id in known_generated_documents or x.origin == "ai" else "manual" if x.origin == "manual" else None}
            for x in docs
        ],
        validations=[
            {**values(x, ("id", "scene_id", "revision_id", "status", "coverage", "issues", "created_at")),
             "coverage": {**x.coverage,
                 **({'archived_story_event_bundle':event_bundles[x.id]} if x.id in event_bundles else {}),
                 **({'archived_fact_state_bundle':state_bundles[x.id]} if x.id in state_bundles else {})}}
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
                    "auto_state_fact_ids",
                    "created_at",
                ),
            )
            for x in commits
        ],
        canon_fact_revision_links=[values(x, ('id', 'scene_id', 'before_revision_id',
            'after_revision_id', 'before_report_id', 'after_report_id', 'evidence', 'evidence_sha256'))
            for x in canon_fact_links],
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
                        "primary_status",
                        "primary_error",
                        "primary_report",
                        "verification_status",
                        "verification_report",
                        "archived_original",
                        "created_at",
                    ),
                ),
                "report": x.report if x.report is not None else x.primary_report,
                "binding": {
                    k: v
                    for k, v in x.binding.items()
                    if k in ("provider", "model", "family", "routing_version", "preset")
                    or (k == "reasoning_effort" and v == "high")
                    or (k == "quote_protocol" and v == "chapter-passage-ids-v1")
                },
                "verification_binding": {k: v for k, v in (x.verification_binding or {}).items()
                    if k in ("provider", "model", "family", "routing_version")
                    or (k == "reasoning_effort" and v == "high")
                    or (k == "quote_protocol" and v == "chapter-passage-ids-v1")} or None,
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
        archived_decisions=archived_decisions,
        archived_candidate_resolutions=archived_candidate_resolutions,
        archived_omission_proposals=archived_omission_proposals,
        archived_decision_canon=archived_decision_canon,
        archived_decision_events=archived_decision_events,
        anchor_disclosure_archive=disclosure_archive,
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
    if data.canon_fact_revision_links or data.archived_decisions or data.archived_candidate_resolutions or data.archived_omission_proposals or any(h.kind in {"style_confirmation", "semantic_auto_carry", "scene_final_checkpoint", "literary_carry", "scene_inplace_resume", "lqe_resume_link", "chapter_finding_review", "scene_disclosure", "scene_triage", "stage_attempt", "semantic_pair", "semantic_guard", "review_reuse", "review_reuse_intent", "batch_warning", "batch_disclosure", "scene_preflight", "scene_pipeline_intent", "scene_stage_evidence", "chapter_audit_evidence", "review_reuse_chain_intent", "auto_fact_state_origin", "scene_resume_intent"} for h in data.history) or any(r.coverage.get("identity_links") or r.coverage.get("scene_occurrences") or r.coverage.get("story_events") or r.coverage.get("fact_states") or r.coverage.get("approved_decision_ids") for r in data.validations):
        try:
            validate_archive(data, allow_original_canon=include_evidence)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise HTTPException(409, f"Нельзя сохранить неполную историю решений. {exc}") from exc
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
            "Задачи раскрытия полей, доказательства их сверки и локальные сертификаты не переносятся; исторические ссылки остаются непроверенными, после импорта требуется новая сверка.",
            "Декларации разбора кандидатов переносятся только как непроверенная история и не участвуют в проверке.",
            "Предложения пропущенных фактов восстанавливаются только как непроверенная история и не участвуют в проверке.",
        ],
    }
    sizes = {f.sha256: f.size for f in files}
    evidence = b""
    if include_evidence:
        try:
            evidence = archive_evidence.build(db, data)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
            raise HTTPException(409, "Нельзя сохранить историю доказательств без потерь") from exc
        manifest["version"] = 3
        manifest["files"].append("evidence.json")
        manifest["evidence_sha256"] = archive_evidence.digest(evidence)
        manifest["limitations"].append(
            "История замечаний и доказательства проверенных предложений доступны только для чтения. "
            "Переносятся сведения о связанных запусках и ответы в проверенных пакетах. "
            "Для восстановления нужна пустая установка и сохранение идентификаторов.")
        if any(row.canonical_refs for row in data.archived_omission_proposals):
            manifest["limitations"].append(archive_evidence.HISTORY_WARNING)
    manifest["blobs"] = sizes
    if sum(sizes.values()) + len(payload) + len(evidence) > MAX_UNPACKED:
        raise HTTPException(413, "Архив превышает лимит распакованного размера")
    out = io.BytesIO()
    # Restored objects may carry the Unix epoch, outside the ZIP date range.
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
        z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        z.writestr("project.json", payload)
        if evidence:
            z.writestr("evidence.json", evidence)
        z.writestr(
            "README_IMPORT.md",
            "\n\n".join(manifest["limitations"]) if evidence else
            "Импорт создаёт новый проект. Архив не содержит ключей; декларации разбора кандидатов переносятся только как непроверенная история. Задачи раскрытия полей, доказательства их сверки и локальные сертификаты не переносятся; требуется новая сверка.",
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


def validate_archive(data: Archive, *, allow_original_canon=False):
    from .editor import text_doc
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
        data.canon_fact_revision_links,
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
        data.archived_decisions,
        data.archived_candidate_resolutions,
        data.archived_omission_proposals,
        data.archived_decision_canon,
        data.archived_decision_events,
        data.historical_books,
    )
    ids = [x.id for group in groups for x in group]
    if len(ids) != len(set(ids)):
        raise ValueError("Повторяющийся ID")
    allowed_disclosure_tables = {
        "anchor_disclosure_tasks",
        "anchor_disclosure_continuations",
        "anchor_disclosure_local_certificates",
    }
    for row in data.anchor_disclosure_archive:
        archive_evidence.check_sensitive(row.payload)
        if (row.source_table not in allowed_disclosure_tables
                or not isinstance(row.payload, dict)
                or row.payload.get("project_id") != data.source_project_id
                or manifest_hash(row.payload) != row.payload_sha256):
            raise ValueError("Повреждена архивная история сверки привязок")
        # These historical values are hashed by their original producers.
        # Retain their bytes semantically and check nested proofs when present;
        # a new outer hash must not conceal changes to the old snapshot.
        if row.source_table == "anchor_disclosure_tasks":
            snapshot, checksum = row.payload.get("snapshot"), row.payload.get("snapshot_hash")
        elif row.source_table == "anchor_disclosure_local_certificates":
            snapshot, checksum = row.payload.get("payload"), row.payload.get("certificate_sha256")
        else:
            snapshot, checksum = None, None
        if (snapshot is None) != (checksum is None) or (
            snapshot is not None
            and (not isinstance(snapshot, dict) or not isinstance(checksum, str)
                 or manifest_hash(snapshot) != checksum)
        ):
            raise ValueError("Повреждён исходный снимок архивной истории")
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
    if data.canon_fact_revision_links and not allow_original_canon:
        raise ValueError('Связи фактов требуют восстановления с исходными ID и доказательствами')
    if data.canon_fact_revision_links:
        from .canon_fact_link import verify_archive_record
        links = {item.id:item for item in data.canon_fact_revision_links}
        for link in data.canon_fact_revision_links:
            verify_archive_record(link, data, revs, reports, commits, facts_by_id, links)
    from .omission_proposals import validate_portable_evidence
    omission_groups, canonical_counts = {}, {}
    for archived in data.archived_omission_proposals:
        revision, report, entity = revs.get(archived.revision_id), reports.get(archived.validation_id), entities.get(archived.entity_id)
        original = archived.original
        if (not revision or revision.scene_id != archived.scene_id or not report
            or report.scene_id != archived.scene_id or report.revision_id != archived.revision_id
            or not entity or not isinstance(original, dict)
            or not {"record", "snapshot", "entity", "validation"} <= set(original)
            or set(original) - {"record", "snapshot", "entity", "validation", "review_bundles", "intention_entities", "intention_runs", "canonical_evidence"}):
            raise ValueError("История пропуска относится к другой сцене")
        record, snapshot, identity = original["record"], original["snapshot"], original["entity"]
        validate_portable_evidence(record, snapshot, revision.text)
        source_report = original["validation"]
        if (not isinstance(source_report, dict) or source_report.get("id") != record["validation_id"]
            or any(source_report.get(k) != record[k] for k in ("project_id", "scene_id", "revision_id"))
            or source_report.get("status") != report.status
            or not isinstance(source_report.get("coverage"), dict)
            or source_report["coverage"].get("extraction_snapshot_v1") != snapshot):
            raise ValueError("Не подтверждён исходный отчёт о пропуске")
        if (not isinstance(identity, dict) or set(identity) != {"id", "name", "kind"}
            or identity["id"] != record["payload"]["subject_entity_id"]
            or identity["name"] != entity.name or identity["kind"] != entity.kind):
            raise ValueError("Сущность истории пропуска не совпадает")
        if record["payload"].get("predicate") == "intention":
            links = original.get("intention_entities")
            intent = record["payload"].get("intention")
            if not isinstance(links, dict) or set(links) != {"object", "recipient"} or not isinstance(intent, dict):
                raise ValueError("Не подтверждены ссылки намерения")
            for role, local_id, original_id, kind in (
                ("object", archived.object_entity_id, intent.get("object_entity_id"), "item"),
                ("recipient", archived.recipient_entity_id, intent.get("recipient_entity_id"), "character"),
            ):
                local, saved = entities.get(local_id), links.get(role)
                if (not local or not isinstance(saved, dict) or set(saved) != {"id", "name", "kind", "aliases"}
                    or saved["id"] != original_id or saved["name"] != local.name or saved["kind"] != kind
                    or local.kind != kind or saved["aliases"] != (local.aliases or [])):
                    raise ValueError("Сущность намерения не совпадает")
        elif archived.object_entity_id is not None or archived.recipient_entity_id is not None or original.get("intention_entities"):
            raise ValueError("Лишние ссылки намерения")
        bundles = original.get("review_bundles", [])
        if not isinstance(bundles, list):
            raise ValueError("Повреждены переносимые ответы моделей")
        if bundles:
            from .portable_review_bundle import verify as verify_bundle
            ids = set()
            for bundle in bundles:
                if (not isinstance(bundle, dict) or bundle.get("record") != record
                    or bundle.get("snapshot") != snapshot or bundle.get("original_report") != source_report
                    or bundle.get("proof_id") in ids):
                    raise ValueError("Повреждены связи ответов моделей")
                verify_bundle(bundle, revision.text)
                ids.add(bundle["proof_id"])
        intent_runs = original.get("intention_runs", [])
        if not isinstance(intent_runs, list) or (intent_runs and record["payload"].get("predicate") != "intention"):
            raise ValueError("Повреждены ответы проверки намерения")
        if intent_runs:
            from .portable_review_bundle import verify_intention
            seen_run_ids = set()
            for item in intent_runs:
                if not isinstance(item, dict) or set(item) != {"proof_id", "run"} or not isinstance(item["run"], dict):
                    raise ValueError("Повреждены ответы проверки намерения")
                matching = [bundle for bundle in bundles if bundle["proof_id"] == item["proof_id"]]
                if len(matching) != 1 or item["run"].get("id") in seen_run_ids:
                    raise ValueError("Повреждена связь проверки намерения")
                verify_intention(matching[0], item["run"], revision.text)
                source_entities = item["run"]["source"]["intention_entities"]
                if (source_entities["object"] != original["intention_entities"]["object"]
                    or source_entities["recipient"] != original["intention_entities"]["recipient"]
                    or source_entities["actor"]["id"] != record["payload"]["subject_entity_id"]
                    or source_entities["actor"]["name"] != identity["name"]
                    or source_entities["actor"]["kind"] != identity["kind"]):
                    raise ValueError("Сущности проверки намерения не совпадают")
                seen_run_ids.add(item["run"]["id"])
        canonical = original.get("canonical_evidence", [])
        if not isinstance(canonical, list) or len(canonical) != len(archived.canonical_refs):
            raise ValueError("Неполная история канонических пропусков")
        if canonical and not allow_original_canon:
            raise ValueError("Импорт канонической истории недоступен до проверки всех локальных ссылок")
        from .portable_review_bundle import verify_canonical
        for saved, refs in zip(canonical, archived.canonical_refs):
            if not isinstance(refs, dict) or set(refs) != {"fact_id", "commit_id", "validation_id"}:
                raise ValueError("Некорректные ссылки канонического пропуска")
            fact, commit, acceptance = facts_by_id.get(refs["fact_id"]), commits.get(refs["commit_id"]), reports.get(refs["validation_id"])
            verify_canonical(saved, revision.text)
            original_fact, original_link = saved["fact"], saved["link"]
            if (not fact or not commit or not acceptance or commit.scene_id != archived.scene_id
                or commit.revision_id != archived.revision_id or commit.validation_id != acceptance.id
                or acceptance.status != saved["acceptance_report"]["status"]
                or fact.source_revision_id != archived.revision_id or fact.id not in commit.fact_ids
                or any(getattr(fact, key) != original_fact.get(key) for key in (
                    "subject", "predicate", "value", "source_type", "status", "quote", "quote_sha256",
                    "start_offset", "end_offset", "modality", "holder", "basis_event_id"))
                or not any(bundle == original_link["evidence"]["proof_bundle"] for bundle in bundles)
                or not any(item["proof_id"] == original_link["proof_id"]
                           and item["run"] == original_link["evidence"]["intention_review_run"] for item in intent_runs)):
                raise ValueError("История канонического факта не соответствует локальным данным")
            canonical_counts[fact.id] = canonical_counts.get(fact.id, 0) + 1
        omission_groups.setdefault((record["project_id"], record["validation_id"], record["omission_hash"]), []).append(record)
    for group in omission_groups.values():
        if sorted(item["version"] for item in group) != list(range(1, len(group) + 1)):
            raise ValueError("История версий пропуска неполна")
    from .archived_candidate_resolutions import validate_original
    candidate_groups = {}
    for archived in data.archived_candidate_resolutions:
        revision, fact = revs.get(archived.revision_id), facts_by_id.get(archived.fact_id)
        if (not revision or revision.scene_id != archived.scene_id or not fact
            or fact.source_revision_id != archived.revision_id or fact.source_type != "model_extraction"):
            raise ValueError("Архивный разбор относится к другой сцене")
        validate_original(archived.original, revision.text)
        original = archived.original
        candidate = original["snapshot"]["candidate"]
        if any(getattr(fact, key) != candidate.get(key) for key in (
            "subject", "predicate", "value", "quote", "modality", "holder", "start_offset", "end_offset", "quote_sha256")):
            raise ValueError("Архивный разбор не соответствует извлечению")
        if fact.basis_event_id is not None or candidate.get("basis_event_id") is not None:
            raise ValueError("История с основанием знания пока не переносится")
        key = tuple(original[k] for k in ("project_id", "scene_id", "run_id", "fact_id"))
        candidate_groups.setdefault(key, []).append(original)
    for group in candidate_groups.values():
        group.sort(key=lambda x: x["version"])
        previous = None
        for version, original in enumerate(group, 1):
            if original["version"] != version or original["supersedes_id"] != previous:
                raise ValueError("Повреждена цепочка разбора кандидата")
            previous = original["id"]
    from .archived_decision_evidence import validate_decision_provenance
    from .semantic import entity_name_key

    entity_name_counts = {}
    for candidate in entities.values():
        key = entity_name_key(candidate.name)
        entity_name_counts[key] = entity_name_counts.get(key, 0) + 1

    for archived in data.archived_decisions:
        revision = revs.get(archived.revision_id)
        fact = facts_by_id.get(archived.fact_id)
        if (not revision or revision.scene_id != archived.scene_id
            or not fact or fact.source_revision_id != archived.revision_id):
            raise ValueError("Архивное решение относится к другой сцене")
        validate_decision_provenance(archived.provenance, text=revision.text)
        evidence = archived.provenance["decision"]["evidence_snapshot"]
        if any(getattr(fact, key) != evidence.get(key) for key in (
            "subject", "predicate", "value", "quote", "modality", "holder",
            "start_offset", "end_offset", "quote_sha256"
        )):
            raise ValueError("Архивное решение не соответствует факту")
    decisions_by_id = {x.id: x for x in data.archived_decisions}
    from .archived_decision_evidence import validate_decision_links

    validate_decision_links(decisions_by_id, commits, reports, facts_by_id, entities,
                            data.archived_decision_events, data.archived_decision_canon)
    for item in data.archived_decision_canon:
        commit, decision, report = commits.get(item.commit_id), decisions_by_id.get(item.decision_id), reports.get(item.validation_id)
        original, accepted = facts_by_id.get(item.original_fact_id), facts_by_id.get(item.accepted_fact_id)
        if (not commit or not decision or not report or not original or not accepted
            or commit.scene_id != item.scene_id or commit.revision_id != item.revision_id
            or commit.validation_id != item.validation_id or decision.scene_id != item.scene_id
            or decision.revision_id != item.revision_id or decision.fact_id != item.original_fact_id
            or report.scene_id != item.scene_id or report.revision_id != item.revision_id
            or original.source_revision_id != item.revision_id or accepted.source_revision_id != item.revision_id
            or accepted.source_type != "author_correction" or accepted.status not in {"accepted", "superseded"}
            or report.status != "PASS" or report.coverage.get("kind") != "final_validation"
            or report.coverage.get("not_run") != []
            or not isinstance(report.coverage.get("approved_decision_ids"), list)
            or not isinstance(report.coverage.get("canon_fact_ids"), list)
            or item.decision_id not in report.coverage.get("approved_decision_ids", [])
            or item.accepted_fact_id not in report.coverage.get("canon_fact_ids", [])
            or any(not isinstance(issue, dict) or issue.get("severity") in {"major", "blocker"}
                   for issue in report.issues)
            or item.accepted_fact_id not in commit.fact_ids
            or item.evidence.get("decision") != item.decision_id
            or item.evidence.get("validation") != item.validation_id
            or item.evidence.get("quote_sha256") != accepted.quote_sha256
            or item.evidence.get("start") != accepted.start_offset
            or item.evidence.get("end") != accepted.end_offset
            or item.evidence.get("original") != decision.provenance["decision"].get("evidence_snapshot")
            or manifest_hash(item.evidence) != item.evidence_hash):
            raise ValueError("Повреждена архивная связь исправленного факта")
        correction = item.evidence.get("correction")
        if not isinstance(correction, dict):
            raise ValueError("Отсутствует атомарное исправление")
        original_decision = decision.provenance["decision"]
        decision_payload = original_decision.get("payload")
        if not isinstance(decision_payload, dict):
            raise ValueError("Повреждено авторское решение")
        original_corrections = decision_payload.get("corrections", [])
        if (original_decision.get("kind") != "correct_assertion" or not original_decision.get("active")
            or not isinstance(original_corrections, list)
            or sum(isinstance(atom, dict) and all(atom.get(k) == correction.get(k)
                   for k in ("predicate", "value", "quote")) for atom in original_corrections) != 1):
            raise ValueError("Автор не подтверждал исправление")
        original_atom = next(atom for atom in original_corrections if isinstance(atom, dict) and all(
            atom.get(k) == correction.get(k) for k in ("predicate", "value", "quote")))
        bindings = item.identity_bindings
        for key in ("subject_entity", "holder_entity", "basis_event"):
            if (bindings.get(key + "_original") != original_atom.get(key + "_id")
                or bindings.get(key + "_id") != correction.get(key + "_id")):
                raise ValueError("Нарушена связь исходной и восстановленной сущности")
        proposal = bindings.get("original_proposal")
        if not isinstance(proposal, dict) or manifest_hash(proposal) != bindings.get("original_proposal_hash"):
            raise ValueError("Повреждён исходный проверенный вывод")
        original_to_local = {
            original_decision["id"]: item.decision_id,
            original_decision["fact_id"]: item.original_fact_id,
            original_decision["revision_id"]: item.revision_id,
            original_decision["scene_id"]: item.scene_id,
        }
        for key in ("subject_entity", "holder_entity", "basis_event"):
            if bindings.get(key + "_original"):
                original_to_local[bindings[key + "_original"]] = bindings.get(key + "_id")
        local_proposal = remap_refs(proposal, original_to_local)
        checks = report.coverage.get("verified_decision_proposals")
        if (item.evidence.get("verified_proposal") != local_proposal
            or not isinstance(report.coverage.get("decision_proposals"), list)
            or local_proposal not in report.coverage.get("decision_proposals", [])
            or not isinstance(checks, list)
            or sum(isinstance(c, dict) and c.get("proposal_hash") == manifest_hash(proposal)
                   and c.get("status") == "PASS" for c in checks) != 1
            or proposal.get("decision_id") != original_decision["id"]
            or proposal.get("original_fact_id") != original_decision["fact_id"]
            or proposal.get("kind") != "correct_assertion"
            or proposal.get("time_status") != "author_declared"
            or proposal.get("entity_id") != original_atom.get("subject_entity_id")
            or proposal.get("holder_entity_id") != original_atom.get("holder_entity_id")
            or proposal.get("basis_event_id") != original_atom.get("basis_event_id")
            or any(proposal.get(k) != original_atom.get(k) for k in ("predicate", "value", "quote", "timing"))):
            raise ValueError("Формальная проверка исправления не подтверждена")
        timing = proposal.get("timing")
        try:
            tick = int(timing["at"])
            q, start, end = timing["quote"], timing["start_offset"], timing["end_offset"]
            text = revs[item.revision_id].text
            if (not isinstance(timing["at"], str) or str(tick) != timing["at"]
                or not -(2**63) <= tick <= 2**63 - 1
                or timing["layer"] not in {"reality", "dream", "memory", "plan"}
                or not isinstance(timing["calendar_id"], str) or not timing["calendar_id"].strip()
                or not isinstance(timing["justification"], str) or not timing["justification"].strip()
                or not isinstance(q, str) or not q or type(start) is not int or type(end) is not int
                or start < 0 or end > len(text) or end <= start or text[start:end] != q
                or text.count(q) != 1 or digest(q) != timing["quote_sha256"]):
                raise ValueError("invalid time")
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Время исправления не подтверждено") from exc
        for key in ("subject_entity", "holder_entity"):
            mapped_id = bindings.get(key + "_id")
            entity = entities.get(mapped_id) if mapped_id else None
            expected = {"name": entity.name, "kind": entity.kind} if entity else None
            if bindings.get(key + "_snapshot") != expected:
                raise ValueError("Сущность не соответствует исходному снимку")
            if entity and entity_name_counts.get(entity_name_key(entity.name)) != 1:
                raise ValueError("Исходная сущность неоднозначна")
        event = events.get(bindings.get("basis_event_id")) if bindings.get("basis_event_id") else None
        event_snapshot = {k: getattr(event, k) for k in ("predicate", "value", "at", "reading_order", "layer", "source")} if event else None
        if bindings.get("basis_event_snapshot") != event_snapshot:
            raise ValueError("Источник знания не соответствует исходному снимку")
        if (not isinstance(correction, dict) or correction.get("subject_entity_id") not in entities
            or entities[correction["subject_entity_id"]].name != accepted.subject
            or correction.get("predicate") != accepted.predicate or correction.get("value") != accepted.value
            or correction.get("quote") != accepted.quote
            or correction.get("basis_event_id") != accepted.basis_event_id):
            raise ValueError("Исправленный факт не соответствует доказательству")
        holder_id = correction.get("holder_entity_id")
        if ((holder_id is None and accepted.holder is not None)
            or (holder_id is not None and (holder_id not in entities
                or entities[holder_id].kind != "character" or entities[holder_id].name != accepted.holder))):
            raise ValueError("Некорректный носитель исправленного факта")
    for item in data.archived_decision_events:
        commit, decision, report = commits.get(item.commit_id), decisions_by_id.get(item.decision_id), reports.get(item.validation_id)
        fact, actor, revision = facts_by_id.get(item.original_fact_id), entities.get(item.actor_entity_id), revs.get(item.revision_id)
        if (not commit or not decision or not report or not fact or not actor or not revision
            or commit.scene_id != item.scene_id or commit.revision_id != item.revision_id
            or commit.validation_id != item.validation_id or decision.scene_id != item.scene_id
            or decision.revision_id != item.revision_id or decision.fact_id != item.original_fact_id
            or report.scene_id != item.scene_id or report.revision_id != item.revision_id
            or fact.source_revision_id != item.revision_id or report.status != "PASS"
            or report.coverage.get("kind") != "final_validation" or report.coverage.get("not_run") != []
            or not isinstance(report.coverage.get("approved_decision_ids"), list)
            or item.decision_id not in report.coverage.get("approved_decision_ids", [])
            or entity_name_counts.get(entity_name_key(actor.name)) != 1):
            raise ValueError("Повреждена архивная связь события")
        original = item.original
        event, validation = original.get("event"), original.get("validation")
        decision_original = decision.provenance["decision"]
        if not isinstance(event, dict) or not isinstance(validation, dict):
            raise ValueError("Отсутствует историческое доказательство события")
        evidence = event.get("evidence")
        if (not isinstance(evidence, dict) or manifest_hash(evidence) != event.get("evidence_hash")
            or evidence.get("original") != decision_original.get("evidence_snapshot")
            or event.get("project_id") != decision_original.get("project_id")
            or event.get("scene_id") != decision_original.get("scene_id")
            or event.get("revision_id") != decision_original.get("revision_id")
            or event.get("original_fact_id") != decision_original.get("fact_id")
            or event.get("decision_id") != decision_original.get("id")
            or evidence.get("decision") != event.get("decision_id")
            or evidence.get("validation") != event.get("validation_id")
            or validation.get("id") != event.get("validation_id")
            or validation.get("project_id") != event.get("project_id")
            or validation.get("scene_id") != event.get("scene_id")
            or validation.get("revision_id") != event.get("revision_id")
            or validation.get("status") != "PASS"
            or item.actor_snapshot != {"original_id": event.get("actor_entity_id"), "name": actor.name, "kind": actor.kind}):
            raise ValueError("Историческое доказательство события повреждено")
        atom = evidence.get("atom")
        proposal = evidence.get("verified_proposal")
        payload = decision_original.get("payload")
        if isinstance(atom, dict) and atom.get("consequences") == "known":
            raise ValueError("Импорт доказательств последствий события пока не поддерживается")
        if (not isinstance(atom, dict) or not isinstance(proposal, dict) or not isinstance(payload, dict)
            or not isinstance(payload.get("atoms"), list)
            or decision_original.get("kind") != "classify_event" or not decision_original.get("active")
            or atom not in payload.get("atoms", []) or manifest_hash(atom) != event.get("atom_hash")
            or atom.get("actor_entity_id") != event.get("actor_entity_id")
            or atom.get("action") != event.get("action") or atom.get("consequences") not in {"known", "none"}
            or not isinstance(atom.get("consequences_reason"), str) or not atom["consequences_reason"].strip()
            or not isinstance(atom.get("quote"), str) or not atom["quote"]
            or revision.text.count(atom["quote"]) != 1 or atom["quote"] not in (fact.quote or "")):
            raise ValueError("Действие не соответствует авторскому решению")
        timing = atom.get("timing")
        try:
            tick = int(timing["at"])
            q, start, end = timing["quote"], timing["start_offset"], timing["end_offset"]
            if (not isinstance(timing["at"], str) or str(tick) != timing["at"]
                or not -(2**63) <= tick <= 2**63 - 1 or tick != event.get("at")
                or timing["calendar_id"] != event.get("calendar_id") or timing["layer"] != event.get("layer")
                or timing["layer"] not in {"reality", "dream", "memory", "plan"}
                or not isinstance(timing["calendar_id"], str) or not timing["calendar_id"].strip()
                or not isinstance(timing["justification"], str) or not timing["justification"].strip()
                or not isinstance(q, str) or not q or type(start) is not int or type(end) is not int
                or start < 0 or end > len(revision.text) or end <= start or revision.text[start:end] != q or revision.text.count(q) != 1
                or digest(q) != timing["quote_sha256"]):
                raise ValueError("invalid time")
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Время архивного события не подтверждено") from exc
        coverage = validation.get("coverage")
        if (not isinstance(coverage, dict) or coverage.get("kind") != "final_validation"
            or not isinstance(coverage.get("approved_decision_ids"), list)
            or not isinstance(coverage.get("decision_proposals"), list)
            or not isinstance(coverage.get("verified_decision_events"), list)
            or not isinstance(validation.get("issues"), list)
            or any(not isinstance(issue, dict) or issue.get("severity") in {"major", "blocker"} for issue in validation["issues"])
            or coverage.get("not_run") != [] or event.get("decision_id") not in coverage.get("approved_decision_ids", [])
            or proposal not in coverage.get("decision_proposals", [])
            or sum(isinstance(check, dict) and check.get("proposal_hash") == manifest_hash(proposal)
                   and check.get("status") == "PASS" for check in coverage.get("verified_decision_events", [])) != 1
            or proposal.get("decision_id") != event.get("decision_id")
            or proposal.get("original_fact_id") != event.get("original_fact_id")
            or proposal.get("kind") != "classify_event" or proposal.get("atom_hash") != event.get("atom_hash")
            or proposal.get("entity_id") != event.get("actor_entity_id")
            or proposal.get("quote") != atom.get("quote") or proposal.get("action") != atom.get("action")
            or proposal.get("consequences") != atom.get("consequences")
            or proposal.get("consequences_reason") != atom.get("consequences_reason")
            or proposal.get("time_status") != "author_declared" or proposal.get("timing") != timing):
            raise ValueError("Формальная проверка архивного события неполна")
        original_to_local = {
            event["decision_id"]: item.decision_id,
            event["original_fact_id"]: item.original_fact_id,
            event["actor_entity_id"]: item.actor_entity_id,
            event["validation_id"]: item.validation_id,
            event["scene_id"]: item.scene_id,
            event["revision_id"]: item.revision_id,
            event["commit_id"]: item.commit_id,
        }
        local_proposal = remap_refs(proposal, original_to_local)
        if (not isinstance(report.coverage.get("decision_proposals"), list)
            or not isinstance(report.coverage.get("verified_decision_events"), list)
            or local_proposal not in report.coverage.get("decision_proposals", [])
            or sum(isinstance(check, dict) and check.get("proposal_hash") == manifest_hash(proposal)
                   and check.get("status") == "PASS" for check in report.coverage.get("verified_decision_events", [])) != 1):
            raise ValueError("Историческая проверка расходится с сохранённым отчётом")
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
        "semantic_auto_carry": {"archived_semantic_auto_carry"},
        'scene_resume_intent': {'archived_scene_resume_intent'},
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
            "audit_phase",
            "primary_status",
            "primary_error",
            "verification_status",
            "verification_provider",
            "verification_model",
            "reasoning_effort",
            "verification_reasoning_effort",
            "quote_protocol",
            "verification_quote_protocol",
            "content",
        } | {f'{phase}_{field}' for phase in ('primary','verification') for field in (
            'transport','actual_provider','requested_model','actual_model','response_id',
            'binding_sha256','source_manifest_sha256')} | {'call_provenance_status'},
        "chapter_finding_review": {"archived_chapter_finding_bundle"},
        "scene_disclosure": {"archived_scene_disclosure_bundle"},
        "scene_triage": {"archived_scene_triage_bundle"},
        "stage_attempt": {"archived_stage_attempt"},
        "semantic_pair": {"archived_semantic_pair"},
        "semantic_guard": {"archived_semantic_guard"},
        "review_reuse": {"archived_review_reuse"},
        "review_reuse_intent": {"archived_review_reuse_intent"},
        "review_reuse_chain_intent": {"archived_review_reuse_chain_intent"},
        "batch_warning": {"archived_batch_warning"},
        "batch_disclosure": {"archived_batch_disclosure"},
        "scene_preflight": {"archived_scene_preflight"},
        "scene_final_checkpoint": {"archived_scene_final_checkpoint"},
        "style_confirmation": {"archived_style_confirmation"},
        "scene_inplace_resume": {"archived_scene_inplace_resume"},
        "lqe_resume_link": {"archived_lqe_resume_link"},
        "scene_pipeline_intent": {"archived_scene_pipeline_intent"},
        "scene_stage_evidence": {"archived_scene_stage_evidence"},
        "chapter_audit_evidence": {"archived_chapter_audit_evidence"},
        "literary_carry": {"archived_literary_carry"},
        "auto_fact_state_origin": {"archived_auto_fact_state_origin"},
    }
    scene_stage_ids=set()
    scene_stage_attempts=set()
    style_confirmation_entry_ids=set()
    from .portable_quote_retry import verify_chains
    portable_runs = {}
    for historical in data.history:
        if historical.kind != 'scene_stage_evidence' or not isinstance(historical.data, dict):
            continue
        bundle = historical.data.get('archived_scene_stage_evidence')
        if isinstance(bundle, dict):
            portable_runs.setdefault(bundle.get('run_id'), []).append(bundle)
    for bundles in portable_runs.values():
        verify_chains(bundles)
    for history in data.history:
        if history.kind not in allowed_history or set(history.data) - allowed_history[history.kind]:
            raise ValueError("Некорректная историческая запись")
        if history.kind=='semantic_auto_carry':
            from .portable_semantic_auto_carry import verify as verify_auto_carry, SCOPED_METHOD
            bundle=history.data.get('archived_semantic_auto_carry')
            if not allow_original_canon or not isinstance(bundle,dict) or bundle.get('id')!=history.id:
                raise ValueError('Журнал автоматических проверок требует исходных ID')
            verify_auto_carry(bundle,data.source_project_id)
            if bundle['method']==SCOPED_METHOD:
                tasks=[h.data.get('archived_semantic_pair') for h in data.history
                       if h.kind=='semantic_pair' and h.id==bundle['task_id']]
                audits=[h.data for h in data.history if h.kind=='chapter_audit'
                        and h.data.get('origin_ref')==bundle['audit_id']]
                head=commits.get(bundle['canon_head_id'])
                if (bundle['scene_id'] not in scenes or bundle['chapter_id'] not in chapters
                    or len(tasks)!=1 or not isinstance(tasks[0],dict) or len(audits)!=1 or not head
                    or tasks[0].get('project_id')!=data.source_project_id
                    or tasks[0].get('scene_id')!=bundle['scene_id']
                    or not isinstance(tasks[0].get('snapshot'),dict)
                    or tasks[0]['snapshot'].get('after_revision_id')!=head.revision_id
                    or audits[0].get('chapter_id')!=bundle['chapter_id']
                    or audits[0].get('branch_id')!=head.branch_id or head.scene_id!=bundle['scene_id']):
                    raise ValueError('Журнал не соответствует архивным сцене и главе')
        if history.kind=='lqe_resume_link':
            from .portable_lqe_resume import verify as verify_lqe_resume
            bundle=history.data.get('archived_lqe_resume_link')
            if not allow_original_canon or not isinstance(bundle,dict) or bundle.get('id')!=history.id:
                raise ValueError('История литературного продолжения требует исходных ID')
            verify_lqe_resume(bundle,data.source_project_id,revs,data.history)
        if history.kind=='style_confirmation':
            from .portable_style_confirmation import verify as verify_style_confirmation
            bundle=history.data.get('archived_style_confirmation')
            if (not allow_original_canon or set(history.data)!={'archived_style_confirmation'}
                or not isinstance(bundle,dict) or history.id!=bundle.get('id')):
                raise ValueError('История проверки стиля требует исходных ID')
            frozen=bundle.get('input',{}); challenge=frozen.get('challenge',{}) if isinstance(frozen,dict) else {}
            revision=revs.get(challenge.get('revision_id')) if isinstance(challenge,dict) else None
            verify_style_confirmation(bundle,data.source_project_id,revision)
            producers=frozen['producer_steps']
            style=next(step for step in producers if step.get('role')=='style_reviewer')
            groups=[h.data.get('archived_scene_stage_evidence') for h in data.history
                    if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                    and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['run_id']]
            expected_kind='style_candidate' if style.get('status')=='provisional' else 'review_result'
            matches=[entry for group in groups for entry in group.get('entries',[])
                     if isinstance(entry,dict) and entry.get('kind')==expected_kind
                     and isinstance(entry.get('data'),dict) and entry['data'].get('record')==style]
            parents=[h.data for h in data.history if h.kind=='run' and h.data.get('origin_ref')==bundle['run_id']]
            if len(matches)!=1 or len(parents)!=1 or parents[0].get('scene_id')!=bundle['scene_id']:
                raise ValueError('Не найдено исходное свидетельство проверки стиля')
            if expected_kind=='style_candidate' and (challenge.get('candidate_id')!=matches[0].get('id')
                or challenge.get('candidate_hash')!=matches[0].get('data_hash')):
                raise ValueError('Не найден точный кандидат проверки стиля')
            from .style_confirmation_producer_links import verify as verify_producer_links
            verify_producer_links([entry for group in groups for entry in group.get('entries',[])],producers,bundle['run_id'])
            applied=[entry for group in groups for entry in group.get('entries',[])
                     if isinstance(entry,dict) and entry.get('kind')=='review_result'
                     and isinstance(entry.get('data'),dict)
                     and entry['data'].get('method')=='scene-style-confirmed-result-v2'
                     and entry['data'].get('confirmation',{}).get('id')==bundle['id']]
            if len(applied)>1 or (applied and applied[0]['data'].get('confirmation')!=bundle):
                raise ValueError('Применённое подтверждение отличается от архивного журнала')
            for entry in bundle['entries']:
                if entry['id'] in style_confirmation_entry_ids: raise ValueError('Повторная запись проверки стиля')
                style_confirmation_entry_ids.add(entry['id'])
            owners=[h for h in data.history if h.kind=='style_confirmation' and isinstance(h.data.get('archived_style_confirmation'),dict)
                    and h.data['archived_style_confirmation'].get('run_id')==bundle['run_id']
                    and h.data['archived_style_confirmation'].get('style_step_hash')==bundle['style_step_hash']]
            if len(owners)!=1: raise ValueError('Повторная проверка исходного отчёта стиля')
        if history.kind=='scene_inplace_resume':
            from .portable_inplace_resume import verify as verify_inplace
            bundle=history.data.get('archived_scene_inplace_resume')
            if not allow_original_canon or not isinstance(bundle,dict) or bundle.get('id')!=history.id:
                raise ValueError('История продолжения требует исходных ID')
            from types import SimpleNamespace
            scoped_reports={v.id:SimpleNamespace(**v.model_dump(),project_id=data.source_project_id) for v in data.validations}
            verify_inplace(bundle,data.source_project_id,revs,data.history,scoped_reports)
        if history.kind=='scene_resume_intent':
            from .portable_scene_resume import verify as verify_scene_resume
            bundle=history.data.get('archived_scene_resume_intent')
            if not allow_original_canon or not isinstance(bundle,dict) or bundle.get('id')!=history.id:
                raise ValueError('История возобновления требует исходных ID')
            revision=revs.get(bundle.get('source',{}).get('scene_revision_id')) if isinstance(bundle.get('source'),dict) else None
            if not revision: raise ValueError('Не найдена ревизия возобновления')
            verify_scene_resume(bundle,data.source_project_id,revision)
            runs=[h.data for h in data.history if h.kind=='run' and h.data.get('origin_ref') in {bundle['run_id'],bundle['origin_run_id']}]
            if len(runs)!=2 or any(x.get('scene_id')!=revision.scene_id for x in runs):
                raise ValueError('Не найдены запуски истории возобновления')
            if bundle['intent'].get('version')=='scene-resume-paused-v2':
                origins=[x for x in runs if x.get('origin_ref')==bundle['origin_run_id']]
                attempts=[h for h in data.history if h.kind=='scene_stage_evidence'
                          and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                          and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['origin_run_id']]
                if (len(origins)!=1 or origins[0].get('status')!='cancelled' or origins[0].get('stage')!=1
                    or not isinstance(origins[0].get('steps'),list) or len(origins[0]['steps'])!=1
                    or origins[0]['steps'][0].get('role')!='scene_local_preflight'
                    or origins[0]['steps'][0].get('status')!='succeeded' or attempts):
                    raise ValueError('Остановленный источник продолжения не подтверждён')
            from .scene_resume import _v2_review_route
            if _v2_review_route(bundle['routing']) and bundle['target_stage'] in (1,2,3,4):
                preflights=[h.data.get('archived_scene_preflight') for h in data.history
                            if h.kind=='scene_preflight' and isinstance(h.data.get('archived_scene_preflight'),dict)
                            and h.data['archived_scene_preflight'].get('run_id') in {bundle['run_id'],bundle['origin_run_id']}]
                if (len(preflights)!=2 or {x.get('run_id') for x in preflights}!={bundle['run_id'],bundle['origin_run_id']}
                    or any(x.get('record')!=bundle['intent']['prefix'][0] or not isinstance(x.get('checkpoint'),dict) for x in preflights)
                    or preflights[0]['checkpoint'].get('id')==preflights[1]['checkpoint'].get('id')):
                    raise ValueError('Не найдены обе контрольные точки перенесённой локальной проверки')
            if bundle['intent'].get('version')=='scene-resume-extract-v3':
                stages=[h.data.get('archived_scene_stage_evidence') for h in data.history
                        if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                        and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['origin_run_id']]
                matches=[(stage,entry) for stage in stages for entry in stage.get('entries',[])
                         if isinstance(entry,dict) and entry.get('id')==bundle['intent']['extract_result_id']
                         and entry.get('kind')=='extract_result']
                if (len(matches)!=1 or matches[0][1].get('data_hash')!=bundle['intent']['extract_result_hash']
                    or matches[0][1].get('data',{}).get('record')!=bundle['intent']['prefix'][1]
                    or not isinstance(matches[0][0].get('source_fence_history'),dict)
                    or matches[0][0]['source_fence_history'].get('status')!='completed'):
                    raise ValueError('Не найдены доказательства перенесённого извлечения')
                if bundle['intent']['origin_was_paused']:
                    origins=[x for x in runs if x.get('origin_ref')==bundle['origin_run_id']]
                    later=[entry for stage in stages for entry in stage.get('entries',[]) if isinstance(entry,dict)
                           and entry.get('kind')=='start' and isinstance(entry.get('data'),dict)
                           and entry['data'].get('stage_index',-1)>=2]
                    if len(origins)!=1 or origins[0].get('status')!='cancelled' or origins[0].get('stage')!=2 or later:
                        raise ValueError('Остановленный источник извлечения не подтверждён')
            if bundle['intent'].get('version')=='writer-resume-v1':
                stages=[h.data.get('archived_scene_stage_evidence') for h in data.history
                        if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                        and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['origin_run_id']]
                transitions=[entry for stage in stages for entry in stage.get('entries',[])
                             if isinstance(entry,dict) and entry.get('kind')=='transition'
                             and entry.get('id')==bundle['intent']['writer_transition_id']]
                if (len(transitions)!=1 or transitions[0].get('data_hash')!=bundle['intent']['writer_transition_hash']
                    or not isinstance(transitions[0].get('data'),dict)):
                    raise ValueError('Не найдено доказательство исходного написания')
                writers=[stage for stage in stages if any(isinstance(entry,dict) and entry.get('id')==transitions[0]['id']
                                                           for entry in stage.get('entries',[]))]
                new_stages=[h.data.get('archived_scene_stage_evidence') for h in data.history
                            if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                            and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['run_id']]
                if len(writers)!=1: raise ValueError('Не найдена история автора')
                from .portable_scene_resume import verified_writer_identity, verify_writer_review_links
                verified_writer_identity(bundle,writers[0])
                parent_runs=[h.data for h in data.history if h.kind=='run' and h.data.get('origin_ref')==bundle['run_id']]
                if len(parent_runs)!=1 or not isinstance(parent_runs[0].get('steps'),list):
                    raise ValueError('Не найдена история продолженного запуска')
                completed=[s for s in parent_runs[0]['steps'] if isinstance(s,dict)
                           and s.get('role') in {'continuity_reviewer','style_reviewer','quality','quality_verifier'} and s.get('status')=='succeeded'
                           and s.get('target_revision_id')==bundle['source'].get('scene_revision_id')]
                review_entries=[e.get('data') for stage in new_stages for e in stage.get('entries',[])
                                if isinstance(e,dict) and e.get('kind') in {'review_result','quality_result'}]
                for step in completed:
                    if sum(isinstance(entry,dict) and isinstance(entry.get('record'),dict)
                           and all(entry['record'].get(key)==step.get(key) for key in ('role','status','target_revision_id'))
                           for entry in review_entries)!=1:
                        raise ValueError('Не найден результат проверки продолженного запуска')
                final_steps=[s for s in parent_runs[0]['steps'] if isinstance(s,dict) and s.get('role')=='final_validate']
                finals=[e.get('data') for stage in new_stages for e in stage.get('entries',[])
                        if isinstance(e,dict) and e.get('kind')=='final_result']
                if final_steps and (len(final_steps)!=1 or len(finals)!=1 or not isinstance(finals[0],dict)
                    or not isinstance(finals[0].get('validation'),dict)
                    or finals[0]['validation'].get('status')!=final_steps[0].get('status')):
                    raise ValueError('Не найден результат итоговой проверки продолженного запуска')
                verify_writer_review_links(bundle,writers[0],new_stages)
            if bundle['intent'].get('version')=='scene-resume-continuity-v1':
                stages=[h.data.get('archived_scene_stage_evidence') for h in data.history
                        if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                        and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['origin_run_id']]
                matches=[(stage,entry) for stage in stages for entry in stage.get('entries',[])
                         if isinstance(entry,dict) and entry.get('id')==bundle['intent']['review_result_id']
                         and entry.get('kind')=='review_result']
                if (len(matches)!=1 or matches[0][1].get('data_hash')!=bundle['intent']['review_result_hash']
                    or matches[0][1].get('data',{}).get('record')!=bundle['intent']['prefix'][2]
                    or not isinstance(matches[0][0].get('source_fence_history'),dict)
                    or matches[0][0]['source_fence_history'].get('status')!='completed'):
                    raise ValueError('Не найдены доказательства перенесённой проверки канона')
                if bundle['intent']['origin_was_paused']:
                    origins=[x for x in runs if x.get('origin_ref')==bundle['origin_run_id']]
                    later=[entry for stage in stages for entry in stage.get('entries',[]) if isinstance(entry,dict)
                           and entry.get('kind')=='start' and isinstance(entry.get('data'),dict)
                           and entry['data'].get('stage_index',-1)>=3]
                    if len(origins)!=1 or origins[0].get('status')!='cancelled' or origins[0].get('stage')!=3 or later:
                        raise ValueError('Остановленный источник проверки канона не подтверждён')
                extracts=[entry for stage in stages for entry in stage.get('entries',[]) if isinstance(entry,dict)
                          and entry.get('kind')=='extract_result']
                if extracts:
                    if len(extracts)!=1 or extracts[0].get('data',{}).get('record')!=bundle['intent']['prefix'][1]:
                        raise ValueError('Не подтверждено исходное извлечение проверки канона')
                else:
                    links=[h.data.get('archived_scene_resume_intent') for h in data.history if h.kind=='scene_resume_intent'
                           and isinstance(h.data.get('archived_scene_resume_intent'),dict)
                           and h.data['archived_scene_resume_intent'].get('run_id')==bundle['origin_run_id']
                           and h.data['archived_scene_resume_intent'].get('intent',{}).get('version')=='scene-resume-extract-v3']
                    if len(links)!=1 or links[0].get('intent',{}).get('prefix')!=bundle['intent']['prefix'][:2]:
                        raise ValueError('Не найдена цепочка исходного извлечения')
            if bundle['intent'].get('version') in ('scene-resume-final-pending-v1','scene-resume-final-terminal-v1'):
                stages=[h.data.get('archived_scene_stage_evidence') for h in data.history
                        if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                        and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['origin_run_id']]
                matches=[(stage,entry) for stage in stages for entry in stage.get('entries',[])
                         if isinstance(entry,dict) and entry.get('id')==bundle['intent']['style_result_id']
                         and entry.get('kind')=='review_result']
                if (len(matches)!=1 or matches[0][1].get('data_hash')!=bundle['intent']['style_result_hash']
                    or matches[0][1].get('data',{}).get('record')!=bundle['intent']['prefix'][3]
                    or not isinstance(matches[0][0].get('source_fence_history'),dict)
                    or matches[0][0]['source_fence_history'].get('status')!='completed'):
                    raise ValueError('Не найдены доказательства перенесённого стиля')
                origins=[x for x in runs if x.get('origin_ref')==bundle['origin_run_id']]
                projected=[{k:step.get(k) for k in ('role','status','target_revision_id')} for step in bundle['intent']['prefix']]
                if bundle['intent']['version']=='scene-resume-final-terminal-v1':
                    points=[h.data.get('archived_scene_final_checkpoint') for h in data.history
                            if h.kind=='scene_final_checkpoint' and isinstance(h.data.get('archived_scene_final_checkpoint'),dict)
                            and h.data['archived_scene_final_checkpoint'].get('id')==bundle['intent']['final_checkpoint_id']]
                    if len(points)!=1: raise ValueError('Не найдена итоговая контрольная точка источника')
                    point=points[0]; record=point.get('record',{}); result=record.get('result',{})
                    if (point.get('record_hash')!=bundle['intent']['final_checkpoint_hash']
                        or record.get('run_id')!=bundle['origin_run_id'] or record.get('stage_index')!=4
                        or record.get('source_snapshot')!=bundle['source'] or result.get('status')!='PASS'
                        or len(origins)!=1 or origins[0].get('status')!='succeeded' or origins[0].get('stage')!=4
                        or origins[0].get('steps')!=projected+[{'role':'final_validate','status':'PASS','target_revision_id':None}]
                        or manifest_hash(bundle['intent']['prefix']+
                            [{'role':'final_validate','status':'PASS','output':result}])!=bundle['intent']['origin_steps_hash']):
                        raise ValueError('Не подтверждён завершённый источник финализации')
                elif (len(origins)!=1 or origins[0].get('status')!='cancelled' or origins[0].get('stage')!=4
                      or origins[0].get('steps')!=projected):
                    raise ValueError('Остановленный источник финализации не подтверждён')
                reviews=[entry for stage in stages for entry in stage.get('entries',[]) if isinstance(entry,dict)
                         and entry.get('kind')=='review_result' and entry.get('data',{}).get('record')==bundle['intent']['prefix'][2]]
                extracts=[entry for stage in stages for entry in stage.get('entries',[]) if isinstance(entry,dict)
                          and entry.get('kind')=='extract_result' and entry.get('data',{}).get('record')==bundle['intent']['prefix'][1]]
                if len(reviews)!=1 or len(extracts)!=1:
                    links=[h.data.get('archived_scene_resume_intent') for h in data.history if h.kind=='scene_resume_intent'
                           and isinstance(h.data.get('archived_scene_resume_intent'),dict)
                           and h.data['archived_scene_resume_intent'].get('run_id')==bundle['origin_run_id']
                           and h.data['archived_scene_resume_intent'].get('intent',{}).get('version')=='scene-resume-continuity-v1']
                    if len(links)!=1 or links[0].get('intent',{}).get('prefix')!=bundle['intent']['prefix'][:3]:
                        raise ValueError('Не найдена цепочка предыдущей проверки стиля')
            if bundle['target_stage'] in (2,3) and bundle['intent'].get('version') not in ('scene-resume-extract-v3','scene-resume-continuity-v1'):
                prior=[h for h in data.history if h.kind=='review_reuse_intent'
                       and h.data.get('archived_review_reuse_intent',{}).get('run_id')==bundle['run_id']]
                if (len(prior)!=1 or prior[0].data['archived_review_reuse_intent'].get('origin_run_id')!=bundle['origin_run_id']
                    or (prior[0].data['archived_review_reuse_intent'].get('intent',{}).get('target_stage')==2)!=(bundle['target_stage']==3)):
                    raise ValueError('Не найдены зависимости повторной проверки')
            if bundle['target_stage']==3 and bundle['intent'].get('version')!='scene-resume-continuity-v1':
                chain=[h for h in data.history if h.kind=='review_reuse_chain_intent'
                       and h.data.get('archived_review_reuse_chain_intent',{}).get('run_id')==bundle['run_id']]
                if len(chain)!=1: raise ValueError('Не найдены зависимости проверки стиля')
        if history.kind == 'batch_disclosure':
            from .portable_batch_disclosure import verify as verify_batch_disclosure
            from .portable_batch_warnings import verify as verify_batch_warnings
            if not allow_original_canon or set(history.data) != {'archived_batch_disclosure'}:
                raise ValueError('История раскрытия требует восстановления с исходными ID')
            bundle = history.data['archived_batch_disclosure']
            verify_batch_disclosure(bundle, data.source_project_id, revs)
            value = bundle['value']; snap = value['snapshot']; pin = snap['previous_pin']
            warnings = [h.data.get('archived_batch_warning') for h in data.history
                        if h.kind == 'batch_warning' and h.id == snap['campaign_id']]
            if history.id != value['id'] or len(warnings) != 1 or not isinstance(warnings[0],dict):
                raise ValueError('Не найдена история пакетной кампании раскрытия')
            verify_batch_warnings(warnings[0],data.source_project_id,revs,data.history)
            campaign = warnings[0]['value']; cursor = snap['cursor']; entries = campaign['entries']
            if (campaign.get('branch_id') != snap['branch_id'] or cursor >= len(campaign['scene_ids'])
                or campaign['scene_ids'][cursor] != snap['target_source']['scene_id']
                or cursor > len(entries) or entries[cursor-1].get('pin') != pin
                or entries[cursor-1].get('run',{}).get('source') != snap['previous_source']
                or entries[cursor-1].get('run',{}).get('steps') != snap['previous_steps']):
                raise ValueError('Нет связанного подтверждённого черновика')
            targets = [h.data for h in data.history if h.kind == 'run' and h.data.get('origin_ref') == value['run_id']]
            if (len(targets) != 1 or targets[0].get('scene_id') != snap['target_source']['scene_id']
                or targets[0].get('branch_id') != snap['branch_id'] or targets[0].get('operation') != 'write'):
                raise ValueError('Не найдена история целевого запуска')
            if 'writer_history' in value:
                from .portable_batch_writer import verify as verify_batch_writer
                verify_batch_writer(value['writer_history'],data.source_project_id,value['run_id'],targets[0].get('status'))
                # The same run may be a completed pin or the historical
                # unfinished run. Never accept contradictory outcome states.
                candidates=[entry.get('run') for entry in entries if isinstance(entry,dict)
                            and isinstance(entry.get('run'),dict) and entry['run'].get('id')==value['run_id']]
                pending=campaign.get('unfinished_run')
                if isinstance(pending,dict) and pending.get('id')==value['run_id']:
                    candidates.append(pending)
                if len(candidates)!=1 or candidates[0].get('status')!=targets[0].get('status'):
                    raise ValueError('История кампании и исход писателя не совпадают')
        if history.kind == 'batch_warning':
            from .portable_batch_warnings import verify as verify_batch_warnings
            if not allow_original_canon or set(history.data) != {'archived_batch_warning'}:
                raise ValueError('История предупреждений требует восстановления с исходными ID')
            bundle = history.data['archived_batch_warning']
            verify_batch_warnings(bundle, data.source_project_id, revs, data.history)
            v = bundle['value']
            if history.id != v['campaign_id'] or v['branch_id'] not in branches or v['chapter_id'] not in chapters:
                raise ValueError('История предупреждений не соответствует проекту')
            linked = {x.scene_id for x in data.chapter_scenes if x.chapter_id == v['chapter_id']}
            if not set(v['scene_ids']).issubset(linked):
                raise ValueError('Сцены предупреждений не принадлежат главе')
            campaigns = [h.data for h in data.history if h.kind == 'campaign' and h.data.get('origin_ref') == v['campaign_id']]
            if (len(campaigns) != 1 or campaigns[0].get('branch_id') != v['branch_id']
                or campaigns[0].get('chapter_id') != v['chapter_id'] or campaigns[0].get('scene_ids') != v['scene_ids']
                or campaigns[0].get('status') != v['status'] or campaigns[0].get('cursor') != v['cursor']):
                raise ValueError('Не найдена история кампании')
            for entry in v['entries']:
                pin, embedded = entry['pin'], entry['report']
                heads = [x for x in data.branch_heads if x.branch_id == v['branch_id'] and x.scene_id == pin['scene_id']]
                historical = v.get('method') in ('batch-warning-history-v2', 'batch-warning-history-v4')
                if (len(heads) != 1 or (not historical and
                    (heads[0].draft_revision_id != entry['head']['draft_revision_id']
                     or heads[0].accepted_revision_id != entry['head']['accepted_revision_id']))):
                    raise ValueError('Черновик предупреждения не соответствует ветке')
                report = reports.get(pin['report_id'])
                if (not report or report.scene_id != pin['scene_id'] or report.revision_id != pin['revision_id']
                    or report.status != embedded['status'] or report.coverage != embedded['coverage']
                    or report.issues != embedded['issues']):
                    raise ValueError('Не найден исходный отчёт предупреждения')
                runs = [h.data for h in data.history if h.kind == 'run' and h.data.get('origin_ref') == pin['run_id']]
                if (len(runs) != 1 or runs[0].get('scene_id') != pin['scene_id']
                    or runs[0].get('branch_id') != v['branch_id'] or runs[0].get('operation') != 'write'
                    or runs[0].get('status') != 'succeeded'):
                    raise ValueError('Не найдена исходная проверка предупреждения')
            if v.get('method') in ('batch-warning-history-v2', 'batch-warning-history-v4') and v.get('unfinished_run'):
                pending = v['unfinished_run']
                runs = [h.data for h in data.history if h.kind == 'run' and h.data.get('origin_ref') == pending['id']]
                if (len(runs) != 1 or runs[0].get('scene_id') != pending['scene_id']
                    or runs[0].get('branch_id') != v['branch_id'] or runs[0].get('operation') != 'write'
                    or runs[0].get('status') != pending['status']):
                    raise ValueError('Не найдена история незавершённого запуска')
        if history.kind == 'semantic_guard':
            from .semantic_guard_bundle import verify as verify_guard
            if not allow_original_canon or set(history.data) != {'archived_semantic_guard'}:
                raise ValueError('История извлечения требует восстановления с исходными ID')
            bundle=history.data['archived_semantic_guard']
            if not isinstance(bundle,dict) or bundle.get('project_id') != data.source_project_id:
                raise ValueError('История извлечения принадлежит другому проекту')
            revision=revs.get(bundle.get('revision_id'))
            saved=bundle.get('report')
            report=reports.get(saved.get('id')) if isinstance(saved,dict) else None
            if not revision or not report:
                raise ValueError('Отсутствует ревизия или отчёт извлечения')
            verify_guard(bundle,data.source_project_id,revision,report)
            from .semantic_guard_bundle import FACT_FIELDS
            for proposal in bundle['proposals']:
                fact=facts_by_id.get(proposal['id'])
                if (not fact or proposal['project_id'] != data.source_project_id
                    or any(getattr(fact,key,None) != proposal[key] for key in FACT_FIELDS if key != 'project_id')):
                    raise ValueError('История извлечения не соответствует предложениям')
        if history.kind == 'scene_stage_evidence':
            from .portable_scene_stage import verify as verify_stage_evidence, verify_extractor_after_writer, verify_continuity_after_writer, verify_style_after_writer, verify_extractor_after_edit, verify_continuity_after_edit, verify_style_after_edit, verify_quality_after_edit, verify_quality_verifier_after_edit, verify_quality_after_writer, verify_quality_verifier_after_writer
            if not allow_original_canon or set(history.data)!={'archived_scene_stage_evidence'}:
                raise ValueError('История вызова требует восстановления с исходными ID')
            bundle=history.data['archived_scene_stage_evidence']
            if not isinstance(bundle,dict) or bundle.get('id')!=history.id:
                raise ValueError('Не совпадает идентификатор истории вызова')
            key=(bundle.get('run_id'),bundle.get('fence'))
            entries=bundle.get('entries')
            from .specialist_source_guard import verify_archive as verify_specialist_source_fence
            verify_specialist_source_fence(bundle)
            if (not isinstance(bundle.get('run_id'),str) or type(bundle.get('fence')) is not int
                or not isinstance(entries,list) or key in scene_stage_attempts):
                raise ValueError('Повторная история одной попытки вызова')
            entry_ids=[e.get('id') for e in entries if isinstance(e,dict)]
            if len(entry_ids)!=len(entries) or any(not isinstance(x,str) or x in scene_stage_ids for x in entry_ids):
                raise ValueError('Повторная запись истории вызова')
            scene_stage_attempts.add(key); scene_stage_ids.update(entry_ids)
            starts=[e for e in bundle.get('entries',[]) if isinstance(e,dict) and e.get('kind')=='start']
            if len(starts)!=1 or not isinstance(starts[0].get('data'),dict):
                raise ValueError('Не найден старт истории вызова')
            start=starts[0]['data']; source=start.get('source')
            intents=[h.data.get('archived_scene_pipeline_intent') for h in data.history
                     if h.kind=='scene_pipeline_intent' and h.id==start.get('intent_id')]
            revision=revs.get(source.get('scene_revision_id')) if isinstance(source,dict) else None
            if len(intents)!=1 or not revision:
                raise ValueError('Не найдена привязка истории вызова')
            transitions=[e for e in entries if isinstance(e,dict) and e.get('kind')=='transition']
            target=(revs.get(transitions[0].get('data',{}).get('after_revision_id'))
                    if len(transitions)==1 and isinstance(transitions[0].get('data'),dict) else None)
            from . import writer_text_context
            if target and writer_text_context.FIELD in transitions[0]['data']:
                writer_text_context.verify_archive_cards(
                    transitions[0]['data'][writer_text_context.FIELD], styles, data.source_project_id)
            regression=[e for e in entries if isinstance(e,dict) and e.get('kind')=='regression']
            editor_id=(regression[0].get('data',{}).get('editor_id') if len(regression)==1
                       and isinstance(regression[0].get('data'),dict) else None)
            editors=[e for h in data.history if h.kind=='scene_stage_evidence'
                     and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                     for e in h.data['archived_scene_stage_evidence'].get('entries',[])
                     if isinstance(e,dict) and e.get('id')==editor_id] if editor_id else []
            accepted_id=start.get('accepted_revision_id')
            accepted_revision=revs.get(accepted_id) if isinstance(accepted_id,str) else None
            initial=intents[0].get('intent',{}).get('initial_source')
            if source==initial:
                verified_author=None
                if start.get('role')=='quality_verifier':
                    resumes=[h.data.get('archived_scene_resume_intent') for h in data.history
                        if h.kind=='scene_resume_intent' and isinstance(h.data.get('archived_scene_resume_intent'),dict)
                        and h.data['archived_scene_resume_intent'].get('run_id')==bundle['run_id']
                        and h.data['archived_scene_resume_intent'].get('intent',{}).get('version')=='writer-resume-v1']
                    if len(resumes)>1: raise ValueError('Повторная история продолжения автора')
                    if resumes:
                        writers=[h.data.get('archived_scene_stage_evidence') for h in data.history
                            if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                            and h.data['archived_scene_stage_evidence'].get('run_id')==resumes[0]['origin_run_id']
                            and any(isinstance(e,dict) and e.get('id')==resumes[0]['intent'].get('writer_transition_id')
                                    for e in h.data['archived_scene_stage_evidence'].get('entries',[]))]
                        if len(writers)!=1: raise ValueError('Не найдена история автора')
                        from .portable_scene_resume import verified_writer_identity
                        verified_author=verified_writer_identity(resumes[0],writers[0])
                verify_stage_evidence(bundle,intents[0],revision,target,editors[0] if len(editors)==1 else None,
                                      accepted_revision,verified_author=verified_author)
                original_rows=[e.get('data') for e in regression if isinstance(e.get('data'),dict)
                               and e['data'].get('method')=='scene-regression-original-candidate-v1']
                for original_row in original_rows:
                    previous=original_row.get('previous_bundle')
                    matching=[h.data.get('archived_scene_stage_evidence') for h in data.history
                              if h.kind=='scene_stage_evidence' and isinstance(h.data,dict)
                              and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                              and isinstance(previous,dict)
                              and h.data['archived_scene_stage_evidence'].get('id')==previous.get('id')]
                    from .portable_scene_stage import same_bundle
                    if len(matching)!=1 or not same_bundle(matching[0],previous):
                        raise ValueError('Не найдена независимая история первого сравнения')
                # The frozen snapshots alone are not evidence: each referenced
                # specialist and primary review must have its own portable,
                # independently verifiable response from the same run.
                if (start.get('role') in {'quality','quality_verifier'}
                    and start.get('routing',{}).get('specialists')
                    and any(e.get('kind')=='quality_result' for e in entries)):
                    from . import lqe_specialists
                    routing=start['routing']; snapshot=start.get('predecessor_snapshot')
                    roles=lqe_specialists.passes(routing.get('bindings',{}))
                    if start['role']=='quality_verifier': roles=[*roles,'quality']
                    if not roles or not isinstance(snapshot,list):
                        raise ValueError('Не найдены зависимости литературной оценки')
                    last_fence=-1
                    for role in roles:
                        expected=[step for step in snapshot if isinstance(step,dict) and step.get('role')==role
                                  and step.get('status')=='succeeded']
                        kind='quality_result' if role=='quality' else 'special_result'
                        matches=[h.data.get('archived_scene_stage_evidence') for h in data.history
                                 if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                                 and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['run_id']
                                 and any(isinstance(e,dict) and e.get('kind')==kind and isinstance(e.get('data'),dict)
                                         and len(expected)==1 and e['data'].get('record')==expected[0]
                                         for e in h.data['archived_scene_stage_evidence'].get('entries',[]))]
                        if len(matches)!=1 or type(matches[0].get('fence')) is not int or not last_fence<matches[0]['fence']<bundle['fence']:
                            raise ValueError('Не найдено доказательство предыдущего этапа литературной оценки')
                        prior=matches[0]; prior_starts=[e.get('data') for e in prior['entries'] if e.get('kind')=='start']
                        if len(prior_starts)!=1 or prior_starts[0].get('source')!=source or prior_starts[0].get('role')!=role:
                            raise ValueError('Доказательство предыдущего этапа относится к другому источнику')
                        verify_stage_evidence(prior,intents[0],revision,accepted_revision=accepted_revision)
                        last_fence=prior['fence']
                if start.get('role')=='quality_verifier':
                    decisions=[h.data.get('archived_scene_inplace_resume') for h in data.history
                        if h.kind=='scene_inplace_resume' and isinstance(h.data.get('archived_scene_inplace_resume'),dict)
                        and h.data['archived_scene_inplace_resume'].get('run_id')==bundle['run_id']]
                    parents=[h.data for h in data.history if h.kind=='run' and h.data.get('origin_ref')==bundle['run_id']]
                    def owns_initial_final(parent):
                        steps=parent.get('steps',[])
                        for index,step in enumerate(steps):
                            if step.get('role')!='final_validate': continue
                            preceding=next((prior for prior in reversed(steps[:index])
                                            if prior.get('role')=='quality_verifier'),None)
                            if preceding and preceding.get('target_revision_id')==revision.id:
                                return True
                        return False
                    if ((decisions or any(entry.get('kind')=='quality_result' for entry in entries))
                        and any(owns_initial_final(parent) for parent in parents)
                        and not any(entry.get('kind')=='quote_reject' for entry in entries)
                        and not any(entry.get('kind')=='final_result' for entry in entries)):
                        raise ValueError('Не найден результат итоговой проверки запуска')
            else:
                from . import lqe_specialists as archive_specialists
                predecessors=[h.data.get('archived_scene_stage_evidence') for h in data.history
                    if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                    and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['run_id']
                    and any(isinstance(e,dict) and e.get('kind')=='transition'
                            and isinstance(e.get('data'),dict)
                            and e['data'].get('method') in {'scene-writer-transition-candidate-v1','scene-branch-writer-transition-candidate-v1','scene-editor-transition-candidate-v1'}
                            for e in h.data['archived_scene_stage_evidence'].get('entries',[]))]
                original_revision=revs.get(initial.get('scene_revision_id')) if isinstance(initial,dict) else None
                predecessors=[g for g in predecessors if any(e.get('kind')=='transition' and e.get('data',{}).get('after_revision_id')==revision.id for e in g.get('entries',[]))]
                if len(predecessors)!=1 or not original_revision:
                    raise ValueError('Не найдена история написания перед извлечением')
                transition=next(e['data'] for e in predecessors[0]['entries'] if e.get('kind')=='transition')
                prior_regressions=[e for e in predecessors[0]['entries'] if e.get('kind')=='regression'
                                   and e.get('id')==transition.get('regression_id')]
                predecessor_editor_id=(prior_regressions[0].get('data',{}).get('editor_id') if len(prior_regressions)==1 else None)
                if (start.get('role') in {'editor','regression_previous','regression_original'}
                    and start.get('routing',{}).get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'):
                    from .archive_next_cycle import verify as verify_next_cycle
                    verify_next_cycle(bundle,intents[0],revision,target,accepted_revision,data.history,revs)
                elif (start.get('role') in {'extractor','continuity_reviewer','style_reviewer','quality','quality_verifier'}
                      and start.get('routing',{}).get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                      and start.get('routing',{}).get('sequence',[])[:start.get('stage_index',0)].count('editor')==2):
                    from .archive_next_cycle import verify_after_second_edit
                    from types import SimpleNamespace
                    scoped_reports={v.id:SimpleNamespace(**v.model_dump(),project_id=data.source_project_id) for v in data.validations}
                    verify_after_second_edit(bundle,intents[0],revision,accepted_revision,data.history,revs,scoped_reports)
                elif start.get('role')=='extractor' and transition.get('method')=='scene-editor-transition-candidate-v1':
                    editor_groups=[h.data.get('archived_scene_stage_evidence') for h in data.history
                        if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                        and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['run_id']
                        and any(isinstance(e,dict) and e.get('kind')=='edit_candidate' and e.get('id')==predecessor_editor_id
                                for e in h.data['archived_scene_stage_evidence'].get('entries',[]))]
                    if len(editor_groups)!=1: raise ValueError('Не найдена история редактора')
                    verify_extractor_after_edit(bundle,intents[0],revision,predecessors[0],editor_groups[0],original_revision,accepted_revision)
                elif start.get('role')=='extractor' and transition.get('method') in {'scene-writer-transition-candidate-v1','scene-branch-writer-transition-candidate-v1'}:
                    verify_extractor_after_writer(bundle,intents[0],revision,predecessors[0],original_revision,accepted_revision)
                elif (start.get('role') in archive_specialists.ROLES
                      and start.get('routing',{}).get('scene_branch_pipeline') and start.get('routing',{}).get('specialists')):
                    from . import lqe_specialists
                    from .portable_scene_stage import verify_specialists_after_writer
                    def specialist_groups(role):
                        return [h.data.get('archived_scene_stage_evidence') for h in data.history
                            if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                            and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['run_id']
                            and any(isinstance(e,dict) and e.get('kind')=='start' and isinstance(e.get('data'),dict)
                                    and e['data'].get('role')==role and e['data'].get('source')==source
                                    for e in h.data['archived_scene_stage_evidence'].get('entries',[]))]
                    expert_extract_groups=specialist_groups('extractor'); expert_continuity_groups=specialist_groups('continuity_reviewer')
                    expert_style_groups=specialist_groups('style_reviewer')
                    expert_roles=lqe_specialists.passes(start['routing']['bindings'])
                    if start['role'] not in expert_roles or any(len(x)!=1 for x in (expert_extract_groups,expert_continuity_groups,expert_style_groups)):
                        raise ValueError('Не найдены зависимости специалиста ветки')
                    before=[]
                    for role in expert_roles[:expert_roles.index(start['role'])]:
                        groups=specialist_groups(role)
                        if len(groups)!=1: raise ValueError('Не найден предыдущий специалист')
                        before.append(groups[0])
                    verify_specialists_after_writer([*before,bundle],intents[0],revision,expert_style_groups[0],expert_continuity_groups[0],
                        expert_extract_groups[0],predecessors[0],original_revision,accepted_revision,allow_unfinished=True)
                elif start.get('role') in {'continuity_reviewer','style_reviewer','quality','quality_verifier'}:
                    extractors=[h.data.get('archived_scene_stage_evidence') for h in data.history
                        if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                        and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['run_id']
                        and any(isinstance(e,dict) and e.get('kind')=='start' and isinstance(e.get('data'),dict)
                                and e['data'].get('role')=='extractor' and e['data'].get('source')==source
                                for e in h.data['archived_scene_stage_evidence'].get('entries',[]))]
                    if len(extractors)!=1: raise ValueError('Не найдено извлечение перед проверкой')
                    if start.get('role')=='continuity_reviewer' and transition.get('method')=='scene-editor-transition-candidate-v1':
                        editor_groups=[h.data.get('archived_scene_stage_evidence') for h in data.history
                            if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                            and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['run_id']
                            and any(isinstance(e,dict) and e.get('kind')=='edit_candidate' and e.get('id')==predecessor_editor_id
                                    for e in h.data['archived_scene_stage_evidence'].get('entries',[]))]
                        if len(editor_groups)!=1: raise ValueError('Не найдена история редактора')
                        verify_continuity_after_edit(bundle,intents[0],revision,extractors[0],predecessors[0],editor_groups[0],original_revision,accepted_revision)
                    elif start.get('role')=='continuity_reviewer':
                        verify_continuity_after_writer(bundle,intents[0],revision,extractors[0],predecessors[0],original_revision,accepted_revision)
                    else:
                        continuity=[h.data.get('archived_scene_stage_evidence') for h in data.history
                            if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                            and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['run_id']
                            and any(isinstance(e,dict) and e.get('kind')=='start' and isinstance(e.get('data'),dict)
                                    and e['data'].get('role')=='continuity_reviewer' and e['data'].get('source')==source
                                    for e in h.data['archived_scene_stage_evidence'].get('entries',[]))]
                        if len(continuity)!=1: raise ValueError('Не найдена проверка канона перед стилем')
                        if transition.get('method')=='scene-editor-transition-candidate-v1':
                            editor_groups=[h.data.get('archived_scene_stage_evidence') for h in data.history
                                if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                                and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['run_id']
                                and any(isinstance(e,dict) and e.get('kind')=='edit_candidate' and e.get('id')==predecessor_editor_id
                                        for e in h.data['archived_scene_stage_evidence'].get('entries',[]))]
                            if len(editor_groups)!=1: raise ValueError('Не найдена история редактора')
                            if start.get('role') in {'quality','quality_verifier'}:
                                style_bundles=[h.data.get('archived_scene_stage_evidence') for h in data.history
                                    if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                                    and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['run_id']
                                    and any(isinstance(e,dict) and e.get('kind')=='start' and isinstance(e.get('data'),dict)
                                            and e['data'].get('role')=='style_reviewer' and e['data'].get('source')==source
                                            for e in h.data['archived_scene_stage_evidence'].get('entries',[]))]
                                if len(style_bundles)!=1: raise ValueError('Не найдена проверка стиля перед литературной оценкой')
                                if start.get('role')=='quality_verifier':
                                    qualities=[h.data.get('archived_scene_stage_evidence') for h in data.history
                                        if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                                        and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['run_id']
                                        and any(isinstance(e,dict) and e.get('kind')=='quality_result'
                                                for e in h.data['archived_scene_stage_evidence'].get('entries',[]))
                                        and any(isinstance(e,dict) and e.get('kind')=='start' and isinstance(e.get('data'),dict)
                                                and e['data'].get('role')=='quality' and e['data'].get('source')==source
                                                for e in h.data['archived_scene_stage_evidence'].get('entries',[]))]
                                    if len(qualities)!=1: raise ValueError('Не найдена первичная литературная оценка')
                                    verify_quality_verifier_after_edit(bundle,intents[0],revision,qualities[0],style_bundles[0],continuity[0],extractors[0],predecessors[0],editor_groups[0],original_revision,accepted_revision)
                                else:
                                    verify_quality_after_edit(bundle,intents[0],revision,style_bundles[0],continuity[0],extractors[0],predecessors[0],editor_groups[0],original_revision,accepted_revision)
                            else:
                                verify_style_after_edit(bundle,intents[0],revision,continuity[0],extractors[0],predecessors[0],editor_groups[0],original_revision,accepted_revision)
                        else:
                            if start.get('role') in {'quality','quality_verifier'}:
                                def stage_groups(role):
                                    return [h.data.get('archived_scene_stage_evidence') for h in data.history
                                        if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                                        and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['run_id']
                                        and any(isinstance(e,dict) and e.get('kind')=='start' and isinstance(e.get('data'),dict)
                                                and e['data'].get('role')==role and e['data'].get('source')==source
                                                for e in h.data['archived_scene_stage_evidence'].get('entries',[]))]
                                writer_styles=stage_groups('style_reviewer')
                                if len(writer_styles)!=1: raise ValueError('Не найдена проверка стиля перед литературной оценкой')
                                if start.get('role')=='quality_verifier':
                                    qualities=stage_groups('quality')
                                    qualities=[q for q in qualities if any(isinstance(e,dict) and e.get('kind')=='quality_result'
                                               for e in q.get('entries',[]))]
                                    if len(qualities)!=1: raise ValueError('Не найдена первичная литературная оценка')
                                    verify_quality_verifier_after_writer(bundle,intents[0],revision,qualities[0],writer_styles[0],continuity[0],extractors[0],predecessors[0],original_revision,accepted_revision)
                                else:
                                    verify_quality_after_writer(bundle,intents[0],revision,writer_styles[0],continuity[0],extractors[0],predecessors[0],original_revision,accepted_revision)
                                if start.get('routing',{}).get('scene_branch_pipeline') and start.get('routing',{}).get('specialists'):
                                    from . import lqe_specialists
                                    from .portable_scene_stage import verify_specialists_before_quality
                                    specialists=[]
                                    for role in lqe_specialists.passes(start['routing']['bindings']):
                                        groups=stage_groups(role)
                                        if len(groups)!=1: raise ValueError('Не найден специалист перед литературной оценкой')
                                        specialists.append(groups[0])
                                    verify_specialists_before_quality(bundle,specialists,intents[0],revision,writer_styles[0],
                                        continuity[0],extractors[0],predecessors[0],original_revision,accepted_revision)
                            else:
                                verify_style_after_writer(bundle,intents[0],revision,continuity[0],extractors[0],predecessors[0],original_revision,accepted_revision)
                else:
                    raise ValueError('Нет подтверждённых зависимостей проверки')
                parents=[h.data for h in data.history if h.kind=='run' and h.data.get('origin_ref')==bundle['run_id']]
                if (start.get('role')=='extractor' and len(parents)==1 and any(step.get('role')=='extractor' and step.get('status')=='succeeded'
                    and step.get('target_revision_id')==revision.id for step in parents[0].get('steps',[]))
                    and not any(entry.get('kind')=='extract_result' for entry in entries)):
                    raise ValueError('Не найден сохранённый результат извлечения')
                if (start.get('role') in {'continuity_reviewer','style_reviewer'} and len(parents)==1
                    and any(step.get('role')==start.get('role') and step.get('status')=='succeeded'
                            and step.get('target_revision_id')==revision.id for step in parents[0].get('steps',[]))
                    and not any(entry.get('kind')=='review_result' for entry in entries)):
                    raise ValueError('Не найден сохранённый результат проверки')
                if start.get('role') in {'quality','quality_verifier'}:
                    results=[entry.get('data',{}).get('record') for entry in entries if entry.get('kind')=='quality_result']
                    steps=[step for parent in parents for step in parent.get('steps',[])
                           if step.get('role')==start.get('role') and step.get('status')=='succeeded'
                           and step.get('target_revision_id')==revision.id]
                    if (len(results)>1 or (results and (len(steps)!=1 or any(
                        steps[0].get(key)!=results[0].get(key) for key in ('role','status','target_revision_id'))))
                        or (steps and not results and not any(entry.get('kind')=='quote_reject' for entry in entries))):
                        raise ValueError('Не найден сохранённый результат литературной оценки')
                    # The same run can have an independent review both before
                    # and after editing. Only the verifier immediately before
                    # final validation owns its final_result evidence.
                    def owns_final(parent):
                        steps=parent.get('steps',[])
                        for index,step in enumerate(steps):
                            if step.get('role')!='final_validate': continue
                            preceding=next((prior for prior in reversed(steps[:index])
                                            if prior.get('role')=='quality_verifier'),None)
                            if preceding and preceding.get('target_revision_id')==revision.id:
                                return True
                        return False
                    if (start.get('role')=='quality_verifier' and any(owns_final(parent) for parent in parents)
                        and not any(entry.get('kind')=='quote_reject' for entry in entries)
                        and not any(entry.get('kind')=='final_result' for entry in entries)):
                        raise ValueError('Не найден результат итоговой проверки запуска')
            from .lqe_specialists import ROLES as SPECIALIST_ROLES
            if start.get('role') in SPECIALIST_ROLES:
                parents=[h.data for h in data.history if h.kind=='run' and h.data.get('origin_ref')==bundle['run_id']]
                results=[entry.get('data',{}).get('record') for entry in entries if entry.get('kind')=='special_result']
                steps=[step for parent in parents for step in parent.get('steps',[])
                       if step.get('role')==start.get('role') and step.get('status')=='succeeded'
                       and step.get('target_revision_id')==revision.id]
                if (len(results)>1 or len(steps)>1 or (steps and not results)
                    or (steps and results and any(steps[0].get(key)!=results[0].get(key)
                        for key in ('role','status','target_revision_id')))):
                    raise ValueError('Не найден сохранённый результат специалиста')
            from .portable_story_event import FACT_FIELDS
            for entry in entries:
                if entry.get('kind')=='final_result':
                    embedded=entry['data']['validation']; saved=reports.get(embedded['id'])
                    if (not saved or any(getattr(saved,key)!=embedded[key] for key in
                        ('scene_id','revision_id','status','coverage','issues'))):
                        raise ValueError('Не найден сохранённый итоговый отчёт')
                if entry.get('kind')=='review_result':
                    embedded=entry['data']['validation']; saved=reports.get(embedded['id'])
                    if (not saved or any(getattr(saved,key)!=embedded[key] for key in
                        ('scene_id','revision_id','status','coverage','issues'))):
                        raise ValueError('Не найден сохранённый отчёт проверки')
                if entry.get('kind')!='extract_result': continue
                for embedded in entry['data']['facts']:
                    saved=facts_by_id.get(embedded['id'])
                    if not saved or any(getattr(saved,key)!=embedded[key] for key in FACT_FIELDS if key!='project_id'):
                        raise ValueError('Не найдены сохранённые результаты извлечения')
        if history.kind == 'scene_pipeline_intent':
            from .portable_scene_pipeline_intent import verify as verify_pipeline_intent
            if not allow_original_canon or set(history.data) != {'archived_scene_pipeline_intent'}:
                raise ValueError('История конвейера требует восстановления с исходными ID')
            bundle = history.data['archived_scene_pipeline_intent']
            if not isinstance(bundle,dict) or bundle.get('id') != history.id:
                raise ValueError('Не совпадает идентификатор конвейера')
            snapshot = bundle.get('intent',{}).get('initial_source',{})
            revision = revs.get(snapshot.get('scene_revision_id')) if isinstance(snapshot,dict) else None
            if not revision: raise ValueError('Не найдена исходная ревизия конвейера')
            verify_pipeline_intent(bundle,data.source_project_id,revision,revisions=revs)
            route=bundle['intent'].get('initial_routing',{})
            links=[h.data.get('archived_lqe_resume_link') for h in data.history
                   if h.kind=='lqe_resume_link' and isinstance(h.data.get('archived_lqe_resume_link'),dict)
                   and h.data['archived_lqe_resume_link'].get('run_id')==bundle['run_id']]
            if bool(route.get('lqe_resume_guard_method')) != (len(links)==1):
                raise ValueError('Не найдена история литературного продолжения')
            branch_contract=bundle.get('intent',{}).get('branch_ancestry')
            if branch_contract is not None:
                from .scene_branch_contract import verify_archive as verify_branch_archive
                verify_branch_archive(branch_contract,revs)
                branch=branches.get(branch_contract['branch_id']); parent=branches.get(branch_contract['parent_id'])
                canon=commits.get(branch_contract['canon_head_id']) if branch_contract['canon_head_id'] else None
                if (not branch or not parent or branch.is_main or not parent.is_main or branch.parent_id!=parent.id
                    or branch.parent_snapshot!=branch_contract['parent_snapshot']
                    or (branch_contract['canon_head_id'] is not None and (not canon or canon.branch_id!=parent.id))):
                    raise ValueError('Не найдена исходная ветка конвейера')
            parents = [h.data for h in data.history if h.kind == 'run' and h.data.get('origin_ref') == bundle['run_id']]
            if len(parents) != 1 or parents[0].get('scene_id') != snapshot.get('scene_id') or parents[0].get('status') != bundle['run_status']:
                raise ValueError('Не найден запуск конвейера')
            marker=bundle.get('intent',{}).get('final_checkpoint_method')
            if marker is not None:
                from .scene_final_checkpoint import METHOD as FINAL_CHECKPOINT_METHOD
                final_steps=[step for step in parents[0].get('steps',[]) if isinstance(step,dict) and step.get('role')=='final_validate']
                points=[h for h in data.history if h.kind=='scene_final_checkpoint'
                        and isinstance(h.data.get('archived_scene_final_checkpoint'),dict)
                        and h.data['archived_scene_final_checkpoint'].get('intent_id')==bundle['id']]
                if marker!=FINAL_CHECKPOINT_METHOD or len(points)!=len(final_steps):
                    raise ValueError('Не найдены контрольные точки итоговых проверок')
        if history.kind == 'scene_final_checkpoint':
            from .portable_scene_final_checkpoint import verify as verify_final_checkpoint
            bundle=history.data.get('archived_scene_final_checkpoint')
            if not allow_original_canon or set(history.data)!={'archived_scene_final_checkpoint'} or not isinstance(bundle,dict) or history.id!=bundle.get('id'):
                raise ValueError('Итоговая проверка требует исходных ID')
            record=bundle.get('record',{}); result=record.get('result',{}) if isinstance(record,dict) else {}
            verify_final_checkpoint(bundle,data.source_project_id,revs.get(record.get('revision_id')),reports.get(result.get('id')))
            intents=[h.data.get('archived_scene_pipeline_intent') for h in data.history
                     if h.kind=='scene_pipeline_intent' and h.id==bundle['intent_id']]
            parents=[h.data for h in data.history if h.kind=='run' and h.data.get('origin_ref')==record.get('run_id')]
            if (len(intents)!=1 or intents[0].get('run_id')!=record.get('run_id')
                or intents[0].get('intent',{}).get('final_checkpoint_method')!='scene-final-checkpoint-v1'
                or len(parents)!=1 or parents[0].get('scene_id')!=record.get('scene_id')):
                raise ValueError('Не найдено намерение итоговой проверки')
            ref=record.get('resume_ref')
            if ref is not None:
                decisions=[h.data.get('archived_scene_inplace_resume') for h in data.history
                           if h.kind=='scene_inplace_resume' and isinstance(h.data.get('archived_scene_inplace_resume'),dict)
                           and h.data['archived_scene_inplace_resume'].get('id')==ref['id']]
                if (len(decisions)!=1 or decisions[0].get('run_id')!=record.get('run_id')
                    or decisions[0].get('stage')!=record.get('stage_index')
                    or decisions[0].get('fence')!=ref['fence']
                    or decisions[0].get('snapshot_hash')!=ref['snapshot_hash']):
                    raise ValueError('Не найдено решение о продолжении итоговой проверки')
            if sum(h.kind=='scene_final_checkpoint' and h.id==history.id for h in data.history)!=1:
                raise ValueError('Повторная контрольная точка итоговой проверки')
        if history.kind == 'scene_preflight':
            from .portable_scene_preflight import verify as verify_preflight
            if not allow_original_canon or set(history.data) != {'archived_scene_preflight'}:
                raise ValueError('Локальные проверки требуют восстановления с исходными ID')
            bundle = history.data['archived_scene_preflight']
            record = bundle.get('record') if isinstance(bundle,dict) else None
            revision = revs.get(record.get('revision_id')) if isinstance(record,dict) else None
            if not revision:
                raise ValueError('Не найдена ревизия локальной проверки')
            verify_preflight(bundle,data.source_project_id,revision)
            intents = [h.data.get('archived_scene_pipeline_intent') for h in data.history
                       if h.kind == 'scene_pipeline_intent' and h.id == bundle['intent_id']]
            if len(intents) != 1 or intents[0].get('run_id') != bundle['run_id']:
                raise ValueError('Не найдено намерение локальной проверки')
            initial_route=intents[0].get('intent',{}).get('initial_routing',{})
            marker=initial_route.get('local_checkpoint_method') if isinstance(initial_route,dict) else None
            if marker is not None and (marker!='scene-local-checkpoint-v1' or 'checkpoint' not in bundle):
                raise ValueError('Не найдена контрольная точка локальной проверки')
            if 'checkpoint' in bundle:
                checkpoint_id=bundle['checkpoint']['id']
                owners=[h for h in data.history if h.kind=='scene_preflight' and isinstance(h.data,dict)
                        and isinstance(h.data.get('archived_scene_preflight'),dict)
                        and isinstance(h.data['archived_scene_preflight'].get('checkpoint'),dict)
                        and h.data['archived_scene_preflight']['checkpoint'].get('id')==checkpoint_id]
                if len(owners)!=1: raise ValueError('Повторная контрольная точка локального этапа')
                ref=bundle['checkpoint'].get('resume_ref')
                if ref is not None:
                    decisions=[h.data.get('archived_scene_inplace_resume') for h in data.history
                        if h.kind=='scene_inplace_resume' and isinstance(h.data.get('archived_scene_inplace_resume'),dict)
                        and h.data['archived_scene_inplace_resume'].get('id')==ref['id']]
                    if (len(decisions)!=1 or decisions[0].get('run_id')!=bundle['run_id']
                        or decisions[0].get('stage')!=record.get('stage_index')
                        or decisions[0].get('fence')!=ref['fence']
                        or decisions[0].get('snapshot_hash')!=ref['snapshot_hash']
                        or decisions[0].get('snapshot',{}).get('source')!=record.get('source_snapshot')):
                        raise ValueError('Не найдено решение о продолжении локальной проверки')
            initial=intents[0].get('intent',{}).get('initial_source')
            if record.get('source_snapshot') != initial:
                # A preflight for a generated revision must be tied to the
                # same Run's independently verifiable writer transition.
                groups=[h.data.get('archived_scene_stage_evidence') for h in data.history
                        if h.kind=='scene_stage_evidence' and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
                        and h.data['archived_scene_stage_evidence'].get('run_id')==bundle['run_id']]
                matching=[]
                for group in groups:
                    entries=group.get('entries',[])
                    starts=[e.get('data',{}) for e in entries if isinstance(e,dict) and e.get('kind')=='start']
                    transitions=[e.get('data',{}) for e in entries if isinstance(e,dict) and e.get('kind')=='transition']
                    if (len(starts)==1 and len(transitions)==1
                        and transitions[0].get('method') in {'scene-writer-transition-candidate-v1','scene-branch-writer-transition-candidate-v1','scene-editor-transition-candidate-v1'}
                        and (transitions[0].get('before_source')==initial or
                             starts[0].get('role')=='regression_original'
                             and starts[0].get('routing',{}).get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                             and starts[0].get('stage_index')==record['stage_index']-1)
                        and transitions[0].get('after_source')==record['source_snapshot']
                        and type(starts[0].get('stage_index')) is int
                        and starts[0]['stage_index']<record['stage_index']):
                        matching.append(group)
                if len(matching)!=1:
                    raise ValueError('Не подтверждён переход к источнику локальной проверки')
            branch_id = record['source_snapshot'].get('branch_id')
            if branch_id is not None and branch_id not in branches:
                raise ValueError('Не найдена ветка локальной проверки')
            parents = [h.data for h in data.history if h.kind == 'run' and h.data.get('origin_ref') == bundle['run_id']]
            if len(parents) != 1 or parents[0].get('scene_id') != bundle['scene_id'] or parents[0].get('operation') not in {'review','write'}:
                raise ValueError('Не найден запуск локальной проверки')
        if history.kind == 'auto_fact_state_origin':
            record=history.data.get('archived_auto_fact_state_origin')
            if not allow_original_canon or not isinstance(record,dict) or record.get('id')!=history.id:
                raise ValueError('История автопринятия требует исходных ID')
        if history.kind == 'chapter_audit':
            from .history import validate_audit_call_metadata
            validate_audit_call_metadata(history.data)
        if history.kind == 'literary_carry':
            from .portable_literary_carry import verify as verify_literary_carry
            bundle=history.data.get('archived_literary_carry')
            if not allow_original_canon or not isinstance(bundle,dict) or bundle.get('id')!=history.id:
                raise ValueError('История литературного переноса требует исходных ID')
            verify_literary_carry(bundle,data.source_project_id)
            proof=bundle['proof']; old=commits.get(proof.get('old_canon_head_id'))
            new=commits.get(proof.get('new_canon_head_id'))
            source=commits.get(proof.get('source_commit_id'))
            links=[link for link in data.canon_fact_revision_links if link.id==proof.get('fact_link_id')]
            audits=[h.data for h in data.history if h.kind=='chapter_audit'
                    and h.data.get('origin_ref')==bundle['audit_id']]
            pair_ref=proof['semantic_pair']
            pairs=[h.data.get('archived_semantic_pair') for h in data.history if h.kind=='semantic_pair'
                   and h.id==pair_ref['task_id'] and isinstance(h.data.get('archived_semantic_pair'),dict)]
            pair_snapshot=pairs[0].get('snapshot',{}) if len(pairs)==1 else {}
            pair_source=pair_snapshot.get('fact_review_source',{}) if isinstance(pair_snapshot,dict) else {}
            if (not old or not new or not source or new.parent_id!=old.id
                or len(links)!=1 or len(audits)!=1 or len(pairs)!=1
                or pairs[0].get('snapshot_hash')!=pair_ref['snapshot_hash']
                or manifest_hash(pairs[0].get('result'))!=pair_ref['result_hash']
                or not isinstance(pair_source,dict) or pair_source.get('method')!='semantic-fact-no-difference-v1'
                or pair_source.get('before_revision_id')!=proof.get('before_revision_id')
                or pair_source.get('after_revision_id')!=proof.get('after_revision_id')
                or pair_source.get('before_report_id')!=links[0].before_report_id
                or pair_source.get('after_report_id')!=links[0].after_report_id
                or audits[0].get('chapter_id')!=proof.get('chapter_id')
                or new.scene_id!=proof.get('changed_scene_id') or new.revision_id!=proof.get('after_revision_id')
                or source.revision_id!=proof.get('before_revision_id')
                or links[0].scene_id!=new.scene_id or links[0].before_revision_id!=source.revision_id
                or links[0].after_revision_id!=new.revision_id
                or pairs[0].get('scene_id')!=new.scene_id):
                raise ValueError('Литературное доказательство не связано с историей проекта')
        if history.kind == 'chapter_audit_evidence':
            from .portable_chapter_audit import verify as verify_audit_evidence
            if not allow_original_canon or set(history.data) != {'archived_chapter_audit_evidence'}:
                raise ValueError('История аудита требует исходных ID')
            bundle=history.data['archived_chapter_audit_evidence']
            verify_audit_evidence(bundle,data.source_project_id)
            if bundle['plan_id']!=history.id: raise ValueError('Не совпадает ID попытки аудита')
            summary=[h.data for h in data.history if h.kind=='chapter_audit'
                     and h.data.get('origin_ref')==bundle['audit_id']]
            if len(summary)!=1: raise ValueError('Не найдена история аудита главы')
            manifest=bundle['plan']['manifest']
            if (manifest.get('chapter_id') not in chapters or manifest.get('branch_id') not in branches
                or summary[0].get('chapter_id')!=manifest.get('chapter_id')
                or summary[0].get('branch_id')!=manifest.get('branch_id')):
                raise ValueError('Снимок аудита не относится к главе и ветке')
            if not isinstance(manifest.get('scenes'),list): raise ValueError('Нет сцен снимка аудита')
            for entry in manifest['scenes']:
                if not isinstance(entry,dict): raise ValueError('Повреждена сцена аудита')
                revision=revs.get(entry.get('revision_id'))
                entry_text = (entry.get('source') or {}).get('text') if manifest.get('kind') == 'literary_chapter_v1' else entry.get('text')
                if (not revision or revision.scene_id!=entry.get('scene_id')
                    or revision.text!=entry_text or revision.sha256!=entry.get('sha256')):
                    raise ValueError('Снимок аудита не соответствует ревизии')
            siblings=[h.data.get('archived_chapter_audit_evidence',{}) for h in data.history
                      if h.kind=='chapter_audit_evidence']
            if sum(1 for b in siblings if b.get('audit_id')==bundle['audit_id'] and b.get('fence')==bundle['fence'])!=1:
                raise ValueError('Дублируется попытка аудита')
            if bundle['receipt'] and sum(1 for b in siblings if isinstance(b.get('receipt'),dict)
                    and b['receipt'].get('id')==bundle['receipt']['id'])!=1:
                raise ValueError('Дублируется ответ аудитора')
            if bundle['receipt'] and bundle['receipt']['id'] in ids:
                raise ValueError('ID ответа совпадает с ID объекта')
        if history.kind == 'review_reuse_intent':
            from .portable_review_intent import verify as verify_intent
            if not allow_original_canon or set(history.data) != {'archived_review_reuse_intent'}:
                raise ValueError('История намерения требует восстановления с исходными ID')
            bundle = history.data['archived_review_reuse_intent']
            if not isinstance(bundle,dict) or bundle.get('id') != history.id:
                raise ValueError('Не совпадает идентификатор намерения')
            source = bundle.get('source')
            revision = revs.get(source.get('scene_revision_id')) if isinstance(source,dict) else None
            if not revision:
                raise ValueError('Не найдена ревизия намерения')
            verify_intent(bundle,data.source_project_id,revision)
            if source.get('branch_id') is not None and source['branch_id'] not in branches:
                raise ValueError('Не найдена ветка намерения')
            origins = [h.data.get('archived_stage_attempt') for h in data.history if h.kind == 'stage_attempt'
                       and h.id == bundle['plan_id']]
            if (len(origins) != 1 or origins[0].get('run_id') != bundle['origin_run_id']
                or origins[0].get('completed') is None or origins[0]['plan'].get('stage_index') != bundle['stage_index']
                or origins[0]['plan'].get('role') != 'continuity_reviewer' or origins[0]['plan'].get('source_snapshot') != source
                or origins[0]['plan'].get('routing_snapshot') != {k:v for k,v in bundle['routing'].items() if k != 'review_reuse'}):
                raise ValueError('Не найдена исходная история намерения')
            parents = [h.data for h in data.history if h.kind == 'run' and h.data.get('origin_ref') == bundle['run_id']]
            if (len(parents) != 1 or parents[0].get('scene_id') != source.get('scene_id')
                or parents[0].get('operation') != 'review' or parents[0].get('status') != bundle['run_status']):
                raise ValueError('Не найден запуск намерения')
        if history.kind == 'review_reuse_chain_intent':
            from .portable_review_chain_intent import verify as verify_chain_intent
            if not allow_original_canon or set(history.data) != {'archived_review_reuse_chain_intent'}:
                raise ValueError('История цепочки требует восстановления с исходными ID')
            bundle = history.data['archived_review_reuse_chain_intent']
            if not isinstance(bundle,dict) or bundle.get('id') != history.id:
                raise ValueError('Не совпадает идентификатор намерения цепочки')
            source = bundle.get('source')
            revision = revs.get(source.get('scene_revision_id')) if isinstance(source,dict) else None
            if not revision:
                raise ValueError('Не найдена ревизия намерения цепочки')
            verify_chain_intent(bundle,data.source_project_id,revision)
            parent = [h.data.get('archived_review_reuse_intent') for h in data.history
                      if h.kind == 'review_reuse_intent' and h.id == bundle['parent_intent_id']]
            origin = [h.data.get('archived_stage_attempt') for h in data.history
                      if h.kind == 'stage_attempt' and h.id == bundle['plan_id']]
            if (len(parent) != 1 or len(origin) != 1 or not isinstance(origin[0].get('completed'),dict)):
                raise ValueError('Не найдены зависимости намерения цепочки')
            intent, base, stage = bundle['intent'], parent[0], origin[0]
            previous = [h.data.get('archived_stage_attempt') for h in data.history
                        if h.kind == 'stage_attempt' and h.id == base.get('plan_id')]
            completed = stage['completed']; predecessors = stage['plan'].get('predecessor_snapshot')
            if (base.get('run_id') != bundle['run_id'] or base.get('source') != source
                or base.get('routing') != bundle['routing'] or base.get('intent_hash') != intent['parent_intent_hash']
                or not isinstance(base.get('intent'),dict) or base['intent'].get('target_stage') != 2
                or base.get('origin_run_id') != intent['origin_run_id'] or stage.get('run_id') != intent['origin_run_id']
                or stage.get('plan_hash') != intent['plan_hash'] or stage['plan'].get('role') != 'style_reviewer'
                or stage['plan'].get('stage_index') != 2 or stage['plan'].get('source_snapshot') != source
                or stage['plan'].get('routing_snapshot') != {k:v for k,v in bundle['routing'].items() if k != 'review_reuse'}
                or completed.get('checkpoint_id') != intent['checkpoint_id']
                or completed.get('checkpoint_hash') != intent['checkpoint_hash']
                or len(previous) != 1 or not isinstance(previous[0].get('completed'),dict)
                or not isinstance(predecessors,list) or len(predecessors) != 2
                or predecessors[1] != previous[0]['completed'].get('record')):
                raise ValueError('Нарушена связь намерения цепочки с проверками')
            parents = [h.data for h in data.history if h.kind == 'run' and h.data.get('origin_ref') == bundle['run_id']]
            if (len(parents) != 1 or parents[0].get('scene_id') != source.get('scene_id')
                or parents[0].get('operation') != 'review' or parents[0].get('status') != bundle['run_status']):
                raise ValueError('Не найден запуск намерения цепочки')
        if history.kind == 'review_reuse':
            from .portable_review_reuse import verify as verify_reuse
            if not allow_original_canon or set(history.data) != {'archived_review_reuse'}:
                raise ValueError('Повторная проверка требует восстановления с исходными ID')
            bundle = history.data['archived_review_reuse']
            if not isinstance(bundle,dict) or bundle.get('id') != history.id:
                raise ValueError('Не совпадает идентификатор повторной проверки')
            origin = bundle.get('origin')
            plan = origin.get('plan') if isinstance(origin,dict) else None
            revision = revs.get(plan.get('revision_id')) if isinstance(plan,dict) else None
            if not revision:
                raise ValueError('Не найдена ревизия повторной проверки')
            verify_reuse(bundle,data.source_project_id,revision)
            intents = [h.data.get('archived_review_reuse_intent') for h in data.history if h.kind == 'review_reuse_intent'
                       and h.data.get('archived_review_reuse_intent',{}).get('run_id') == bundle['run_id']]
            if (len(intents) != 1 or intents[0].get('origin_run_id') != origin.get('run_id')
                or intents[0].get('source') != bundle['source'] or intents[0].get('routing') != bundle['routing']):
                raise ValueError('Не найдено исходное намерение повторной проверки')
            if bundle.get('format') == 'review-reuse-history-v2':
                chains = [h.data.get('archived_review_reuse_chain_intent') for h in data.history
                          if h.kind == 'review_reuse_chain_intent'
                          and h.data.get('archived_review_reuse_chain_intent',{}).get('run_id') == bundle['run_id']]
                prior = [h.data.get('archived_review_reuse') for h in data.history
                         if h.kind == 'review_reuse' and h.id == bundle.get('prior_reuse',{}).get('id')]
                if (len(chains) != 1 or chains[0].get('parent_intent_id') != intents[0].get('id')
                    or chains[0].get('plan_id') != origin.get('plan_id') or prior != [bundle.get('prior_reuse')]
                    or intents[0].get('plan_id') != bundle['prior_reuse']['origin'].get('plan_id')):
                    raise ValueError('Не найдена полная цепочка повторной проверки')
            elif intents[0].get('plan_id') != origin.get('plan_id'):
                raise ValueError('Не найдено исходное намерение повторной проверки')
            if bundle['source'].get('branch_id') is not None and bundle['source']['branch_id'] not in branches:
                raise ValueError('Не найдена ветка повторной проверки')
            origins = [h.data.get('archived_stage_attempt') for h in data.history if h.kind == 'stage_attempt'
                       and h.id == origin.get('plan_id')]
            if origins != [origin]:
                raise ValueError('Не найдена исходная история этапа')
            for run_id in (origin['run_id'], bundle['run_id']):
                parents = [h.data for h in data.history if h.kind == 'run' and h.data.get('origin_ref') == run_id]
                if len(parents) != 1 or parents[0].get('scene_id') != bundle['scene_id'] or parents[0].get('operation') != 'review':
                    raise ValueError('История повторной проверки не связана с исходными запусками')
            for embedded in (origin['completed']['validation'],bundle['validation']):
                report = reports.get(embedded.get('id'))
                if (not report or embedded.get('project_id') != data.source_project_id
                    or report.scene_id != embedded.get('scene_id') or report.revision_id != embedded.get('revision_id')
                    or report.status != embedded.get('status') or report.coverage != embedded.get('coverage')
                    or report.issues != embedded.get('issues')):
                    raise ValueError('Не найдены оба отчёта повторной проверки')
        if history.kind == "semantic_pair":
            from .semantic_pair_archive import verify_package
            if not allow_original_canon or set(history.data) != {"archived_semantic_pair"}:
                raise ValueError("История сравнения требует восстановления с исходными ID")
            bundle = history.data["archived_semantic_pair"]
            archive_evidence.check_sensitive(bundle)
            verify_package(bundle)
            if bundle["id"] != history.id or bundle["project_id"] != data.source_project_id:
                raise ValueError("Сравнение не принадлежит исходному проекту")
            snapshot = bundle["snapshot"]
            if snapshot.get("branch_id") is not None and snapshot["branch_id"] not in branches:
                raise ValueError("История сравнения ссылается на отсутствующую ветку")
            old, new = revs.get(snapshot.get("before_revision_id")), revs.get(snapshot.get("after_revision_id"))
            if (not old or not new or old.scene_id != bundle["scene_id"] or new.scene_id != bundle["scene_id"]
                or old.text != snapshot.get("before_text") or new.text != snapshot.get("after_text")
                or old.sha256 != snapshot.get("before_sha256") or new.sha256 != snapshot.get("after_sha256")
                or hashlib.sha256(old.text.encode()).hexdigest() != snapshot.get("before_raw_sha256")
                or hashlib.sha256(new.text.encode()).hexdigest() != snapshot.get("after_raw_sha256")
                or (old.id != new.id and new.parent_id != old.id)):
                raise ValueError("История сравнения не соответствует ревизиям")
            if 'fact_review_source' in snapshot:
                from .semantic_guard_bundle import FACT_FIELDS, verify as verify_semantic_bundle
                embedded=snapshot.get('fact_review_bundles')
                if not isinstance(embedded,list) or len(embedded)!=2:
                    raise ValueError('Не найдены оба отчёта сравнения фактов')
                for evidence,revision in zip(embedded,(old,new)):
                    saved=evidence.get('report',{}) if isinstance(evidence,dict) else {}
                    report=reports.get(saved.get('id'))
                    if not report:
                        raise ValueError('Не найден исходный отчёт сравнения фактов')
                    verify_semantic_bundle(evidence,data.source_project_id,revision,report)
                    for proposal in evidence.get('proposals',[]):
                        fact=facts_by_id.get(proposal.get('id'))
                        if (not fact or proposal.get('project_id') != data.source_project_id
                            or any(getattr(fact,key,None)!=proposal.get(key) for key in FACT_FIELDS if key != 'project_id')):
                            raise ValueError('Не найдено исходное предложение сравнения фактов')
        if history.kind == "stage_attempt":
            from .portable_stage_checkpoint import verify_attempt
            if not allow_original_canon or set(history.data) != {"archived_stage_attempt"}:
                raise ValueError("История этапов требует восстановления с исходными ID")
            bundle = history.data["archived_stage_attempt"]
            if not isinstance(bundle, dict) or bundle.get("plan_id") != history.id:
                raise ValueError("Не совпадает идентификатор попытки")
            plan = bundle.get("plan")
            revision = revs.get(plan.get("revision_id")) if isinstance(plan, dict) else None
            if not revision:
                raise ValueError("Не найдена ревизия попытки")
            verify_attempt(bundle, data.source_project_id, revision)
            branch_id = plan["source_snapshot"].get("branch_id")
            if branch_id is not None and branch_id not in branches:
                raise ValueError("История этапа ссылается на отсутствующую ветку")
            if bundle.get("completed") is not None:
                embedded = bundle["completed"].get("validation", {})
                report = reports.get(embedded.get("id"))
                if (not report or data.source_project_id != embedded.get("project_id")
                    or report.scene_id != embedded.get("scene_id") or report.revision_id != embedded.get("revision_id")
                    or report.status != embedded.get("status") or report.coverage != embedded.get("coverage")
                    or report.issues != embedded.get("issues")):
                    raise ValueError("История этапа не соответствует сохранённому отчёту")
        if history.kind == "scene_triage":
            from .portable_triage import verify
            if not allow_original_canon or set(history.data) != {"archived_scene_triage_bundle"}:
                raise ValueError("Разбор замечаний требует восстановления с исходными ID")
            bundle = history.data["archived_scene_triage_bundle"]
            report = reports.get(bundle.get("report_id"))
            if not report or bundle.get("project_id") != data.source_project_id:
                raise ValueError("Нет исходного отчёта разбора замечаний")
            verify(bundle, report, revs[report.revision_id])
            parents = [h.data for h in data.history if h.kind == "run" and h.data.get("origin_ref") == bundle["run_id"]]
            if len(parents) != 1 or parents[0].get("scene_id") != report.scene_id:
                raise ValueError("Нет исходного запуска разбора замечаний")
        if history.kind == "scene_disclosure":
            from .portable_scene_disclosure import verify
            if not allow_original_canon or set(history.data) != {"archived_scene_disclosure_bundle"}:
                raise ValueError("Проверки раскрытия требуют восстановления с исходными ID")
            bundle = history.data["archived_scene_disclosure_bundle"]
            if not isinstance(bundle, dict) or bundle.get("id") != history.id:
                raise ValueError("Не совпадает идентификатор проверки раскрытия")
            verify(bundle, data)
            for trace in bundle["writers"]:
                parents = [h.data for h in data.history if h.kind == "run" and h.data.get("origin_ref") == trace["id"]]
                if (len(parents) != 1 or parents[0].get("scene_id") != trace["scene_id"]
                    or parents[0].get("operation") != "write" or parents[0].get("status") != trace["status"]):
                    raise ValueError("Проверка раскрытия не связана с задачей автора")
        if history.kind == "chapter_finding_review":
            from .portable_chapter_finding import verify
            if not allow_original_canon or set(history.data) != {"archived_chapter_finding_bundle"}:
                raise ValueError("Проверки замечаний требуют восстановления с исходными ID")
            bundle = history.data["archived_chapter_finding_bundle"]
            if bundle.get("id") != history.id:
                raise ValueError("Не совпадает идентификатор проверки замечаний")
            verify(bundle, data.source_project_id, chapters, revs)
            parents = [h.data for h in data.history if h.kind == "chapter_audit"
                       and h.data.get("origin_ref") == bundle["audit_id"]]
            if (len(parents) != 1 or parents[0].get("chapter_id") != bundle["chapter_id"]
                or parents[0].get("manifest_sha256") != manifest_hash(bundle["chapter_manifest"])
                or parents[0].get("provider") != bundle["primary_binding"].get("provider")
                or parents[0].get("model") != bundle["primary_binding"].get("model")
                or parents[0].get("verification_provider") != bundle["verification_binding"].get("provider")
                or parents[0].get("verification_model") != bundle["verification_binding"].get("model")
                or parents[0].get("audit_phase") != "complete"
                or parents[0].get("primary_status") != bundle["primary_status"]
                or parents[0].get("verification_status") != bundle["verification_status"]):
                raise ValueError("История замечания не связана с исходным отчётом главы")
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
        if r.source not in ("human", "ai", "ai_variant", "import", "restore", "reviewed_edit"):
            raise ValueError("Неизвестный источник ревизии")
        if r.source == "ai_variant" and not r.parent_id:
            raise ValueError("У альтернативы отсутствует исходная ревизия")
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
    verified_canonical_story_events = set()
    verified_canonical_fact_states = set()
    for report in data.validations:
        if (
            report.scene_id not in scenes
            or report.revision_id not in revs
            or revs[report.revision_id].scene_id != report.scene_id
        ):
            raise ValueError("Отчёт относится к другой сцене")
        markers = report.coverage.get("story_events")
        bundle = report.coverage.get("archived_story_event_bundle")
        if markers:
            from .portable_story_event import verify as verify_story_events
            if not isinstance(markers, list) or not isinstance(bundle, dict):
                raise ValueError("Нет переносимых доказательств сюжетных событий")
            if (bundle.get("report_id") != report.id
                or bundle.get("run_id") != report.coverage.get("story_event_run_id")
                or manifest_hash(bundle.get("source")) != report.coverage.get("source_manifest_hash")):
                raise ValueError("Исходный запуск не связан с отчётом")
            finals = [step for step in bundle.get("steps", []) if step.get("role") == "final_validate"]
            if len(finals) != 1:
                raise ValueError("Нет итогового отчёта запуска")
            final, output = finals[0], finals[0].get("output", {})
            public_coverage = {k: v for k, v in report.coverage.items() if k not in {"archived_story_event_bundle", "archived_fact_state_bundle"}}
            if (final.get("status") != report.status or output.get("status") != report.status
                or output.get("scene_id") != report.scene_id or output.get("revision_id") != report.revision_id
                or output.get("issues") != report.issues or output.get("coverage") != public_coverage):
                raise ValueError("Итоговый отчёт запуска был изменён")
            original = [item["evidence"] for item in bundle.get("events", [])]
            verify_story_events(bundle, revs[report.revision_id].text, original,
                                require_author=revs[report.revision_id].source == "ai")
            if bundle.get('format') == 'story-event-reused-extractor-v2':
                from .portable_story_event import FACT_FIELDS
                proof = bundle.get('extractor_reuse')
                if not isinstance(proof,dict) or proof.get('project_id') != data.source_project_id:
                    raise ValueError('Не подтверждён проект повторного извлечения')
                for embedded in proof.get('facts',[]):
                    saved = facts_by_id.get(embedded.get('id')) if isinstance(embedded,dict) else None
                    if (not saved or any(getattr(saved,key) != embedded[key] for key in FACT_FIELDS if key != 'project_id')):
                        raise ValueError('Не найдено точное утверждение повторного извлечения')
                for run_id in (proof.get('origin_run_id'),proof.get('run_id')):
                    parents=[h.data for h in data.history if h.kind == 'run' and h.data.get('origin_ref') == run_id]
                    if (len(parents) != 1 or parents[0].get('scene_id') != report.scene_id
                        or parents[0].get('operation') != 'review'):
                        raise ValueError('Не найден исходный запуск повторного извлечения')
                    if run_id == proof.get('origin_run_id') and parents[0].get('status') != proof.get('origin_status'):
                        raise ValueError('Изменился исходный статус повторного извлечения')
                    if run_id == proof.get('origin_run_id'):
                        history_steps = [(s.get('role'),s.get('status')) for s in parents[0].get('steps',[])]
                        origin_steps = [(s.get('role'),s.get('status')) for s in proof['origin_steps_status']]
                        if history_steps != origin_steps:
                            raise ValueError('История исходного запуска не совпадает с доказательствами')
                    elif not any(s.get('role') == 'extractor' and s.get('status') == 'reused'
                                 and s.get('target_revision_id') == report.revision_id
                                 for s in parents[0].get('steps',[])):
                        raise ValueError('В истории запуска нет повторного извлечения')
            if (len(markers) != len(original)
                or len({item.get("fact_id") for item in markers}) != len(markers)):
                raise ValueError("Повреждён список сюжетных событий")
            for marker, item in zip(markers, bundle["events"], strict=True):
                fact = facts_by_id.get(marker.get("fact_id"))
                actor = entities.get(marker.get("actor_id"))
                original_marker = item["evidence"]
                # This format is deliberately preserve-IDs-only. Every local
                # binding, including holder and basis, must still be identical
                # to the exact fact and actor the reviewers actually examined.
                if (marker != original_marker
                    or marker.get("scene_id") != report.scene_id or marker.get("revision_id") != report.revision_id
                    or not fact or not actor or fact.source_revision_id != report.revision_id
                    or any(getattr(fact, key) != item["fact"][key] for key in (
                        "id", "subject", "predicate", "value", "source_type", "source_revision_id", "quote", "quote_sha256",
                        "start_offset", "end_offset", "modality", "holder", "basis_event_id"))
                    or any(getattr(actor, key) != item["actor"][key] for key in ("id", "name", "kind"))
                    or not set(item["actor"]["aliases"] or []).issubset(actor.aliases or [])
                    or marker.get("quote_sha256") != item["evidence"]["quote_sha256"]):
                    raise ValueError("Повреждены локальные ссылки сюжетного события")
                if fact.status == "accepted":
                    if (not allow_original_canon or report.status != "PASS"
                        or report.coverage.get("kind") != "final_validation"
                        or report.coverage.get("not_run") != []
                        or report.coverage.get("independent_review") != "PASS"
                        or report.coverage.get("scene_review_method") != "two-actual-reviewers-v1"
                        or any(issue.get("severity") in ("major", "blocker") for issue in report.issues)
                        or fact.id not in report.coverage.get("canon_fact_ids", [])):
                        raise ValueError("Нет переносимого канонического подтверждения события")
                    candidates = [c for c in data.canon_commits if c.scene_id == report.scene_id
                                  and c.revision_id == report.revision_id and c.validation_id == report.id
                                  and fact.id in c.fact_ids]
                    if len(candidates) != 1 or candidates[0].parent_id != report.coverage.get("base_canon_head_id"):
                        raise ValueError("Нет единственного исходного снимка канона")
                    origin = candidates[0]
                    branch = branches.get(origin.branch_id)
                    if not branch or not branch.is_main:
                        raise ValueError("Каноническое событие отсутствует в основной ветке")
                    cursor, visited, found = branch.canon_head_id, set(), False
                    while cursor and cursor not in visited:
                        visited.add(cursor)
                        node = commits.get(cursor)
                        if (not node or node.branch_id != origin.branch_id
                            or node.snapshot.get(report.scene_id, {}).get("accepted_revision_id") != report.revision_id
                            or (node.scene_id == report.scene_id and fact.id not in node.fact_ids)):
                            raise ValueError("Цепочка канона события повреждена")
                        if node.id == origin.id:
                            found = True
                            break
                        cursor = node.parent_id
                    if not found or fact.id in verified_canonical_story_events:
                        raise ValueError("Каноническая цепочка события не подтверждена")
                    verified_canonical_story_events.add(fact.id)
        elif bundle:
            raise ValueError("Нет списка подтверждённых сюжетных событий")
        state_markers=report.coverage.get('fact_states')
        state_bundle=report.coverage.get('archived_fact_state_bundle')
        if state_markers:
            from .portable_fact_state import verify as verify_fact_states
            if not allow_original_canon or not isinstance(state_markers,list) or not isinstance(state_bundle,dict):
                raise ValueError('Нет переносимых доказательств состояний')
            if (state_bundle.get('report_id')!=report.id
                or state_bundle.get('run_id')!=report.coverage.get('fact_state_run_id')
                or manifest_hash(state_bundle.get('source'))!=report.coverage.get('source_manifest_hash')):
                raise ValueError('Исходный запуск не связан с состояниями')
            verify_fact_states(state_bundle,revs[report.revision_id].text,state_markers,
                               require_author=revs[report.revision_id].source == 'ai',allow_legacy=True)
            finals=[s for s in state_bundle['steps'] if isinstance(s,dict) and s.get('role')=='final_validate']
            public_coverage={k:v for k,v in report.coverage.items()
                             if k not in {'archived_story_event_bundle','archived_fact_state_bundle'}}
            if (len(finals)!=1 or finals[0].get('status')!=report.status
                or (finals[0].get('output') or {}).get('status')!=report.status
                or (finals[0].get('output') or {}).get('scene_id')!=report.scene_id
                or (finals[0].get('output') or {}).get('revision_id')!=report.revision_id
                or (finals[0].get('output') or {}).get('issues')!=report.issues
                or (finals[0].get('output') or {}).get('coverage')!=public_coverage):
                raise ValueError('Итоговый отчёт о состояниях изменён')
            for marker,raw in zip(state_markers,state_bundle['facts'],strict=True):
                fact=facts_by_id.get(marker.get('fact_id'))
                if (not fact or marker.get('scene_id')!=report.scene_id
                    or marker.get('revision_id')!=report.revision_id
                    or any(getattr(fact,key)!=raw[key] for key in (
                        'id','subject','predicate','value','source_type','source_revision_id','quote','quote_sha256',
                        'start_offset','end_offset','modality','holder','basis_event_id'))):
                    raise ValueError('Локальное состояние изменено')
                for entity_id in (marker.get('subject_entity_id'),marker.get('target_entity_id')):
                    if entity_id is None: continue
                    entity=entities.get(entity_id)
                    snapshots=[e for e in state_bundle['world_snapshot']['entities']
                               if isinstance(e,dict) and e.get('id')==entity_id]
                    if (not entity or len(snapshots)!=1
                        or any(getattr(entity,k)!=snapshots[0].get(k) for k in ('id','name','kind'))
                        or not set(snapshots[0].get('aliases') or []).issubset(entity.aliases or [])):
                        raise ValueError('Локальная сущность состояния изменена')
                if fact.status=='accepted':
                    if (not allow_original_canon or report.status!='PASS'
                        or report.coverage.get('kind')!='final_validation' or report.coverage.get('not_run')!=[]
                        or report.coverage.get('independent_review')!='PASS'
                        or report.coverage.get('scene_review_method')!='two-actual-reviewers-v1'
                        or any(issue.get('severity') in ('major','blocker') for issue in report.issues)
                        or fact.id not in report.coverage.get('canon_fact_ids',[])):
                        raise ValueError('Нет канонического подтверждения состояния')
                    origins=[c for c in data.canon_commits if c.scene_id==report.scene_id
                        and c.revision_id==report.revision_id and c.validation_id==report.id and fact.id in c.fact_ids]
                    if len(origins)!=1 or origins[0].parent_id!=report.coverage.get('base_canon_head_id'):
                        raise ValueError('Нет исходного снимка канона состояния')
                    origin=origins[0]; branch=branches.get(origin.branch_id)
                    if not branch or not branch.is_main: raise ValueError('Состояние не в основной ветке')
                    from .canon_fact_link import verify_archived_canon_chain
                    verify_archived_canon_chain(commits, data.canon_fact_revision_links,
                        branch, report.scene_id, origin, fact.id)
                    if fact.id in verified_canonical_fact_states:
                        raise ValueError('Цепочка состояния не подтверждена')
                    verified_canonical_fact_states.add(fact.id)
        elif state_bundle:
            raise ValueError('Нет списка проверенных состояний')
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
    from .auto_fact_state_origin import verify_archived as verify_state_origin
    origins=[h.data.get('archived_auto_fact_state_origin') for h in data.history
             if h.kind=='auto_fact_state_origin']
    audit_bundles=[h.data.get('archived_chapter_audit_evidence') for h in data.history
                   if h.kind=='chapter_audit_evidence']
    marked={(c.id,fid) for c in data.canon_commits if isinstance(c.auto_state_fact_ids,list)
            for fid in c.auto_state_fact_ids}
    if (any(not isinstance(row,dict) for row in origins)
        or {(row['commit_id'],row['fact_id']) for row in origins}!=marked
        or len(origins)!=len(marked)):
        raise ValueError('Неполная история автопринятия состояний')
    for row in origins:
        commit=commits.get(row['commit_id']); fact=facts_by_id.get(row['fact_id']); report=reports.get(row['validation_id'])
        if not commit or not fact or not report or fact.id not in verified_canonical_fact_states:
            raise ValueError('Нет подтверждённого канонического состояния')
        verify_state_origin(row,data.source_project_id,fact,commit,report,audit_bundles)
    for commit in data.canon_commits:
        if commit.auto_state_fact_ids is not None and (not isinstance(commit.auto_state_fact_ids,list)
            or not commit.auto_state_fact_ids or len(set(commit.auto_state_fact_ids))!=len(commit.auto_state_fact_ids)):
            raise ValueError('Некорректный список автопринятых состояний')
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
        if any(facts_by_id[fact_id].source_revision_id is not None
               and facts_by_id[fact_id].source_revision_id != commit.revision_id for fact_id in commit.fact_ids):
            links = [row for row in data.canon_fact_revision_links
                     if row.scene_id == commit.scene_id and row.after_revision_id == commit.revision_id
                     and row.after_report_id == commit.validation_id]
            if (len(links) != 1 or not isinstance(links[0].evidence.get('pairs'), list)
                or {item.get('fact_id') for item in links[0].evidence['pairs'] if isinstance(item, dict)} != set(commit.fact_ids)
                or len(links[0].evidence['pairs']) != len(commit.fact_ids)):
                raise ValueError('У перенесённых фактов нет подтверждённой связи')
        review = reports[commit.validation_id]
        if "triage" in review.coverage:
            proofs = [h for h in data.history if h.kind == "scene_triage"
                      and h.data.get("archived_scene_triage_bundle", {}).get("report_id") == review.id]
            if len(proofs) != 1:
                raise ValueError("Нет доказательства источника замечаний")
            from .review_triage import METHOD as TRIAGE_METHOD, build as build_triage, status as triage_status
            triage = review.coverage["triage"]
            incomplete, blocked = review.coverage.get("not_run"), review.coverage.get("blocked_facts")
            if (not isinstance(triage, dict) or triage.get("version") != TRIAGE_METHOD
                or not isinstance(incomplete, list) or not isinstance(blocked, list)):
                raise ValueError("Не подтверждён разбор замечаний канона")
            expected_triage = build_triage(review.issues, incomplete, blocked, revs[commit.revision_id].text)
            if triage != expected_triage or review.status != "PASS" or triage_status(False, triage) != "PASS":
                raise ValueError("Разбор замечаний канона изменён или содержит блокировки")
            warnings = triage["soft_warnings"]
            scene_snapshot = commit.snapshot.get(commit.scene_id)
            if (not isinstance(scene_snapshot, dict)
                or warnings and scene_snapshot.get("acknowledged_warning_digest") != manifest_hash(warnings)):
                raise ValueError("Не подтверждено рассмотрение предупреждений")
        for sid, refs in commit.snapshot.items():
            if sid not in scenes or not isinstance(refs, dict):
                raise ValueError("Некорректный снимок канона")
            for name in ("draft_revision_id", "accepted_revision_id"):
                rid = refs.get(name)
                if rid is not None and (rid not in revs or revs[rid].scene_id != sid):
                    raise ValueError("Некорректная ревизия канона")
    from .release_anchors import validate_archive_release
    anchor_index = {x.id: x for x in data.assertion_time_anchors}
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
        validate_archive_release(
            release, audits.get(release.manifest.get("book_audit_id")), anchor_index, facts_by_id, revs
        )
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
                item["document"] != (revs[item["revision_id"]].document
                                     or text_doc(revs[item["revision_id"]].text, item["revision_id"]))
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
    correction_counts = {}
    for link in data.archived_decision_canon:
        correction_counts[link.accepted_fact_id] = correction_counts.get(link.accepted_fact_id, 0) + 1
    for f in data.facts:
        if f.status == "accepted" and f.predicate.strip().casefold() == "story_event" and f.id not in verified_canonical_story_events:
            raise ValueError("Принятые сюжетные события пока нельзя восстановить из архива")
        if f.basis_event_id is not None and f.basis_event_id not in events:
            raise ValueError("Источник знания отсутствует в проекте")
        if f.status not in (
            "proposal",
            "accepted",
            "rejected",
            "superseded",
        ) or f.source_type not in ("author_declaration", "model_extraction", "author_correction", "omission_correction"):
            raise ValueError("Источник или статус факта не поддерживается")
        if f.source_type == "author_correction" and correction_counts.get(f.id) != 1:
            raise ValueError("Отсутствует происхождение исправленного факта")
        if f.source_type == "omission_correction" and canonical_counts.get(f.id) != 1:
            raise ValueError("Отсутствует происхождение пропущенного факта")
        if f.source_type in {"model_extraction", "author_correction", "omission_correction"}:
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
            card.scope not in {"author", "series", "book", "chapter", "scene", "voice"}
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
            else card.target_id in chapters
            if card.scope == "chapter"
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
async def import_archive(file: UploadFile = File(...), db: Session = Depends(get_db), preserve_ids: bool = False):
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
            or manifest.get("version") not in (2, 3)
        ):
            raise ValueError("Неподдерживаемый формат")
        if manifest.get("sha256") != hashlib.sha256(payload).hexdigest():
            raise ValueError("Контрольная сумма не совпадает")
        data = Archive.model_validate_json(payload)
        validate_archive(data, allow_original_canon=preserve_ids and manifest["version"] == 3)
        if data.anchor_disclosure_archive and not preserve_ids:
            raise HTTPException(
                409,
                "Архив содержит исходные доказательства с привязкой к идентификаторам. "
                "Восстановите его с сохранением ID в пустую установку.",
            )
        evidence = None
        if manifest["version"] == 3:
            if (not preserve_ids or not manifest.get("content_sha256")
                    or manifest.get("files") != ["project.json", "evidence.json"]
                    or "evidence.json" not in z.namelist()):
                raise ValueError("Историю можно восстановить только с сохранением идентификаторов")
            evidence = z.read("evidence.json")
            try:
                archive_evidence.validate(archive_evidence.decode(evidence, manifest.get("evidence_sha256")), data)
            except (ValueError, TypeError, AttributeError, KeyError, RecursionError) as exc:
                raise ValueError("Повреждена история доказательств") from exc
        elif "evidence.json" in z.namelist() or "evidence_sha256" in manifest:
            raise ValueError("Неверная версия архива с историей")
        if preserve_ids:
            # Restore is only safe in an installation without projects. Lock
            # out concurrent project creation in PostgreSQL until commit.
            if not data.source_project_id:
                raise ValueError("В архиве отсутствует исходный ID проекта")
            if db.bind.dialect.name == "postgresql":
                db.execute(text("LOCK TABLE literature_projects IN EXCLUSIVE MODE"))
            if db.scalar(select(Project.id).limit(1)) is not None:
                raise HTTPException(409, "Восстановление с сохранением ID доступно только в пустой установке")
        expected_content_hash = manifest.get("content_sha256")
        if expected_content_hash:
            canonical_hash = content_hash(data)
            if canonical_hash != expected_content_hash and _stored_content_hash(data) != expected_content_hash:
                raise ValueError("Нормализованный хеш содержимого не совпадает")
            expected_content_hash = canonical_hash
        data = utc_archive(data)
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
            obj.id: obj.id if preserve_ids else uid()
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
                data.canon_fact_revision_links,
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
                data.archived_decisions,
                data.archived_candidate_resolutions,
                data.archived_omission_proposals,
                data.archived_decision_canon,
                data.archived_decision_events,
                data.historical_books,
            )
            for obj in group
        }
        p = Project(
            id=data.source_project_id if preserve_ids else uid(),
            title=data.title,
            description=data.description,
            wizard_config=data.wizard_config.model_dump(),
            status="archived" if any(row.canonical_refs for row in data.archived_omission_proposals) else "active",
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
                    origin=x.origin if x.origin in {"ai", "manual"} else "unknown",
                    parent_id=ids.get(x.parent_id),
                    approved_at=x.approved_at,
                    created_at=x.created_at,
                )
            )
        db.flush()
        for x in data.validations:
            coverage = remap_refs(x.coverage, ids)
            if x.coverage.get("identity_links") and not preserve_ids:
                # Preserve the original hashed source alongside local references.
                coverage["archived_identity_manifest"] = x.coverage.get(
                    "archived_identity_manifest", x.coverage.get("source_manifest")
                )
            db.add(
                Validation(
                    id=ids[x.id],
                    project_id=p.id,
                    scene_id=ids[x.scene_id],
                    revision_id=ids[x.revision_id],
                    status=x.status,
                    coverage=coverage,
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
                    auto_state_fact_ids=x.auto_state_fact_ids,
                    created_at=x.created_at,
                )
            )
        db.flush()
        from .canon_fact_link import CanonFactLink
        for x in data.canon_fact_revision_links:
            db.add(CanonFactLink(id=ids[x.id], project_id=p.id, scene_id=ids[x.scene_id],
                before_revision_id=ids[x.before_revision_id], after_revision_id=ids[x.after_revision_id],
                before_report_id=ids[x.before_report_id], after_report_id=ids[x.after_report_id],
                evidence=x.evidence, evidence_sha256=x.evidence_sha256))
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

        from .release_anchors import remap_anchors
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
            remap_anchors(db, original.manifest, content)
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
            remap_anchors(db, original.manifest, content)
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
                    primary_status=x.primary_status,
                    primary_error=x.primary_error,
                    primary_report=remap_refs(x.primary_report, ids) if x.primary_report else None,
                    verification_binding=x.verification_binding,
                    verification_status=x.verification_status,
                    verification_report=remap_refs(x.verification_report, ids) if x.verification_report else None,
                    archived_original=x.archived_original or {
                        "manifest": x.manifest, "manifest_sha256": x.manifest_sha256,
                        "report": x.report, "primary_report": x.primary_report,
                        "primary_status": x.primary_status, "primary_error": x.primary_error,
                        "verification_report": x.verification_report,
                        "verification_status": x.verification_status,
                        "binding": x.binding, "verification_binding": x.verification_binding,
                    },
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
        from .archived_decisions import ArchivedDecision, ArchivedDecisionCanon, ArchivedDecisionEvent
        from .archived_candidate_resolutions import ArchivedCandidateResolution
        from .archived_omission_proposals import ArchivedOmissionProposal
        for x in data.archived_omission_proposals:
            db.add(ArchivedOmissionProposal(id=ids[x.id], project_id=p.id,
                scene_id=ids[x.scene_id], revision_id=ids[x.revision_id], validation_id=ids[x.validation_id],
                entity_id=ids[x.entity_id], object_entity_id=ids[x.object_entity_id] if x.object_entity_id else None,
                recipient_entity_id=ids[x.recipient_entity_id] if x.recipient_entity_id else None,
                canonical_refs=remap_refs(x.canonical_refs, ids), original=x.original))
        for x in data.archived_candidate_resolutions:
            db.add(ArchivedCandidateResolution(id=ids[x.id], project_id=p.id,
                scene_id=ids[x.scene_id], revision_id=ids[x.revision_id], fact_id=ids[x.fact_id],
                original=x.original))
        for x in data.archived_decisions:
            db.add(ArchivedDecision(id=ids[x.id], project_id=p.id,
                scene_id=ids[x.scene_id], revision_id=ids[x.revision_id], fact_id=ids[x.fact_id],
                provenance=remap_decision_history(x.provenance, ids)))
        db.flush()
        for x in data.archived_decision_canon:
            mapped_evidence = remap_refs(x.evidence, ids)
            mapped_evidence["decision"] = ids[x.decision_id]
            mapped_evidence["validation"] = ids[x.validation_id]
            original_proposal = x.identity_bindings.get("original_proposal")
            mapped_bindings = remap_refs({k: v for k, v in x.identity_bindings.items() if k != "original_proposal"}, ids)
            mapped_bindings["original_proposal"] = original_proposal
            db.add(ArchivedDecisionCanon(id=ids[x.id], project_id=p.id,
                scene_id=ids[x.scene_id], revision_id=ids[x.revision_id], commit_id=ids[x.commit_id],
                original_fact_id=ids[x.original_fact_id], decision_id=ids[x.decision_id],
                validation_id=ids[x.validation_id], accepted_fact_id=ids[x.accepted_fact_id],
                evidence=mapped_evidence, evidence_hash=manifest_hash(mapped_evidence),
                identity_bindings=mapped_bindings))
        for x in data.archived_decision_events:
            db.add(ArchivedDecisionEvent(id=ids[x.id], project_id=p.id, scene_id=ids[x.scene_id],
                revision_id=ids[x.revision_id], commit_id=ids[x.commit_id], original_fact_id=ids[x.original_fact_id],
                decision_id=ids[x.decision_id], validation_id=ids[x.validation_id], actor_entity_id=ids[x.actor_entity_id],
                original=x.original, actor_snapshot=x.actor_snapshot))
        if data.anchor_disclosure_archive:
            from .anchor_disclosure_archive import AnchorDisclosureArchive
            for x in data.anchor_disclosure_archive:
                db.add(AnchorDisclosureArchive(
                    source_table=x.source_table,
                    payload=x.payload,
                    imported=True,
                    archived_at=x.archived_at))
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
        if evidence is not None:
            db.add(archive_evidence.RestoredEvidence(project_id=p.id,
                digest=archive_evidence.digest(evidence), payload=evidence.decode()))
            db.flush()
            for row in data.archived_omission_proposals:
                if row.canonical_refs:
                    archive_evidence.check_restored_chain(db, p.id, row)
        if expected_content_hash:
            restored_zip = export_archive(p.id, db).body
            restored_manifest = json.loads(
                zipfile.ZipFile(io.BytesIO(restored_zip)).read("manifest.json")
            )
            if restored_manifest.get("content_sha256") != expected_content_hash:
                raise ValueError("Контрольный хеш после восстановления не совпадает")
            if evidence is not None and restored_manifest.get("evidence_sha256") != archive_evidence.digest(evidence):
                raise ValueError("История изменилась после восстановления")
        db.commit()
        return {
            "id": p.id,
            "title": p.title,
            "status": p.status,
            "restored_unverified": True,
            "content_sha256": expected_content_hash,
            "content_hash_verified": bool(expected_content_hash),
            "identifiers_preserved": preserve_ids,
            "warnings": [
                archive_evidence.HISTORY_WARNING if any(row.canonical_refs for row in data.archived_omission_proposals)
                else "Восстановлены данные реализованных модулей; импортированный канон требует проверки.",
                "Задачи раскрытия полей, доказательства их сверки и локальные сертификаты не перенесены; декларации кандидатов сохранены только как непроверенная история."
            ],
        }
    except (
        ValueError,
        KeyError,
        TypeError,
        UnicodeDecodeError,
        AttributeError,
        RecursionError,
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
    archive_evidence.require_promotable(db, project_id)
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
