"""Append-only author consideration of evidence-backed model extractions.

These decisions are pending independent review; they never change model output,
accepted facts, aliases or canon, and do not themselves yield a validation PASS.
"""

from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base, get_db
from .literature import Fact, Revision, digest, manifest_hash, project, scene, uid
from .semantic import Entity
from .story_time import Tick

router = APIRouter(prefix="/projects/{project_id}", tags=["extraction-decisions"])


class ExtractionDecision(Base):
    __tablename__ = "extraction_decisions"
    __table_args__ = (UniqueConstraint("run_id", "fact_id", "kind", "slot", "version", name="uq_extraction_decision_version"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"), index=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("editorial_runs.id"), index=True)
    fact_id: Mapped[str] = mapped_column(ForeignKey("literature_facts.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    slot: Mapped[str] = mapped_column(String(16))
    version: Mapped[int] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean)
    supersedes_id: Mapped[str | None] = mapped_column(ForeignKey("extraction_decisions.id"), nullable=True)
    original_manifest_hash: Mapped[str] = mapped_column(String(64))
    original_output_hash: Mapped[str] = mapped_column(String(64))
    evidence_fingerprint: Mapped[str] = mapped_column(String(64))
    context_hash: Mapped[str] = mapped_column(String(64))
    context_snapshot: Mapped[dict] = mapped_column(JSON)
    evidence_snapshot: Mapped[dict] = mapped_column(JSON)
    payload: Mapped[dict] = mapped_column(JSON)
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class AtomTime(BaseModel):
    model_config = ConfigDict(extra="forbid")
    at: Tick
    calendar_id: str = Field(min_length=1, max_length=80)
    layer: Literal["reality", "dream", "memory", "plan"]
    justification: str = Field(min_length=1, max_length=4000)
    quote: str = Field(min_length=1, max_length=8000)


class ActionContract(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["holder_transition", "opened_transition"]
    target_entity_id: str = Field(min_length=1, max_length=36)
    target_quote: str = Field(min_length=1, max_length=8000)
    before: str = Field(min_length=1, max_length=2000)
    after: str = Field(min_length=1, max_length=2000)
    before_tick: Tick
    after_tick: Tick
    effects_complete: Literal[True]


class EventAtom(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quote: str = Field(min_length=1, max_length=8000)
    action: str = Field(min_length=1, max_length=2000)
    actor_entity_id: str = Field(min_length=1, max_length=36)
    consequences: Literal["known", "none", "unknown"]
    consequences_reason: str = Field(min_length=1, max_length=4000)
    timing: AtomTime | None = None
    contract: ActionContract | None = None


class CorrectionAtom(BaseModel):
    model_config = ConfigDict(extra="forbid")
    quote: str = Field(min_length=1, max_length=8000)
    subject_entity_id: str = Field(min_length=1, max_length=36)
    predicate: str = Field(min_length=1, max_length=300)
    value: str = Field(min_length=1, max_length=4000)
    holder_entity_id: str | None = Field(default=None, max_length=36)
    basis_event_id: str | None = Field(default=None, max_length=36)
    timing: AtomTime | None = None


def _atom_payload(atom, revision):
    """Capture explicit author time and exact immutable text evidence, if supplied."""
    import hashlib

    result = atom.model_dump()
    contract = getattr(atom, "contract", None)
    if contract is not None:
        if (contract.before_tick >= contract.after_tick or not contract.target_quote.strip()
            or contract.target_quote not in atom.quote or revision.text.count(contract.target_quote) != 1):
            raise HTTPException(422, "Проверьте объект действия и порядок его состояний")
        result["contract"] = {**contract.model_dump(), "before_tick": str(contract.before_tick),
                              "after_tick": str(contract.after_tick)}
    timing = atom.timing
    if timing is None:
        return result
    quote = timing.quote
    if (not timing.justification.strip() or not timing.calendar_id.strip()
        or revision.text.count(quote) != 1):
        raise HTTPException(422, "Проверьте основание времени и точную цитату")
    start = revision.text.find(quote)
    result["timing"] = {**timing.model_dump(), "at": str(timing.at),
        "start_offset": start, "end_offset": start + len(quote),
        "quote_sha256": hashlib.sha256(quote.encode("utf-8")).hexdigest()}
    return result


class DecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["resolve_entity", "reject_inaccurate", "classify_event", "correct_assertion"]
    expected_version: int = Field(ge=0)
    expected_revision_id: str
    expected_manifest_hash: str = Field(min_length=64, max_length=64)
    expected_output_hash: str = Field(min_length=64, max_length=64)
    expected_evidence_fingerprint: str = Field(min_length=64, max_length=64)
    expected_context_hash: str = Field(min_length=64, max_length=64)
    active: bool = True
    reason: str = Field(min_length=1, max_length=8000)
    target: Literal["subject", "holder"] | None = None
    entity_id: str | None = Field(default=None, max_length=36)
    atoms: list[EventAtom] = Field(default_factory=list, max_length=30)
    corrections: list[CorrectionAtom] = Field(default_factory=list, max_length=30)


def encode_decision(row):
    result = {name: getattr(row, name) for name in (
        "id", "project_id", "scene_id", "revision_id", "run_id", "fact_id", "kind", "slot", "version",
        "active", "supersedes_id", "original_manifest_hash", "original_output_hash",
        "evidence_fingerprint", "context_hash", "context_snapshot", "evidence_snapshot", "payload", "reason", "created_at",
    )}
    result["created_at"] = row.created_at.isoformat() if row.created_at else None
    return result


def latest_decisions(db, project_id, scene_id, revision_id, run_id):
    rows = db.scalars(select(ExtractionDecision).where(
        ExtractionDecision.project_id == project_id, ExtractionDecision.scene_id == scene_id,
        ExtractionDecision.revision_id == revision_id, ExtractionDecision.run_id == run_id,
    ).order_by(ExtractionDecision.fact_id, ExtractionDecision.kind, ExtractionDecision.version.desc())).all()
    latest = {}
    for row in rows:
        latest.setdefault((row.fact_id, row.kind, row.slot), row)
    return [_checked_decision(db, x) for x in latest.values() if x.active]


def latest_scene_decisions(db, project_id, scene_id, revision_id):
    rows = db.scalars(select(ExtractionDecision).where(
        ExtractionDecision.project_id == project_id, ExtractionDecision.scene_id == scene_id,
        ExtractionDecision.revision_id == revision_id,
    ).order_by(ExtractionDecision.run_id, ExtractionDecision.fact_id,
               ExtractionDecision.kind, ExtractionDecision.version.desc())).all()
    latest = {}
    for row in rows:
        latest.setdefault((row.run_id, row.fact_id, row.kind, row.slot), row)
    return [_checked_decision(db, x) for x in latest.values() if x.active]


def block_decision_acceptance(db, project_id, scene_id, revision_id):
    """Fail closed until reviewed decisions have fully supported canon provenance."""
    if db.scalar(select(ExtractionDecision.id).where(
        ExtractionDecision.project_id == project_id,
        ExtractionDecision.scene_id == scene_id,
        ExtractionDecision.revision_id == revision_id,
    ).limit(1)):
        raise HTTPException(409, "Принятие с авторскими решениями пока не поддерживается")


def _checked_decision(db, row):
    _, fact, revision, source_hash, output_hash, fingerprint, _ = _source(
        db, row.project_id, row.scene_id, row.run_id, row.fact_id, with_context=False
    )
    if (row.revision_id != revision.id or row.original_manifest_hash != source_hash
        or row.original_output_hash != output_hash or row.evidence_fingerprint != fingerprint
        or row.evidence_snapshot != _evidence_snapshot(fact)
        or not isinstance(row.context_snapshot, dict) or manifest_hash(row.context_snapshot) != row.context_hash):
        raise HTTPException(409, "Повреждено происхождение авторского решения")
    result = encode_decision(row)
    # The full source snapshot is persisted and checked above.  Do not embed it
    # inside the next snapshot, which would recursively duplicate old contexts.
    result.pop("context_snapshot", None)
    return result


def _evidence_snapshot(fact):
    return {k: getattr(fact, k) for k in (
        "subject", "predicate", "value", "quote", "modality", "holder", "basis_event_id",
        "start_offset", "end_offset", "quote_sha256",
    )}


def _source(db, project_id, scene_id, run_id, fact_id, *, with_context=True):
    from .assertion_anchors import extraction_fingerprint
    from .jobs import Run, scene_context

    obj = scene(db, project_id, scene_id)
    run = db.get(Run, run_id)
    fact = db.get(Fact, fact_id)
    if not run or run.project_id != project_id or run.scene_id != scene_id or not fact or fact.project_id != project_id:
        raise HTTPException(404, "Извлечение не найдено")
    if run.kind != "review" or run.source.get("branch_id") or run.status not in {"paused_review", "succeeded"}:
        raise HTTPException(409, "Требуется завершённое исходное извлечение основной ветки")
    revision = db.get(Revision, run.source.get("scene_revision_id"))
    if (not revision or revision.scene_id != scene_id or obj.revision_id != revision.id
        or fact.source_revision_id != revision.id or revision.text != run.source.get("text")
        or revision.sha256 != digest(revision.text)):
        raise HTTPException(409, "Ревизия извлечения устарела")
    steps = [s for s in run.steps if s.get("role") == "extractor" and s.get("status") == "succeeded"]
    if len(steps) != 1:
        raise HTTPException(409, "Исходное извлечение неоднозначно")
    step = steps[0]
    output = step.get("output", {})
    evidence = step.get("extraction", {})
    ids, facts = evidence.get("ids", []), output.get("facts", [])
    source_hash = manifest_hash(run.source)
    if (step.get("source_manifest_hash") != source_hash or step.get("target_revision_id") != revision.id
        or evidence.get("rejected") or not isinstance(ids, list) or not isinstance(facts, list)
        or len(ids) != len(facts) or any(not isinstance(x, str) for x in ids)
        or len(ids) != len(set(ids)) or ids.count(fact_id) != 1):
        raise HTTPException(409, "Неполное или устаревшее доказательство извлечения")
    raw = facts[ids.index(fact_id)]
    if not isinstance(raw, dict) or any(raw.get(k) != getattr(fact, k) for k in (
        "subject", "predicate", "value", "quote", "modality", "holder", "basis_event_id"
    )):
        raise HTTPException(409, "Исходное извлечение не совпадает с доказательством")
    fingerprint = extraction_fingerprint(fact, revision)
    context = scene_context(db, project_id, scene_id) if with_context else None
    return run, fact, revision, source_hash, manifest_hash(output), fingerprint, context


@router.get("/scenes/{scene_id}/extractions/{run_id}/{fact_id}/decisions")
def get_decisions(project_id: str, scene_id: str, run_id: str, fact_id: str, db: Annotated[Session, Depends(get_db)]):
    project(db, project_id)
    _, fact, revision, source_hash, output_hash, fingerprint, context = _source(db, project_id, scene_id, run_id, fact_id)
    context_hash = manifest_hash(context)
    # Revoked slots still have a version. Return their audit trail so the next
    # decision can use optimistic concurrency without reusing version zero.
    history = [
        {k: getattr(row, k) for k in ("kind", "slot", "version", "active", "reason", "payload")}
        for row in db.scalars(select(ExtractionDecision).where(
            ExtractionDecision.project_id == project_id, ExtractionDecision.scene_id == scene_id,
            ExtractionDecision.run_id == run_id, ExtractionDecision.fact_id == fact_id,
            ExtractionDecision.revision_id == revision.id,
        ).order_by(ExtractionDecision.version.desc(), ExtractionDecision.id))
    ]
    from .formal_predicates import FORMAL_PREDICATES
    from .assertion_anchors import AssertionTimeAnchor, anchor_json
    from .branches import BranchHead
    anchor = db.scalar(select(AssertionTimeAnchor).where(
        AssertionTimeAnchor.project_id == project_id, AssertionTimeAnchor.scene_id == scene_id,
        AssertionTimeAnchor.revision_id == revision.id, AssertionTimeAnchor.fingerprint == fingerprint,
    ))
    accepted = scene(db, project_id, scene_id).accepted_revision_id == revision.id or bool(db.scalar(
        select(BranchHead.scene_id).where(BranchHead.scene_id == scene_id,
                                         BranchHead.accepted_revision_id == revision.id).limit(1)
    ))
    return {"revision_id": revision.id, "original_manifest_hash": source_hash, "original_output_hash": output_hash,
            "anchor": anchor_json(anchor) if anchor else None, "accepted": accepted,
            "can_set_anchor": not accepted or (fact.status == "proposal" and anchor is None),
            "history": history, "predicates": sorted(FORMAL_PREDICATES | {"unclassified"}),
            "evidence_fingerprint": fingerprint, "context_hash": context_hash,
            "fact": _evidence_snapshot(fact) | {"id": fact.id},
            "decisions": [x for x in latest_decisions(db, project_id, scene_id, revision.id, run_id) if x["fact_id"] == fact_id]}


@router.post("/scenes/{scene_id}/extractions/{run_id}/{fact_id}/decisions", status_code=201)
def add_decision(project_id: str, scene_id: str, run_id: str, fact_id: str, body: DecisionBody, db: Annotated[Session, Depends(get_db)]):
    project(db, project_id, True)
    _, fact, revision, source_hash, output_hash, fingerprint, context = _source(db, project_id, scene_id, run_id, fact_id)
    from .branches import BranchHead

    obj = scene(db, project_id, scene_id)
    if obj.accepted_revision_id == revision.id or db.scalar(
        select(BranchHead.scene_id).where(
            BranchHead.scene_id == scene_id,
            BranchHead.accepted_revision_id == revision.id,
        ).limit(1)
    ):
        raise HTTPException(409, "Решения принятой ревизии неизменны; создайте новую ревизию")
    context_hash = manifest_hash(context)
    if (body.expected_revision_id != revision.id or body.expected_manifest_hash != source_hash
        or body.expected_output_hash != output_hash or body.expected_evidence_fingerprint != fingerprint
        or body.expected_context_hash != context_hash):
        raise HTTPException(409, "Исходные данные или контекст изменились")
    if not body.reason.strip():
        raise HTTPException(422, "Укажите основание решения")
    if body.kind == "resolve_entity" and body.target not in {"subject", "holder"}:
        raise HTTPException(422, "Укажите разрешаемое поле")
    slot = body.target if body.kind == "resolve_entity" else ""
    prior = db.scalar(select(ExtractionDecision).where(
        ExtractionDecision.run_id == run_id, ExtractionDecision.fact_id == fact_id,
        ExtractionDecision.kind == body.kind, ExtractionDecision.slot == slot,
    ).order_by(ExtractionDecision.version.desc()).limit(1))
    if body.expected_version != (prior.version if prior else 0):
        raise HTTPException(409, "Решение уже изменилось")
    if not body.active:
        if not prior or not prior.active or (body.kind != "resolve_entity" and body.target is not None) or body.entity_id is not None or body.atoms or body.corrections:
            raise HTTPException(422, "Нечего отозвать или переданы лишние поля")
        payload = {}
    else:
        active = latest_decisions(db, project_id, scene_id, revision.id, run_id)
        others = {d["kind"] for d in active if d["fact_id"] == fact_id and d["kind"] != body.kind}
        if ((body.kind in {"reject_inaccurate", "correct_assertion"} and others)
            or (body.kind not in {"reject_inaccurate", "correct_assertion"} and others & {"reject_inaccurate", "correct_assertion"})):
            raise HTTPException(409, "Сначала отзовите противоречащее решение")
        if body.kind == "resolve_entity":
            if body.target is None or body.entity_id is None or body.atoms or body.corrections or (body.target == "holder" and not fact.holder):
                raise HTTPException(422, "Укажите разрешаемую сущность")
            entity = db.get(Entity, body.entity_id)
            if not entity or entity.project_id != project_id or (body.target == "holder" and entity.kind != "character"):
                raise HTTPException(422, "Сущность не относится к проекту или имеет неверный тип")
            payload = {"target": body.target, "entity_id": entity.id}
        elif body.kind == "classify_event":
            if body.target is not None or body.entity_id is not None or body.corrections or not body.atoms or fact.predicate.strip().casefold() != "unclassified":
                raise HTTPException(422, "Событие требует атомарных действий из неразобранного извлечения")
            intervals = []
            for atom in body.atoms:
                entity = db.get(Entity, atom.actor_entity_id)
                start = revision.text.find(atom.quote)
                if (not entity or entity.project_id != project_id or not atom.action.strip() or not atom.consequences_reason.strip()
                    or atom.quote not in fact.quote or start < 0 or revision.text.count(atom.quote) != 1):
                    raise HTTPException(422, "Проверьте действующее лицо, действие и дословную цитату")
                intervals.append((start, start + len(atom.quote)))
            if any(a[0] < b[1] and b[0] < a[1] for i, a in enumerate(intervals) for b in intervals[i + 1:]):
                raise HTTPException(422, "Цитаты атомарных действий пересекаются")
            payload = {"atoms": [_atom_payload(x, revision) for x in body.atoms]}
        elif body.kind == "correct_assertion":
            from .formal_predicates import FORMAL_PREDICATES
            from .semantic import WorldEvent

            if body.target is not None or body.entity_id is not None or body.atoms or not body.corrections:
                raise HTTPException(422, "Укажите атомарные исправленные утверждения")
            for item in body.corrections:
                entity = db.get(Entity, item.subject_entity_id)
                holder = db.get(Entity, item.holder_entity_id) if item.holder_entity_id else None
                basis = db.get(WorldEvent, item.basis_event_id) if item.basis_event_id else None
                if (not entity or entity.project_id != project_id or not item.value.strip()
                    or item.predicate.strip().casefold() not in FORMAL_PREDICATES | {"unclassified"}
                    or item.quote not in fact.quote or revision.text.count(item.quote) != 1
                    or (item.holder_entity_id and (not holder or holder.project_id != project_id or holder.kind != "character"))
                    or (item.basis_event_id and (not basis or basis.project_id != project_id))):
                    raise HTTPException(422, "Проверьте исправленное утверждение и его доказательство")
            payload = {"corrections": [_atom_payload(x, revision) for x in body.corrections]}
        else:
            if body.target is not None or body.entity_id is not None or body.atoms or body.corrections:
                raise HTTPException(422, "Для отклонения укажите только основание")
            payload = {}
    row = ExtractionDecision(id=uid(), project_id=project_id, scene_id=scene_id, revision_id=revision.id,
        run_id=run_id, fact_id=fact_id, kind=body.kind, slot=slot, version=body.expected_version + 1, active=body.active,
        supersedes_id=prior.id if prior else None, original_manifest_hash=source_hash, original_output_hash=output_hash,
        evidence_fingerprint=fingerprint, context_hash=context_hash, context_snapshot=context,
        evidence_snapshot=_evidence_snapshot(fact), payload=payload, reason=body.reason.strip())
    db.add(row)
    db.commit()
    db.refresh(row)
    return encode_decision(row)
