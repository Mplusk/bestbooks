"""Reviewed author declarations and corrections with an immutable baseline."""

import hashlib
import json
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import JSON, ForeignKey, String, Text, select
from sqlalchemy.orm import Mapped, Session, mapped_column
from .db import Base, get_db
from .literature import Fact, Revision, Scene, Validation, project, uid
from .branches import main_branch
from .providers import now

router = APIRouter(prefix="/projects/{project_id}/changes", tags=["Изменения канона"])


class CanonChange(Base):
    __tablename__ = "canon_change_requests"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    old_id: Mapped[str | None] = mapped_column(ForeignKey("literature_facts.id"))
    proposed_id: Mapped[str | None] = mapped_column(ForeignKey("literature_facts.id"))
    new_fact: Mapped[dict] = mapped_column(JSON)
    reason: Mapped[str] = mapped_column(Text)
    base_hash: Mapped[str] = mapped_column(String(64))
    impact: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(24), default="proposed")
    created_at: Mapped[int] = mapped_column(default=now)
    decided_at: Mapped[int | None] = mapped_column()
    result_id: Mapped[str | None] = mapped_column(ForeignKey("literature_facts.id"))


class ChangeInput(BaseModel):
    old_id: str | None = None
    proposal_id: str | None = None
    subject: str = Field(min_length=1, max_length=300)
    predicate: str = Field(min_length=1, max_length=300)
    value: str = Field(min_length=1, max_length=8000)
    reason: str = Field(min_length=1, max_length=4000)


class Decision(BaseModel):
    decision: Literal["approve", "reject"]
    base_hash: str = Field(min_length=64, max_length=64)


def encode(row):
    return {col.name: getattr(row, col.name) for col in row.__table__.columns}


def identity(db, project_id):
    branch = main_branch(db, project_id)
    rows = db.execute(
        select(Fact.id, Fact.subject, Fact.predicate, Fact.value)
        .where(Fact.project_id == project_id, Fact.status == "accepted")
        .order_by(Fact.id)
    )
    body = [branch.canon_head_id, [list(r) for r in rows]]
    return hashlib.sha256(
        json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def analyze(db, project_id, subject, old=None):
    rows = db.execute(
        select(Scene.id, Scene.title, Revision.id)
        .join(Revision, Revision.id == Scene.revision_id)
        .where(Scene.project_id == project_id, Revision.text.contains(subject, autoescape=True))
        .order_by(Scene.id)
    )
    # A query may depend on the absence of a fact. Retain the broader scope in addition to direct evidence.
    validated = db.execute(
        select(Validation.id, Validation.scene_id, Validation.revision_id)
        .where(Validation.project_id == project_id, Validation.status == "PASS")
        .order_by(Validation.id)
    )
    return {
        "text_matches": [{"scene_id": s, "title": t, "revision_id": r} for s, t, r in rows],
        "revalidate": [{"report_id": v, "scene_id": s, "revision_id": r} for v, s, r in validated],
        "scope": "project",
        "source_id": old,
    }


@router.get("")
def list_changes(project_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    return [
        encode(r)
        for r in db.scalars(
            select(CanonChange)
            .where(CanonChange.project_id == project_id)
            .order_by(CanonChange.created_at.desc())
            .limit(200)
        )
    ]


@router.post("", status_code=201)
def propose(project_id: str, body: ChangeInput, db: Session = Depends(get_db)):
    project(db, project_id, True)
    for id, state in ((body.old_id, "accepted"), (body.proposal_id, "proposal")):
        if id:
            fact = db.get(Fact, id)
            if not fact or fact.project_id != project_id or fact.status != state:
                raise HTTPException(409, "Источник отсутствует или уже изменился")
            if state == "proposal" and fact.modality not in {
                "author_declaration",
                "narrated_observation",
            }:
                raise HTTPException(
                    409, "Реплику, план или убеждение нельзя принять как установленную истину"
                )
            if state == "proposal" and (fact.subject, fact.predicate, fact.value) != (
                body.subject,
                body.predicate,
                body.value,
            ):
                raise HTTPException(422, "Предложение не совпадает с исходным утверждением")
    if body.old_id is None and db.scalar(
        select(Fact.id).where(
            Fact.project_id == project_id,
            Fact.status == "accepted",
            Fact.subject == body.subject,
            Fact.predicate == body.predicate,
        )
    ):
        raise HTTPException(409, "Укажите прежнее утверждение для исправления")
    r = CanonChange(
        project_id=project_id,
        old_id=body.old_id,
        proposed_id=body.proposal_id,
        new_fact=body.model_dump(include={"subject", "predicate", "value"}),
        reason=body.reason,
        base_hash=identity(db, project_id),
        impact=analyze(db, project_id, body.subject, body.old_id),
    )
    db.add(r)
    db.commit()
    return encode(r)


@router.post("/{id}/decision")
def decide(project_id: str, id: str, body: Decision, db: Session = Depends(get_db)):
    project(db, project_id, True)
    change = db.get(CanonChange, id)
    if not change or change.project_id != project_id:
        raise HTTPException(404, "Предложение не найдено")
    if change.status != "proposed" or change.base_hash != body.base_hash:
        raise HTTPException(409, "Предложение уже рассмотрено или основание изменилось")
    if body.decision == "reject":
        change.status = "rejected"
    else:
        if change.base_hash != identity(db, project_id) or change.impact != analyze(
            db, project_id, change.new_fact["subject"], change.old_id
        ):
            raise HTTPException(409, "Канон или область влияния изменились. Требуется новый анализ")
        if change.old_id:
            db.get(Fact, change.old_id).status = "superseded"
        if change.proposed_id:
            f = db.get(Fact, change.proposed_id)
            if f.status != "proposal":
                raise HTTPException(409, "Исходное предложение уже рассмотрено")
            f.status = "accepted"
        else:
            f = Fact(
                id=uid(),
                project_id=project_id,
                **change.new_fact,
                source_type="author_declaration",
                modality="author_declaration",
                status="accepted",
            )
            db.add(f)
            db.flush()
        change.result_id = f.id
        change.status = "applied"
        from .revalidation import enqueue_change

        enqueue_change(db, change)
    change.decided_at = now()
    db.commit()
    return encode(change)
