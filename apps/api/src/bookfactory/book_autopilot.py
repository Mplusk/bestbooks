"""Whole-book scaffolding from an approved plan and multi-chapter autopilot orchestration."""

from __future__ import annotations

import hashlib
import json
import time
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import JSON, ForeignKey, Integer, String, Text, UniqueConstraint, exists, select
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import branches, campaigns, files, jobs, providers, semantic
from .db import Base, get_db
from .literature import (
    PlanningDocument,
    Revision,
    Scene,
    book,
    digest,
    now as dt_now,
    project,
    uid,
)

router = APIRouter(tags=["Автопилот книги"])

ALLOWED_EXPORT_FORMATS = {"txt", "md", "docx", "epub", "pdf"}
TERMINAL_STATUSES = {"succeeded", "cancelled", "failed"}
ACTIVE_STATUSES = {
    "queued",
    "running",
    "auditing_book",
    "exporting",
    "pause_requested",
    "cancel_requested",
}
PAUSED_STATUSES = {"paused_review", "paused_provider", "paused_stale", "paused_user"}


def _ts() -> int:
    return int(time.time())


class BookAutopilotRun(Base):
    __tablename__ = "book_autopilot_runs"
    __table_args__ = (
        UniqueConstraint("project_id", "book_id", "request_key", name="uq_book_autopilot_request"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    book_id: Mapped[str] = mapped_column(ForeignKey("literature_books.id"), index=True)
    request_key: Mapped[str] = mapped_column(String(128))
    body_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    workflow_mode: Mapped[str] = mapped_column(String(24), default="semi_auto")
    chapter_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    cursor: Mapped[int] = mapped_column(Integer, default=0)
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    current_branch_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    current_campaign_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    book_audit_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    export_formats: Mapped[list[str]] = mapped_column(JSON, default=list)
    export_file_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    instructions: Mapped[str] = mapped_column(Text, default="")
    config_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[int] = mapped_column(Integer, default=_ts)
    updated_at: Mapped[int] = mapped_column(Integer, default=_ts)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ScaffoldEntityInput(StrictModel):
    name: str = Field(min_length=1, max_length=300)
    kind: Literal["character", "place", "item", "rule"] = "character"
    description: str = Field(default="", max_length=8000)
    aliases: list[str] = Field(default_factory=list, max_length=20)


class ScaffoldSceneInput(StrictModel):
    title: str = Field(min_length=1, max_length=300)
    plan_text: str = Field(min_length=1, max_length=12000)
    pov_name: str | None = Field(default=None, max_length=300)
    location_name: str | None = Field(default=None, max_length=300)
    time_offset: int | None = Field(default=None, ge=0, le=1_000_000)


class ScaffoldChapterInput(StrictModel):
    title: str = Field(min_length=1, max_length=300)
    scenes: list[ScaffoldSceneInput] = Field(min_length=1, max_length=20)


class ScaffoldPlanOutput(StrictModel):
    entities: list[ScaffoldEntityInput] = Field(default_factory=list)
    chapters: list[ScaffoldChapterInput] = Field(min_length=1, max_length=60)


class ScaffoldBookInput(StrictModel):
    plan_document_id: str | None = Field(default=None, max_length=36)
    instructions: str = Field(default="", max_length=8000)
    chapters: list[ScaffoldChapterInput] | None = Field(default=None, max_length=60)
    entities: list[ScaffoldEntityInput] = Field(default_factory=list, max_length=200)
    create_entities: bool = True
    start_at: int | None = Field(default=None, ge=0, le=10_000_000)
    time_step: int = Field(default=10, ge=1, le=10000)


class BookAutopilotInput(StrictModel):
    workflow_mode: Literal["semi_auto", "batch_draft", "guided"] = "semi_auto"
    chapter_ids: list[str] | None = Field(default=None, max_length=100)
    instructions: str = Field(default="", max_length=8000)
    auto_audit_book: bool = True
    auto_export: bool = True
    export_formats: list[Literal["txt", "md", "docx", "epub", "pdf"]] = Field(
        default_factory=lambda: ["epub", "docx"]
    )

    @field_validator("export_formats")
    @classmethod
    def check_formats(cls, value: list[str]) -> list[str]:
        seen = []
        for fmt in value:
            if fmt not in seen:
                seen.append(fmt)
        return seen


def _encode(db: Session, obj: BookAutopilotRun) -> dict:
    current_campaign = None
    if obj.current_campaign_id:
        camp = db.get(campaigns.Campaign, obj.current_campaign_id)
        if camp:
            current_campaign = campaigns.show(camp)
    exported = []
    if obj.export_file_ids:
        for fid in obj.export_file_ids:
            row = db.get(files.FileObject, fid)
            if row and row.project_id == obj.project_id:
                exported.append(files.info(row))
    total_chapters = len(obj.chapter_ids or [])
    completed_chapters = min(obj.cursor, total_chapters)
    return {
        "id": obj.id,
        "project_id": obj.project_id,
        "book_id": obj.book_id,
        "status": obj.status,
        "workflow_mode": obj.workflow_mode,
        "chapter_ids": list(obj.chapter_ids or []),
        "cursor": obj.cursor,
        "completed_chapters": completed_chapters,
        "total_chapters": total_chapters,
        "current_chapter_id": (
            obj.chapter_ids[obj.cursor]
            if obj.chapter_ids and 0 <= obj.cursor < len(obj.chapter_ids)
            else None
        ),
        "current_branch_id": obj.current_branch_id,
        "current_campaign_id": obj.current_campaign_id,
        "current_campaign": current_campaign,
        "book_audit_id": obj.book_audit_id,
        "export_formats": list(obj.export_formats or []),
        "export_file_ids": list(obj.export_file_ids or []),
        "exported_files": exported,
        "instructions": obj.instructions,
        "config": dict(obj.config_snapshot or {}),
        "reason": obj.reason,
        "created_at": obj.created_at,
        "updated_at": obj.updated_at,
    }


def _generate_scaffold_with_planner(
    db: Session,
    project_id: str,
    book_obj,
    plan_text: str,
    extra_instructions: str,
) -> ScaffoldPlanOutput:
    """Ask the configured planner role to split a book plan into chapters, scenes and entities."""
    profile = providers.effective(db, project_id, book_obj.id)
    binding = profile["bindings"].get("planner")
    if not binding:
        raise HTTPException(409, "Для нарезки плана настройте модель роли planner")
    conn, model_row, family = providers.get_binding(db, binding)
    providers.require_operation(conn, model_row, family, "planner")
    from .settings import limits as get_limits, policies as get_policies, prompts as get_prompts

    resolved_binding = {
        **binding,
        "provider": conn.provider,
        "family": family,
        "input_limit": model_row.input_limit,
        "catalog_output_limit": model_row.output_limit,
        "credential_generation": conn.generation,
    }
    schema = jobs.strict_schema(ScaffoldPlanOutput)
    api = providers.adapter(conn)
    if (
        conn.provider == "ollama"
        and resolved_binding["model"].casefold().partition(":")[0] in jobs.OLLAMA_GLM_STRUCTURED_MODELS
    ):
        api.structured_glm_reasoning_effort = "high"
    try:
        prompt = (
            "Разбей утверждённый план книги на последовательные главы и конкретные сцены.\n"
            "Для каждой сцены задай короткое название, подробный пошаговый план из 4–6 конкретных сюжетных битов "
            "(вход в сцену, цель и конфликт, поворот/открытие, эмоциональный финал и мостик к следующей сцене, "
            "какие герои присутствуют), имя главного POV-персонажа (если есть) и название локации.\n"
            "Также перечисли ВСЕХ упоминаемых именованных персонажей, локации и ключевые предметы в entities "
            "(с вариантами/сокращениями имён в aliases, чтобы дальнейшая проверка канона не создавала неизвестных сущностей).\n"
            "Верни строго JSON по схеме без лишнего текста."
        )
        custom_prompt = get_prompts(db)["values"].get("planner")
        if custom_prompt:
            prompt += "\n" + custom_prompt
        payload = json.dumps(
            {
                "книга": {"id": book_obj.id, "title": book_obj.title, "description": book_obj.description},
                "план": plan_text,
                "указания_автора": extra_instructions,
                "политики": get_policies(db)["values"],
            },
            ensure_ascii=False,
        )
        limit_values = get_limits(db)["values"]
        budget = min(128000, max(8000, int(limit_values.get("writer_output", 16000))))
        result = api.generate(resolved_binding["model"], family, prompt, payload, budget, schema=schema)
        return ScaffoldPlanOutput.model_validate_json(result.text)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(409, f"Не удалось разбить план на главы и сцены: {exc}") from exc
    finally:
        api.close()


def _upsert_entities(
    db: Session,
    project_id: str,
    entities_input: list[ScaffoldEntityInput],
) -> tuple[dict[str, semantic.Entity], list[dict]]:
    existing = db.scalars(
        select(semantic.Entity).where(semantic.Entity.project_id == project_id)
    ).all()
    by_key: dict[str, semantic.Entity] = {}
    for item in existing:
        by_key[semantic.entity_name_key(item.name)] = item
        for alias in item.aliases or []:
            if isinstance(alias, str) and alias.strip():
                by_key.setdefault(semantic.entity_name_key(alias), item)
    created = []
    for spec in entities_input:
        key = semantic.entity_name_key(spec.name)
        if not key or key in by_key:
            continue
        aliases = [a.strip() for a in spec.aliases if a.strip() and semantic.entity_name_key(a) != key]
        row = semantic.Entity(
            id=uid(),
            project_id=project_id,
            name=spec.name.strip(),
            kind=spec.kind,
            description=spec.description.strip(),
            aliases=aliases,
        )
        db.add(row)
        db.flush()
        by_key[key] = row
        for alias in aliases:
            by_key.setdefault(semantic.entity_name_key(alias), row)
        created.append({"id": row.id, "name": row.name, "kind": row.kind})
    return by_key, created


@router.post("/projects/{project_id}/books/{book_id}/scaffold-plan", status_code=201)
def scaffold_book_from_plan(
    project_id: str,
    book_id: str,
    body: ScaffoldBookInput,
    db: Session = Depends(get_db),
):
    """Turn a book plan into ordered chapters, empty scenes, approved scene plans, scopes, and entities."""
    project(db, project_id, True, lock=True)
    book_obj = book(db, project_id, book_id)

    plan_doc = None
    if body.plan_document_id:
        plan_doc = db.get(PlanningDocument, body.plan_document_id)
        if not plan_doc or plan_doc.project_id != project_id:
            raise HTTPException(404, "Документ плана не найден")
    elif body.chapters is None:
        plan_doc = db.scalar(
            select(PlanningDocument)
            .where(
                PlanningDocument.project_id == project_id,
                PlanningDocument.kind == "plan",
                PlanningDocument.approved_at.is_not(None),
            )
            .order_by(PlanningDocument.approved_at.desc(), PlanningDocument.created_at.desc())
            .limit(1)
        )
        if not plan_doc:
            plan_doc = db.scalar(
                select(PlanningDocument)
                .where(PlanningDocument.project_id == project_id, PlanningDocument.kind == "concept")
                .order_by(PlanningDocument.created_at.desc())
                .limit(1)
            )

    if body.chapters is not None:
        scaffold = ScaffoldPlanOutput(entities=body.entities, chapters=body.chapters)
    else:
        plan_text = plan_doc.content if plan_doc else (book_obj.description or book_obj.title)
        if not plan_text or not plan_text.strip():
            raise HTTPException(409, "Нет текста плана или описания книги для разбиения на главы")
        scaffold = _generate_scaffold_with_planner(
            db, project_id, book_obj, plan_text, body.instructions
        )

    all_entities = list(body.entities) + list(scaffold.entities)
    if body.create_entities:
        # Ensure POVs and locations mentioned in scenes are registered too so
        # later scene extraction/validation can resolve them immediately.
        for ch in scaffold.chapters:
            for sc in ch.scenes:
                if sc.pov_name:
                    all_entities.append(ScaffoldEntityInput(name=sc.pov_name, kind="character"))
                if sc.location_name:
                    all_entities.append(ScaffoldEntityInput(name=sc.location_name, kind="place"))
        entity_map, created_entities = _upsert_entities(db, project_id, all_entities)
    else:
        entity_map, created_entities = _upsert_entities(db, project_id, [])

    existing_chapters = db.scalars(
        select(campaigns.Chapter).where(
            campaigns.Chapter.project_id == project_id, campaigns.Chapter.book_id == book_id
        )
    ).all()
    next_chapter_order = max((c.order for c in existing_chapters), default=0) + 1
    existing_scenes = db.scalars(
        select(Scene).where(Scene.project_id == project_id, Scene.book_id == book_id)
    ).all()
    next_scene_order = max((s.order for s in existing_scenes), default=0) + 1
    existing_scopes = db.scalars(
        select(semantic.SceneScope)
        .join(Scene, Scene.id == semantic.SceneScope.scene_id)
        .where(semantic.SceneScope.project_id == project_id, Scene.book_id == book_id)
    ).all()
    next_reading = max((sc.reading_order or 0 for sc in existing_scopes), default=0) + 1
    if body.start_at is not None:
        current_at = body.start_at
    else:
        max_at = max((sc.at for sc in existing_scopes if sc.at is not None), default=None)
        current_at = (max_at + body.time_step) if max_at is not None else 0

    main_b = db.scalar(
        select(branches.Branch).where(
            branches.Branch.project_id == project_id,
            branches.Branch.is_main.is_(True),
        )
    )
    approved_ts = dt_now()
    created_chapters = []
    for ch_spec in scaffold.chapters:
        ch = campaigns.Chapter(
            id=uid(),
            project_id=project_id,
            book_id=book_id,
            title=ch_spec.title.strip(),
            order=next_chapter_order,
        )
        next_chapter_order += 1
        db.add(ch)
        db.flush()

        ch_scenes = []
        for idx, sc_spec in enumerate(ch_spec.scenes, start=1):
            sc = Scene(
                id=uid(),
                project_id=project_id,
                book_id=book_id,
                title=sc_spec.title.strip(),
                order=next_scene_order,
            )
            next_scene_order += 1
            db.add(sc)
            db.flush()

            empty_rev = Revision(
                id=uid(),
                scene_id=sc.id,
                text="",
                sha256=digest(""),
                source="human",
            )
            db.add(empty_rev)
            db.flush()
            sc.revision_id = empty_rev.id

            if main_b is not None:
                db.add(
                    branches.BranchHead(
                        branch_id=main_b.id,
                        scene_id=sc.id,
                        draft_revision_id=empty_rev.id,
                        accepted_revision_id=None,
                    )
                )

            db.add(campaigns.ChapterScene(chapter_id=ch.id, scene_id=sc.id, order=idx))

            scene_plan_content = sc_spec.plan_text.strip()
            if sc_spec.location_name:
                scene_plan_content = f"Локация: {sc_spec.location_name.strip()}\n\n{scene_plan_content}"
            if sc_spec.pov_name:
                scene_plan_content = f"POV: {sc_spec.pov_name.strip()}\n{scene_plan_content}"

            scene_plan = PlanningDocument(
                id=uid(),
                project_id=project_id,
                kind="plan",
                title=f"План сцены: {sc.title}"[:300],
                content=scene_plan_content,
                sha256=digest(scene_plan_content),
                origin="manual",
                approved_at=approved_ts,
            )
            db.add(scene_plan)
            db.flush()

            pov_entity = (
                entity_map.get(semantic.entity_name_key(sc_spec.pov_name))
                if sc_spec.pov_name
                else None
            )
            scene_at = (
                (body.start_at if body.start_at is not None else 0) + sc_spec.time_offset
                if sc_spec.time_offset is not None
                else current_at
            )
            if sc_spec.time_offset is None:
                current_at += body.time_step
            db.add(
                semantic.SceneScope(
                    scene_id=sc.id,
                    project_id=project_id,
                    at=scene_at,
                    reading_order=next_reading,
                    layer="reality",
                    calendar_id="story",
                    plan_id=scene_plan.id,
                    pov_id=pov_entity.id if pov_entity and pov_entity.kind == "character" else None,
                )
            )
            next_reading += 1
            ch_scenes.append(
                {"scene_id": sc.id, "title": sc.title, "plan_id": scene_plan.id, "at": scene_at}
            )
        created_chapters.append({"chapter_id": ch.id, "title": ch.title, "scenes": ch_scenes})

    db.commit()
    return {
        "project_id": project_id,
        "book_id": book_id,
        "created_entities": created_entities,
        "chapters": created_chapters,
    }


@router.post("/projects/{project_id}/books/{book_id}/autopilot", status_code=202)
def start_book_autopilot(
    project_id: str,
    book_id: str,
    body: BookAutopilotInput,
    idempotency_key: str | None = Header(default=None, max_length=128),
    db: Session = Depends(get_db),
):
    """Queue a whole-book multi-chapter autopilot run."""
    project(db, project_id, True, lock=True)
    book(db, project_id, book_id)

    req_key = (idempotency_key or "").strip() or f"auto:{uid()}"
    payload = body.model_dump()
    payload_hash = hashlib.sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()

    existing = db.scalar(
        select(BookAutopilotRun).where(
            BookAutopilotRun.project_id == project_id,
            BookAutopilotRun.book_id == book_id,
            BookAutopilotRun.request_key == req_key,
        )
    )
    if existing:
        if existing.body_hash != payload_hash:
            raise HTTPException(409, "Ключ запроса уже использован для другого автопилота книги")
        return _encode(db, existing)

    all_chapters = db.scalars(
        select(campaigns.Chapter)
        .where(campaigns.Chapter.project_id == project_id, campaigns.Chapter.book_id == book_id)
        .order_by(campaigns.Chapter.order, campaigns.Chapter.id)
    ).all()
    if not all_chapters:
        raise HTTPException(409, "В книге ещё нет глав. Сначала создайте или нарежьте главы по плану.")

    if body.chapter_ids is not None:
        by_id = {ch.id: ch for ch in all_chapters}
        if len(set(body.chapter_ids)) != len(body.chapter_ids) or any(cid not in by_id for cid in body.chapter_ids):
            raise HTTPException(422, "Некорректный список глав книги")
        selected_ids = list(body.chapter_ids)
    else:
        selected_ids = [ch.id for ch in all_chapters]

    if not selected_ids:
        raise HTTPException(409, "Не выбрана ни одна глава")

    non_empty = [
        cid for cid in selected_ids if campaigns.chapter_json(db, db.get(campaigns.Chapter, cid))["scene_ids"]
    ]
    if not non_empty:
        raise HTTPException(409, "В выбранных главах нет ни одной сцены")

    style_doc = db.scalar(
        select(PlanningDocument).where(
            PlanningDocument.project_id == project_id,
            PlanningDocument.kind == "style",
            PlanningDocument.approved_at.is_not(None),
        ).limit(1)
    )
    if not style_doc:
        raise HTTPException(409, "Перед запуском автопилота утвердите стиль проекта")

    blocked_run_id = _open_project_source_fence_run_id(db, project_id)
    if blocked_run_id:
        raise HTTPException(
            409,
            "В проекте есть задача с неизвестным исходом (блокировка данных и настроек). "
            "Откройте страницу «Задачи», проверьте остановку старого исполнителя и нажмите «Подтвердить остановку».",
        )

    active_conflict = db.scalar(
        select(BookAutopilotRun).where(
            BookAutopilotRun.project_id == project_id,
            BookAutopilotRun.book_id == book_id,
            BookAutopilotRun.status.in_(sorted(ACTIVE_STATUSES)),
        ).limit(1)
    )
    if active_conflict:
        raise HTTPException(409, "Для этой книги уже выполняется автопилот")

    obj = BookAutopilotRun(
        id=uid(),
        project_id=project_id,
        book_id=book_id,
        request_key=req_key,
        body_hash=payload_hash,
        status="queued",
        workflow_mode=body.workflow_mode,
        chapter_ids=non_empty,
        cursor=0,
        attempt=0,
        export_formats=list(body.export_formats),
        export_file_ids=[],
        instructions=body.instructions,
        config_snapshot={
            "auto_audit_book": body.auto_audit_book,
            "auto_export": body.auto_export,
        },
        reason="Ожидает запуска первой главы.",
        created_at=_ts(),
        updated_at=_ts(),
    )
    db.add(obj)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(
            select(BookAutopilotRun).where(
                BookAutopilotRun.project_id == project_id,
                BookAutopilotRun.book_id == book_id,
                BookAutopilotRun.request_key == req_key,
            )
        )
        if existing and existing.body_hash == payload_hash:
            return _encode(db, existing)
        raise HTTPException(409, "Ключ запроса уже использован для другого автопилота книги")
    db.refresh(obj)
    return _encode(db, obj)


@router.get("/projects/{project_id}/books/{book_id}/autopilot")
def list_book_autopilots(project_id: str, book_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    book(db, project_id, book_id)
    rows = db.scalars(
        select(BookAutopilotRun)
        .where(BookAutopilotRun.project_id == project_id, BookAutopilotRun.book_id == book_id)
        .order_by(BookAutopilotRun.created_at.desc(), BookAutopilotRun.id.desc())
        .limit(20)
    ).all()
    return [_encode(db, row) for row in rows]


@router.get("/book-autopilots/{autopilot_id}")
def get_book_autopilot(autopilot_id: str, db: Session = Depends(get_db)):
    obj = db.get(BookAutopilotRun, autopilot_id)
    if not obj:
        raise HTTPException(404, "Автопилот книги не найден")
    project(db, obj.project_id)
    return _encode(db, obj)


@router.post("/book-autopilots/{autopilot_id}/{action}")
def book_autopilot_action(
    autopilot_id: str,
    action: Literal["pause", "resume", "cancel"],
    db: Session = Depends(get_db),
):
    obj = db.scalar(
        select(BookAutopilotRun).where(BookAutopilotRun.id == autopilot_id).with_for_update()
    )
    if not obj:
        raise HTTPException(404, "Автопилот книги не найден")
    project(db, obj.project_id, True)

    if action == "pause":
        if obj.status in {"queued", "running"}:
            if obj.current_campaign_id:
                camp = db.get(campaigns.Campaign, obj.current_campaign_id)
                if camp and camp.status in {"queued", "running"}:
                    camp.status = "pause_requested" if camp.job_id else "paused_user"
            obj.status = "pause_requested" if obj.current_campaign_id else "paused_user"
            obj.reason = "Приостановлено автором."
    elif action == "cancel":
        if obj.status not in TERMINAL_STATUSES:
            if obj.current_campaign_id:
                camp = db.get(campaigns.Campaign, obj.current_campaign_id)
                if camp and camp.status not in {"accepted", "cancelled"}:
                    camp.status = "cancel_requested" if camp.job_id else "cancelled"
            obj.status = "cancel_requested" if obj.current_campaign_id else "cancelled"
            obj.reason = "Отменено автором."
    elif action == "resume":
        if obj.status not in PAUSED_STATUSES:
            raise HTTPException(409, "Автопилот не находится на паузе")
        if obj.current_campaign_id:
            camp = db.scalar(
                select(campaigns.Campaign)
                .where(campaigns.Campaign.id == obj.current_campaign_id)
                .with_for_update()
            )
            if camp and camp.status == "accepted":
                obj.current_campaign_id = None
                obj.current_branch_id = None
                obj.cursor += 1
                obj.status = "queued"
                obj.reason = None
            elif camp and camp.status in {"paused_user", "paused_provider", "paused_review"}:
                campaigns.campaign_action(camp.id, "resume", db=db)
                obj.status = "running"
                obj.reason = f"Возобновлена глава {obj.cursor + 1} из {len(obj.chapter_ids)}."
            elif camp and camp.status in {"queued", "running", "auditing", "needs_audit"}:
                obj.status = "running"
                obj.reason = None
            else:
                # Stale/cancelled chapter campaign -> start fresh branch & campaign on next tick.
                obj.current_campaign_id = None
                obj.current_branch_id = None
                obj.attempt += 1
                obj.status = "queued"
                obj.reason = None
        else:
            obj.attempt += 1
            obj.status = "queued"
            obj.reason = None

    obj.updated_at = _ts()
    db.commit()
    db.refresh(obj)
    return _encode(db, obj)


def _chapter_pending_scenes(
    db: Session, project_id: str, chapter_id: str, workflow_mode: str
) -> tuple[list[str], Literal["write", "review"]]:
    ch = campaigns.chapter(db, project_id, chapter_id)
    scene_ids = campaigns.chapter_json(db, ch)["scene_ids"]
    if not scene_ids:
        return [], "write"
    scenes = {sid: db.get(Scene, sid) for sid in scene_ids}

    def _is_empty_draft(sid: str) -> bool:
        sc = scenes.get(sid)
        rev = db.get(Revision, sc.revision_id) if sc and sc.revision_id else None
        return not sc or not rev or (not rev.text.strip() and sc.accepted_revision_id != rev.id)

    if workflow_mode == "batch_draft":
        pending = [sid for sid in scene_ids if _is_empty_draft(sid)]
        return pending, "write"
    first_unaccepted = next(
        (
            idx
            for idx, sid in enumerate(scene_ids)
            if not scenes.get(sid)
            or not scenes[sid].revision_id
            or scenes[sid].accepted_revision_id != scenes[sid].revision_id
        ),
        None,
    )
    if first_unaccepted is None:
        return [], "write"
    remaining = scene_ids[first_unaccepted:]
    # Guarded branch write requires empty drafts; if the leading unaccepted
    # scene(s) already contain draft prose, review/accept them instead of failing.
    first_empty = _is_empty_draft(remaining[0])
    batch: list[str] = []
    for sid in remaining:
        if _is_empty_draft(sid) != first_empty:
            break
        batch.append(sid)
    return batch, ("write" if first_empty else "review")


def _build_chapter_autopilot_instructions(db: Session, obj: BookAutopilotRun) -> str:
    """Build bounded chapter writing instructions with rolling prior-chapter recap and canon entity discipline."""
    parts: list[str] = []
    base = (obj.instructions or "").strip()
    if base:
        parts.append(base[:3600])

    total_chapters = len(obj.chapter_ids or [])
    if total_chapters > 1:
        parts.append(
            f"Границы главы ({obj.cursor + 1} из {total_chapters}): пиши и проверяй только события "
            "утверждённого плана текущей сцены и главы. Общее описание проекта/книги охватывает всю "
            "книгу целиком — события следующих глав происходят позже и не являются противоречием "
            "или незавершённостью текущей сцены."
        )

    # Rolling recap of up to 3 most recent already-completed chapters so even
    # lightweight writer models preserve plot momentum, tone, and chapter bridges.
    prior_ids = list((obj.chapter_ids or [])[: obj.cursor])[-3:]
    recap_lines: list[str] = []
    recap_budget = 2400
    for ch_id in prior_ids:
        ch = db.get(campaigns.Chapter, ch_id)
        if not ch or ch.project_id != obj.project_id:
            continue
        scene_ids = campaigns.chapter_json(db, ch)["scene_ids"]
        scene_snippets: list[str] = []
        for sid in scene_ids[-2:]:
            sc = db.get(Scene, sid)
            if not sc:
                continue
            rev_id = sc.accepted_revision_id or sc.revision_id
            rev = db.get(Revision, rev_id) if rev_id else None
            text = (rev.text or "").strip() if rev else ""
            if not text:
                continue
            excerpt = text if len(text) <= 420 else f"{text[:180].rstrip()} … {text[-220:].lstrip()}"
            excerpt = " ".join(excerpt.split())
            scene_snippets.append(f"• {sc.title}: {excerpt}")
        if scene_snippets:
            block = f"Глава «{ch.title}»:\n" + "\n".join(scene_snippets)
            if sum(len(x) for x in recap_lines) + len(block) <= recap_budget:
                recap_lines.append(block)
    if recap_lines:
        parts.append(
            "Контекст предыдущих глав (продолжай сюжет и эмоциональную линию без противоречий):\n"
            + "\n".join(recap_lines)
        )

    # Compact canon entity roster so lightweight writers stay grounded and avoid
    # spawning unregistered named entities that stall formal validation.
    entities = db.scalars(
        select(semantic.Entity)
        .where(semantic.Entity.project_id == obj.project_id)
        .order_by(semantic.Entity.name)
        .limit(30)
    ).all()
    if entities:
        roster = ", ".join(
            f"{e.name} ({e.kind})" for e in entities if isinstance(e.name, str) and e.name.strip()
        )
        if roster:
            parts.append(
                "Дисциплина канона и сцен: строго следуй пошаговым битам плана сцены, используй "
                "зарегистрированные сущности канона и не вводи случайных новых именованных персонажей "
                f"без опоры на план. Известные сущности: {roster[:900]}."
            )
    else:
        parts.append(
            "Дисциплина сцен: строго следуй пошаговым битам плана сцены, избегай воды и повторов."
        )

    return "\n\n".join(parts)[:7800]


def _open_project_source_fence_run_id(db: Session, project_id: str) -> str | None:
    from .specialist_source_guard import SpecialistSourceFence, SpecialistSourceFenceRelease

    return db.scalar(
        select(SpecialistSourceFence.run_id)
        .where(
            SpecialistSourceFence.project_id == project_id,
            SpecialistSourceFence.status.in_(("running", "unknown_remote_outcome")),
            ~exists(
                select(SpecialistSourceFenceRelease.id).where(
                    SpecialistSourceFenceRelease.fence_id == SpecialistSourceFence.id
                )
            ),
        )
        .limit(1)
    )


def _autopilot_runtime_error_reason(exc: Exception) -> str:
    """Return a safe, user-facing explanation when a database guard or unexpected error stops a tick."""
    if isinstance(exc, DBAPIError):
        orig = getattr(exc, "orig", None)
        sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
        msg = str(orig or exc).casefold()
        if sqlstate == "55000" or "guard active" in msg or "disclosure active" in msg:
            return (
                "проект заблокирован незавершённой задачей с неизвестным исходом; "
                "подтвердите остановку исполнителя на странице «Задачи» и возобновите автопилот."
            )
        if sqlstate == "40001" or "busy" in msg:
            return "данные или настройки проекта временно заняты другой операцией; возобновите автопилот."
    return "не удалось подготовить шаг автопилота; проверьте состояние задач и журнала сервера."


def _export_book_artifacts(db: Session, obj: BookAutopilotRun) -> list[str]:
    from .transfers import export_book

    saved_ids = []
    for fmt in obj.export_formats or []:
        if fmt not in ALLOWED_EXPORT_FORMATS:
            continue
        result = export_book(obj.project_id, obj.book_id, fmt, db)
        quality = result.headers.get("X-BookFactory-Quality")
        row = files.save(
            db,
            obj.project_id,
            result.body,
            f"autopilot-{obj.book_id[:8]}.{fmt}",
            result.media_type,
            "export",
            quality,
        )
        saved_ids.append(row.id)
    return saved_ids


def tick_book_autopilots(db: Session):
    """Advance whole-book autopilot runs between chapters, audit, and final export."""
    ids = db.scalars(
        select(BookAutopilotRun.id).where(
            BookAutopilotRun.status.in_(sorted(ACTIVE_STATUSES))
        )
    ).all()
    for autopilot_id in ids:
        obj = db.scalar(
            select(BookAutopilotRun)
            .where(BookAutopilotRun.id == autopilot_id)
            .with_for_update(skip_locked=True)
        )
        if obj is None:
            continue

        if obj.status == "cancel_requested":
            if obj.current_campaign_id:
                camp = db.get(campaigns.Campaign, obj.current_campaign_id)
                if camp and camp.status not in {"accepted", "cancelled"}:
                    if camp.status not in {"cancel_requested"}:
                        camp.status = "cancel_requested" if camp.job_id else "cancelled"
                        db.commit()
                    if camp.status != "cancelled":
                        continue
            obj.status = "cancelled"
            obj.reason = obj.reason or "Отменено автором."
            obj.updated_at = _ts()
            db.commit()
            continue

        if obj.status == "pause_requested":
            if obj.current_campaign_id:
                camp = db.get(campaigns.Campaign, obj.current_campaign_id)
                if camp and camp.status in {"queued", "running", "auditing"}:
                    if camp.status != "pause_requested":
                        camp.status = "pause_requested" if camp.job_id else "paused_user"
                        db.commit()
                    if camp.status not in PAUSED_STATUSES and camp.status != "accepted":
                        continue
            obj.status = "paused_user"
            obj.reason = obj.reason or "Приостановлено автором."
            obj.updated_at = _ts()
            db.commit()
            continue

        if obj.status == "queued":
            if obj.cursor >= len(obj.chapter_ids or []):
                if obj.config_snapshot.get("auto_audit_book"):
                    obj.status = "auditing_book"
                    obj.reason = "Все главы готовы; выполняется финальный аудит книги."
                elif obj.config_snapshot.get("auto_export"):
                    obj.status = "exporting"
                    obj.reason = "Все главы готовы; формируется экспорт книги."
                else:
                    obj.status = "succeeded"
                    obj.reason = "Все главы книги завершены."
                obj.updated_at = _ts()
                db.commit()
                continue

            chapter_id = obj.chapter_ids[obj.cursor]
            try:
                pending_scenes, campaign_kind = _chapter_pending_scenes(
                    db, obj.project_id, chapter_id, obj.workflow_mode
                )
            except HTTPException as exc:
                obj.status = "paused_stale"
                obj.reason = str(exc.detail)
                obj.updated_at = _ts()
                db.commit()
                continue

            if not pending_scenes:
                obj.cursor += 1
                obj.current_campaign_id = None
                obj.current_branch_id = None
                obj.updated_at = _ts()
                db.commit()
                continue

            from .settings import limits as get_limits

            max_scenes = int(get_limits(db)["values"].get("max_scenes", 20))
            if len(pending_scenes) > max_scenes:
                pending_scenes = pending_scenes[:max_scenes]

            try:
                ch = campaigns.chapter(db, obj.project_id, chapter_id)
                branch_data = branches.create_branch(
                    obj.project_id,
                    branches.CreateBranch(title=f"Автопилот: {ch.title[:240]}"),
                    db=db,
                )
                branch_id = branch_data["id"]
                chapter_instructions = _build_chapter_autopilot_instructions(db, obj)
                camp_data = campaigns.create_campaign(
                    campaigns.CampaignInput(
                        project_id=obj.project_id,
                        chapter_id=chapter_id,
                        kind=campaign_kind,
                        scene_ids=pending_scenes,
                        instructions=chapter_instructions,
                        branch_id=branch_id,
                        workflow_mode=obj.workflow_mode,
                    ),
                    idempotency_key=f"book-autopilot:{obj.id}:{obj.cursor}:{obj.attempt}",
                    db=db,
                )
                obj = db.scalar(
                    select(BookAutopilotRun)
                    .where(BookAutopilotRun.id == autopilot_id)
                    .with_for_update()
                )
                obj.current_branch_id = branch_id
                obj.current_campaign_id = camp_data["id"]
                obj.status = "running"
                obj.reason = f"Глава {obj.cursor + 1} из {len(obj.chapter_ids)}: «{ch.title}»."
            except HTTPException as exc:
                obj = db.scalar(
                    select(BookAutopilotRun)
                    .where(BookAutopilotRun.id == autopilot_id)
                    .with_for_update()
                )
                if obj is None:
                    continue
                obj.status = "paused_provider"
                obj.reason = f"Глава {obj.cursor + 1}: {exc.detail}"
            except Exception as exc:
                db.rollback()
                obj = db.scalar(
                    select(BookAutopilotRun)
                    .where(BookAutopilotRun.id == autopilot_id)
                    .with_for_update()
                )
                if obj is None:
                    continue
                obj.status = "paused_provider"
                obj.reason = f"Глава {obj.cursor + 1}: {_autopilot_runtime_error_reason(exc)}"
            obj.updated_at = _ts()
            db.commit()
            continue

        if obj.status == "running":
            camp = (
                db.get(campaigns.Campaign, obj.current_campaign_id)
                if obj.current_campaign_id
                else None
            )
            if not camp:
                obj.status = "paused_stale"
                obj.reason = "Кампания текущей главы не найдена."
                obj.updated_at = _ts()
                db.commit()
                continue

            if camp.status == "accepted":
                obj.current_campaign_id = None
                obj.current_branch_id = None
                chapter_id = (
                    obj.chapter_ids[obj.cursor]
                    if obj.chapter_ids and 0 <= obj.cursor < len(obj.chapter_ids)
                    else None
                )
                more_in_chapter = []
                if chapter_id:
                    try:
                        more_in_chapter, _ = _chapter_pending_scenes(
                            db, obj.project_id, chapter_id, obj.workflow_mode
                        )
                    except HTTPException:
                        more_in_chapter = []
                if more_in_chapter:
                    obj.attempt += 1
                    obj.status = "queued"
                    obj.reason = f"Глава {obj.cursor + 1}: переход к следующим сценам главы."
                else:
                    obj.cursor += 1
                    obj.attempt = 0
                    obj.status = "queued"
                    obj.reason = f"Глава {obj.cursor} принята; переход к следующей."
            elif camp.status in {"queued", "running", "auditing"}:
                obj.reason = (
                    camp.reason
                    or f"Глава {obj.cursor + 1}/{len(obj.chapter_ids)}: сцена {min(camp.cursor + 1, len(camp.scene_ids))} из {len(camp.scene_ids)}."
                )
            elif camp.status == "needs_audit":
                obj.status = "paused_review"
                obj.reason = camp.reason or f"Глава {obj.cursor + 1} ожидает проверки и принятия."
            elif camp.status in {"paused_review", "paused_provider", "paused_stale", "paused_user"}:
                obj.status = camp.status
                obj.reason = camp.reason or f"Глава {obj.cursor + 1}: {camp.status}."
            elif camp.status == "cancelled":
                obj.status = "cancelled"
                obj.reason = camp.reason or "Кампания главы отменена."
            obj.updated_at = _ts()
            db.commit()
            continue

        if obj.status == "auditing_book":
            from . import book_audits

            if not obj.book_audit_id:
                try:
                    audit_data = book_audits.start_book_audit(obj.project_id, obj.book_id, db=db)
                    obj = db.scalar(
                        select(BookAutopilotRun)
                        .where(BookAutopilotRun.id == autopilot_id)
                        .with_for_update()
                    )
                    obj.book_audit_id = audit_data["id"]
                    obj.reason = "Выполняется финальный аудит всей книги."
                except HTTPException as exc:
                    obj = db.scalar(
                        select(BookAutopilotRun)
                        .where(BookAutopilotRun.id == autopilot_id)
                        .with_for_update()
                    )
                    if obj is None:
                        continue
                    if obj.config_snapshot.get("auto_export"):
                        obj.status = "exporting"
                        obj.reason = f"Финальный аудит пропущен ({exc.detail}); выполняется черновой экспорт."
                    else:
                        obj.status = "paused_review"
                        obj.reason = f"Не удалось запустить аудит книги: {exc.detail}"
                except Exception as exc:
                    db.rollback()
                    obj = db.scalar(
                        select(BookAutopilotRun)
                        .where(BookAutopilotRun.id == autopilot_id)
                        .with_for_update()
                    )
                    if obj is None:
                        continue
                    obj.status = "paused_provider"
                    obj.reason = f"Не удалось запустить аудит книги: {_autopilot_runtime_error_reason(exc)}"
                obj.updated_at = _ts()
                db.commit()
                continue

            audit_row = db.get(book_audits.BookAudit, obj.book_audit_id)
            if not audit_row:
                obj.status = "paused_stale"
                obj.reason = "Запись финального аудита книги не найдена."
            elif audit_row.status in {"queued", "running"}:
                pass
            elif audit_row.status == "PASS":
                if obj.config_snapshot.get("auto_export"):
                    obj.status = "exporting"
                    obj.reason = "Финальный аудит книги пройден; формируются файлы экспорта."
                else:
                    obj.status = "succeeded"
                    obj.reason = "Финальный аудит книги пройден."
            else:
                obj.status = "paused_review"
                obj.reason = f"Финальный аудит книги остановился со статусом {audit_row.status}."
            obj.updated_at = _ts()
            db.commit()
            continue

        if obj.status == "exporting":
            try:
                saved_ids = _export_book_artifacts(db, obj)
                obj.export_file_ids = saved_ids
                obj.status = "succeeded"
                obj.reason = "Книга готова и экспортирована."
            except HTTPException as exc:
                obj.status = "paused_review"
                obj.reason = f"Ошибка финального экспорта книги: {exc.detail}"
            except Exception as exc:
                db.rollback()
                obj = db.scalar(
                    select(BookAutopilotRun)
                    .where(BookAutopilotRun.id == autopilot_id)
                    .with_for_update()
                )
                if obj is None:
                    continue
                obj.status = "paused_provider"
                obj.reason = f"Ошибка финального экспорта книги: {_autopilot_runtime_error_reason(exc)}"
            obj.updated_at = _ts()
            db.commit()
