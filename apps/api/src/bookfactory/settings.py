"""Versioned author policies, bounded technical settings and prompt instructions."""

from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from . import lqe_metrics
from sqlalchemy import JSON, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column
from .db import Base, get_db
from .providers import ROLES, now

router = APIRouter(prefix="/settings", tags=["Параметры редакции"])


class ConfigRevision(Base):
    __tablename__ = "workspace_config_revisions"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(32), index=True)
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(default=now)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Policy(Strict):
    mode: Literal["manual", "assisted", "autopilot"] = "assisted"
    repair_rounds: int = Field(default=3, ge=0, le=5)
    lqe_step_percent: int = Field(default=15, ge=0, le=100)
    lqe_total_percent: int = Field(default=30, ge=0, le=100)
    lqe_uncertainty: int = Field(default=2, ge=0, le=100)
    lqe_minimum: int = Field(default=90, ge=0, le=100)
    lqe_weights: dict[str, int] = Field(
        default_factory=lambda: dict(lqe_metrics.DEFAULT_WEIGHTS)
    )
    lqe_thresholds: dict[str, int] = Field(
        default_factory=lambda: dict(lqe_metrics.DEFAULT_THRESHOLDS)
    )

    _weights = field_validator("lqe_weights", mode="before")(
        lqe_metrics.validate_weights
    )
    _thresholds = field_validator("lqe_thresholds", mode="before")(
        lqe_metrics.validate_thresholds
    )

    chapter_audit_interval: int = Field(default=5, ge=1, le=20)
    minor_details: Literal["propose", "allow_after_review"] = "allow_after_review"


class Limits(Strict):
    context_tokens: int = Field(default=64000, ge=1024, le=64000)
    max_scenes: int = Field(default=20, ge=1, le=20)
    call_concurrency: int = Field(default=2, ge=1, le=2)
    network_attempts: int = Field(default=3, ge=1, le=3)
    writer_output: int = Field(default=16000, ge=128, le=16000)
    review_output: int = Field(default=8000, ge=128, le=16000)


class PromptBody(Strict):
    role: str
    instruction: str = Field(max_length=8000)


def payload(db, name, defaults):
    row = db.scalar(
        select(ConfigRevision)
        .where(ConfigRevision.name == name)
        .order_by(ConfigRevision.id.desc())
        .limit(1)
    )
    return {
        "version": row.id if row else 0,
        "values": {**defaults, **(row.payload if row else {})},
    }


def save(db, name, data):
    r = ConfigRevision(name=name, payload=data)
    db.add(r)
    db.commit()
    return {"version": r.id, "values": data}


@router.get("/policies")
def policies(db: Session = Depends(get_db)):
    return payload(db, "policies", Policy().model_dump())


@router.put("/policies")
def set_policies(body: Policy, db: Session = Depends(get_db)):
    return save(db, "policies", body.model_dump())


@router.get("/technical-limits")
def limits(db: Session = Depends(get_db)):
    return payload(db, "limits", Limits().model_dump())


@router.put("/technical-limits")
def set_limits(body: Limits, db: Session = Depends(get_db)):
    return save(db, "limits", body.model_dump())


@router.get("/prompts")
def prompts(db: Session = Depends(get_db)):
    return payload(db, "prompts", {})


@router.put("/prompts")
def set_prompt(body: PromptBody, db: Session = Depends(get_db)):
    if body.role not in ROLES or body.role == "embeddings":
        raise HTTPException(422, "Неизвестная редакционная роль")
    return save(db, "prompts", {**prompts(db)["values"], body.role: body.instruction})


def snapshot(db):
    from .jobs import (
        EDITORIAL_INSTRUCTION,
        LQE_MODELS,
        PROMPTS,
        ContinuityReport,
        Extraction,
        Report,
        strict_schema,
    )
    from .planning import SeriesOutline

    frozen_prompts = {
        **prompts(db),
        "base_version": 1,
        "base_instruction": EDITORIAL_INSTRUCTION,
        "base_templates": dict(PROMPTS),
    }
    return {
        "policies": policies(db),
        "limits": limits(db),
        "prompts": frozen_prompts,
        "output_schemas": {
            cls.__name__: strict_schema(cls)
            for cls in (
                Extraction,
                ContinuityReport,
                Report,
                SeriesOutline,
                *LQE_MODELS.values(),
            )
        },
    }
