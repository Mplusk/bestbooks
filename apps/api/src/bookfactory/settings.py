"""Versioned author policies, bounded technical settings and prompt instructions."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import JSON, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import lqe_metrics
from .db import Base, get_db
from .lqe_profiles import Profile, preset
from .providers import ROLES, now, lock_model_configuration

router = APIRouter(prefix="/settings", tags=["Параметры редакции"])


class ConfigRevision(Base):
    __tablename__ = "workspace_config_revisions"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(32), index=True)
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(default=now)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Policy(Profile):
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
    lqe_allow_sparse_canon: bool = False
    autopilot_ignore_minor_warnings: bool = False

    @model_validator(mode="before")
    @classmethod
    def mode_defaults(cls, values):
        if isinstance(values, dict) and isinstance(values.get("lqe_mode"), str):
            return {**preset(values["lqe_mode"]), **values}
        return values


class Limits(Strict):
    context_tokens: int = Field(default=64000, ge=1024, le=1048576)
    max_scenes: int = Field(default=20, ge=1, le=20)
    call_concurrency: int = Field(default=2, ge=1, le=2)
    network_attempts: int = Field(default=3, ge=1, le=3)
    writer_output: int = Field(default=16000, ge=128, le=128000)
    review_output: int = Field(default=8000, ge=128, le=128000)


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
    lock_model_configuration(db)
    r = ConfigRevision(name=name, payload=data)
    db.add(r)
    db.commit()
    return {"version": r.id, "values": data}


@router.get("/policies")
def policies(db: Session = Depends(get_db)):
    return payload(db, "policies", Policy().model_dump())


@router.put("/policies")
def set_policies(body: Policy, db: Session = Depends(get_db)):
    lock_model_configuration(db)
    values = body.model_dump()
    previous = payload(db, "policies", {})["values"]
    for key in ("lqe_minimum", "lqe_thresholds", "lqe_weights"):
        if key in previous and key not in body.model_fields_set:
            values[key] = previous[key]
    for key in Profile.model_fields:
        if key not in body.model_fields_set:
            if key in previous:
                values[key] = previous[key]
            elif not set(Profile.model_fields).intersection(body.model_fields_set):
                values.pop(key)
    return save(db, "policies", values)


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
    lock_model_configuration(db)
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
        SpanContinuityReport,
        SpanStyleReport,
        FactStateContinuityReport,
        FactStateStyleReport,
        strict_schema,
    )
    from .planning import SeriesOutline
    from .extraction_basis import METHOD as BASIS_METHOD
    from .extraction_guidance import OUTPUT_GUIDANCE
    from .fact_span_coverage import (
        INSTRUCTION, MAX_SPANS, MAX_SPAN_CHARS, METHOD, REVIEW_ROUTING_GUIDANCE, TARGET_SPAN_CHARS,
    )
    from .fact_state_review import INSTRUCTION as STATE_INSTRUCTION, METHOD as STATE_METHOD

    frozen_prompts = {
        **prompts(db),
        "base_version": 2,
        "base_instruction": EDITORIAL_INSTRUCTION,
        "base_templates": {**PROMPTS, "extractor": PROMPTS["extractor"] + OUTPUT_GUIDANCE},
    }
    # Preserve the exact configuration of pre-profile workspaces until an
    # author saves a profile. In-flight comparisons depend on this snapshot.
    saved = payload(db, "policies", {})
    defaults = Policy().model_dump()
    if not set(Profile.model_fields).intersection(saved["values"]):
        for key in Profile.model_fields:
            defaults.pop(key)
    saved["values"] = {**defaults, **saved["values"]}
    return {
        "policies": saved,
        "limits": limits(db),
        "prompts": frozen_prompts,
        "fact_span_contract": {"method": METHOD, "instruction": INSTRUCTION + REVIEW_ROUTING_GUIDANCE,
                               "max_spans": MAX_SPANS, "max_span_chars": MAX_SPAN_CHARS,
                               "target_span_chars": TARGET_SPAN_CHARS},
        "fact_state_contract": {"method": STATE_METHOD, "instruction": STATE_INSTRUCTION},
        "extraction_basis_method": BASIS_METHOD,
        "output_schemas": {
            cls.__name__: strict_schema(cls)
            for cls in (
                Extraction,
                ContinuityReport,
                Report,
                SpanContinuityReport,
                SpanStyleReport,
                FactStateContinuityReport,
                FactStateStyleReport,
                SeriesOutline,
                *LQE_MODELS.values(),
            )
        },
    }
