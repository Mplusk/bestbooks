"""Bounded chapter campaigns; unfinished acceptance gates always stop progression."""

import hashlib
import json
from datetime import datetime
from typing import Literal
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, UniqueConstraint, select, text
from sqlalchemy.orm import Mapped, Session, load_only, mapped_column
from .db import Base, get_db
from .literature import Scene, book, now, project, uid
from . import jobs
from . import auto_fact_state_origin

router = APIRouter(tags=["chapters", "campaigns"])


class Chapter(Base):
    __tablename__ = "literature_chapters"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    book_id: Mapped[str] = mapped_column(ForeignKey("literature_books.id"), index=True)
    title: Mapped[str] = mapped_column(String(300))
    order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ChapterScene(Base):
    __tablename__ = "literature_chapter_scenes"
    __table_args__ = (UniqueConstraint("scene_id"),)
    chapter_id: Mapped[str] = mapped_column(ForeignKey("literature_chapters.id"), primary_key=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"), primary_key=True)
    order: Mapped[int] = mapped_column(Integer, default=0)


class Campaign(Base):
    __tablename__ = "literature_campaigns"
    __table_args__ = (UniqueConstraint("project_id", "request_key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    chapter_id: Mapped[str] = mapped_column(ForeignKey("literature_chapters.id"), index=True)
    branch_id: Mapped[str | None] = mapped_column(
        ForeignKey("literature_branches.id"), nullable=True
    )
    audit_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    request_key: Mapped[str] = mapped_column(String(128))
    body_hash: Mapped[str] = mapped_column(String(64))
    scene_ids: Mapped[list] = mapped_column(JSON)
    kind: Mapped[str] = mapped_column(String(16))
    instructions: Mapped[str] = mapped_column(String(8000), default="")
    config_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    cursor: Mapped[int] = mapped_column(Integer, default=0)
    job_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class ChapterInput(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    order: int = 0


class SceneInput(BaseModel):
    scene_id: str
    order: int = 0


class ChapterAcceptInput(BaseModel):
    branch_id: str
    expected_canon_head_id: str | None
    expected_revisions: dict[str, str]
    audit_id: str
    validation_ids: dict[str, str]


# Batch drafts remain isolated from acceptance and require qualified,
# independent model routes and locked evidence for every step.
BATCH_DRAFT_AVAILABLE = True


class CampaignInput(BaseModel):
    project_id: str
    chapter_id: str
    branch_id: str | None = None
    scene_ids: list[str] = Field(min_length=1, max_length=20)
    kind: Literal["write", "review"] = "write"
    instructions: str = Field(default="", max_length=8000)
    workflow_mode: Literal["guided", "semi_auto", "batch_draft"] | None = None


def chapter(db, project_id, chapter_id):
    obj = db.get(Chapter, chapter_id)
    if obj is None or obj.project_id != project_id:
        raise HTTPException(404, "Глава не найдена")
    return obj


def _lock_campaign_configuration(db):
    """Never wait for configuration after locking campaign/project rows."""
    if db.get_bind().dialect.name == 'postgresql' and not db.scalar(
        text('SELECT pg_try_advisory_xact_lock(:key)'), {'key': 18695673560544068}
    ):
        raise HTTPException(409, 'Настройки моделей изменяются; повторите позже')


def _campaign_route_snapshot(db, project_id, book_id):
    """Capture the effective book route and public credential generations."""
    from . import providers
    if any(isinstance(item,(providers.Profile,providers.Connection))
           for collection in (db.dirty,db.new,db.deleted) for item in collection):
        raise HTTPException(409,'Маршрут или подключение модели изменяются')
    # SessionLocal may retain a clean but stale Profile object across commits.
    # Refresh the currently selected revisions before effective() uses them;
    # never silently fall back to an older row when a PostgreSQL lock is busy.
    with db.no_autoflush:
        for scope in ('workspace',project_id,'book:'+book_id):
            profile_id=db.scalar(select(providers.Profile.id).where(providers.Profile.scope==scope)
                                 .order_by(providers.Profile.id.desc()).limit(1))
            if profile_id is None: continue
            query=select(providers.Profile).where(providers.Profile.id==profile_id).execution_options(populate_existing=True)
            if db.get_bind().dialect.name == 'postgresql': query=query.with_for_update(skip_locked=True)
            if not db.scalar(query): raise HTTPException(409,'Маршрут моделей изменяется')
    route=providers.effective(db,project_id,book_id)
    bindings=route.get('bindings')
    if not isinstance(bindings,dict):
        raise HTTPException(409,'Маршрут моделей повреждён')
    ids=set()
    for binding in bindings.values():
        if not isinstance(binding,dict) or not isinstance(binding.get('fallbacks',[]),list):
            raise HTTPException(409,'Маршрут моделей повреждён')
        for target in [binding,*binding.get('fallbacks',[])]:
            if not isinstance(target,dict) or not isinstance(target.get('connection_id'),str):
                raise HTTPException(409,'Маршрут моделей повреждён')
            ids.add(target['connection_id'])
    connections={}
    for connection_id in sorted(ids):
        query=select(providers.Connection).where(providers.Connection.id==connection_id).execution_options(populate_existing=True)
        if db.get_bind().dialect.name == 'postgresql': query=query.with_for_update(skip_locked=True)
        connection=db.scalar(query)
        if not connection:
            raise HTTPException(409,'Подключение модели недоступно или изменяется')
        # An environment key can be changed outside the application without
        # updating generation; do not pretend its identity is frozen.
        if connection.managed:
            raise HTTPException(409,'Для кампании используйте подключение с ключом, сохранённым в настройках')
        connections[connection_id]={'provider':connection.provider,'generation':connection.generation,
                                    'enabled':connection.enabled,'managed':connection.managed}
    return {'method':'campaign-book-routing-v1','book_id':book_id,
            'route':{key:route.get(key) for key in ('version','preset','sources','bindings')},
            'connections':connections}


def _require_campaign_route(db, obj):
    frozen=obj.config_snapshot.get('book_routing') if isinstance(obj.config_snapshot,dict) else None
    if not isinstance(frozen,dict) or frozen.get('method')!='campaign-book-routing-v1':
        raise HTTPException(409,'У кампании нет снимка настроек книги; создайте новую кампанию')
    _lock_campaign_configuration(db)
    book_id=chapter(db,obj.project_id,obj.chapter_id).book_id
    if frozen!=_campaign_route_snapshot(db,obj.project_id,book_id):
        raise HTTPException(409,'Маршрут книги или подключение модели изменились; создайте новую кампанию')


def _scene_pipeline_policy(mode, kind, branch_id):
    from . import scene_branch_contract, scene_resume, scene_stage_evidence, specialist_source_guard

    if branch_id and kind == 'write' and mode in {'guided', 'semi_auto', 'batch_draft'}:
        return 'guarded_branch' if scene_branch_contract.ENABLED else 'legacy'
    if not branch_id and mode == 'guided' and kind in {'review', 'write'}:
        if scene_stage_evidence.ENABLED and specialist_source_guard.ENABLED and scene_resume.ENABLED:
            return 'guarded_main'
    return 'legacy'


def _selected_scene_pipeline(obj):
    snapshot = obj.config_snapshot
    mode = snapshot.get('campaign_workflow_mode')
    policy = snapshot.get('scene_pipeline_policy', 'legacy')
    if policy == 'legacy':
        return None
    if policy not in {'guarded_main', 'guarded_branch'} or policy != _scene_pipeline_policy(mode, obj.kind, obj.branch_id):
        raise HTTPException(409, 'Настройка конвейера кампании изменилась. Возобновление остановлено до проверки настроек.')
    return policy


def _require_campaign_run_route(obj, run):
    """Match stored Run routing to the frozen book route, including fallbacks."""
    frozen = obj.config_snapshot.get('book_routing', {})
    expected, connections = frozen.get('route', {}), frozen.get('connections', {})
    actual = run.routing if isinstance(run.routing, dict) else {}
    snapshot = obj.config_snapshot
    if 'scene_pipeline_policy' in snapshot:
        from .scene_pipeline_intent import METHOD
        policy = _selected_scene_pipeline(obj)
        if (actual.get('scene_pipeline') != (METHOD if policy else None)
            or bool(actual.get('scene_branch_pipeline')) != (policy == 'guarded_branch')):
            raise HTTPException(409, 'Конвейер задачи не совпадает с режимом кампании')
    expected_bindings, actual_bindings = expected.get('bindings'), actual.get('bindings')
    error = 'Маршрут запуска не совпадает со снимком кампании'
    if (not isinstance(expected_bindings, dict) or not isinstance(actual_bindings, dict)
        or any(actual.get(key) != expected.get(key) for key in ('version', 'preset', 'sources'))
        or actual.get('run_override')):
        raise HTTPException(409, error)
    defaults = {'openai': 'responses', 'gemini': 'interactions', 'gigachat': 'chatCompletions',
                'deepseek': 'chatCompletions', 'ollama': 'chatCompletions'}

    def target_matches(before, after):
        if not isinstance(before, dict) or not isinstance(after, dict):
            return False
        conn = connections.get(before.get('connection_id'), {})
        family = before.get('family')
        resolved = family or defaults.get(conn.get('provider'))
        return (all(before.get(k) == after.get(k) for k in ('connection_id', 'model', 'output_limit', 'reasons'))
                and after.get('family') in (family, resolved)
                and ('provider' not in after or after['provider'] == conn.get('provider'))
                and ('credential_generation' not in after or after['credential_generation'] == conn.get('generation')))

    def binding_matches(before, after):
        if not target_matches(before, after):
            return False
        old, new = before.get('fallbacks', []), after.get('fallbacks', [])
        return (isinstance(old, list) and isinstance(new, list) and len(old) == len(new)
                and all(target_matches(a, b) for a, b in zip(old, new)))

    if any(not binding_matches(binding, actual_bindings.get(role))
           for role, binding in expected_bindings.items()):
        raise HTTPException(409, error)
    # Runtime aliases must resolve to a configured role, including fallbacks.
    derived = {'quality', 'quality_verifier', 'regression_previous', 'regression_original'}
    for role, binding in actual_bindings.items():
        if role not in expected_bindings and (role not in derived or not any(
            binding_matches(original, binding) for original in expected_bindings.values()
        )):
            raise HTTPException(409, error)


def chapter_json(db, obj):
    links = db.scalars(
        select(ChapterScene)
        .where(ChapterScene.chapter_id == obj.id)
        .order_by(ChapterScene.order, ChapterScene.scene_id)
    ).all()
    return {
        "id": obj.id,
        "project_id": obj.project_id,
        "book_id": obj.book_id,
        "title": obj.title,
        "order": obj.order,
        "scene_ids": [link.scene_id for link in links],
        "created_at": obj.created_at,
    }


_STYLE_CONFIRMATION_WAIT = 'Ожидается независимое подтверждение проверки стиля'
_RUN_NOT_LOADED = object()
_SAFE_PROJECTED_REASONS = {
    _STYLE_CONFIRMATION_WAIT,
    'Неполная проверка критериев или замечаний',
    'Проверяющий не объяснил замечание или не указал действие либо недостающие данные',
}


def _display_run_columns():
    # Avoid loading full model responses and preview text for campaign cards.
    return load_only(jobs.Run.id, jobs.Run.project_id, jobs.Run.scene_id, jobs.Run.kind,
                     jobs.Run.source, jobs.Run.status, jobs.Run.error, raiseload=True)


def _display_reason(obj, run):
    """Project a linked task's newer state without changing the campaign."""
    if (obj.status != 'paused_review' or obj.reason != _STYLE_CONFIRMATION_WAIT
        or not run or run.id != obj.job_id or run.project_id != obj.project_id
        or run.kind != obj.kind or not isinstance(obj.scene_ids, list) or type(obj.cursor) is not int
        or obj.cursor < 0 or obj.cursor >= len(obj.scene_ids) or run.scene_id != obj.scene_ids[obj.cursor]
        or not isinstance(run.source, dict) or run.source.get('branch_id') != obj.branch_id):
        return obj.reason
    if run.status == 'paused_review':
        return (run.error if run.error in _SAFE_PROJECTED_REASONS
                else 'Связанная задача ожидает проверки. Откройте её результат.')
    if run.status in {'queued', 'running', 'waiting_retry', 'waiting_disclosure'}:
        return 'Связанная задача продолжает работу. Откройте её, чтобы увидеть текущий этап.'
    if run.status == 'succeeded':
        return 'Связанная задача завершена. Проверьте сцену перед переходом к следующей.'
    if run.status == 'unknown_remote_outcome':
        return 'Исход запроса связанной задачи неизвестен; автоматический повтор запрещён.'
    if run.status in {'paused_provider', 'paused_stale', 'paused_user', 'failed', 'cancelled'}:
        return 'Связанная задача остановлена. Откройте её, чтобы узнать причину.'
    return obj.reason


def show(obj, related_run=_RUN_NOT_LOADED):
    warnings = []
    snapshot = obj.config_snapshot if isinstance(obj.config_snapshot, dict) else {}
    warning_state = None
    if snapshot.get("campaign_workflow_mode") == "batch_draft":
        from sqlalchemy.orm import object_session
        from .batch_draft_guard import warning_snapshot
        db = object_session(obj)
        warnings, valid = warning_snapshot(db, obj) if db is not None else ([], False)
        warning_state = "recorded" if valid else "unavailable"
    if related_run is _RUN_NOT_LOADED:
        from sqlalchemy.orm import object_session
        db = object_session(obj)
        related_run = (db.scalar(select(jobs.Run).options(_display_run_columns()).where(
            jobs.Run.id == obj.job_id, jobs.Run.project_id == obj.project_id)) if db is not None and obj.job_id
                       and obj.status == 'paused_review' and obj.reason == _STYLE_CONFIRMATION_WAIT else None)
    return {
        "id": obj.id,
        "project_id": obj.project_id,
        "chapter_id": obj.chapter_id,
        "scene_ids": obj.scene_ids,
        "branch_id": obj.branch_id,
        "audit_id": obj.audit_id,
        "kind": obj.kind,
        "cursor": obj.cursor,
        "job_id": obj.job_id,
        "status": obj.status,
        "config_snapshot": obj.config_snapshot,
        "workflow_mode": obj.config_snapshot.get("campaign_workflow_mode") if isinstance(obj.config_snapshot, dict) else None,
        "batch_context_required": (snapshot.get('batch_context_required')
                                   if type(snapshot.get('batch_context_required')) is bool else None),
        "soft_warnings": warnings,
        "soft_warnings_state": warning_state,
        "reason": _display_reason(obj, related_run),
        "created_at": obj.created_at,
    }


@router.get("/projects/{project_id}/books/{book_id}/chapters")
def list_chapters(project_id: str, book_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    book(db, project_id, book_id)
    return [
        chapter_json(db, x)
        for x in db.scalars(
            select(Chapter)
            .where(Chapter.project_id == project_id, Chapter.book_id == book_id)
            .order_by(Chapter.order, Chapter.id)
        ).all()
    ]


@router.post("/projects/{project_id}/books/{book_id}/chapters", status_code=201)
def create_chapter(
    project_id: str, book_id: str, body: ChapterInput, db: Session = Depends(get_db)
):
    project(db, project_id, True)
    book(db, project_id, book_id)
    obj = Chapter(project_id=project_id, book_id=book_id, **body.model_dump())
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return chapter_json(db, obj)


@router.patch("/projects/{project_id}/chapters/{chapter_id}")
def update_chapter(
    project_id: str, chapter_id: str, body: ChapterInput, db: Session = Depends(get_db)
):
    project(db, project_id, True)
    obj = chapter(db, project_id, chapter_id)
    obj.title, obj.order = body.title, body.order
    db.commit()
    return chapter_json(db, obj)


@router.post("/projects/{project_id}/chapters/{chapter_id}/scenes", status_code=201)
def attach_scene(project_id: str, chapter_id: str, body: SceneInput, db: Session = Depends(get_db)):
    project(db, project_id, True)
    obj = chapter(db, project_id, chapter_id)
    target = db.get(Scene, body.scene_id)
    if target is None or target.project_id != project_id or target.book_id != obj.book_id:
        raise HTTPException(404, "Сцена этой книги не найдена")
    existing = db.scalar(select(ChapterScene).where(ChapterScene.scene_id == body.scene_id))
    if existing:
        raise HTTPException(409, "Сцена уже находится в главе")
    db.add(ChapterScene(chapter_id=chapter_id, scene_id=body.scene_id, order=body.order))
    from sqlalchemy.exc import IntegrityError

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Сцена уже находится в главе")
    return chapter_json(db, obj)


@router.delete("/projects/{project_id}/chapters/{chapter_id}/scenes/{scene_id}")
def detach_scene(project_id: str, chapter_id: str, scene_id: str, db: Session = Depends(get_db)):
    project(db, project_id, True)
    obj = chapter(db, project_id, chapter_id)
    link = db.get(ChapterScene, (chapter_id, scene_id))
    if not link:
        raise HTTPException(404, "Сцена не найдена в главе")
    db.delete(link)
    db.commit()
    return chapter_json(db, obj)


@router.delete("/projects/{project_id}/chapters/{chapter_id}")
def delete_chapter(project_id: str, chapter_id: str, db: Session = Depends(get_db)):
    project(db, project_id, True)
    obj = chapter(db, project_id, chapter_id)
    if db.scalar(
        select(ChapterScene.scene_id).where(ChapterScene.chapter_id == chapter_id).limit(1)
    ) or db.scalar(select(Campaign.id).where(Campaign.chapter_id == chapter_id).limit(1)):
        raise HTTPException(409, "Удалить можно только пустую главу без запусков")
    db.delete(obj)
    db.commit()
    return {"ok": True}


@router.post("/projects/{project_id}/chapters/{chapter_id}/audit")
def audit_chapter(project_id: str, chapter_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    obj = chapter(db, project_id, chapter_id)
    links = chapter_json(db, obj)["scene_ids"]
    scenes = [db.get(Scene, sid) for sid in links]
    unaccepted = [
        s.id for s in scenes if s and (not s.revision_id or s.accepted_revision_id != s.revision_id)
    ]
    return {
        "status": "INCONCLUSIVE",
        "scene_count": len(scenes),
        "unaccepted_scene_ids": unaccepted,
        "not_run": [
            "стыки",
            "повторения",
            "темп",
            "раскрытия",
            "итоговые состояния",
            "контракт плана",
        ],
        "reason": "Содержательный аудит главы ещё не выполнен; глава не готова к выпуску.",
    }


@router.post("/projects/{project_id}/chapters/{chapter_id}/accept")
def accept_chapter(
    project_id: str, chapter_id: str, body: ChapterAcceptInput, db: Session = Depends(get_db)
):
    result = accept_chapter_atomic(project_id, chapter_id, body, db)
    db.commit()
    return result


def accept_chapter_atomic(project_id: str, chapter_id: str, body: ChapterAcceptInput, db: Session, *, automatic_consensus=False):
    """Validate the frozen chapter and promote all scene heads in one transaction."""
    locked_book_id = None
    if automatic_consensus:
        from .providers import lock_model_configuration, lock_profile_catalog
        lock_model_configuration(db)
        # A long-lived dispatcher session can retain previous identities.
        # Preserve its pending work, then reload before choosing the profile.
        db.flush()
        db.expire_all()
        locked_book_id = chapter(db, project_id, chapter_id).book_id
        lock_profile_catalog(db, project_id, locked_book_id)
    from .branches import Branch, BranchHead, CanonCommit, get_branch
    from .chapter_audits import ChapterAudit, build_manifest
    from .literature import Fact, Validation, manifest_hash

    project(db, project_id, True)
    if automatic_consensus:
        # Project is now locked. Flush before expiring so pending caller data
        # is not silently discarded, then rebuild all source identities.
        db.flush()
        db.expire_all()
        project(db, project_id, True)
    obj = chapter(db, project_id, chapter_id)
    if automatic_consensus and obj.book_id != locked_book_id:
        raise HTTPException(409, "Книга главы изменилась; повторите проверку")
    branch = get_branch(db, project_id, body.branch_id, True)
    if branch.is_main or not branch.parent_id:
        raise HTTPException(409, "Нужна рабочая ветка с зафиксированным родителем")
    parent = db.scalar(
        select(Branch)
        .where(Branch.id == branch.parent_id, Branch.project_id == project_id)
        .with_for_update()
    )
    if not parent or parent.archived or not parent.is_main:
        raise HTTPException(409, "Родительская ветка недоступна")
    if (
        parent.canon_head_id != branch.canon_head_id
        or parent.canon_head_id != body.expected_canon_head_id
    ):
        raise HTTPException(409, "Канон изменился после создания ветки")
    parent_heads = db.scalars(
        select(BranchHead).where(BranchHead.branch_id == parent.id).with_for_update()
    ).all()
    current = {
        h.scene_id: {
            "draft_revision_id": h.draft_revision_id,
            "accepted_revision_id": h.accepted_revision_id,
        }
        for h in parent_heads
    }
    if current != branch.parent_snapshot:
        raise HTTPException(409, "Родительский снимок изменился после создания ветки")
    ids = chapter_json(db, obj)["scene_ids"]
    if not ids or set(ids) != set(body.expected_revisions):
        raise HTTPException(409, "Состав главы изменился или ожидания неполны")
    if automatic_consensus:
        # Run workers can update results without Project. Project prevents new
        # scene runs; skip any busy row rather than waiting in reverse order.
        run_ids = set(db.scalars(select(jobs.Run.id).where(jobs.Run.project_id == project_id,
                            jobs.Run.scene_id.in_(ids))).all())
        locked_runs = db.scalars(select(jobs.Run).where(jobs.Run.id.in_(run_ids))
                            .with_for_update(skip_locked=True).execution_options(populate_existing=True)).all()
        if {run.id for run in locked_runs} != run_ids:
            raise HTTPException(409, "Проверка сцены изменяется; повторите позже")
    heads = db.scalars(
        select(BranchHead)
        .where(BranchHead.branch_id == branch.id, BranchHead.scene_id.in_(ids))
        .with_for_update()
    ).all()
    actual = {h.scene_id: h.draft_revision_id for h in heads}
    if actual != body.expected_revisions:
        raise HTTPException(409, "Версии сцен рабочей ветки изменились")
    audit = db.get(ChapterAudit, body.audit_id)
    if (
        not audit
        or audit.project_id != project_id
        or audit.chapter_id != chapter_id
        or audit.branch_id != branch.id
    ):
        raise HTTPException(404, "Аудит главы не найден")
    if (
        audit.status != "PASS"
        or not audit.report
        or audit.report.get("problems")
        or audit.report.get("manifest_sha256") != audit.manifest_sha256
    ):
        raise HTTPException(409, "Аудит главы не пройден")
    from .chapter_audits import verified_branch_audit
    if not verified_branch_audit(db, audit, obj.book_id):
        raise HTTPException(409, "Нужны две актуальные независимые проверки главы разными моделями")
    current_manifest = build_manifest(db, project_id, chapter_id, branch.id)
    if (
        manifest_hash(current_manifest) != audit.manifest_sha256
        or manifest_hash(audit.manifest) != audit.manifest_sha256
    ):
        raise HTTPException(409, "После аудита изменился снимок главы")
    if set(body.validation_ids) != set(ids):
        raise HTTPException(409, "Нужны проверки всех сцен главы")
    evidence = {item["scene_id"]: item for item in current_manifest["scenes"]}
    reports = {}
    facts_by_scene = {}
    previous_by_scene = {}
    assertions = []
    from .temporal_facts import assert_no_temporal_conflicts, fact_identity_factory

    comparison_key, dedup_key, _ = fact_identity_factory(db, project_id)

    for sid in ids:
        report = db.get(Validation, body.validation_ids[sid])
        source = evidence[sid]
        if (
            not report
            or report.project_id != project_id
            or report.scene_id != sid
            or report.revision_id != actual[sid]
        ):
            raise HTTPException(409, "Проверка сцены не соответствует снимку")
        c = report.coverage
        if (
            report.status != "PASS"
            or c.get("kind") != "final_validation"
            or c.get("not_run")
            or c.get("branch_id") != branch.id
            or c.get("base_canon_head_id") != parent.canon_head_id
            or c.get("source_manifest_hash") != source["source_hash"]
            or any(i.get("severity") in ("major", "blocker") for i in report.issues)
        ):
            raise HTTPException(409, "Проверка сцены устарела или не пройдена")
        from .lqe_independent import require_latest_for_acceptance
        require_latest_for_acceptance(db, project_id, sid, actual[sid], report.created_at, branch_id=branch.id)
        from .literature import require_current_scene_review_method
        require_current_scene_review_method(db, project_id, sid, report)
        allowed = set(c.get("canon_fact_ids", []))
        proposed = db.scalars(
            select(Fact).where(
                Fact.project_id == project_id,
                Fact.status == "proposal",
                Fact.source_revision_id == actual[sid],
                Fact.modality == "narrated_observation",
                Fact.id.in_(allowed),
            )
        ).all()
        if {f.id for f in proposed} != allowed:
            raise HTTPException(409, "Предложения канона требуют рассмотрения")
        scene_row = db.get(Scene, sid)
        previous = []
        if scene_row and scene_row.accepted_revision_id:
            from .canon_fact_link import require_no_active_carry
            require_no_active_carry(db, project_id, scene_row.accepted_revision_id)
        if (
            scene_row
            and scene_row.accepted_revision_id
            and scene_row.accepted_revision_id != actual[sid]
        ):
            previous = db.scalars(
                select(Fact).where(
                    Fact.project_id == project_id,
                    Fact.status == "accepted",
                    Fact.source_revision_id == scene_row.accepted_revision_id,
                )
            ).all()
            if any(comparison_key(f) not in {comparison_key(x) for x in proposed} for f in previous):
                raise HTTPException(
                    409,
                    "Изменённые или удалённые факты принятой сцены требуют отдельного изменения канона",
                )
        assertions.extend(proposed)
        assert_no_temporal_conflicts(db, project_id, assertions)
        reports[sid] = report
        facts_by_scene[sid] = proposed
        previous_by_scene[sid] = previous
    parent_by_id = {h.scene_id: h for h in parent_heads}
    from .assertion_anchors import block_anchored_acceptance
    from .extraction_decisions import block_decision_acceptance

    for sid in ids:
        block_anchored_acceptance(db, project_id, sid, actual[sid])
        block_decision_acceptance(db, project_id, sid, actual[sid])
    # A branch merge must not replace previously accepted canon merely because
    # a new extraction happens to match.  Check every scene before touching
    # any head, so a multi-scene chapter is kept atomic.
    if any(previous_by_scene[sid] for sid in ids):
        raise HTTPException(409, "Принятые факты сохранены: перенос доказательств на новую ревизию пока не подтверждён")
    if automatic_consensus:
        # All checks run while the project, branches and heads are locked and
        # before the first change to accepted facts or scene heads.
        from .automatic_consensus import require_consensus
        try:
            require_consensus(db, project_id, branch.id, audit, ids, actual, reports,
                              facts_by_scene, previous_by_scene, dedup_key)
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            raise HTTPException(409, "Автопринятие остановлено: повреждены доказательства фактов") from exc
    for sid in ids:
        source = db.get(Scene, sid)
        ph = parent_by_id.get(sid)
        bh = next(h for h in heads if h.scene_id == sid)
        if not source or not ph or source.revision_id != ph.draft_revision_id:
            raise HTTPException(409, "Основная версия сцены изменилась")
        source.revision_id = actual[sid]
        source.accepted_revision_id = actual[sid]
        ph.draft_revision_id = actual[sid]
        ph.accepted_revision_id = actual[sid]
        bh.accepted_revision_id = actual[sid]
        unique = {}
        for fact in sorted(facts_by_scene[sid], key=lambda f: f.id):
            if dedup_key(fact) in unique:
                fact.status = "superseded"
            else:
                unique[dedup_key(fact)] = fact
                fact.status = "accepted"
        facts_by_scene[sid] = list(unique.values())
    db.flush()
    snapshot = {
        h.scene_id: {
            "draft_revision_id": h.draft_revision_id,
            "accepted_revision_id": h.accepted_revision_id,
        }
        for h in parent_heads
    }
    commit_ids = []
    from .fact_state_review import STATE_PREDICATES
    for sid in ids:
        commit = CanonCommit(
            id=uid(),
            project_id=project_id,
            branch_id=parent.id,
            parent_id=parent.canon_head_id,
            scene_id=sid,
            revision_id=actual[sid],
            validation_id=reports[sid].id,
            snapshot=snapshot,
            fact_ids=[f.id for f in facts_by_scene[sid]],
            auto_state_fact_ids=(([f.id for f in facts_by_scene[sid]
                                   if f.predicate.strip().casefold() in STATE_PREDICATES] or None)
                                 if automatic_consensus else None),
        )
        db.add(commit)
        # PostgreSQL enforces the origin -> canon commit FK immediately.
        # Flush the commit before creating its origin; both remain in this
        # transaction, so a failed origin still rolls the acceptance back.
        if automatic_consensus and commit.auto_state_fact_ids:
            db.flush()
        if automatic_consensus:
            for fact in facts_by_scene[sid]:
                if fact.predicate.strip().casefold() in STATE_PREDICATES:
                    auto_fact_state_origin.create(db,project_id,fact,commit,reports[sid],audit)
        parent.canon_head_id = commit.id
        commit_ids.append(commit.id)
    from .revalidation import enqueue_snapshot_change
    enqueue_snapshot_change(db, project_id, "commit:" + commit_ids[-1], "canon_commit")
    from .lqe_chapters import after_chapter
    literary = after_chapter(db, project_id, chapter_id) if parent.is_main else None
    return {
        "literary_review": literary,
        "chapter_id": chapter_id,
        "branch_id": branch.id,
        "scene_ids": ids,
        "canon_head_id": parent.canon_head_id,
        "commit_ids": commit_ids,
        "audit_id": audit.id,
    }


@router.post("/campaigns", status_code=202)
def create_campaign(
    body: CampaignInput,
    idempotency_key: str = Header(min_length=1, max_length=128),
    db: Session = Depends(get_db),
):
    project(db, body.project_id, True)
    chapter(db, body.project_id, body.chapter_id)
    payload = body.model_dump(exclude_none=True)
    # Omitted mode preserves the exact idempotency hash for existing clients.
    payload.setdefault("branch_id", None)
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    old = db.scalar(
        select(Campaign).where(
            Campaign.project_id == body.project_id, Campaign.request_key == idempotency_key
        )
    )
    if old:
        if old.body_hash != digest:
            raise HTTPException(409, "Ключ запроса уже использован для другой кампании")
        return show(old)
    if body.workflow_mode == "batch_draft" and not BATCH_DRAFT_AVAILABLE:
        raise HTTPException(409, "Пакетный черновик пока недоступен: не завершена проверка безопасности")
    if body.workflow_mode == "batch_draft" and (not body.branch_id or body.kind != "write"):
        raise HTTPException(409, "Пакетный черновик доступен только для написания в рабочей ветке")
    if body.workflow_mode == "semi_auto" and not body.branch_id:
        raise HTTPException(409, "Полуавтоматический режим доступен только в рабочей ветке")
    if len(set(body.scene_ids)) != len(body.scene_ids):
        raise HTTPException(422, "Повторяющиеся сцены недопустимы")
    linked = chapter_json(db, chapter(db, body.project_id, body.chapter_id))["scene_ids"]
    if any(s not in linked for s in body.scene_ids):
        raise HTTPException(422, "Все сцены должны входить в выбранную главу")
    if [s for s in linked if s in body.scene_ids] != body.scene_ids:
        raise HTTPException(422, "Сцены должны идти в порядке главы")
    indices = [linked.index(s) for s in body.scene_ids]
    if indices != list(range(indices[0], indices[0] + len(indices))):
        raise HTTPException(422, "Диапазон сцен должен быть непрерывным")
    if body.branch_id:
        from .branches import BranchHead, get_branch
        from .semantic import SceneScope

        branch = get_branch(db, body.project_id, body.branch_id, True)
        if branch.is_main or not branch.parent_id:
            raise HTTPException(409, "Выберите рабочую ветку")
        scopes = [db.get(SceneScope, sid) for sid in body.scene_ids]
        if any(not sc or sc.at is None or sc.reading_order is None for sc in scopes):
            raise HTTPException(409, "Для каждой сцены укажите время и порядок чтения")
        if any(
            scopes[i].reading_order >= scopes[i + 1].reading_order for i in range(len(scopes) - 1)
        ):
            raise HTTPException(409, "Порядок чтения сцен должен возрастать")
        if len({sc.layer for sc in scopes}) != 1:
            raise HTTPException(409, "Сцены кампании должны находиться в одном слое мира")
        if any(db.get(BranchHead, (branch.id, sid)) is None for sid in body.scene_ids):
            raise HTTPException(409, "Сцена отсутствует в снимке ветки")
        if body.workflow_mode == "batch_draft":
            from .literature import Revision
            for sid in body.scene_ids:
                head = db.get(BranchHead, (branch.id, sid))
                revision = db.get(Revision, head.draft_revision_id) if head.draft_revision_id else None
                if not revision or revision.text.strip() or head.accepted_revision_id == revision.id:
                    raise HTTPException(409, "Для пакетного черновика выберите пустые непринятые сцены")
    from .settings import snapshot
    from .providers import effective

    _lock_campaign_configuration(db)
    config = snapshot(db)
    book_id=chapter(db,body.project_id,body.chapter_id).book_id
    config["routing"] = effective(db, body.project_id, book_id)
    config['book_routing'] = _campaign_route_snapshot(db,body.project_id,book_id)
    if body.workflow_mode is not None:
        config["campaign_workflow_mode"] = body.workflow_mode
        config['scene_pipeline_policy'] = _scene_pipeline_policy(body.workflow_mode, body.kind, body.branch_id)
    if body.workflow_mode == "batch_draft":
        config["batch_pins"] = []
        # Freeze the context policy for the whole campaign. A restart with a
        # different environment must never silently downgrade later scenes.
        from . import batch_disclosure
        config['batch_context_required'] = bool(batch_disclosure.WORKER_AVAILABLE and batch_disclosure.CONTEXT_TRANSFER_AVAILABLE)
    policy = config["policies"]["values"]
    limits = config["limits"]["values"]
    if len(body.scene_ids) > limits["max_scenes"]:
        raise HTTPException(422, "Превышено настроенное ограничение сцен")
    if body.workflow_mode == "batch_draft" and config.get("scene_pipeline_policy") == "guarded_branch":
        # These are the same frozen prerequisites enforced by the dispatcher.
        # Reject an impossible campaign before returning 202, rather than
        # creating a job that is guaranteed to stop on its first tick.
        if policy.get("mode") not in {"assisted", "autopilot"}:
            raise HTTPException(409, "Для пакетного черновика выберите сопровождаемый режим или автопилот и подтвердите квалификацию моделей")
        if not config.get("batch_context_required"):
            raise HTTPException(409, "Защищённая передача контекста пакета отключена; запуск невозможен")
    if policy["mode"] == "manual" and len(body.scene_ids) > 1:
        raise HTTPException(409, "Ручной режим разрешает только одну сцену в кампании")
    # Campaigns do not span chapters: requiring an audit at every chapter end is
    # stricter than the configured maximum audit interval and cannot skip a gate.
    obj = Campaign(
        id=uid(), request_key=idempotency_key, body_hash=digest, config_snapshot=config,
        **{key: value for key, value in payload.items() if key != "workflow_mode"},
    )
    db.add(obj)
    from sqlalchemy.exc import IntegrityError

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        old = db.scalar(
            select(Campaign).where(
                Campaign.project_id == body.project_id, Campaign.request_key == idempotency_key
            )
        )
        if old and old.body_hash == digest:
            return show(old)
        raise HTTPException(409, "Ключ запроса уже использован для другой кампании")
    return show(obj)


@router.get("/campaigns")
def list_campaigns(project_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    campaigns = db.scalars(
        select(Campaign)
        .where(Campaign.project_id == project_id)
        .order_by(Campaign.created_at.desc())
    ).all()
    ids = {x.job_id for x in campaigns if x.job_id and x.status == 'paused_review'
           and x.reason == _STYLE_CONFIRMATION_WAIT}
    runs = {run.id: run for run in db.scalars(select(jobs.Run).options(_display_run_columns()).where(
        jobs.Run.project_id == project_id, jobs.Run.id.in_(ids))).all()} if ids else {}
    return [show(x, runs.get(x.job_id)) for x in campaigns]


@router.get("/campaigns/{campaign_id}")
def get_campaign(campaign_id: str, db: Session = Depends(get_db)):
    obj = db.get(Campaign, campaign_id)
    if not obj:
        raise HTTPException(404, "Кампания не найдена")
    return show(obj)


def advance_batch_step(db: Session, obj: Campaign, run: jobs.Run):
    """Record an already completed step once; never start another model call."""
    from .batch_draft_guard import completed_draft_pin
    if not BATCH_DRAFT_AVAILABLE or not obj.branch_id or obj.job_id != run.id:
        raise ValueError("Пакетный запуск недоступен или изменился")
    pin = completed_draft_pin(db, obj, run)
    obj.config_snapshot = {**obj.config_snapshot, "batch_pins": [*obj.config_snapshot["batch_pins"], pin]}
    obj.cursor += 1
    obj.job_id = None
    if obj.cursor < len(obj.scene_ids):
        obj.status, obj.reason = "queued", None
    else:
        obj.status = "needs_audit"
        obj.reason = "Независимые черновики готовы к рассмотрению. Проверьте связность и примите сцены перед аудитом главы."


@router.post("/campaigns/{campaign_id}/{action}")
def campaign_action(
    campaign_id: str, action: Literal["pause", "resume", "cancel"], db: Session = Depends(get_db)
):
    obj = db.scalar(select(Campaign).where(Campaign.id == campaign_id).with_for_update())
    if not obj:
        raise HTTPException(404, "Кампания не найдена")
    if not isinstance(obj.config_snapshot, dict) or obj.config_snapshot.get("campaign_workflow_mode") not in (None, "guided", "semi_auto", "batch_draft"):
        raise HTTPException(409, "Режим кампании не подтверждён")
    if action == "pause" and obj.status in ("queued", "running"):
        obj.status = "pause_requested" if obj.job_id else "paused_user"
    elif action == "resume" and obj.status in ("paused_user", "paused_provider", "paused_review"):
        _require_campaign_route(db,obj)
        if obj.config_snapshot.get("campaign_workflow_mode") == "batch_draft" and not BATCH_DRAFT_AVAILABLE:
            raise HTTPException(409, "Пакетный режим отключён до проверки безопасности")
        if obj.config_snapshot.get("campaign_workflow_mode") == "batch_draft" and obj.job_id:
            run = db.scalar(select(jobs.Run).where(jobs.Run.id == obj.job_id).with_for_update(skip_locked=True))
            if not run:
                raise HTTPException(409, "Запуск недоступен или изменяется")
            _require_campaign_run_route(obj, run)
            if run.status == "succeeded":
                try:
                    advance_batch_step(db, obj, run)
                except (HTTPException, ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
                    raise HTTPException(409, "Независимая проверка и её доказательства не подтверждены") from exc
                db.commit()
                return show(obj)
        if obj.status == "paused_review":
            if obj.config_snapshot.get("campaign_workflow_mode") == "batch_draft":
                raise HTTPException(409, "Пакет остановлен для проверки; автоматическое принятие черновиков недоступно")
            if obj.branch_id:
                run = db.get(jobs.Run, obj.job_id) if obj.job_id else None
                if not run or run.status != "succeeded":
                    raise HTTPException(409, "Нужна успешная проверка текущей сцены ветки")
                _require_campaign_run_route(obj, run)
                if uncertain_campaign_run(run):
                    raise HTTPException(409, "История проверки содержит неизвестный исход или исчерпанный лимит попыток")
                accept_local_step(db, obj, run)
            else:
                if (obj.config_snapshot.get("campaign_workflow_mode") == "guided"
                    and (not isinstance(obj.scene_ids, list) or type(obj.cursor) is not int
                         or obj.cursor < 0 or obj.cursor >= len(obj.scene_ids)
                         or not isinstance(obj.scene_ids[obj.cursor], str))):
                    raise HTTPException(409, "Не подтверждён текущий шаг кампании")
                scene = db.get(Scene, obj.scene_ids[obj.cursor])
                if (
                    not scene
                    or not scene.revision_id
                    or scene.accepted_revision_id != scene.revision_id
                ):
                    raise HTTPException(
                        409, "Следующая сцена недоступна: текущая версия ещё не принята"
                    )
                if obj.config_snapshot.get("campaign_workflow_mode") == "guided":
                    verify_guided_main_acceptance(db, obj)
            obj.cursor += 1
            obj.job_id = None
        elif obj.job_id:
            run = db.scalar(select(jobs.Run).where(jobs.Run.id == obj.job_id).with_for_update())
            if not run:
                raise HTTPException(409, "Запуск не найден")
            _require_campaign_run_route(obj, run)
            if run.status == "succeeded":
                obj.status = "paused_review"
                obj.reason = "Примите текущую сцену перед переходом к следующей."
                db.commit()
                return show(obj)
            if run.status not in ("paused_user", "paused_provider"):
                raise HTTPException(409, "Этот запуск нельзя продолжить автоматически")
            # A prior ambiguous delivery or exhausted attempt budget remains
            # unsafe even if a later error has replaced the top-level error.
            # All campaign modes share this delivery boundary.
            if uncertain_campaign_run(run):
                raise HTTPException(409, "История запуска содержит неизвестный исход или исчерпанный лимит попыток")
            if obj.config_snapshot.get("campaign_workflow_mode") == "batch_draft":
                from .batch_draft_guard import validate_completed_stages
                try: validate_completed_stages(run)
                except (ValueError,TypeError,KeyError,AttributeError) as exc:
                    raise HTTPException(409, "История выполненных этапов не подтверждена") from exc
            if run.error in {"attempt_budget_exhausted", "retry_after_unrepresentable"}:
                raise HTTPException(
                    409,
                    "Повтор этого запуска невозможен; проверьте провайдера и создайте новый запуск",
                )
            if (
                run.status == "paused_user"
                and run.due > jobs.now()
                and any(
                    s.get("status") == "deferred" and s.get("stage_index") == run.stage
                    for s in run.steps
                )
            ):
                run.status, run.error = "waiting_retry", "rate_limit"
            else:
                run.status, run.error, run.due = "queued", None, 0
            jobs.log(db, run)
        obj.status = (
            ("running" if obj.job_id else "queued")
            if obj.cursor < len(obj.scene_ids)
            else "needs_audit"
        )
        obj.reason = None
        if obj.status == "needs_audit" and not obj.branch_id and obj.kind == "write":
            from .lqe_chapters import after_chapter
            obj.reason = after_chapter(db, obj.project_id, obj.chapter_id)["message"]
    elif action == "cancel" and obj.status not in ("cancelled", "needs_audit", "accepted"):
        obj.status = "cancel_requested" if obj.job_id else "cancelled"
    else:
        raise HTTPException(409, "Команда недоступна в текущем состоянии")
    db.commit()
    return show(obj)


def verify_guided_main_acceptance(db: Session, obj: Campaign):
    """Verify the campaign's exact result was accepted; never mutate canon."""
    from . import literature
    from .branches import Branch, BranchHead, CanonCommit

    def reject():
        raise HTTPException(409, "Не подтверждено принятие результата текущей задачи кампании")

    # Campaign is already locked by the endpoint. Other paths can hold project
    # or branch locks first, so do not wait and create a lock-order cycle.
    project_row = db.scalar(select(literature.Project).where(literature.Project.id == obj.project_id)
                            .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if not project_row or project_row.status != "active":
        reject()
    if (obj.branch_id or not isinstance(obj.scene_ids, list) or type(obj.cursor) is not int
        or obj.cursor < 0 or obj.cursor >= len(obj.scene_ids) or not obj.job_id):
        reject()
    sid = obj.scene_ids[obj.cursor]
    if not isinstance(sid, str):
        reject()
    run = db.scalar(select(jobs.Run).where(jobs.Run.id == obj.job_id).with_for_update(skip_locked=True)
                    .execution_options(populate_existing=True))
    if (not run or run.project_id != obj.project_id or run.scene_id != sid or run.kind not in {"write", "review"}
        or run.request_key != f"campaign:{obj.id}:{obj.cursor}" or run.status != "succeeded"
        or run.error is not None or not isinstance(run.source, dict) or run.source.get("branch_id")
        or uncertain_campaign_run(run)):
        reject()
    # Refresh the scene after the project lock: the preflight read in the
    # endpoint may have preceded a concurrent acceptance or edit.
    scene = db.scalar(select(Scene).where(Scene.id == sid, Scene.project_id == obj.project_id)
                      .execution_options(populate_existing=True))
    if not scene:
        reject()
    revision = db.get(literature.Revision, scene.revision_id) if scene.revision_id else None
    if (not revision or revision.scene_id != sid or not isinstance(revision.text, str)
        or revision.sha256 != literature.digest(revision.text)
        or scene.accepted_revision_id != revision.id or run.source.get("scene_revision_id") != revision.id):
        reject()
    steps = [step for step in run.steps if isinstance(step, dict) and step.get("role") == "final_validate"]
    if len(steps) != 1 or steps[0].get("status") != "PASS" or not isinstance(steps[0].get("output"), dict):
        reject()
    output = steps[0]["output"]
    report = db.get(literature.Validation, output.get("id")) if isinstance(output.get("id"), str) else None
    if (not report or report.project_id != obj.project_id or report.scene_id != sid
        or report.revision_id != revision.id or report.status != "PASS"
        or not isinstance(report.coverage, dict) or not isinstance(report.issues, list)
        or output.get("status") != "PASS" or output.get("scene_id") != sid
        or output.get("revision_id") != revision.id or output.get("coverage") != report.coverage
        or output.get("issues") != report.issues or report.coverage.get("branch_id")
        or report.coverage.get("kind") != "final_validation" or report.coverage.get("not_run")):
        reject()
    main = db.scalar(select(Branch).where(Branch.project_id == obj.project_id, Branch.is_main.is_(True))
                     .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    head = db.get(BranchHead, (main.id, sid)) if main else None
    if (not main or main.archived or not head or head.draft_revision_id != revision.id
        or head.accepted_revision_id != revision.id or not main.canon_head_id):
        reject()
    # Follow the real chain, not an arbitrary unlinked historical commit.
    commit_id, visited = main.canon_head_id, set()
    while commit_id and len(visited) < 2000:
        if commit_id in visited:
            reject()
        visited.add(commit_id)
        commit = db.get(CanonCommit, commit_id)
        if (not commit or commit.project_id != obj.project_id or commit.branch_id != main.id
            or not isinstance(commit.snapshot, dict)):
            reject()
        scene_snapshot = commit.snapshot.get(sid)
        if not isinstance(scene_snapshot, dict) or scene_snapshot.get("accepted_revision_id") != revision.id:
            reject()
        if commit.scene_id == sid:
            if commit.revision_id != revision.id or commit.validation_id != report.id:
                reject()
            break
        commit_id = commit.parent_id
    else:
        reject()
    literature.require_current_scene_review_method(db, obj.project_id, sid, report)


def accept_local_step(db: Session, obj: Campaign, run: jobs.Run):
    """Only a current, fully validated branch revision enters working memory."""
    from .branches import Branch, BranchHead, get_branch
    from .literature import Fact, Validation, manifest_hash
    from .qualification import independent_review_evidence_current

    from .lqe_edits import unsafe_legacy_revision
    if unsafe_legacy_revision(db, run.project_id, run.scene_id, run.source.get("scene_revision_id")):
        raise HTTPException(409, "Старое сравнение раскрыло сторону; нужна новая проверка")
    if not independent_review_evidence_current(db,run):
        raise HTTPException(409, "Нет независимой проверки другой моделью. Проверьте назначения моделей и запустите новую кампанию.")

    branch = get_branch(db, obj.project_id, obj.branch_id, True)
    parent = db.scalar(
        select(Branch)
        .where(Branch.id == branch.parent_id, Branch.project_id == obj.project_id)
        .with_for_update()
    )
    if (
        not parent
        or not parent.is_main
        or parent.archived
        or parent.canon_head_id != branch.canon_head_id
    ):
        raise HTTPException(409, "Родительский канон изменился")
    parent_heads = db.scalars(
        select(BranchHead).where(BranchHead.branch_id == parent.id).with_for_update()
    ).all()
    if {
        h.scene_id: {
            "draft_revision_id": h.draft_revision_id,
            "accepted_revision_id": h.accepted_revision_id,
        }
        for h in parent_heads
    } != branch.parent_snapshot:
        raise HTTPException(409, "Родительский снимок изменился")
    sid = obj.scene_ids[obj.cursor]
    head = db.get(BranchHead, (branch.id, sid))
    from .assertion_anchors import block_anchored_acceptance
    from .extraction_decisions import block_decision_acceptance

    if head and head.draft_revision_id:
        block_anchored_acceptance(db, obj.project_id, sid, head.draft_revision_id)
        block_decision_acceptance(db, obj.project_id, sid, head.draft_revision_id)
    steps = [s for s in run.steps if s.get("role") == "final_validate"]
    report = db.get(Validation, steps[-1].get("output", {}).get("id")) if steps else None
    if (
        not head
        or not report
        or report.project_id != obj.project_id
        or report.scene_id != sid
        or report.revision_id != head.draft_revision_id
    ):
        raise HTTPException(409, "Нет итоговой проверки текущей версии ветки")
    current = jobs.scene_context(db, obj.project_id, sid, branch.id)
    c = report.coverage
    from .literature import require_current_scene_review_method
    require_current_scene_review_method(db, obj.project_id, sid, report)
    if (
        report.status != "PASS"
        or c.get("kind") != "final_validation"
        or c.get("not_run")
        or c.get("branch_id") != branch.id
        or c.get("base_canon_head_id") != branch.canon_head_id
        or c.get("source_manifest_hash") != manifest_hash(current)
        or any(i.get("severity") in ("major", "blocker") for i in report.issues)
    ):
        raise HTTPException(409, "Итоговая проверка устарела или не пройдена")
    proposed = db.scalars(
        select(Fact).where(
            Fact.project_id == obj.project_id,
            Fact.status == "proposal",
            Fact.source_revision_id == head.draft_revision_id,
            Fact.modality == "narrated_observation",
        )
    ).all()
    allow_deferred = bool(c.get("sparse_autopilot_proposals"))
    if not allow_deferred and any(f.id not in set(c.get("canon_fact_ids", [])) for f in proposed):
        raise HTTPException(409, "Предложения канона требуют рассмотрения")
    head.accepted_revision_id = head.draft_revision_id
    db.flush()


def branch_is_current(db: Session, obj: Campaign):
    from .branches import Branch, BranchHead, get_branch

    branch = get_branch(db, obj.project_id, obj.branch_id, True)
    parent = db.scalar(
        select(Branch)
        .where(Branch.id == branch.parent_id, Branch.project_id == obj.project_id)
        .with_for_update()
    )
    if (
        not parent
        or not parent.is_main
        or parent.archived
        or parent.canon_head_id != branch.canon_head_id
    ):
        return False
    heads = db.scalars(
        select(BranchHead).where(BranchHead.branch_id == parent.id).with_for_update()
    ).all()
    return {
        h.scene_id: {
            "draft_revision_id": h.draft_revision_id,
            "accepted_revision_id": h.accepted_revision_id,
        }
        for h in heads
    } == branch.parent_snapshot


def provider_steps_verified(run, db=None):
    """Auto-advance only when each remote result matches its frozen model route."""
    from .literature import distinct_scene_reviewers, scene_step_identity
    if not isinstance(run.steps, list) or not isinstance(run.routing, dict):
        return False
    remote = []
    reviews = {}
    for index, step in enumerate(run.steps):
        if not isinstance(step, dict):
            return False
        role = step.get("role")
        if role == 'scene_local_preflight':
            from .scene_pipeline_preflight import verified_for_automatic_acceptance
            if db is None or not verified_for_automatic_acceptance(db,run,step): return False
            continue
        if role == "final_validate":
            continue
        # Allow a single superseded invalid_quote attempt on LQE quality stages
        # when the exact same provider route succeeded on its retry at the same stage.
        superseded_quote = (
            role in {"quality", "quality_verifier"}
            and step.get("status") == "invalid_quote"
            and type(step.get("stage_index")) is int
            and sum(
                isinstance(other, dict)
                and other.get("role") == role
                and other.get("stage_index") == step["stage_index"]
                and other.get("status") == "invalid_quote"
                for other in run.steps
            ) == 1
            and any(
                isinstance(later, dict)
                and later.get("role") == role
                and later.get("stage_index") == step["stage_index"]
                and later.get("status") == "succeeded"
                for later in run.steps[index + 1:]
            )
        )
        effective_role = role
        if effective_role == "quality_verifier":
            effective_role = run.routing.get("quality_verifier_role")
        if effective_role == "quality" and step.get("reviewer_role"):
            effective_role = step["reviewer_role"]
        if effective_role in {"regression_previous", "regression_original"}:
            bindings = run.routing.get("bindings", {})
            effective_role = "regression_reviewer" if isinstance(bindings, dict) and "regression_reviewer" in bindings else "style_reviewer"
        checked_step = {**step, "status": "succeeded"} if superseded_quote else step
        identity = scene_step_identity(run, effective_role, checked_step) if isinstance(effective_role, str) else None
        if not identity:
            return False
        if superseded_quote:
            continue
        if effective_role in {"continuity_reviewer", "style_reviewer"}:
            reviews[effective_role] = identity
        remote.append(step)
    return bool(remote and set(reviews) == {"continuity_reviewer", "style_reviewer"}
                and distinct_scene_reviewers(reviews["continuity_reviewer"], reviews["style_reviewer"]))


def uncertain_campaign_run(run):
    """Unknown outcomes and exhausted budgets must never be treated as success."""
    from .scene_resume import known_origin_history

    return not known_origin_history(run)


def qualified_runs(db: Session, obj: Campaign):
    from .qualification import qualifies_for_automatic_acceptance

    ch = chapter(db, obj.project_id, obj.chapter_id)
    if obj.scene_ids != chapter_json(db, ch)["scene_ids"]:
        return None
    repair_map = obj.config_snapshot.get("scene_repairs") if isinstance(obj.config_snapshot, dict) else None
    runs = []
    for index, sid in enumerate(obj.scene_ids):
        repair_entry = repair_map.get(str(index)) if isinstance(repair_map, dict) else None
        repair_attempt = int(repair_entry.get("attempts") or 0) if isinstance(repair_entry, dict) else 0
        expected_key = (
            f"campaign:{obj.id}:{index}"
            if repair_attempt <= 0
            else f"campaign:{obj.id}:{index}:repair:{repair_attempt}"
        )
        run = db.scalar(
            select(jobs.Run).where(
                jobs.Run.project_id == obj.project_id,
                jobs.Run.request_key == expected_key,
            )
        )
        try:
            qualified = bool(run and qualifies_for_automatic_acceptance(db, run, ch.book_id))
        except HTTPException:
            qualified = False
        if (
            not run
            or run.scene_id != sid
            or run.source.get("branch_id") != obj.branch_id
            or not qualified
        ):
            return None
        runs.append(run)
    return runs


def begin_branch_audit(db: Session, obj: Campaign):
    if obj.config_snapshot.get("campaign_workflow_mode") in {"guided", "batch_draft"}:
        obj.status = "needs_audit"
        obj.reason = "Проверьте главу и подтвердите перенос в основную ветку."
        return
    if obj.config_snapshot.get("policies", {}).get("values", {}).get("mode") != "autopilot":
        obj.status = "needs_audit"
        obj.reason = "Проверьте главу и подтвердите перенос в основную ветку."
        return
    from .automatic_consensus import enabled, require_audit_routes
    if not enabled(db):
        obj.status = "needs_audit"
        obj.reason = "Автопринятие выключено: проверка доказательств требует включённого режима и PostgreSQL."
        return
    from .providers import lock_model_configuration, lock_profile_catalog
    lock_model_configuration(db)
    try:
        owner_project = project(db, obj.project_id, True)
        if owner_project.restored_unverified is not False:
            raise HTTPException(409, "Восстановленный проект требует проверки")
        lock_profile_catalog(db, obj.project_id, chapter(db, obj.project_id, obj.chapter_id).book_id)
    except HTTPException as exc:
        obj.status = "needs_audit"
        obj.reason = "Автопринятие остановлено: " + str(exc.detail)
        return
    if not qualified_runs(db, obj):
        obj.status = "needs_audit"
        obj.reason = "Автопринятие недоступно: требуется подтверждённая квалификация всех запусков и полный состав главы."
        return
    from .chapter_audits import create_audit

    try:
        with db.begin_nested():
            audit = create_audit(db, obj.project_id, obj.chapter_id, obj.branch_id)
            require_audit_routes(audit)
            obj.audit_id = audit.id
            obj.status = "auditing"
            obj.reason = "Выполняется аудит главы перед автопринятием."
    except HTTPException as exc:
        obj.status = "needs_audit"
        obj.reason = "Автопринятие остановлено: " + str(exc.detail)


def finish_autopilot(db: Session, obj: Campaign):
    from .chapter_audits import ChapterAudit
    from .qualification import configuration

    if obj.config_snapshot.get("campaign_workflow_mode") in {"guided", "batch_draft"}:
        obj.status = "needs_audit"
        obj.reason = "Ручной режим: подтвердите перенос главы отдельно."
        return

    # Freeze configuration before qualification, not only before promotion.
    from .providers import lock_model_configuration, lock_profile_catalog
    lock_model_configuration(db)
    db.flush()
    db.expire_all()
    if obj.config_snapshot.get("campaign_workflow_mode") in {"guided", "batch_draft"}:
        obj.status = "needs_audit"
        obj.reason = "Ручной режим: подтвердите перенос главы отдельно."
        return
    try:
        lock_profile_catalog(db, obj.project_id, chapter(db, obj.project_id, obj.chapter_id).book_id)
    except HTTPException as exc:
        obj.status = 'needs_audit'
        obj.reason = 'Автопринятие остановлено: ' + str(exc.detail)
        return

    audit = db.get(ChapterAudit, obj.audit_id) if obj.audit_id else None
    if not audit:
        obj.status = "needs_audit"
        obj.reason = "Аудит главы не найден."
        return
    if audit.status in ("queued", "running"):
        return
    if audit.status != "PASS" or not audit.report:
        policies = (
            (obj.config_snapshot.get("policies") or {}).get("values") or {}
            if isinstance(obj.config_snapshot, dict)
            else {}
        )
        audit_retries = (
            int(obj.config_snapshot.get("audit_retries") or 0)
            if isinstance(obj.config_snapshot, dict)
            else 0
        )
        if (
            isinstance(obj.config_snapshot, dict)
            and obj.config_snapshot.get("campaign_workflow_mode") == "semi_auto"
            and isinstance(policies, dict)
            and policies.get("mode") == "autopilot"
            and audit.status in ("INCONCLUSIVE", "paused_provider")
            and audit.error != "unknown_remote_outcome"
            and audit_retries < 2
        ):
            from .automatic_consensus import require_audit_routes
            from .chapter_audits import create_audit

            try:
                with db.begin_nested():
                    retried = create_audit(db, obj.project_id, obj.chapter_id, obj.branch_id)
                    require_audit_routes(retried)
                    obj.audit_id = retried.id
                    obj.config_snapshot = {**obj.config_snapshot, "audit_retries": audit_retries + 1}
                    obj.status = "auditing"
                    obj.reason = f"Повтор аудита главы ({audit_retries + 1}/2) после {audit.status}."
                    return
            except HTTPException:
                pass
        obj.status = "needs_audit"
        obj.reason = "Аудит главы не пройден: " + (audit.error or audit.status)
        return
    runs = qualified_runs(db, obj)
    ch = chapter(db, obj.project_id, obj.chapter_id)
    try:
        config = configuration(db, obj.project_id, ch.book_id) if runs else None
    except HTTPException:
        config = None
    binding = config["bindings"].get("series_auditor") if config else None
    if (
        not binding
        or any(
            audit.binding.get(k) != binding.get(k)
            for k in ("connection_id", "provider", "model", "family")
        )
        or (binding.get("resolved") and audit.report.get("actual_model") != binding["resolved"])
    ):
        obj.status = "needs_audit"
        obj.reason = "Аудитор или квалификация профиля изменились; требуется подтверждение автора."
        return
    if any(
        not r.steps
        or not isinstance(r.steps[-1].get("output"), dict)
        or not r.steps[-1]["output"].get("id")
        for r in runs
    ):
        obj.status = "needs_audit"
        obj.reason = "Нет итогового отчёта одной из сцен."
        return
    validations = {run.scene_id: run.steps[-1]["output"]["id"] for run in runs}
    from .branches import get_branch

    branch = get_branch(db, obj.project_id, obj.branch_id, True)
    body = ChapterAcceptInput(
        branch_id=branch.id,
        expected_canon_head_id=branch.canon_head_id,
        expected_revisions={s["scene_id"]: s["revision_id"] for s in audit.manifest["scenes"]},
        audit_id=audit.id,
        validation_ids=validations,
    )
    try:
        with db.begin_nested():
            accept_chapter_atomic(obj.project_id, obj.chapter_id, body, db, automatic_consensus=True)
    except HTTPException as exc:
        obj.status = "needs_audit"
        obj.reason = "Автопринятие остановлено: " + str(exc.detail)
        return
    obj.status = "accepted"
    obj.reason = "Глава прошла аудит и принята автоматически по квалифицированному профилю."


def _locked_waiting_disclosure(db, run):
    """Return busy/task without waiting while campaign and run locks are held."""
    if run.status!='waiting_disclosure': return False,None
    from . import batch_disclosure
    task_id=db.scalar(select(batch_disclosure.BatchDisclosureTask.id)
        .join(batch_disclosure.BatchDisclosureIntent,
              batch_disclosure.BatchDisclosureTask.intent_id==batch_disclosure.BatchDisclosureIntent.id)
        .where(batch_disclosure.BatchDisclosureIntent.run_id==run.id))
    if not task_id: return False,None
    task=db.scalar(select(batch_disclosure.BatchDisclosureTask)
        .where(batch_disclosure.BatchDisclosureTask.id==task_id)
        .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    return (not task or task.status=='running'),task


def _branch_semi_auto_repair_notes(run: jobs.Run, attempt: int) -> str | None:
    """Summarize verified quality/review blockers from a paused branch run for a fresh write attempt."""
    steps = run.steps if isinstance(run.steps, list) else []
    priority_items = []
    secondary_items = []
    blockers_seen = []

    def _latest(role_name: str):
        for step in reversed(steps):
            if isinstance(step, dict) and step.get("role") == role_name and step.get("status") == "succeeded":
                return step
        return None

    for role_name in ("quality_verifier", "quality"):
        step = _latest(role_name)
        if not step:
            continue
        q = step.get("verification_quality") or step.get("quality") or {}
        if not isinstance(q, dict):
            continue
        for b in q.get("blockers") or []:
            if isinstance(b, str) and b not in blockers_seen:
                blockers_seen.append(b)
        raw_findings = q.get("evidence") or (step.get("output") or {}).get("findings") or []
        for item in raw_findings:
            if not isinstance(item, dict):
                continue
            sev = str(item.get("severity") or "").upper()
            if sev not in {"CRITICAL", "HIGH", "MEDIUM"}:
                continue
            crit = str(item.get("criterion") or "quality")
            quote = str(item.get("quote") or "").strip()[:180]
            expl = str(item.get("explanation") or "").strip()[:260]
            rec = str(item.get("recommendation") or "").strip()[:200]
            line = f"[{sev}/{crit}] {expl}"
            if quote:
                line += f" (проблемный фрагмент прошлого черновика: «{quote}»)"
            if rec:
                line += f" — рекомендация: {rec}"
            if sev in {"CRITICAL", "HIGH"}:
                priority_items.append(line)
            else:
                secondary_items.append(line)

    for role_name in ("continuity_reviewer", "style_reviewer"):
        step = _latest(role_name)
        if not step:
            continue
        for item in (step.get("output") or {}).get("findings") or []:
            if not isinstance(item, dict):
                continue
            sev = str(item.get("severity") or "").lower()
            if sev not in {"critical", "major"}:
                continue
            cat = str(item.get("category") or role_name)
            desc = str(item.get("description") or "").strip()[:260]
            quote = str(item.get("quote") or "").strip()[:180]
            line = f"[{sev.upper()}/{cat}] {desc}"
            if quote:
                line += f" («{quote}»)"
            priority_items.append(line)

    final_step = _latest("final_validate")
    if final_step is None:
        for step in reversed(steps):
            if isinstance(step, dict) and step.get("role") == "final_validate":
                final_step = step
                break
    if final_step:
        final_out = final_step.get("output") or {}
        triage_hard = ((final_out.get("coverage") or {}).get("triage") or {}).get("hard_blockers") or []
        final_issues = [item for item in triage_hard if isinstance(item, dict) and item.get("source") == "issue"]
        if not final_issues:
            final_issues = [
                item
                for item in (final_out.get("issues") or [])
                if isinstance(item, dict) and str(item.get("severity") or "").lower() in {"blocker", "critical", "major"}
            ]
        for item in final_issues:
            sev = str(item.get("severity") or "major").lower()
            cat = str(item.get("category") or "final_validate")
            desc = str(item.get("description") or item.get("message") or "").strip()[:260]
            quote = str(item.get("quote") or "").strip()[:180]
            rec = str(item.get("suggestion") or "").strip()[:180]
            line = f"[{sev.upper()}/{cat}] {desc}"
            if quote:
                line += f" («{quote}»)"
            if rec:
                line += f" — рекомендация: {rec}"
            priority_items.append(line)

    chosen = []
    seen = set()
    for line in [*priority_items, *secondary_items]:
        if line and line not in seen:
            seen.add(line)
            chosen.append(line)
        if len(chosen) >= 5:
            break

    if not chosen and not blockers_seen:
        err = str(getattr(run, "error", "") or "").strip()
        if not err:
            return None
        chosen = [f"Предыдущий запуск остановился с причиной «{err}» — перепиши сцену чисто, связно и строго по плану."]

    header = (
        f"АВТОИСПРАВЛЕНИЕ ЧЕРНОВИКА (попытка {attempt}): предыдущий черновик не прошёл независимую проверку качества. "
        "Напиши сцену заново по утверждённому плану, полностью устранив указанные дефекты:"
    )
    body_lines = [f"{idx}. {text}" for idx, text in enumerate(chosen, 1)]
    if not body_lines:
        body_lines = [f"1. Устранить блокирующие замечания проверки: {', '.join(blockers_seen[:6])}."]
    footer = (
        "Обязательно проверь внутреннюю логику между всеми абзацами сцены (без взаимоисключающих деталей), "
        "согласование и грамотность русских фраз, а также строгое соответствие плану и фактам."
    )
    return "\n".join([header, *body_lines, footer])[:2600]


def _queue_semi_auto_branch_repair(db: Session, obj: Campaign, run: jobs.Run) -> bool:
    """In Semi-Auto autopilot mode, retry a cleanly quality-blocked branch draft up to repair_rounds."""
    if not obj.branch_id or obj.kind != "write" or not isinstance(obj.config_snapshot, dict):
        return False
    if obj.config_snapshot.get("campaign_workflow_mode") != "semi_auto":
        return False
    policies = (obj.config_snapshot.get("policies") or {}).get("values") or {}
    if not isinstance(policies, dict) or policies.get("mode") != "autopilot":
        return False
    max_repairs = min(max(int(policies.get("repair_rounds", 3) or 0), 0), 3)
    if max_repairs <= 0:
        return False
    if run.error not in {
        "Остаются замечания или не достигнуты пороги качества",
        "Нужна проверка автора: FAIL",
        "Проверяющий не подтвердил цитату",
        "Неполная проверка критериев или замечаний",
        "Итоговая проверка не пройдена",
        "Нужна проверка автора: INCOMPLETE",
        "Нужна проверка автора: INCONCLUSIVE",
        "Проверяющий не объяснил замечание или не указал действие либо недостающие данные",
        "Обнаружены символы чужого алфавита (артефакт генерации)",
        "invalid_structured_output",
        "incomplete",
        "empty_result",
    }:
        return False
    if uncertain_campaign_run(run):
        return False
    try:
        _require_campaign_run_route(obj, run)
    except (HTTPException, KeyError, TypeError, AttributeError):
        return False

    repairs = dict(obj.config_snapshot.get("scene_repairs") or {})
    entry = repairs.get(str(obj.cursor)) if isinstance(repairs.get(str(obj.cursor)), dict) else {}
    attempts = int(entry.get("attempts") or 0)
    if attempts >= max_repairs:
        return False

    notes = _branch_semi_auto_repair_notes(run, attempts + 1)
    if not notes:
        return False

    from sqlalchemy import update as sa_update
    from .branches import Branch, BranchHead
    from .literature import Revision, digest

    branch = db.get(Branch, obj.branch_id)
    if not branch or branch.project_id != obj.project_id or branch.is_main or branch.archived:
        return False
    draft_id = (run.source or {}).get("scene_revision_id") if isinstance(run.source, dict) else None
    if not draft_id:
        return False
    head = db.scalar(
        select(BranchHead)
        .where(BranchHead.branch_id == obj.branch_id, BranchHead.scene_id == run.scene_id)
        .with_for_update()
    )
    if not head or head.draft_revision_id != draft_id or head.accepted_revision_id == draft_id:
        return False
    draft_rev = db.get(Revision, draft_id)
    if not draft_rev or draft_rev.scene_id != run.scene_id or draft_rev.source != "ai":
        return False

    reset_rev = Revision(
        id=uid(),
        scene_id=run.scene_id,
        parent_id=draft_id,
        text="",
        sha256=digest(""),
        source="human",
        provider=None,
    )
    db.add(reset_rev)
    db.flush()
    updated = db.execute(
        sa_update(BranchHead)
        .where(
            BranchHead.branch_id == obj.branch_id,
            BranchHead.scene_id == run.scene_id,
            BranchHead.draft_revision_id == draft_id,
        )
        .values(draft_revision_id=reset_rev.id)
    )
    if updated.rowcount != 1:
        return False

    repairs[str(obj.cursor)] = {
        "attempts": attempts + 1,
        "notes": notes,
        "previous_run_id": run.id,
        "reset_revision_id": reset_rev.id,
    }
    obj.config_snapshot = {**obj.config_snapshot, "scene_repairs": repairs}
    obj.job_id = None
    obj.status = "queued"
    obj.reason = f"Автоповтор черновика ({attempts + 1}/{max_repairs}) по замечаниям проверки качества."
    return True


def tick_campaigns(db: Session):
    """Called by the durable dispatcher. A row lock serializes actions and job creation."""
    ids = db.scalars(
        select(Campaign.id).where(
            Campaign.status.in_(
                ["queued", "running", "pause_requested", "cancel_requested", "auditing"]
            )
        )
    ).all()
    for campaign_id in ids:
        obj = db.scalar(
            select(Campaign).where(Campaign.id == campaign_id).with_for_update(skip_locked=True)
        )
        if obj is None:
            continue
        if (isinstance(obj.config_snapshot, dict) and obj.config_snapshot.get("campaign_workflow_mode") == "batch_draft"
            and not BATCH_DRAFT_AVAILABLE):
            obj.status = "paused_review"
            obj.reason = "Пакетный режим отключён до проверки безопасности."
            db.commit()
            continue
        if not isinstance(obj.config_snapshot, dict) or obj.config_snapshot.get("campaign_workflow_mode") not in (None, "guided", "semi_auto", "batch_draft"):
            obj.status = "paused_review"
            obj.reason = "Режим кампании не подтверждён; выполнение остановлено."
            db.commit()
            continue
        if obj.status == "auditing":
            finish_autopilot(db, obj)
        elif obj.status == "queued" and obj.job_id is None:
            if obj.cursor >= len(obj.scene_ids):
                obj.status = "needs_audit"
                db.commit()
                continue
            from .settings import snapshot
            from .providers import effective

            try:
                _require_campaign_route(db,obj)
            except HTTPException as exc:
                if str(exc.detail) == 'Настройки моделей изменяются; повторите позже':
                    obj.reason = str(exc.detail)
                else:
                    obj.status = 'paused_stale'
                    obj.reason = str(exc.detail)
                db.commit()
                continue
            current = snapshot(db)
            current["routing"] = effective(db, obj.project_id, chapter(db,obj.project_id,obj.chapter_id).book_id)
            if any(
                current[k]["version"] != obj.config_snapshot.get(k, {}).get("version")
                for k in ("policies", "limits", "prompts", "routing")
            ):
                obj.status = "paused_stale"
                obj.reason = "Настройки изменились после создания кампании. Создайте новый запуск."
                db.commit()
                continue
            if obj.branch_id and obj.config_snapshot.get("campaign_workflow_mode") != "batch_draft":
                try:
                    valid_branch = branch_is_current(db, obj)
                except HTTPException:
                    valid_branch = False
                if not valid_branch:
                    obj.status = "paused_stale"
                    obj.reason = "Родительская ветка изменилась. Создайте новый рабочий снимок."
                    db.commit()
                    continue
            if obj.branch_id and obj.config_snapshot.get("campaign_workflow_mode") == "batch_draft":
                invalid = None
            elif obj.branch_id:
                from .branches import BranchHead
                from .literature import Validation, manifest_hash

                previous = [
                    db.get(BranchHead, (obj.branch_id, sid)) for sid in obj.scene_ids[: obj.cursor]
                ]
                invalid = next(
                    (
                        i
                        for i, h in enumerate(previous)
                        if not h
                        or not h.draft_revision_id
                        or h.accepted_revision_id != h.draft_revision_id
                    ),
                    None,
                )
                if invalid is None:
                    for i, h in enumerate(previous):
                        source = jobs.scene_context(db, obj.project_id, h.scene_id, obj.branch_id)
                        candidates = db.scalars(
                            select(Validation).where(
                                Validation.project_id == obj.project_id,
                                Validation.scene_id == h.scene_id,
                                Validation.revision_id == h.draft_revision_id,
                                Validation.status == "PASS",
                            )
                        ).all()
                        if not any(
                            v.coverage.get("branch_id") == obj.branch_id
                            and v.coverage.get("kind") == "final_validation"
                            and not v.coverage.get("not_run")
                            and v.coverage.get("source_manifest_hash") == manifest_hash(source)
                            for v in candidates
                        ):
                            invalid = i
                            break
            else:
                previous = [
                    db.scalar(select(Scene).where(Scene.id == sid).with_for_update())
                    for sid in obj.scene_ids[: obj.cursor]
                ]
                invalid = next(
                    (
                        i
                        for i, s in enumerate(previous)
                        if not s or not s.revision_id or s.accepted_revision_id != s.revision_id
                    ),
                    None,
                )
            if invalid is not None:
                obj.cursor = invalid
                obj.status = "paused_review"
                obj.reason = "Ранее принятая сцена изменилась и требует повторной проверки."
                db.commit()
                continue
            try:
                with db.begin_nested():
                    from .scene_pipeline_intent import METHOD as SCENE_PIPELINE_METHOD
                    pipeline_policy = _selected_scene_pipeline(obj)
                    branch_pipeline = pipeline_policy == 'guarded_branch'
                    batch_marker=None
                    if obj.config_snapshot.get("campaign_workflow_mode") == "batch_draft":
                        from .literature import Project, Revision
                        from .branches import BranchHead
                        from .qualification import current as current_qualification
                        locked_project = db.scalar(select(Project).where(Project.id == obj.project_id)
                                                   .with_for_update(skip_locked=True))
                        if not locked_project:
                            raise HTTPException(409, "Проект занят; повторите позже")
                        mode = obj.config_snapshot.get("policies", {}).get("values", {}).get("mode")
                        if mode != "autopilot" and not (branch_pipeline and mode == "assisted"):
                            raise HTTPException(409, "Для пакета требуется квалифицированный сопровождаемый режим или автопилот")
                        assessment = current_qualification(db, obj.project_id, chapter(db, obj.project_id, obj.chapter_id).book_id)
                        if assessment.get("status") != "qualified" or not assessment.get("configuration_hash"):
                            raise HTTPException(409, "Квалификация моделей не подтверждена; вызов не выполнен")
                        head = db.scalar(select(BranchHead).where(BranchHead.branch_id == obj.branch_id,
                                         BranchHead.scene_id == obj.scene_ids[obj.cursor]).with_for_update(skip_locked=True))
                        initial = db.get(Revision, head.draft_revision_id) if head and head.draft_revision_id else None
                        if not initial or initial.scene_id != obj.scene_ids[obj.cursor] or initial.text.strip() or head.accepted_revision_id == initial.id:
                            raise HTTPException(409, "Следующая сцена изменилась или уже принята; вызов не выполнен")
                        if branch_pipeline:
                            from . import batch_disclosure
                            if not batch_disclosure.WORKER_AVAILABLE or not batch_disclosure.CONTEXT_TRANSFER_AVAILABLE:
                                raise HTTPException(409,'Защищённая передача контекста пакета отключена; вызов не выполнен')
                            pins=obj.config_snapshot.get('batch_pins')
                            if not isinstance(pins,list) or len(pins)!=obj.cursor:
                                raise HTTPException(409,'Доказательства пакетного черновика повреждены')
                            for pin in pins:
                                previous=db.get(jobs.Run,pin.get('run_id')) if isinstance(pin,dict) else None
                                if (not previous or not isinstance(previous.routing,dict)
                                    or previous.routing.get('scene_pipeline')!='local-preflight-v1'
                                    or not previous.routing.get('scene_branch_pipeline')):
                                    raise HTTPException(409,'Нельзя смешивать прежний и новый маршруты пакета')
                            batch_marker={'campaign_id':obj.id,'cursor':obj.cursor,'pins':pins,'initial_revision_id':initial.id}
                    repair_map = obj.config_snapshot.get("scene_repairs") if isinstance(obj.config_snapshot, dict) else None
                    repair_state = repair_map.get(str(obj.cursor)) if isinstance(repair_map, dict) else None
                    repair_attempt = int(repair_state.get("attempts") or 0) if isinstance(repair_state, dict) else 0
                    repair_notes = str(repair_state.get("notes") or "").strip() if isinstance(repair_state, dict) else ""
                    step_instructions = (
                        (f"{obj.instructions}\n\n{repair_notes}".strip() if obj.instructions else repair_notes)[:7800]
                        if repair_notes
                        else obj.instructions
                    )
                    step_key = (
                        f"campaign:{obj.id}:{obj.cursor}"
                        if repair_attempt <= 0
                        else f"campaign:{obj.id}:{obj.cursor}:repair:{repair_attempt}"
                    )
                    run = jobs.start(
                        db,
                        jobs.TaskInput(
                            project_id=obj.project_id,
                            scene_id=obj.scene_ids[obj.cursor],
                            kind=obj.kind,
                            instructions=step_instructions,
                            branch_id=obj.branch_id,
                            scene_pipeline=SCENE_PIPELINE_METHOD if pipeline_policy else None,
                        ),
                        key=step_key,
                        commit=False,
                        **({'campaign_marker':batch_marker} if batch_marker is not None else {}),
                        **({'assisted_campaign_id': obj.id} if branch_pipeline
                           and obj.config_snapshot.get('campaign_workflow_mode') in {'semi_auto', 'batch_draft'}
                           and obj.config_snapshot.get('policies', {}).get('values', {}).get('mode') == 'assisted'
                           else {}),
                    )
                    if obj.config_snapshot.get("campaign_workflow_mode") == "batch_draft":
                        pins = obj.config_snapshot.get("batch_pins")
                        if not isinstance(pins, list) or len(pins) != obj.cursor:
                            raise HTTPException(409, "Доказательства пакетного черновика повреждены")
                        if (run.source.get("scene_revision_id") != initial.id
                            or run.routing.get("qualification_hash") != assessment["configuration_hash"]):
                            raise HTTPException(409, "Ревизия или квалификация изменились; вызов не выполнен")
                        from .batch_draft_guard import validate_routes
                        try:
                            validate_routes(run,db=db) if branch_pipeline else validate_routes(run)
                        except ValueError as exc:
                            raise HTTPException(409, "Маршруты моделей не подтверждены; вызов не выполнен") from exc
                        if not branch_pipeline:
                            run.routing = {**run.routing, "batch_draft": {"campaign_id": obj.id,
                                           "cursor": obj.cursor, "pins": pins, "initial_revision_id": initial.id}}
                    obj.job_id = run.id
                    obj.status = "running"
                    obj.reason = None
                    if obj.config_snapshot.get("campaign_workflow_mode") == "batch_draft":
                        from .batch_draft_guard import validate_campaign_pins
                        db.flush()
                        try:
                            validate_campaign_pins(db, run)
                        except ValueError as exc:
                            raise HTTPException(409, "Контекст пакетного черновика не подтверждён") from exc
            except HTTPException as exc:
                obj.status = "paused_provider"
                obj.reason = str(exc.detail)
            except Exception:
                # Do not expose internal configuration or keep retrying an unknown error.
                db.rollback()
                obj = db.scalar(
                    select(Campaign)
                    .where(Campaign.id == campaign_id)
                    .with_for_update(skip_locked=True)
                )
                if obj and obj.status == "queued" and obj.job_id is None:
                    obj.status = "paused_provider"
                    obj.reason = (
                        "Не удалось подготовить запуск. Проверьте конфигурацию и журнал сервера."
                    )
                else:
                    continue
        elif obj.job_id:
            run = db.scalar(select(jobs.Run).where(jobs.Run.id == obj.job_id).with_for_update())
            if not run:
                obj.status = "paused_provider"
                obj.reason = "Запуск не найден"
            elif obj.status == "cancel_requested":
                busy,task=_locked_waiting_disclosure(db,run)
                if busy: continue
                if task and task.status=='unknown_remote_outcome':
                    obj.status='cancelled'
                    obj.reason='Кампания отменена; исход отправленной проверки неизвестен, повтор запрещён.'
                    db.commit()
                    continue
                if task and task.status=='queued':
                    task.status,task.error,task.lease='paused_review','Кампания отменена',0
                before = run.status
                if run.status in ("running", "pause_requested", "cancel_requested"):
                    run.status = "cancel_requested"
                elif run.status not in ("succeeded", "failed", "cancelled", "unknown_remote_outcome"):
                    run.status = "cancelled"
                if before != run.status:
                    jobs.log(db, run)
                if run.status in ("succeeded", "failed", "cancelled", "unknown_remote_outcome"):
                    obj.status = "cancelled"
            elif obj.status == "pause_requested":
                before = run.status
                if run.status == "running":
                    run.status = "pause_requested"
                elif run.status in ("queued", "waiting_retry", "waiting_disclosure"):
                    busy,task=_locked_waiting_disclosure(db,run)
                    if busy: continue
                    if task and task.status=='unknown_remote_outcome':
                        obj.status='paused_provider'
                        obj.reason='Неизвестен исход проверки контекста; автоматический повтор запрещён.'
                        db.commit()
                        continue
                    run.status = "paused_user"
                    obj.status = "paused_user"
                elif run.status == "succeeded":
                    obj.status = "paused_review"
                    obj.reason = "Примите текущую сцену перед переходом к следующей."
                elif run.status == "paused_user":
                    obj.status = "paused_user"
                elif run.status in (
                    "paused_provider",
                    "paused_stale",
                    "unknown_remote_outcome",
                    "failed",
                    "cancelled",
                ):
                    obj.status = "paused_provider"
                    obj.reason = run.error or run.status
                if before != run.status:
                    jobs.log(db, run)
            elif run.status == "succeeded":
                if uncertain_campaign_run(run):
                    obj.status = 'paused_review'
                    obj.reason = 'История запуска содержит неизвестный исход или исчерпанный лимит попыток.'
                    db.commit()
                    continue
                try:
                    _require_campaign_run_route(obj, run)
                except (HTTPException, KeyError, TypeError, AttributeError):
                    obj.status = 'paused_stale'
                    obj.reason = 'Маршрут запуска не совпадает со снимком кампании.'
                    db.commit()
                    continue
                if obj.branch_id:
                    workflow_mode = obj.config_snapshot.get("campaign_workflow_mode")
                    if workflow_mode == "batch_draft":
                        try:
                            advance_batch_step(db, obj, run)
                        except (HTTPException, ValueError, KeyError, TypeError, AttributeError, IndexError):
                            obj.status = "paused_review"
                            obj.reason = "Пакет остановлен: независимая проверка и её доказательства не подтверждены."
                        db.commit()
                        continue
                    if workflow_mode == "guided":
                        obj.status = "paused_review"
                        obj.reason = "Проверьте сцену и подтвердите переход к следующей."
                        db.commit()
                        continue
                    if workflow_mode == "semi_auto":
                        from .qualification import qualifies_for_automatic_acceptance
                        ch = chapter(db, obj.project_id, obj.chapter_id)
                        try:
                            qualified = (not uncertain_campaign_run(run)
                                         and qualifies_for_automatic_acceptance(db, run, ch.book_id)
                                         and provider_steps_verified(run,db))
                        except (HTTPException, KeyError, TypeError, AttributeError, IndexError, ValueError):
                            qualified = False
                        if not qualified:
                            obj.status = "paused_review"
                            obj.reason = "Автопереход недоступен: независимая квалификация не подтверждена."
                            db.commit()
                            continue
                    try:
                        accept_local_step(db, obj, run)
                        obj.cursor += 1
                        obj.job_id = None
                        if obj.cursor < len(obj.scene_ids):
                            obj.status = "queued"
                            obj.reason = None
                        else:
                            begin_branch_audit(db, obj)
                    except HTTPException as exc:
                        obj.status = "paused_review"
                        obj.reason = str(exc.detail)
                else:
                    obj.status = "paused_review"
                    obj.reason = "Примите текущую сцену перед переходом к следующей."
            elif run.status == "paused_review":
                if not _queue_semi_auto_branch_repair(db, obj, run):
                    obj.status = "paused_review"
                    obj.reason = run.error or "Требуется проверка автора."
            elif run.status == "paused_provider" and run.error in {
                "invalid_structured_output",
                "incomplete",
                "empty_result",
            }:
                if not _queue_semi_auto_branch_repair(db, obj, run):
                    obj.status = "paused_provider"
                    obj.reason = run.error or run.status
            elif run.status in (
                "failed",
                "cancelled",
                "paused_provider",
                "paused_stale",
                "unknown_remote_outcome",
            ):
                obj.status = "paused_provider"
                obj.reason = run.error or run.status
        db.commit()
