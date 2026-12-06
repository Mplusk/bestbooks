"""Append-only, unreviewed candidate decisions for an already accepted scene.

These owner declarations are not model assessments and are never consumed by
final validation, canon acceptance, publication or any model call.
"""

from datetime import datetime, timezone
import hashlib
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import literature
from .assertion_anchors import AssertionTimeAnchor, assertion_fingerprint
from .branches import BranchHead, CanonCommit, main_branch
from .db import Base, get_db
from .extraction_decisions import _evidence_snapshot, _source

router = APIRouter(prefix="/projects/{project_id}", tags=["Разбор кандидатов принятой сцены"])


class CandidateResolution(Base):
    __tablename__ = "accepted_candidate_resolutions"
    __table_args__ = (UniqueConstraint("project_id", "scene_id", "run_id", "fact_id", "version",
                                       name="uq_candidate_resolution_version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"), index=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("editorial_runs.id"), index=True)
    fact_id: Mapped[str] = mapped_column(ForeignKey("literature_facts.id"), index=True)
    version: Mapped[int] = mapped_column(Integer)
    supersedes_id: Mapped[str | None] = mapped_column(ForeignKey("accepted_candidate_resolutions.id"), nullable=True)
    operator: Mapped[str] = mapped_column(String(24))
    disposition: Mapped[str] = mapped_column(String(32))
    reason: Mapped[str] = mapped_column(Text)
    snapshot: Mapped[dict] = mapped_column(JSON)
    snapshot_hash: Mapped[str] = mapped_column(String(64))
    record_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ResolutionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision_id: str = Field(min_length=1, max_length=36)
    expected_snapshot_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_version: int = Field(strict=True, ge=0)
    operator: Literal["owner", "delegated_codex"]
    disposition: Literal["retain", "exclude_noncanonical", "revoke"]
    reason: str = Field(min_length=1, max_length=8000)


def _record_hash(row):
    value = {key: getattr(row, key) for key in (
        "id", "project_id", "scene_id", "revision_id", "run_id", "fact_id", "version",
        "supersedes_id", "operator", "disposition", "reason", "snapshot_hash")}
    created = row.created_at
    if not isinstance(created, datetime):
        raise ValueError("Invalid creation time")
    value["created_at"] = (created if created.tzinfo else created.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()
    return literature.manifest_hash(value)


def _history(db, project_id, scene_id, run_id, fact_id):
    rows = db.scalars(select(CandidateResolution).where(
        CandidateResolution.project_id == project_id, CandidateResolution.scene_id == scene_id,
        CandidateResolution.run_id == run_id, CandidateResolution.fact_id == fact_id,
    ).order_by(CandidateResolution.version)).all()
    previous = None
    for version, row in enumerate(rows, 1):
        if (row.version != version or row.supersedes_id != (previous.id if previous else None)
            or not isinstance(row.snapshot, dict) or literature.manifest_hash(row.snapshot) != row.snapshot_hash
            or any(row.snapshot.get(key) != getattr(row, key) for key in
                   ("project_id", "scene_id", "revision_id", "run_id", "fact_id"))
            or _record_hash(row) != row.record_hash):
            raise HTTPException(409, "Повреждена история разбора кандидата")
        previous = row
    return rows


def _accepted_commit(db, project_id, scene_id, revision_id, branch):
    """Resolve the actual main lineage, not an unrelated same-revision commit."""
    current, visited, lineage = branch.canon_head_id, set(), []
    selected, selected_validation = None, None
    while current:
        if current in visited:
            break
        visited.add(current)
        commit = db.get(CanonCommit, current)
        if (not commit or commit.project_id != project_id or commit.branch_id != branch.id
            or not isinstance(commit.snapshot, dict)
            or (selected is None and (not isinstance(commit.snapshot.get(scene_id), dict)
                or commit.snapshot[scene_id].get("accepted_revision_id") != revision_id))):
            break
        lineage.append(literature.manifest_hash({key: getattr(commit, key) for key in (
            "id", "project_id", "branch_id", "parent_id", "scene_id", "revision_id",
            "validation_id", "snapshot", "fact_ids")}))
        if selected is None and commit.scene_id == scene_id:
            check = db.get(literature.Validation, commit.validation_id)
            if (commit.revision_id != revision_id or not isinstance(commit.fact_ids, list)
                or any(not isinstance(value, str) for value in commit.fact_ids)
                or len(set(commit.fact_ids)) != len(commit.fact_ids)
                or not check or check.project_id != project_id or check.scene_id != scene_id
                or check.revision_id != revision_id or check.status != "PASS"):
                break
            accepted = db.scalars(select(literature.Fact).where(
                literature.Fact.project_id == project_id, literature.Fact.source_revision_id == revision_id,
                literature.Fact.status == "accepted")).all()
            if {item.id for item in accepted} != set(commit.fact_ids):
                break
            selected, selected_validation = commit, check
        current = commit.parent_id
    if current is None and selected is not None:
        return selected, selected_validation, lineage
    raise HTTPException(409, "Не подтверждён принятый снимок канона сцены")


def _snapshot(db, project_id, scene_id, run_id, fact_id):
    from .jobs import Run, reusable_extractor_identity, scene_context

    project = literature.project(db, project_id, True)
    scene = literature.scene(db, project_id, scene_id)
    from .canon_fact_link import require_no_active_carry
    require_no_active_carry(db, project_id, scene.accepted_revision_id)
    original = db.get(Run, run_id)
    if not original or original.project_id != project_id or original.scene_id != scene_id:
        raise HTTPException(404, "Извлечение не найдено")
    # A worker may hold the run before taking the project lock. Never wait for
    # that lock while holding the project: skip the busy run and fail closed.
    locked = db.scalar(select(Run).where(Run.id == run_id).with_for_update(skip_locked=True)
                       .execution_options(populate_existing=True))
    if not locked:
        raise HTTPException(409, "Исходное извлечение занято; повторите позже")
    run, fact, revision, source_hash, output_hash, fingerprint, _ = _source(
        db, project_id, scene_id, run_id, fact_id, with_context=False)
    branch = main_branch(db, project_id)
    head = db.get(BranchHead, (branch.id, scene_id))
    if (getattr(project, "restored_unverified", False) or not branch.canon_head_id
        or scene.revision_id != revision.id or scene.accepted_revision_id != revision.id
        or not head or head.draft_revision_id != revision.id or head.accepted_revision_id != revision.id
        or revision.text.count(fact.quote) != 1):
        raise HTTPException(409, "Нужна актуальная принятая ревизия с однозначной цитатой")
    commit, validation, lineage = _accepted_commit(db, project_id, scene_id, revision.id, branch)
    step = next(s for s in run.steps if s.get("role") == "extractor" and s.get("status") == "succeeded")
    identity = literature.scene_step_identity(run, "extractor", step)
    verified = bool(identity and identity.get("provider") in {"openai", "gigachat", "deepseek", "ollama"}
                    and reusable_extractor_identity(run, step))
    routing = run.routing if isinstance(run.routing, dict) else {}
    bindings = routing.get("bindings") if isinstance(routing.get("bindings"), dict) else {}
    producer = None if not verified else {key: identity.get(key) for key in (
        "provider", "model", "actual_model", "resolved_model", "transport", "response_id", "fallback_index")}
    anchors = db.scalars(select(AssertionTimeAnchor).where(
        AssertionTimeAnchor.project_id == project_id, AssertionTimeAnchor.scene_id == scene_id,
        AssertionTimeAnchor.revision_id == revision.id).order_by(AssertionTimeAnchor.id)).all()
    anchor_rows = []
    for anchor in anchors:
        anchor_fact = db.get(literature.Fact, anchor.fact_id)
        if (not anchor_fact or anchor_fact.project_id != project_id
            or type(anchor.version) is not int or anchor.version < 1
            or type(anchor.at) is not int or not -(2**63) <= anchor.at <= 2**63 - 1
            or not isinstance(anchor.calendar_id, str) or not anchor.calendar_id.strip()
            or anchor.layer not in {"reality", "dream", "memory", "plan"}
            or assertion_fingerprint(anchor_fact, revision) != anchor.fingerprint):
            raise HTTPException(409, "Повреждена временная привязка сцены")
        anchor_rows.append({"id": anchor.id, "version": anchor.version, "fact_id": anchor.fact_id,
                            "fingerprint": anchor.fingerprint, "at": str(anchor.at),
                            "calendar_id": anchor.calendar_id, "layer": anchor.layer,
                            "accepted": anchor_fact.id in commit.fact_ids,
                            "start_offset": anchor_fact.start_offset, "end_offset": anchor_fact.end_offset,
                            "justification_hash": literature.manifest_hash(anchor.justification)})
    context = scene_context(db, project_id, scene_id)
    snapshot = {"method": "accepted-scene-candidate-declaration-v1", "project_id": project_id,
        "scene_id": scene_id, "revision_id": revision.id, "revision_sha256": revision.sha256,
        "revision_raw_sha256": hashlib.sha256(revision.text.encode("utf-8")).hexdigest(),
        "run_id": run_id, "fact_id": fact_id, "source_manifest_hash": source_hash,
        "extractor_output_hash": output_hash, "extractor_step_hash": literature.manifest_hash(step),
        "extractor_route_hash": literature.manifest_hash(bindings.get("extractor")),
        "candidate_fingerprint": fingerprint,
        "candidate": _evidence_snapshot(fact) | {"id": fact.id, "status": fact.status},
        "producer": producer, "branch_id": branch.id, "canon_head_id": branch.canon_head_id,
        "scene_lineage_hash": literature.manifest_hash(lineage),
        "scene_commit_id": commit.id, "scene_commit_hash": literature.manifest_hash({
            key: getattr(commit, key) for key in ("id", "project_id", "branch_id", "parent_id", "scene_id",
                                                 "revision_id", "validation_id", "snapshot", "fact_ids")}),
        "validation_hash": literature.manifest_hash({key: getattr(validation, key) for key in (
            "id", "project_id", "scene_id", "revision_id", "status", "coverage", "issues")}),
        "accepted_fact_ids": sorted(commit.fact_ids), "anchors": anchor_rows,
        "context_hash": literature.manifest_hash(context)}
    return snapshot, verified


def _public(row, snapshot_hash):
    return {"id": row.id, "version": row.version, "supersedes_id": row.supersedes_id,
            "revision_id": row.revision_id, "operator": row.operator, "disposition": row.disposition,
            "reason": row.reason, "snapshot_hash": row.snapshot_hash, "record_hash": row.record_hash,
            "current": row.snapshot_hash == snapshot_hash, "review_status": "not_reviewed",
            "created_at": row.created_at.isoformat()}


PATH = "/scenes/{scene_id}/extractions/{run_id}/{fact_id}/candidate-resolutions"


@router.get("/scenes/{scene_id}/candidate-resolution-history")
def imported_history(project_id: str, scene_id: str, db: Annotated[Session, Depends(get_db)],
                     limit: int = Query(default=50, ge=1, le=100), offset: int = Query(default=0, ge=0)):
    """Owner can inspect imported history; it is never an active decision."""
    from .archived_candidate_resolutions import ArchivedCandidateResolution, validate_original

    literature.project(db, project_id)
    literature.scene(db, project_id, scene_id)
    rows = db.scalars(select(ArchivedCandidateResolution).where(
        ArchivedCandidateResolution.project_id == project_id, ArchivedCandidateResolution.scene_id == scene_id,
    ).order_by(ArchivedCandidateResolution.id).offset(offset).limit(limit)).all()
    result = []
    for row in rows:
        revision = db.get(literature.Revision, row.revision_id)
        fact = db.get(literature.Fact, row.fact_id)
        if (not revision or revision.scene_id != scene_id or not fact or fact.project_id != project_id
            or fact.source_revision_id != revision.id or fact.source_type != "model_extraction"):
            raise HTTPException(409, "Повреждена принадлежность архивного разбора")
        try:
            validate_original(row.original, revision.text)
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(409, "Повреждена архивная история разбора") from exc
        candidate = row.original["snapshot"]["candidate"]
        if (candidate.get("basis_event_id") is not None or fact.basis_event_id is not None
            or any(getattr(fact, key) != candidate.get(key) for key in (
            "subject", "predicate", "value", "quote", "modality", "holder",
            "start_offset", "end_offset", "quote_sha256"))):
            raise HTTPException(409, "Архивное свидетельство не соответствует факту")
        result.append({"id": row.id, "revision_id": row.revision_id, "fact_id": row.fact_id,
                       "status": "imported_unverified", "active": False, "original": row.original})
    return result


@router.get(PATH)
def preview(project_id: str, scene_id: str, run_id: str, fact_id: str, db: Annotated[Session, Depends(get_db)]):
    snapshot, verified = _snapshot(db, project_id, scene_id, run_id, fact_id)
    snapshot_hash = literature.manifest_hash(snapshot)
    history = _history(db, project_id, scene_id, run_id, fact_id)
    return {"snapshot_hash": snapshot_hash, "revision_id": snapshot["revision_id"],
            "canon_head_id": snapshot["canon_head_id"], "candidate": snapshot["candidate"] | {
                "fingerprint": snapshot["candidate_fingerprint"]},
            "producer_verified": verified,
            "decision_supported": snapshot["candidate"]["basis_event_id"] is None,
            "latest_version": history[-1].version if history else 0,
            "history": [_public(row, snapshot_hash) for row in history]}


@router.post(PATH, status_code=201)
def create(project_id: str, scene_id: str, run_id: str, fact_id: str, body: ResolutionRequest,
           db: Annotated[Session, Depends(get_db)]):
    snapshot, verified = _snapshot(db, project_id, scene_id, run_id, fact_id)
    digest = literature.manifest_hash(snapshot)
    rows = _history(db, project_id, scene_id, run_id, fact_id)
    previous = rows[-1] if rows else None
    if (body.expected_revision_id != snapshot["revision_id"] or body.expected_snapshot_hash != digest
        or body.expected_version != (previous.version if previous else 0)):
        raise HTTPException(409, "Снимок или версия разбора изменились")
    if not verified:
        raise HTTPException(409, "Происхождение извлечения не подтверждено")
    if snapshot["candidate"]["basis_event_id"] is not None:
        raise HTTPException(409, "Разбор кандидата со ссылкой на основание знания пока не поддерживается")
    if not body.reason.strip():
        raise HTTPException(422, "Укажите основание решения")
    if body.disposition == "revoke" and (not previous or previous.disposition == "revoke"):
        raise HTTPException(409, "Нет действующего решения для отзыва")
    if body.disposition == "exclude_noncanonical" and (
        fact_id in snapshot["accepted_fact_ids"] or snapshot["candidate"]["status"] == "accepted"
        or any(anchor["fact_id"] == fact_id or anchor["fingerprint"] == snapshot["candidate_fingerprint"]
               or (anchor["accepted"] and anchor["start_offset"] < snapshot["candidate"]["end_offset"]
                   and snapshot["candidate"]["start_offset"] < anchor["end_offset"])
               for anchor in snapshot["anchors"])):
        raise HTTPException(409, "Принятый или привязанный факт нельзя исключить")
    row = CandidateResolution(id=literature.uid(), project_id=project_id, scene_id=scene_id,
        revision_id=snapshot["revision_id"], run_id=run_id, fact_id=fact_id,
        version=(previous.version if previous else 0) + 1, supersedes_id=previous.id if previous else None,
        operator=body.operator, disposition=body.disposition, reason=body.reason.strip(),
        snapshot=snapshot, snapshot_hash=digest, record_hash="", created_at=literature.now())
    row.record_hash = _record_hash(row)
    db.add(row)
    db.commit()
    return _public(row, digest)
