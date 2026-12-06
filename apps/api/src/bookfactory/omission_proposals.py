"""Versioned proposals for omissions; never writes facts or canon."""
import hashlib
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, ForeignKey, Integer, String, UniqueConstraint, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base, get_db
from .extraction_decisions import AtomTime, _atom_payload
from .formal_predicates import FORMAL_PREDICATES
from .literature import Revision, Validation, manifest_hash, project, scene, uid
from .semantic import Entity
from .intentions import IntentionInput, validate_entities, validate_text

router = APIRouter(prefix="/projects/{project_id}", tags=["Предложения пропущенных фактов"])


class OmissionProposal(Base):
    __tablename__ = "omission_proposals"
    __table_args__ = (UniqueConstraint("validation_id", "omission_hash", "version", name="uq_omission_proposal_version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"))
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"))
    validation_id: Mapped[str] = mapped_column(ForeignKey("literature_validations.id"))
    snapshot_hash: Mapped[str] = mapped_column(String(64))
    omission_hash: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer)
    payload: Mapped[dict] = mapped_column(JSON)
    evidence: Mapped[dict] = mapped_column(JSON)
    evidence_hash: Mapped[str] = mapped_column(String(64))


class ProposalInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision_id: str
    expected_snapshot_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    omission_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_version: int = Field(ge=0)
    subject_entity_id: str
    predicate: str = Field(min_length=1, max_length=300)
    value: str = Field(min_length=1, max_length=4000)
    timing: AtomTime
    intention: IntentionInput | None = None


def encode(row):
    return {col.name: getattr(row, col.name) for col in row.__table__.columns} | {"status": "pending_review"}


def validate_portable_evidence(original, snapshot, revision_text):
    """Validate original-ID evidence before import; never make it an active proposal.

    Original IDs are part of the proof and must not be rewritten. A restored
    historical record must instead have separately remapped local references.
    """
    def reject():
        raise ValueError("Повреждена архивная запись пропущенного факта")
    if not isinstance(original, dict) or not isinstance(snapshot, dict) or not isinstance(revision_text, str):
        reject()
    from .correction_snapshot import revision_matches
    evidence, payload = original.get("evidence"), original.get("payload")
    if (not isinstance(evidence, dict) or not isinstance(payload, dict)
        or type(original.get("version")) is not int or original["version"] < 1
        or any(not isinstance(original.get(key), str) or not original[key] for key in
               ("id", "project_id", "scene_id", "revision_id", "validation_id", "snapshot_hash", "omission_hash"))
        or manifest_hash(evidence) != original.get("evidence_hash")
        or evidence.get("snapshot_hash") != original["snapshot_hash"]
        or evidence.get("validation_id") != original["validation_id"]
        or evidence.get("payload") != payload
        or snapshot.get("snapshot_hash") != original["snapshot_hash"]
        or manifest_hash({k: v for k, v in snapshot.items() if k != "snapshot_hash"}) != snapshot["snapshot_hash"]
        or any(snapshot.get(key) != original[key] for key in ("project_id", "scene_id", "revision_id"))
        or not revision_matches(snapshot, revision_text)):
        reject()
    issue = evidence.get("omission")
    if (not isinstance(issue, dict) or manifest_hash(issue) != original["omission_hash"]
        or issue not in snapshot.get("omissions", []) or payload.get("source_omission_hash") != original["omission_hash"]):
        reject()
    quote, start, end = issue.get("quote"), issue.get("start_offset"), issue.get("end_offset")
    if (not isinstance(quote, str) or not quote or type(start) is not int or type(end) is not int
        or start < 0 or end <= start or revision_text[start:end] != quote or revision_text.count(quote) != 1
        or hashlib.sha256(quote.encode()).hexdigest() != issue.get("quote_sha256")
        or payload.get("quote") != quote or payload.get("predicate") not in FORMAL_PREDICATES | {"intention"}
        or not isinstance(payload.get("subject_entity_id"), str) or not payload["subject_entity_id"]
        or not isinstance(payload.get("value"), str) or not payload["value"].strip()):
        reject()
    if payload.get("predicate") == "intention":
        try:
            intent = validate_text(payload.get("intention"), quote, revision_text)
            if intent["actor_entity_id"] != payload["subject_entity_id"]:
                reject()
        except HTTPException as exc:
            raise ValueError("Повреждено намерение") from exc
    elif payload.get("intention") is not None:
        reject()
    timing = payload.get("timing")
    if not isinstance(timing, dict):
        reject()
    q, a, b = timing.get("quote"), timing.get("start_offset"), timing.get("end_offset")
    try:
        tick = int(timing["at"])
        if (not isinstance(timing["at"], str) or str(tick) != timing["at"] or not -(2**63) <= tick <= 2**63 - 1
            or timing.get("layer") not in {"reality", "dream", "memory", "plan"}
            or not isinstance(timing.get("calendar_id"), str) or not timing["calendar_id"].strip()
            or not isinstance(timing.get("justification"), str) or not timing["justification"].strip()
            or not isinstance(q, str) or not q or type(a) is not int or type(b) is not int
            or a < 0 or b <= a or revision_text[a:b] != q or revision_text.count(q) != 1
            or hashlib.sha256(q.encode()).hexdigest() != timing.get("quote_sha256")):
            reject()
    except (KeyError, TypeError, ValueError, OverflowError):
        reject()
    return True


def latest_for_snapshot(db, project_id, scene_id, parent_snapshot):
    """Rebuild exact latest proposals and version evidence; never infer a fact."""
    if (not isinstance(parent_snapshot, dict) or parent_snapshot.get("project_id") != project_id
        or parent_snapshot.get("scene_id") != scene_id or not isinstance(parent_snapshot.get("omissions"), list)
        or manifest_hash({k: v for k, v in parent_snapshot.items() if k != "snapshot_hash"})
            != parent_snapshot.get("snapshot_hash")):
        raise HTTPException(409, "Снимок пропусков повреждён")
    omissions = parent_snapshot["omissions"]
    if any(not isinstance(item, dict) for item in omissions):
        raise HTTPException(409, "Снимок пропусков повреждён")
    expected = {manifest_hash(item): item for item in omissions}
    if len(expected) != len(omissions):
        raise HTTPException(409, "Нет однозначного списка пропусков")
    if not expected:
        decisions = parent_snapshot.get("decisions")
        if not isinstance(decisions, list) or not decisions:
            raise HTTPException(409, "Нет исправлений или пропусков")
        return [], []
    rows = db.scalars(select(OmissionProposal).where(
        OmissionProposal.project_id == project_id, OmissionProposal.scene_id == scene_id,
        OmissionProposal.snapshot_hash == parent_snapshot["snapshot_hash"],
        OmissionProposal.revision_id == parent_snapshot.get("revision_id"))
        .order_by(OmissionProposal.omission_hash, OmissionProposal.version.desc())).all()
    latest = {}
    for row in rows:
        if row.omission_hash not in expected:
            raise HTTPException(409, "Предложение не относится к снимку")
        report = db.get(Validation, row.validation_id)
        if (not report or report.project_id != project_id or report.scene_id != scene_id
            or report.revision_id != row.revision_id or not isinstance(report.coverage, dict)
            or report.coverage.get("extraction_snapshot_v1") != parent_snapshot
            or not isinstance(row.evidence, dict) or manifest_hash(row.evidence) != row.evidence_hash
            or row.evidence.get("omission") != expected[row.omission_hash]
            or row.evidence.get("payload") != row.payload or row.evidence.get("validation_id") != row.validation_id
            or row.evidence.get("snapshot_hash") != row.snapshot_hash
            or not isinstance(row.payload, dict) or row.payload.get("source_omission_hash") != row.omission_hash
            or row.payload.get("quote") != expected[row.omission_hash].get("quote")):
            raise HTTPException(409, "Повреждено происхождение предложения")
        if row.omission_hash in latest and latest[row.omission_hash].validation_id != row.validation_id:
            raise HTTPException(409, "Неоднозначный исходный отчёт")
        latest.setdefault(row.omission_hash, row)
    if set(latest) != set(expected):
        raise HTTPException(409, "Не все пропуски типизированы")
    ordered = [latest[key] for key in sorted(latest)]
    for row in ordered:
        # Revalidate the same version-bound source quote and chronology proof
        # used for archive portability before a live proposal can feed model
        # review or canon. Matching hashes alone do not prove source spans.
        revision = db.get(Revision, row.revision_id)
        if not revision or revision.scene_id != scene_id:
            raise HTTPException(409, "Ревизия доказательства отсутствует")
        try:
            validate_portable_evidence(encode(row), parent_snapshot, revision.text)
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(409, "Доказательства пропущенного факта повреждены") from exc
        entity = db.get(Entity, row.payload.get("subject_entity_id"))
        if (not entity or entity.project_id != project_id
            or row.payload.get("predicate") not in FORMAL_PREDICATES | {"intention"}
            or not isinstance(row.payload.get("value"), str) or not row.payload["value"].strip()):
            raise HTTPException(409, "Сущность или тип предложения изменились")
        if row.payload.get("predicate") == "intention":
            validate_entities(db, project_id, entity.id, row.payload.get("intention"), row.payload.get("quote"), revision.text)
    return ([row.payload for row in ordered], [{"omission_hash": row.omission_hash,
             "proposal_id": row.id, "version": row.version, "evidence_hash": row.evidence_hash}
            for row in ordered])


@router.get("/scenes/{scene_id}/validations/{validation_id}/omission-proposals")
def list_proposals(project_id: str, scene_id: str, validation_id: str, db: Annotated[Session, Depends(get_db)]):
    project(db, project_id)
    scene(db, project_id, scene_id)
    report = db.get(Validation, validation_id)
    if not report or report.project_id != project_id or report.scene_id != scene_id:
        raise HTTPException(404, "Отчёт не найден")
    # validation_id is globally unique: include all its rows so a corrupted
    # project/scene reference cannot disappear as an apparently empty list.
    rows = db.scalars(select(OmissionProposal).where(OmissionProposal.validation_id == validation_id)
        .order_by(OmissionProposal.omission_hash, OmissionProposal.version.desc())).all()
    latest = {}
    for row in rows:
        if (row.project_id != project_id or row.scene_id != scene_id or row.revision_id != report.revision_id
            or not isinstance(row.evidence, dict)
            or manifest_hash(row.evidence) != row.evidence_hash
            or row.evidence.get("payload") != row.payload or row.evidence.get("snapshot_hash") != row.snapshot_hash
            or row.evidence.get("validation_id") != validation_id
            or manifest_hash(row.evidence.get("omission")) != row.omission_hash):
            raise HTTPException(409, "Повреждено происхождение предложения")
        # A historical proposal is checked against its own immutable source
        # revision, never against the scene's currently selected revision.
        revision = db.get(Revision, row.revision_id)
        snapshot = report.coverage.get("extraction_snapshot_v1") if isinstance(report.coverage, dict) else None
        if not revision or revision.scene_id != scene_id:
            raise HTTPException(409, "Ревизия доказательства отсутствует")
        try:
            validate_portable_evidence(encode(row), snapshot, revision.text)
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(409, "Доказательства пропущенного факта повреждены") from exc
        latest.setdefault(row.omission_hash, row)
    return {"items": [encode(row) for row in latest.values()]}


@router.get("/scenes/{scene_id}/omission-proposal-history")
def imported_history(project_id: str, scene_id: str, db: Annotated[Session, Depends(get_db)]):
    """Return restored original evidence, never as an active decision."""
    from .archived_omission_proposals import ArchivedOmissionProposal

    project(db, project_id)
    scene(db, project_id, scene_id)
    from .archive_full import require_archived_canonical_completeness
    try:
        require_archived_canonical_completeness(db, project_id, scene_id)
    except ValueError as exc:
        raise HTTPException(409, "Повреждена архивная история пропуска") from exc
    rows = db.scalars(select(ArchivedOmissionProposal).where(
        ArchivedOmissionProposal.project_id == project_id,
        ArchivedOmissionProposal.scene_id == scene_id).order_by(ArchivedOmissionProposal.id)).all()
    result = []
    for row in rows:
        revision, entity, report = db.get(Revision, row.revision_id), db.get(Entity, row.entity_id), db.get(Validation, row.validation_id)
        origin = row.original
        if (not revision or revision.scene_id != scene_id or not entity or entity.project_id != project_id
            or not report or report.project_id != project_id or report.scene_id != scene_id
            or report.revision_id != revision.id or not isinstance(origin, dict)):
            raise HTTPException(409, "Повреждена архивная история пропуска")
        try:
            validate_portable_evidence(origin["record"], origin["snapshot"], revision.text)
            identity, source_report = origin["entity"], origin["validation"]
            if (identity != {"id": origin["record"]["payload"]["subject_entity_id"], "name": entity.name, "kind": entity.kind}
                or source_report["id"] != origin["record"]["validation_id"]
                or source_report["status"] != report.status
                or any(source_report[k] != origin["record"][k] for k in ("project_id", "scene_id", "revision_id"))
                or source_report["coverage"]["extraction_snapshot_v1"] != origin["snapshot"]):
                raise ValueError("bad source")
            if origin["record"]["payload"].get("predicate") == "intention":
                refs = origin.get("intention_entities")
                intent = origin["record"]["payload"].get("intention")
                if not isinstance(refs, dict) or set(refs) != {"object", "recipient"} or not isinstance(intent, dict):
                    raise ValueError("bad intention references")
                for role, local_id, source_key, kind in (
                    ("object", row.object_entity_id, "object_entity_id", "item"),
                    ("recipient", row.recipient_entity_id, "recipient_entity_id", "character"),
                ):
                    local = db.get(Entity, local_id) if local_id else None
                    original = refs.get(role)
                    if (not local or local.project_id != project_id or local.kind != kind
                        or not isinstance(original, dict)
                        or original != {"id": intent.get(source_key), "name": local.name,
                                        "kind": local.kind, "aliases": local.aliases or []}):
                        raise ValueError("bad intention identity")
            elif row.object_entity_id is not None or row.recipient_entity_id is not None:
                raise ValueError("unexpected intention references")
            bundles = origin.get("review_bundles", [])
            if not isinstance(bundles, list):
                raise ValueError("bad review bundles")
            from .portable_review_bundle import verify as verify_bundle
            seen = set()
            for bundle in bundles:
                if (not isinstance(bundle, dict) or bundle.get("record") != origin["record"]
                    or bundle.get("snapshot") != origin["snapshot"]
                    or bundle.get("original_report") != source_report or bundle.get("proof_id") in seen):
                    raise ValueError("bad review provenance")
                verify_bundle(bundle, revision.text)
                seen.add(bundle["proof_id"])
            intent_runs = origin.get("intention_runs", [])
            if not isinstance(intent_runs, list) or (intent_runs and origin["record"]["payload"].get("predicate") != "intention"):
                raise ValueError("bad intention responses")
            if intent_runs:
                from .portable_review_bundle import verify_intention
                seen_runs = set()
                for item in intent_runs:
                    if not isinstance(item, dict) or set(item) != {"proof_id", "run"} or not isinstance(item["run"], dict):
                        raise ValueError("bad intention response")
                    matching = [bundle for bundle in bundles if bundle["proof_id"] == item["proof_id"]]
                    run_id = item["run"].get("id")
                    if len(matching) != 1 or not isinstance(run_id, str) or not run_id or run_id in seen_runs:
                        raise ValueError("bad intention response link")
                    verify_intention(matching[0], item["run"], revision.text)
                    run_entities = item["run"]["source"]["intention_entities"]
                    if (run_entities["object"] != origin["intention_entities"]["object"]
                        or run_entities["recipient"] != origin["intention_entities"]["recipient"]
                        or run_entities["actor"]["id"] != origin["record"]["payload"]["subject_entity_id"]
                        or run_entities["actor"]["name"] != entity.name
                        or run_entities["actor"]["kind"] != entity.kind):
                        raise ValueError("bad intention review identities")
                    seen_runs.add(run_id)
            from .archive_full import validate_archived_canonical
            validate_archived_canonical(db, project_id, row, revision)
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(409, "Повреждена архивная история пропуска") from exc
        result.append({"id": row.id, "revision_id": row.revision_id, "validation_id": row.validation_id,
                       "entity_id": row.entity_id, "object_entity_id": row.object_entity_id,
                       "recipient_entity_id": row.recipient_entity_id, "original": origin,
                       "status": "restored_unverified", "read_only": True})
    return {"items": result}


@router.post("/scenes/{scene_id}/validations/{validation_id}/omission-proposals", status_code=201)
def add_proposal(project_id: str, scene_id: str, validation_id: str, body: ProposalInput,
                 db: Annotated[Session, Depends(get_db)]):
    from .jobs import Run, scene_context
    project(db, project_id, True)
    obj = scene(db, project_id, scene_id)
    revision = db.get(Revision, body.expected_revision_id)
    report = db.get(Validation, validation_id)
    coverage = report.coverage if report and isinstance(report.coverage, dict) else {}
    snap = coverage.get("extraction_snapshot_v1")
    if (not revision or revision.scene_id != scene_id or obj.revision_id != revision.id
        or not report or report.project_id != project_id or report.scene_id != scene_id
        or report.revision_id != revision.id or not isinstance(snap, dict)
        or snap.get("project_id") != project_id or snap.get("scene_id") != scene_id
        or snap.get("revision_id") != revision.id or snap.get("snapshot_hash") != body.expected_snapshot_hash
        or manifest_hash({k: v for k, v in snap.items() if k != "snapshot_hash"}) != body.expected_snapshot_hash
        or coverage.get("source_manifest_hash") != manifest_hash(scene_context(db, project_id, scene_id))):
        raise HTTPException(409, "Исходный снимок или версия сцены изменились")
    run = db.get(Run, snap.get("review_run_id"))
    if (not run or run.project_id != project_id or run.scene_id != scene_id
        or not any(isinstance(s, dict) and s.get("role") == "final_validate"
                   and isinstance(s.get("output"), dict) and s["output"].get("id") == report.id
                   and s["output"].get("coverage") == coverage for s in (run.steps or []))):
        raise HTTPException(409, "Не подтверждён исходный отчёт")
    omissions = snap.get("omissions")
    if not isinstance(omissions, list):
        raise HTTPException(409, "Нет доказательства пропуска")
    matches = [o for o in omissions if isinstance(o, dict) and manifest_hash(o) == body.omission_hash]
    if len(matches) != 1:
        raise HTTPException(409, "Не найдено однозначное замечание")
    issue = matches[0]
    quote, start, end = issue.get("quote"), issue.get("start_offset"), issue.get("end_offset")
    if (not isinstance(quote, str) or not quote or type(start) is not int or type(end) is not int
        or start < 0 or end <= start or revision.text[start:end] != quote or revision.text.count(quote) != 1
        or hashlib.sha256(quote.encode()).hexdigest() != issue.get("quote_sha256")):
        raise HTTPException(409, "Цитата пропуска повреждена")
    entity = db.get(Entity, body.subject_entity_id)
    predicate = body.predicate.strip().casefold()
    if not entity or entity.project_id != project_id or predicate not in FORMAL_PREDICATES | {"intention"} or not body.value.strip():
        raise HTTPException(422, "Проверьте сущность, тип и значение предложения")
    intent = None
    if predicate == "intention":
        intent = validate_entities(db, project_id, entity.id, body.intention, quote, revision.text)
    elif body.intention is not None:
        raise HTTPException(422, "Контракт намерения допустим только для намерения")
    # This stores explicit author-supplied time and its precise evidence; no time is inferred.
    class Atom:
        timing = body.timing
        def model_dump(self): return {"timing": body.timing.model_dump()}
    timing = _atom_payload(Atom(), revision)["timing"]
    prior = db.scalar(select(OmissionProposal).where(OmissionProposal.validation_id == validation_id,
        OmissionProposal.omission_hash == body.omission_hash).order_by(OmissionProposal.version.desc()).limit(1))
    if body.expected_version != (prior.version if prior else 0):
        raise HTTPException(409, "Предложение уже изменилось")
    payload = {"source_omission_hash": body.omission_hash, "subject_entity_id": entity.id,
               "predicate": predicate, "value": body.value.strip(), "quote": quote, "timing": timing}
    if intent is not None:
        payload["intention"] = intent
    evidence = {"snapshot_hash": body.expected_snapshot_hash, "validation_id": validation_id,
                "omission": issue, "payload": payload}
    row = OmissionProposal(id=uid(), project_id=project_id, scene_id=scene_id, revision_id=revision.id,
        validation_id=validation_id, snapshot_hash=body.expected_snapshot_hash, omission_hash=body.omission_hash,
        version=body.expected_version + 1, payload=payload, evidence=evidence, evidence_hash=manifest_hash(evidence))
    db.add(row); db.commit(); db.refresh(row)
    return encode(row)
