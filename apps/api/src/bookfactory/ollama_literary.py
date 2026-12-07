"""Activate the Ollama Cloud writing workflow only after its model probes pass."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import literature, providers
from .db import get_db
from .lqe_independent import model_name

router = APIRouter(tags=["ИИ"])
PATH = "/routing/ollama-literary"
FAMILY = "chatCompletions"
GLM = "glm-5.3"
FLASH = "glm-5.3-flash"
KIMI = "kimi-k3.1-pro"
DEEPSEEK = "deepseek-v4-pro"
OPERATIONS = {
    GLM: ("text", "stream", "structured"),
    FLASH: ("text", "structured"),
    KIMI: ("structured",),
    DEEPSEEK: ("structured",),
}
ROLE_MODELS = {
    "architect": GLM,
    "planner": GLM,
    "writer": GLM,
    "editor": KIMI,
    "continuity_reviewer": DEEPSEEK,
    "plot_expert": DEEPSEEK,
    "style_reviewer": GLM,
    "linguist": GLM,
    "summarizer": FLASH,
    "extractor": FLASH,
    "series_auditor": KIMI,
    "regression_reviewer": DEEPSEEK,
    "final_reviewer": DEEPSEEK,
}
OPTIONAL_MODELS = {
    "literary_critic": KIMI,
    "dialogue_expert": GLM,
    "character_expert": GLM,
    "emotional_expert": GLM,
    "audience_expert": GLM,
}


class Activation(providers.Input):
    project_id: str
    connection_id: str


def inspect_models(db, connection):
    if connection.provider != "ollama" or not connection.enabled:
        raise HTTPException(409, "Выберите включённое подключение Ollama Cloud")
    results = []
    resolved = set()
    for model, operations in OPERATIONS.items():
        entry = db.get(providers.Catalog, (connection.id, model))
        available = entry is not None and entry.state == "available"
        ready = []
        if available:
            for operation in operations:
                try:
                    providers.require_operation(connection, entry, FAMILY, "", operation=operation)
                except HTTPException:
                    continue
                ready.append(operation)
            identity = model_name(entry.probes.get(f"resolved/{FAMILY}"))
            if identity.partition(":")[0] == model:
                resolved.add(identity)
        results.append({"model": model, "available": available, "operations": list(operations), "ready": ready})
    return results, len(resolved) == len(OPERATIONS)


def updated_bindings(current, connection_id, effective_roles):
    models = {**ROLE_MODELS, **{role: model for role, model in OPTIONAL_MODELS.items() if role in effective_roles}}
    return {
        **current,
        **{
            role: providers.Binding(
                connection_id=connection_id, model=model, family=FAMILY,
                output_limit=32000 if model == DEEPSEEK else None,
            ).model_dump()
            for role, model in models.items()
            if role not in current or current[role] is not None
        },
    }


@router.get(PATH)
def preview(project_id: str, connection_id: str, db: Session = Depends(get_db)):
    profile = providers.effective(db, project_id)
    connection = providers.connection(db, connection_id)
    models, independent = inspect_models(db, connection)
    return {
        "models": models,
        "independent": independent,
        "active": profile["preset"] == "custom" and all(
            profile["bindings"].get(role, {}).get("connection_id") == connection_id
            and profile["bindings"].get(role, {}).get("model") == model
            for role, model in ROLE_MODELS.items()
        ),
    }


@router.post(PATH)
def activate(data: Activation, db: Session = Depends(get_db)):
    providers.lock_model_configuration(db)
    literature.project(db, data.project_id, lock=True)
    connection = providers.connection(db, data.connection_id, lock=True)
    models, independent = inspect_models(db, connection)
    if any(m["ready"] != m["operations"] for m in models):
        raise HTTPException(409, "Сначала завершите проверки всех четырёх моделей Ollama Cloud")
    if not independent:
        raise HTTPException(409, "Ollama Cloud должен подтвердить четыре разные фактические модели")

    def apply(scope, effective_roles):
        row = db.scalar(select(providers.Profile).where(providers.Profile.scope == scope)
                        .order_by(providers.Profile.id.desc()).limit(1))
        bindings = updated_bindings(row.bindings if row else {}, connection.id, effective_roles)
        if not row or row.preset != "custom" or row.bindings != bindings:
            db.add(providers.Profile(scope=scope, preset="custom", bindings=bindings))

    apply(data.project_id, providers.effective(db, data.project_id)["bindings"])
    # A book-level revision inherits the new series defaults except where it
    # overrides them. Update the previously overridden books in the same commit.
    book_ids = db.scalars(select(literature.Book.id).where(literature.Book.project_id == data.project_id))
    for book_id in book_ids:
        scope = "book:" + book_id
        if db.scalar(select(providers.Profile.id).where(providers.Profile.scope == scope).limit(1)) is not None:
            apply(scope, providers.effective(db, data.project_id, book_id)["bindings"])
    db.commit()
    return providers.effective(db, data.project_id)
