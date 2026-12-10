"""Model capability evidence and profile revisions, separate from model discovery."""

from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import JSON, ForeignKey, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column
from .db import Base, get_db
from .providers import Catalog, get_binding, now, lock_model_configuration

router = APIRouter(tags=["Возможности моделей"])


def smallest_limit(*values):
    """Keep the most restrictive known positive provider or manual limit."""
    return min((v for v in values if type(v) is int and v > 0), default=None)


def explicit_context_limit(binding, default=64000):
    """Raise this legacy ceiling only for a newly expressible explicit budget."""
    value = binding.get("output_limit")
    return 128000 if type(value) is int and 64000 < value <= 128000 else default


def generation_limits(binding, context, default_output, *, unknown_output=16000,
                      structured=False, limits_version=0):
    """Reserve exactly the output allowance sent to the provider."""
    # DeepSeek thinking and its final JSON share max_tokens. Use a larger
    # default only when neither a role override nor saved workspace limits
    # were specified. A known catalog cap always remains authoritative.
    provider = binding.get("provider")
    model = binding.get("model", "").lower()
    deepseek_pro = (
        provider == "deepseek" and model == "deepseek-v4-pro"
        or provider == "ollama" and model.partition(":")[0] == "deepseek-v4-pro"
    )
    if structured and deepseek_pro:
        if not binding.get("output_limit") and not limits_version:
            default_output = 32000
        unknown_output = max(unknown_output, 32000)
    # Ollama GLM reasoning and JSON share the output budget. A conservative
    # unknown cap must not silently truncate an explicit supported route limit;
    # known catalog/manual caps below remain authoritative.
    if structured and provider == "ollama" and model.partition(":")[0] in {"glm-5.3", "glm-5.3-flash"}:
        unknown_output = max(unknown_output, 64000)
    # Frozen extractor policy for this exact Ollama model. Explicit role,
    # workspace and catalog limits remain authoritative.
    if (structured and provider == "ollama" and model.partition(":")[0] == "glm-5.3-flash"
        and binding.get("extraction_output_default") in (64000, 128000) and binding.get("reasoning_effort") == "high"):
        frozen_default = binding["extraction_output_default"]
        if not binding.get("output_limit") and not limits_version:
            default_output = frozen_default
        unknown_output = max(unknown_output, frozen_default)
    # Explicit values above the former API ceiling are necessarily new.
    # Respect known catalogue caps while allowing an intentional higher request.
    requested = binding.get("output_limit")
    explicit_values = [requested, default_output if limits_version else None]
    for value in explicit_values:
        if type(value) is int and 64000 < value <= 128000:
            unknown_output = max(unknown_output, value)
    output = min(
        binding.get("output_limit") or default_output,
        binding.get("catalog_output_limit") or unknown_output,
    )
    default_input = 16000
    if (
        provider == "openai"
        and not any(tok in model for tok in ("embedding", "moderation", "audio", "tts", "whisper", "image", "realtime"))
    ):
        # OpenAI /v1/models omits context_length; avoid falsely capping modern
        # OpenAI chat/responses models to 16k UTF-8 bytes in preflight.
        if any(model.startswith(p) for p in ("gpt-6", "gpt-5", "gpt-4.1")):
            default_input = 400000
        elif any(model.startswith(p) for p in ("gpt-4o", "o3", "o4")):
            default_input = 128000
    cap = min(binding.get("input_limit") or default_input, context)
    if binding.get("shared_window"):
        cap = min(cap, binding["shared_window"] - output - 2048)
    return cap, output


class Capability(Base):
    __tablename__ = "capability_revisions"
    id: Mapped[int] = mapped_column(primary_key=True)
    connection_id: Mapped[str] = mapped_column(ForeignKey("provider_connections.id"), index=True)
    model: Mapped[str] = mapped_column(String(512))
    family: Mapped[str] = mapped_column(String(30))
    source: Mapped[str] = mapped_column(String(30))
    flags: Mapped[dict] = mapped_column(JSON)
    note: Mapped[str] = mapped_column(String(1000))
    at: Mapped[int] = mapped_column(default=now)


class CapabilityInput(BaseModel):
    model: str = Field(max_length=512)
    family: Literal["interactions", "generateContent", "responses", "chatCompletions"]
    input_limit: int | None = Field(default=None, ge=512, le=5000000)
    output_limit: int | None = Field(default=None, ge=128, le=250000)
    shared_window: int | None = Field(default=None, ge=512, le=5000000)
    note: str = Field(min_length=1, max_length=1000)


def add(db, conn, model, family, source, flags, note):
    row = Capability(
        connection_id=conn, model=model, family=family, source=source, flags=flags, note=note
    )
    db.add(row)
    db.flush()
    return row


def manual(db, conn, model, family):
    return db.scalar(
        select(Capability)
        .where(
            Capability.connection_id == conn,
            Capability.model == model,
            Capability.family == family,
            Capability.source == "manual",
        )
        .order_by(Capability.id.desc())
        .limit(1)
    )


def freeze_manual_limits(db, binding, family):
    """Pin configured limits without raising a reported provider cap."""
    if not binding.get("connection_id") or not binding.get("model"):
        return binding
    cap = manual(db, binding["connection_id"], binding["model"], family)
    if not cap:
        return binding
    result = dict(binding)
    for key, source in (("input_limit", "input_limit"),
                        ("catalog_output_limit", "output_limit")):
        if source in cap.flags:
            result[key] = smallest_limit(cap.flags[source], result.get(key))
    result["shared_window"] = cap.flags.get("shared_window")
    result["capability_revision"] = cap.id
    return result


@router.post("/providers/{id}/capabilities")
def set_capability(id: str, body: CapabilityInput, db: Session = Depends(get_db)):
    lock_model_configuration(db)
    get_binding(db, dict(connection_id=id, model=body.model, family=body.family))
    flags = body.model_dump(
        include={"input_limit", "output_limit", "shared_window"}, exclude_none=True
    )
    if not flags:
        raise HTTPException(422, "Укажите хотя бы один подтверждённый предел модели")
    row = add(db, id, body.model, body.family, "manual", flags, body.note)
    db.commit()
    return {"version": row.id, "values": row.flags}


@router.get("/providers/{id}/capabilities")
def capabilities(id: str, model: str, db: Session = Depends(get_db)):
    rows = db.scalars(
        select(Capability)
        .where(Capability.connection_id == id, Capability.model == model)
        .order_by(Capability.id.desc())
        .limit(50)
    )
    return [
        {
            "version": r.id,
            "family": r.family,
            "source": r.source,
            "values": r.flags,
            "at": r.at,
            "note": r.note,
        }
        for r in rows
    ]


def observe(db, connection_id, model, family, resolved):
    if not resolved:
        return True
    # Called by workers that may already hold project locks: never wait for
    # the configuration lock in the reverse order, and never write catalog
    # metadata while a disclosure dispatch is in flight.
    from .providers import try_lock_model_configuration
    if not try_lock_model_configuration(db):
        return False
    m = db.scalar(
        select(Catalog)
        .where(Catalog.connection_id == connection_id, Catalog.model == model)
        .with_for_update()
    )
    if not m:
        return True
    probes = dict(m.probes)
    old = probes.get("resolved/" + family)
    if old != resolved:
        add(
            db,
            connection_id,
            model,
            family,
            "provider",
            {"resolved_version": resolved, "previous": old},
            "Фактическая версия изменилась" if old else "Версия из ответа модели",
        )
        probes["resolved/" + family] = resolved
        if old:
            probes = {k: v for k, v in probes.items() if not k.startswith(family + "/")}
            probes["qualification"] = "unverified"
        m.probes = probes
    return True
