"""Explicit author-supplied story times for specific evidence-backed assertions.

These are not world events and do not accept an assertion into canon.  The
author supplies the time; textual order is never used to infer chronology.
"""

import hashlib
import json
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import (
    BigInteger,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    select,
)
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base, get_db
from .literature import Fact, Revision, project, scene, uid
from .story_time import Tick

router = APIRouter(prefix="/projects/{project_id}", tags=["Мир"])


class AssertionTimeAnchor(Base):
    __tablename__ = "world_assertion_time_anchors"
    __table_args__ = (
        UniqueConstraint(
            "project_id",
            "revision_id",
            "fingerprint",
            name="uq_assertion_anchor_fingerprint",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("literature_projects.id"), index=True
    )
    scene_id: Mapped[str] = mapped_column(
        ForeignKey("literature_scenes.id"), index=True
    )
    revision_id: Mapped[str] = mapped_column(
        ForeignKey("literature_revisions.id"), index=True
    )
    fact_id: Mapped[str] = mapped_column(ForeignKey("literature_facts.id"))
    fingerprint: Mapped[str] = mapped_column(String(64))
    at: Mapped[int] = mapped_column(BigInteger)
    calendar_id: Mapped[str] = mapped_column(String(80))
    layer: Mapped[str] = mapped_column(String(24))
    justification: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")


class AnchorInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision_id: str
    fact_id: str
    at: Tick
    calendar_id: str = Field(min_length=1, max_length=80)
    layer: Literal["reality", "dream", "memory", "plan"]
    justification: str = Field(min_length=1, max_length=8000)
    expected_version: int | None = Field(default=None, ge=1)
    expected_evidence_fingerprint: str | None = Field(default=None, min_length=64, max_length=64)


def assertion_fingerprint(fact: Fact, revision: Revision) -> str:
    """Only narrated observations may be anchored to events in the world."""
    if fact.modality != "narrated_observation":
        raise HTTPException(409, "Некорректное доказательство утверждения")
    return extraction_fingerprint(fact, revision)


def extraction_fingerprint(fact: Fact, revision: Revision) -> str:
    """Verify extracted evidence for editorial review, preserving historical hashes."""
    if (
        fact.source_revision_id != revision.id
        or fact.source_type != "model_extraction"
        or not fact.quote
        or fact.start_offset is None
        or fact.end_offset is None
        or fact.start_offset < 0
        or fact.end_offset <= fact.start_offset
        or fact.end_offset > len(revision.text)
        or revision.text[fact.start_offset : fact.end_offset] != fact.quote
        or hashlib.sha256(fact.quote.encode("utf-8")).hexdigest() != fact.quote_sha256
    ):
        raise HTTPException(409, "Некорректное доказательство утверждения")
    fields = [
        revision.id,
        fact.subject,
        fact.predicate,
        fact.value,
        fact.modality,
        fact.holder,
        fact.basis_event_id,
        fact.quote_sha256,
        fact.start_offset,
        fact.end_offset,
    ]
    return hashlib.sha256(
        json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def anchor_json(anchor: AssertionTimeAnchor) -> dict:
    return {
        "id": anchor.id,
        "project_id": anchor.project_id,
        "scene_id": anchor.scene_id,
        "revision_id": anchor.revision_id,
        "fact_id": anchor.fact_id,
        "fingerprint": anchor.fingerprint,
        "at": str(anchor.at),
        "calendar_id": anchor.calendar_id,
        "layer": anchor.layer,
        "justification": anchor.justification,
        "version": anchor.version,
    }


def block_anchored_acceptance(
    db: Session, project_id: str, scene_id: str, revision_id: str
):
    if db.scalar(
        select(AssertionTimeAnchor.id)
        .where(
            AssertionTimeAnchor.project_id == project_id,
            AssertionTimeAnchor.scene_id == scene_id,
            AssertionTimeAnchor.revision_id == revision_id,
        )
        .limit(1)
    ):
        raise HTTPException(
            409, "Временные привязки ещё не поддерживаются при принятии сцены"
        )


@router.get("/scenes/{scene_id}/assertion-time-anchors")
def list_anchors(
    project_id: str, scene_id: str, db: Annotated[Session, Depends(get_db)]
):
    scene(db, project_id, scene_id)
    rows = db.scalars(
        select(AssertionTimeAnchor)
        .where(
            AssertionTimeAnchor.project_id == project_id,
            AssertionTimeAnchor.scene_id == scene_id,
        )
        .order_by(AssertionTimeAnchor.id)
    ).all()
    return [anchor_json(x) for x in rows]


@router.put("/scenes/{scene_id}/assertion-time-anchor")
def set_anchor(
    project_id: str,
    scene_id: str,
    body: AnchorInput,
    db: Annotated[Session, Depends(get_db)],
):
    anchor = stage_anchor(project_id, scene_id, body, db)
    from .revalidation import enqueue_snapshot_change

    enqueue_snapshot_change(
        db, project_id, f"anchor:{anchor.id}:{anchor.version}", "assertion_anchor"
    )
    db.commit()
    db.refresh(anchor)
    return anchor_json(anchor)


def stage_anchor(project_id: str, scene_id: str, body: AnchorInput, db: Session):
    """Validate and stage an anchor. The caller schedules revalidation and commits."""
    project(db, project_id, True)
    current = scene(db, project_id, scene_id)
    if current.revision_id != body.expected_revision_id:
        raise HTTPException(409, "Ревизия сцены изменилась")
    # A canon snapshot must never lose the clock it was accepted against.  An
    # author edits the scene into a new revision to reconsider its time anchor.
    from .branches import BranchHead

    revision = db.get(Revision, body.expected_revision_id)
    fact_for_gate = db.get(Fact, body.fact_id)
    # Исключение: создание (не перезапись) привязки для ещё не принятого
    # предложения не меняет время уже принятого канона — путь canon-append.
    allows_new_proposal_anchor = (
        body.expected_version is None
        and fact_for_gate is not None
        and fact_for_gate.status != "accepted"
    )
    if not allows_new_proposal_anchor and (current.accepted_revision_id == body.expected_revision_id or db.scalar(
        select(BranchHead.scene_id)
        .where(
            BranchHead.scene_id == scene_id,
            BranchHead.accepted_revision_id == body.expected_revision_id,
        )
        .limit(1)
    )):
        raise HTTPException(
            409, "Время принятой ревизии неизменно; создайте новую ревизию"
        )
    revision = db.get(Revision, body.expected_revision_id)
    fact = fact_for_gate
    if (
        not revision
        or revision.scene_id != scene_id
        or not fact
        or fact.project_id != project_id
    ):
        raise HTTPException(404, "Утверждение или ревизия не найдены")
    if not body.justification.strip() or not body.calendar_id.strip():
        raise HTTPException(422, "Укажите календарь и авторское основание времени")
    fingerprint = assertion_fingerprint(fact, revision)
    if body.expected_evidence_fingerprint is not None and body.expected_evidence_fingerprint != fingerprint:
        raise HTTPException(409, "Утверждение или цитата изменились. Загрузите доказательство заново.")
    anchor = db.scalar(
        select(AssertionTimeAnchor)
        .where(
            AssertionTimeAnchor.project_id == project_id,
            AssertionTimeAnchor.revision_id == revision.id,
            AssertionTimeAnchor.fingerprint == fingerprint,
        )
        .with_for_update()
    )
    if anchor:
        if body.expected_version != anchor.version:
            raise HTTPException(409, "Временная привязка изменилась")
        anchor.version += 1
    elif body.expected_version is not None:
        raise HTTPException(409, "Временная привязка отсутствует")
    else:
        anchor = AssertionTimeAnchor(
            id=uid(),
            project_id=project_id,
            scene_id=scene_id,
            revision_id=revision.id,
            fact_id=fact.id,
            fingerprint=fingerprint,
            version=1,
        )
        db.add(anchor)
    anchor.at, anchor.calendar_id, anchor.layer = body.at, body.calendar_id, body.layer
    anchor.justification = body.justification
    return anchor
