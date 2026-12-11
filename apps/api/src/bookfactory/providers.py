import os
import secrets
import time
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, Text, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Mapped, Session, mapped_column

from .adapters import GeminiAdapter, OpenAIAdapter, GigaChatAdapter, DeepSeekAdapter, OllamaAdapter, ProviderError, normalize_error
from .db import Base, SessionLocal, get_db
from .provider_keys import decrypt, encrypt, key_hint
from .model_compatibility import compatibility, category
from .lqe_specialists import ROLES as SPECIALISTS

router = APIRouter(tags=["ИИ"])
ROLES = (
    "architect",
    "planner",
    "writer",
    "extractor",
    "continuity_reviewer",
    "style_reviewer",
    "regression_reviewer",
    *SPECIALISTS,
    "editor",
    "summarizer",
    "series_auditor",
    "embeddings",
)
REVIEWERS = ("continuity_reviewer", "style_reviewer", "series_auditor")
PRESETS = ("openai", "gemini", "openai_gemini", "gemini_openai", "custom")


def lock_configuration_barrier(db):
    if db.get_bind().dialect.name == 'postgresql':
        db.execute(text('SELECT pg_advisory_xact_lock(:key)'), {'key': 18695673560544068})


def lock_model_configuration(db):
    """Serialize configuration operations without holding locks over the network."""
    lock_configuration_barrier(db)
    ensure_configuration_idle(db)


def try_lock_model_configuration(db, *, completing_batch_task=None, completing_specialist_fence=None):
    """Nonblocking variant for callers already holding project/run locks."""
    if db.get_bind().dialect.name == 'postgresql':
        if not db.scalar(text('SELECT pg_try_advisory_xact_lock(:key)'), {'key': 18695673560544068}):
            return False
    try:
        ensure_configuration_idle(db, completing_batch_task=completing_batch_task,
                                  completing_specialist_fence=completing_specialist_fence)
    except HTTPException:
        return False
    return True


def ensure_configuration_idle(db, *, completing_batch_task=None, completing_specialist_fence=None):
    # A committed dispatch may still be in flight, including after worker
    # loss. Hold no database locks across the network; instead prevent
    # configuration writes until the outcome is known. Unknown outcomes are
    # deliberately sticky until independently resolved.
    from .batch_disclosure import BatchDisclosureTask, BatchDisclosureRelease
    batch_busy=select(BatchDisclosureTask.id).where(
        (BatchDisclosureTask.status == 'running') | (
            (BatchDisclosureTask.status == 'unknown_remote_outcome') & ~select(BatchDisclosureRelease.id).where(
                BatchDisclosureRelease.task_id == BatchDisclosureTask.id,
                BatchDisclosureRelease.fence == BatchDisclosureTask.fence).exists())
    )
    if completing_batch_task is not None:
        batch_busy=batch_busy.where(BatchDisclosureTask.id != completing_batch_task)
    if db.scalar(batch_busy.limit(1)):
        raise HTTPException(409, 'Настройки заняты проверкой пакетного черновика; исход вызова должен быть установлен')
    from .specialist_source_guard import SpecialistSourceFence, SpecialistSourceFenceRelease
    specialist_busy=select(SpecialistSourceFence.id).where(
        SpecialistSourceFence.status.in_(('running','unknown_remote_outcome')),
        ~select(SpecialistSourceFenceRelease.id).where(SpecialistSourceFenceRelease.fence_id==SpecialistSourceFence.id).exists())
    if completing_specialist_fence is not None:
        specialist_busy=specialist_busy.where(SpecialistSourceFence.id!=completing_specialist_fence)
    if db.scalar(specialist_busy.limit(1)):
        raise HTTPException(409,'Настройки заняты литературной проверкой; исход вызова должен быть установлен')
    # Only guarded snapshots or fact-review tasks participate: old blind
    # comparisons do not have a durable guard and must remain inert history.
    # The feature is PostgreSQL-only; SQLite is used for synthetic tests.
    if db.get_bind().dialect.name == 'postgresql':
        from .semantic_pair_tasks import SemanticPairTask, SemanticPairRelease
        if db.scalar(select(SemanticPairTask.id).where(
            (SemanticPairTask.snapshot['fact_review_source'].as_string().is_not(None) |
             (SemanticPairTask.snapshot['source_guard_version'].as_string() == 'semantic-source-guard-v1')),
            (SemanticPairTask.status == 'running') | (
                (SemanticPairTask.status == 'unknown_remote_outcome') & ~select(SemanticPairRelease.id).where(
                    SemanticPairRelease.task_id == SemanticPairTask.id,
                    SemanticPairRelease.fence == SemanticPairTask.fence).exists())
        ).limit(1)):
            raise HTTPException(409, 'Настройки заняты семантическим сравнением; исход вызова должен быть установлен')


def lock_model_catalogs(db, targets):
    """Keep resolved-model observations fixed without waiting on active workers."""
    if db.get_bind().dialect.name != 'postgresql':
        return
    keys=set()
    for target in targets:
        if not isinstance(target,dict):
            raise HTTPException(409, 'Настройки модели повреждены')
        for item in [target, *(target.get('fallbacks') or [])]:
            if not isinstance(item,dict) or not item.get('connection_id') or not item.get('model'):
                raise HTTPException(409, 'Маршрут модели повреждён')
            keys.add((item['connection_id'],item['model']))
    # SessionLocal retains objects across commits. Lock and refresh each
    # connection after acquiring the global configuration guard; an older
    # identity-map copy must never qualify a rotated or disabled key.
    for connection_id in sorted({key[0] for key in keys}):
        connection_row=db.scalar(select(Connection).where(Connection.id==connection_id)
            .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if connection_row is None:
            raise HTTPException(409, 'Подключение модели занято или изменилось; повторите проверку')
    for connection_id, model in sorted(keys):
        row=db.scalar(select(Catalog).where(Catalog.connection_id==connection_id, Catalog.model==model)
                      .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if row is None:
            raise HTTPException(409, 'Каталог модели занят или изменился; повторите проверку')


def lock_profile_catalog(db, project_id, book_id):
    profile=effective(db,project_id,book_id)
    lock_model_catalogs(db,profile['bindings'].values())


def uid():
    return str(uuid4())


def now():
    return int(time.time())


class Connection(Base):
    __tablename__ = "provider_connections"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    provider: Mapped[str] = mapped_column(String(12))
    gigachat_scope: Mapped[str | None] = mapped_column(String(24), nullable=True)
    name: Mapped[str] = mapped_column(String(100))
    secret: Mapped[str] = mapped_column(Text, default="")
    managed: Mapped[bool] = mapped_column(Boolean, default=False)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    generation: Mapped[int] = mapped_column(default=1)
    status: Mapped[str] = mapped_column(String(24), default="pending")
    last_attempt: Mapped[int] = mapped_column(default=0)
    last_success: Mapped[int] = mapped_column(default=0)
    due: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(String(64))


class Catalog(Base):
    __tablename__ = "model_catalog"
    connection_id: Mapped[str] = mapped_column(
        ForeignKey("provider_connections.id"), primary_key=True
    )
    model: Mapped[str] = mapped_column(String(512), primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    raw: Mapped[dict] = mapped_column(JSON)
    methods: Mapped[list] = mapped_column(JSON)
    input_limit: Mapped[int | None] = mapped_column(Integer)
    output_limit: Mapped[int | None] = mapped_column(Integer)
    first_seen: Mapped[int] = mapped_column(default=now)
    last_seen: Mapped[int] = mapped_column(default=now)
    missing_since: Mapped[int] = mapped_column(default=0)
    state: Mapped[str] = mapped_column(String(32), default="available")
    probes: Mapped[dict] = mapped_column(JSON, default=dict)


class Profile(Base):
    __tablename__ = "routing_revisions"
    id: Mapped[int] = mapped_column(primary_key=True)
    scope: Mapped[str] = mapped_column(String(50), index=True)
    preset: Mapped[str] = mapped_column(String(32))
    bindings: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[int] = mapped_column(default=now)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Connect(Input):
    provider: Literal["openai", "gemini", "gigachat", "deepseek", "ollama"]
    gigachat_scope: Literal["GIGACHAT_API_PERS", "GIGACHAT_API_B2B", "GIGACHAT_API_CORP"] | None = None
    name: str = Field(min_length=1, max_length=100)
    api_key: SecretStr = Field(min_length=8, max_length=1000)


class Rotate(Input):
    api_key: SecretStr = Field(min_length=8, max_length=1000)


class Target(Input):
    connection_id: str
    model: str = Field(min_length=1, max_length=512)
    family: Literal["responses", "interactions", "generateContent", "chatCompletions"] | None = None
    output_limit: int | None = Field(default=None, ge=16, le=128000)


class Alternate(Target):
    reasons: list[
        Literal[
            "rate_limit", "quota_exhausted", "model_unavailable", "permission", "schema_unsupported"
        ]
    ] = Field(min_length=1, max_length=5)


class Binding(Target):
    fallbacks: list[Alternate] = Field(default_factory=list, max_length=4)


class RoutingInput(Input):
    book_id: str | None = None
    project_id: str | None = None
    preset: Literal["openai", "gemini", "openai_gemini", "gemini_openai", "custom"]
    bindings: dict[str, Binding]
    disabled_specialists: list[str] = Field(default_factory=list, max_length=len(SPECIALISTS))


class Probe(Input):
    model: str
    operation: Literal["text", "structured", "stream", "embeddings"]
    family: Literal["responses", "interactions", "generateContent", "chatCompletions"] | None = None


def server_key(provider):
    key_name = provider.upper() + "_API_KEY"
    path = os.getenv(key_name + "_FILE")
    return Path(path).read_text().strip() if path else os.getenv(key_name, "").strip()


def adapter(c):
    if not c.enabled:
        raise HTTPException(409, "Подключение отключено")
    from .adapters import google_api_blocked
    if c.provider == "gemini" and google_api_blocked():
        raise HTTPException(409, "Google API отключён настройкой сервера")
    if c.managed:
        key = server_key(c.provider)
    else:
        key = decrypt(c)
    if not key:
        raise HTTPException(409, "Отсутствует ключ подключения")
    if c.provider == "gigachat":
        return GigaChatAdapter(key, c.gigachat_scope or "GIGACHAT_API_PERS")
    if c.provider == "deepseek":
        return DeepSeekAdapter(key)
    if c.provider == "ollama":
        return OllamaAdapter(key)
    return (OpenAIAdapter if c.provider == "openai" else GeminiAdapter)(key)


def connection(db, id, lock=False):
    c = (
        db.scalar(select(Connection).where(Connection.id == id).with_for_update())
        if lock
        else db.get(Connection, id)
    )
    if not c:
        raise HTTPException(404, "Подключение не найдено")
    return c


def configured():
    with SessionLocal.begin() as db:
        # Do not let startup create a managed connection while a protected
        # disclosure is in flight. Startup must remain available when the
        # guard is busy, so defer creation instead of waiting or failing.
        if db.get_bind().dialect.name == 'postgresql' and not try_lock_model_configuration(db):
            return
        for provider in ("openai", "gemini"):
            if server_key(provider) and not db.scalar(
                select(Connection.id).where(Connection.managed, Connection.provider == provider)
            ):
                db.add(
                    Connection(
                        id="env-" + provider,
                        provider=provider,
                        name=provider.capitalize(),
                        managed=True,
                    )
                )


def summary(c):
    return dict(
        id=c.id,
        provider=c.provider,
        gigachat_scope=c.gigachat_scope,
        name=c.name,
        status=c.status if c.enabled else "disabled",
        enabled=c.enabled,
        last_success_at=c.last_success or None,
        last_attempt_at=c.last_attempt or None,
        error=c.error,
        managed=c.managed,
        key_hint=key_hint(c),
    )


@router.get("/providers")
def providers(db: Session = Depends(get_db)):
    return {"items": [summary(c) for c in db.scalars(select(Connection).order_by(Connection.name))]}


@router.post("/providers", status_code=201)
def connect(data: Connect, db: Session = Depends(get_db)):
    lock_model_configuration(db)
    if data.gigachat_scope and data.provider != "gigachat":
        raise HTTPException(422, "Область доступа применима только к GigaChat")
    c = Connection(id=uid(), provider=data.provider, name=data.name, generation=1,
                   gigachat_scope=(data.gigachat_scope or "GIGACHAT_API_PERS") if data.provider == "gigachat" else None)
    c.secret = encrypt(c, data.api_key.get_secret_value())
    db.add(c)
    db.commit()
    return summary(c)


@router.post("/providers/{id}/rotate")
def rotate(id: str, data: Rotate, db: Session = Depends(get_db)):
    lock_model_configuration(db)
    c = connection(db, id, True)
    if c.managed:
        raise HTTPException(409, "Ключ задан на сервере")
    c.generation += 1
    c.secret = encrypt(c, data.api_key.get_secret_value())
    c.enabled = True
    c.status, c.due, c.error = "pending", 0, None
    for m in db.scalars(select(Catalog).where(Catalog.connection_id == id)):
        m.state = "stale"
    db.commit()
    return summary(c)


@router.post("/providers/{id}/disable")
def disable(id: str, db: Session = Depends(get_db)):
    lock_model_configuration(db)
    c = connection(db, id, True)
    c.enabled = False
    c.generation += 1
    c.secret = ""
    db.commit()
    return summary(c)


@router.post("/providers/{id}/sync", status_code=202)
def schedule(id: str, db: Session = Depends(get_db)):
    c = connection(db, id, True)
    if not c.enabled:
        raise HTTPException(409, "Подключение отключено")
    if c.status not in {"pending", "syncing"}:
        if now() - c.last_attempt < 60:
            raise HTTPException(429, "Повторите через минуту", headers={"Retry-After": "60"})
        c.status, c.due = "pending", 0
    db.commit()
    return summary(c)


def sync_one(id):
    with SessionLocal.begin() as db:
        c = connection(db, id, True)
        if not c.enabled or c.due > now():
            return
        c.last_attempt = stamp = now()
        generation = c.generation
        c.status, c.due = "syncing", now() + 600
    api = None
    try:
        api = adapter(c)
        rows = {row[0]: row for row in api.list_models()}
        if len(rows) > 50000:
            raise RuntimeError("catalog_limit")
        failure = None
    except Exception as exc:
        failure = normalize_error(exc)
    finally:
        if api:
            api.close()
    with SessionLocal.begin() as db:
        lock_model_configuration(db)
        c = connection(db, id, True)
        if c.generation != generation or c.last_attempt != stamp or not c.enabled:
            return
        if failure:
            c.status, c.error, c.due = "error", failure, now() + 900
            return
        existing = {
            m.model: m for m in db.scalars(select(Catalog).where(Catalog.connection_id == id))
        }
        for name, (_, label, raw, methods, il, ol) in rows.items():
            entry = existing.pop(name, None) or Catalog(connection_id=id, model=name)
            entry.name, entry.raw = label, raw
            if methods or not entry.methods or c.provider != "ollama":
                entry.methods = methods
            if il is not None or c.provider != "ollama":
                entry.input_limit = il
            if ol is not None or c.provider != "ollama":
                entry.output_limit = ol
            entry.last_seen, entry.state, entry.missing_since = now(), "available", 0
            db.add(entry)
        for entry in existing.values():
            if not entry.missing_since:
                entry.missing_since, entry.state = now(), "not_listed"
            elif now() - entry.missing_since >= 900:
                entry.state = "missing_from_catalog"
        c.last_success, c.due = now(), now() + 21600 + secrets.randbelow(601) - 300
        c.status, c.error = "ready", None if rows else "empty_catalog"


@router.get("/providers/{id}/models")
def models(
    id: str,
    limit: int = Query(200, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    c = connection(db, id, True)
    if c.enabled and now() - c.last_success > 900 and c.status == "ready":
        try:
            c.status, c.due = "pending", 0
            db.commit()
        except SQLAlchemyError:
            # A read-only model list must not 500 when a project source fence
            # temporarily guards configuration writes; return the cached catalog.
            db.rollback()
            c = connection(db, id, True)
    items = list(
        db.scalars(
            select(Catalog)
            .where(Catalog.connection_id == id)
            .order_by(Catalog.model)
            .offset(offset)
            .limit(limit + 1)
        )
    )
    return {
        **summary(c),
        "items": [
            dict(
                id=m.model,
                name=m.name,
                state=m.state,
                methods=m.methods,
                first_seen=m.first_seen,
                last_seen=m.last_seen,
                input_limit=m.input_limit,
                output_limit=m.output_limit,
                probes=m.probes,
                compatibility=compatibility(c.provider, m.methods, m.raw),
            )
            for m in items[:limit]
        ],
        "next_cursor": offset + limit if len(items) > limit else None,
        "is_stale": now() - c.last_success > 21600,
    }


def get_binding(db, b):
    c = connection(db, b["connection_id"])
    m = db.get(Catalog, (c.id, b["model"]))
    if not c.enabled or not m or m.state != "available":
        raise HTTPException(409, "Модель недоступна в каталоге подключения")
    supported = {
        "openai": ("responses",),
        "gemini": ("interactions", "generateContent"),
        "gigachat": ("chatCompletions",),
        "deepseek": ("chatCompletions",),
        "ollama": ("chatCompletions",),
    }.get(c.provider, ())
    family = b.get("family") or next(iter(supported), None)
    if family not in supported:
        raise HTTPException(422, "Семейство API несовместимо с подключением")
    return c, m, family


def require_operation(conn, model, family, role, operation=None):
    desired = operation or (
        "stream"
        if role == "writer"
        else "embeddings"
        if role == "embeddings"
        else "structured"
        if role in {*REVIEWERS, *SPECIALISTS, "extractor", "architect", "editor", "regression_reviewer"}
        else "text"
    )
    assessment = compatibility(conn.provider, model.methods, model.raw)[category(desired)]
    if assessment["state"] == "unsupported":
        raise HTTPException(409, assessment["reason"])
    probe = model.probes.get(f"{family}/{desired}", {})
    if probe.get("result") != "supported" or probe.get("generation", 1) != conn.generation:
        raise HTTPException(
            409,
            f"Для роли {role} выполните проверку модели в разделе подключений: {family} / {desired}",
        )


@router.get("/routing/readiness")
def readiness(
    project_id: str | None = None, book_id: str | None = None, db: Session = Depends(get_db)
):
    profile = effective(db, project_id, book_id)
    rows = []
    for role in ROLES:
        binding = profile["bindings"].get(role)
        if role in SPECIALISTS and not binding:
            continue
        if role == "regression_reviewer" and not binding:
            binding = profile["bindings"].get("style_reviewer")
        if not binding:
            rows.append({"role": role, "ready": False, "reason": "Модель не назначена"})
            continue
        try:
            c, m, family = get_binding(db, binding)
            require_operation(c, m, family, role)
        except HTTPException as error:
            rows.append({"role": role, "ready": False, "reason": str(error.detail)})
        else:
            rows.append(
                {
                    "role": role,
                    "ready": True,
                    "model": m.model,
                    "provider": c.provider,
                    "family": family,
                }
            )
    return {"roles": rows, "sources": profile["sources"]}


@router.post("/providers/{id}/probe")
def probe(id: str, data: Probe, db: Session = Depends(get_db)):
    import json

    c, m, family = get_binding(db, dict(connection_id=id, **data.model_dump()))
    assessment = compatibility(c.provider, m.methods, m.raw)[category(data.operation)]
    if assessment["state"] == "unsupported":
        raise HTTPException(409, assessment["reason"])
    generation = c.generation
    needs_ollama_details = c.provider == "ollama" and m.input_limit is None
    probed_methods, probed_context = [], None
    api = adapter(c)
    db.commit()
    try:
        from .permits import permit

        with permit():
            if data.operation == "embeddings":
                api.embed(m.model, "Литературная проба")
            else:
                schema = (
                    {
                        "type": "object",
                        "properties": {"ok": {"type": "boolean"}},
                        "required": ["ok"],
                        "additionalProperties": False,
                    }
                    if data.operation == "structured"
                    else None
                )
                result = api.generate(
                    m.model,
                    family,
                    "Ответьте кратко.",
                    'Подтвердите готовность единственным объектом {"ok":true}.' if schema and c.provider == "ollama" else "Подтвердите готовность.",
                    min(4096, m.output_limit or 4096) if c.provider in {"deepseek", "ollama"} else (256 if schema else 128),
                    schema,
                    data.operation == "stream",
                )
                if schema:
                    obj = json.loads(result.text)
                    if not isinstance(obj, dict) or set(obj) != {"ok"} or obj["ok"] is not True:
                        raise ProviderError("invalid_structured_output")
        status = "supported"
        if needs_ollama_details and hasattr(api, "model_details"):
            try:
                probed_methods, probed_context = api.model_details(m.model)
            except Exception:
                probed_methods, probed_context = [], None
    except Exception as exc:
        status = normalize_error(exc)
    finally:
        api.close()
    db.expire_all()
    lock_model_configuration(db)
    c = connection(db, id, True)
    m = db.get(Catalog, (id, data.model))
    if c.generation != generation:
        raise HTTPException(409, "Ключ изменился в ходе проверки")
    from .capabilities import add, observe

    if status == "supported" and data.operation != "embeddings":
        observe(db, id, data.model, family, result.model)
    if status == "supported" and probed_context is not None and m.input_limit is None:
        m.input_limit = probed_context
    if status == "supported" and probed_methods and not m.methods:
        m.methods = probed_methods
    add(db, id, data.model, family, "probe", {data.operation: status}, "Результат пробного запроса")
    m.probes = {
        **m.probes,
        f"{family}/{data.operation}": {"result": status, "generation": generation, "at": now()},
    }
    db.commit()
    return {"result": status, "qualification": "unverified"}


def effective(db, scope=None, book_id=None, *, include_disabled=False):
    if scope:
        from .literature import project

        project(db, scope)
    if book_id:
        if not scope:
            raise HTTPException(422, "Укажите проект книги")
        from .literature import book

        book(db, scope, book_id)

    def latest(key):
        return db.scalar(
            select(Profile).where(Profile.scope == key).order_by(Profile.id.desc()).limit(1)
        )

    base = latest("workspace")
    override = latest(scope) if scope else None
    book_profile = latest("book:" + book_id) if book_id else None
    item = book_profile or override or base
    sources = {}
    bindings = {}
    for level, profile in (("workspace", base), ("series", override), ("book", book_profile)):
        if not profile:
            continue
        for role, binding in profile.bindings.items():
            if level == "book" and role in SPECIALISTS and binding is None:
                bindings.pop(role, None)
                sources.pop(role, None)
            else:
                bindings[role] = binding
                sources[role] = level
    result = {
        "version": item.id if item else None,
        "preset": item.preset if item else "custom",
        "sources": sources,
        "bindings": bindings,
        "roles": ROLES,
        "presets": PRESETS,
    }
    if include_disabled and book_profile:
        result["disabled_specialists"] = [role for role in SPECIALISTS
                                          if role in book_profile.bindings and book_profile.bindings[role] is None]
    return result


@router.get("/routing")
def routing(
    project_id: str | None = None, book_id: str | None = None, db: Session = Depends(get_db)
):
    return effective(db, project_id, book_id, include_disabled=True)


@router.put("/routing")
def set_routing(data: RoutingInput, db: Session = Depends(get_db)):
    lock_model_configuration(db)
    if data.project_id:
        from .literature import project

        project(db, data.project_id, lock=True)
    effective(db, data.project_id, data.book_id)
    validate_roles(db, data)
    db.add(
        Profile(
            scope=("book:" + data.book_id) if data.book_id else (data.project_id or "workspace"),
            preset=data.preset,
            bindings={**{k: v.model_dump() for k, v in data.bindings.items()},
                      **dict.fromkeys(data.disabled_specialists)},
        )
    )
    db.commit()
    return effective(db, data.project_id, data.book_id, include_disabled=True)


def validate_roles(db, data):
    if set(data.bindings) - set(ROLES):
        raise HTTPException(422, "Неизвестная роль")
    disabled = set(data.disabled_specialists)
    if disabled and (not data.book_id or disabled - set(SPECIALISTS) or disabled.intersection(data.bindings)):
        raise HTTPException(422, "Для книги можно отключить только дополнительные роли без собственного назначения")
    for role, bind in data.bindings.items():
        c, _, _ = get_binding(db, bind.model_dump())
        seen = {(bind.connection_id, bind.model, bind.family)}
        for fallback in bind.fallbacks:
            alt, _, _ = get_binding(db, fallback.model_dump())
            key = (fallback.connection_id, fallback.model, fallback.family)
            if key in seen:
                raise HTTPException(422, "Резервная модель повторяется")
            seen.add(key)
            if (
                data.preset in {"openai_gemini", "gemini_openai"}
                and role in (*REVIEWERS, *SPECIALISTS, "writer", "editor", "regression_reviewer")
                and alt.provider != c.provider
            ):
                raise HTTPException(422, "Резервный маршрут нарушает независимость проверки")
        if data.preset != "custom" and role != "embeddings":
            pair = data.preset.split("_")
            expected = pair[-1] if role in (*REVIEWERS, *SPECIALISTS, "extractor", "regression_reviewer") else pair[0]
            if c.provider != expected:
                raise HTTPException(422, "Подключение не соответствует выбранному профилю")
