"""Version-bound delegated disclosure and isolated scene-only proof tasks.

The operator's decision authorizes only the selected disclosure; it is not a
review, acceptance, identity proof, or a mutation of existing canon.
"""

import hashlib
import json
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, ForeignKey, Integer, String, UniqueConstraint, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import literature, providers
from .assertion_anchors import AssertionTimeAnchor
from .branches import main_branch
from .db import Base, get_db

router = APIRouter(tags=["Сверка временных привязок"])

# Produced by executing contract_sha256() from git revision 9d8b48b.  Keep the
# v2 validator below unchanged: this identifies the old instruction and schema,
# independent of later edits to the live worker's prompt or output schema.
LEGACY_V2_CONTRACT_SHA256 = "be43a52ea5508a03ff5073a00385c8af6f48269c7e65fb1f17b2cd3e7ead6cb3"


class DisclosureTask(Base):
    __tablename__ = "anchor_disclosure_tasks"
    __table_args__ = (UniqueConstraint("project_id", "request_key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"), index=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"))
    anchor_id: Mapped[str] = mapped_column(ForeignKey("world_assertion_time_anchors.id"))
    request_key: Mapped[str] = mapped_column(String(128))
    body_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    phase: Mapped[str] = mapped_column(String(16), default="first")
    snapshot: Mapped[dict] = mapped_column(JSON)
    snapshot_hash: Mapped[str] = mapped_column(String(64))
    first_result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    second_result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    lease: Mapped[int] = mapped_column(Integer, default=0)
    fence: Mapped[int] = mapped_column(Integer, default=0)
    due: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[int] = mapped_column(Integer)


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operator: Literal["delegated_codex", "owner"]
    expected_revision_id: str = Field(min_length=1, max_length=36)
    expected_canon_head_id: str = Field(min_length=1, max_length=36)
    anchor_id: str = Field(min_length=1, max_length=36)
    expected_anchor_version: int = Field(strict=True, ge=1)
    expected_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    fields: list[Literal["subject", "value", "holder"]] = Field(min_length=1, max_length=3)
    reviewers: list[providers.Target] = Field(min_length=2, max_length=2)
    supporting_quotes: list[str] = Field(min_length=1, max_length=8)
    reason: str = Field(min_length=1, max_length=2000)


def encoded(payload):
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(payload):
    return hashlib.sha256(encoded(payload).encode()).hexdigest()


def public(task, proof_current=None, *, db=None):
    result = {"id": task.id, "status": task.status, "phase": task.phase, "error": task.error,
            "project_id": task.project_id, "scene_id": task.scene_id, "revision_id": task.revision_id,
            "anchor_id": task.anchor_id, "operator": task.snapshot["operator"], "approval": "declared_unverified",
            "fields": task.snapshot["fields"], "reason": task.snapshot["reason"],
            "supporting_quotes": task.snapshot["payload"]["supporting_quotes"],
            "anchor_version": task.snapshot["payload"]["anchor_version"],
            "fingerprint": task.snapshot["payload"]["fingerprint"], "created_at": task.created_at,
            "first_result": task.first_result, "second_result": task.second_result}
    from .anchor_disclosure_continuation import continuation_allowed
    result["continuation_allowed"] = bool(db is not None and continuation_allowed(db, task))
    result["snapshot_hash"] = task.snapshot_hash
    result["source_canon_head_id"] = task.snapshot.get("canon_head_id")
    result["local_certificate_allowed"], result["local_certificate"] = False, None
    if db is not None and task.status == "succeeded":
        from .anchor_local_certificate import availability
        result["local_certificate_allowed"], result["local_certificate"] = availability(db, task)
    if proof_current is not None:
        result["proof_current"] = proof_current
    return result


def freeze_bindings(db, bindings):
    from .capabilities import manual
    from .jobs import known_identity_overlap, quality_identity_overlap

    selected = []
    if not isinstance(bindings, list) or len(bindings) != 2:
        raise HTTPException(409, "Выберите две модели проверки")
    for role, binding in zip(("continuity_reviewer", "style_reviewer"), bindings, strict=True):
        connection, model, family = providers.get_binding(db, binding)
        if connection.provider == "gemini":
            raise HTTPException(409, "Google API отключён для этой сверки")
        providers.require_operation(connection, model, family, role, operation="structured")
        overrides = manual(db, connection.id, model.model, family)
        flags = overrides.flags if overrides else {}
        selected.append({"connection_id": connection.id, "provider": connection.provider,
                         "model": model.model, "family": family, "credential_generation": connection.generation,
                         "resolved_model": (model.probes or {}).get("resolved/" + family),
                         "input_limit": flags.get("input_limit", model.input_limit),
                         "shared_window": flags.get("shared_window"),
                         "catalog_output_limit": flags.get("output_limit", model.output_limit),
                         "output_limit": binding.get("output_limit")})
    if (selected[0]["provider"] == selected[1]["provider"] or known_identity_overlap(*selected)
        or quality_identity_overlap(*selected)):
        raise HTTPException(409, "Для сверки назначьте модели разных провайдеров")
    return selected


def preflight_new_disclosure(snapshot):
    """Reject provably impossible selected limits before either paid reviewer runs.

    Only new tasks use this guard. Existing idempotency keys and frozen tasks
    retain their original semantics. Local byte estimation matches the worker's
    fallback for GigaChat and DeepSeek; for OpenAI it is a conservative screen,
    not a substitute for its exact remote token count.
    """
    from .capabilities import explicit_context_limit, generation_limits
    from .anchor_disclosure_worker import (
        DisclosureReview, INSTRUCTION, V3_CONTRACT_SHA256,
        DisclosureReviewV4, INSTRUCTION_V4, V4_CONTRACT_SHA256,
    )
    from .jobs import strict_schema

    contract = snapshot["worker_contract_sha256"]
    if contract == V3_CONTRACT_SHA256:
        instruction, schema = INSTRUCTION, strict_schema(DisclosureReview)
    elif contract == V4_CONTRACT_SHA256:
        instruction, schema = INSTRUCTION_V4, strict_schema(DisclosureReviewV4)
    else:
        raise HTTPException(409, "Версия проверки не поддерживается")
    material = instruction + encoded(snapshot["payload"]) + json.dumps(schema, ensure_ascii=False)
    for binding in snapshot["bindings"]:
        cap, output = generation_limits(binding, explicit_context_limit(binding), 3000)
        requested = binding.get("output_limit")
        if requested is not None and output < requested:
            raise HTTPException(409, {"code": "disclosure_preflight_not_started",
                "message": "Выбранный лимит ответа недоступен по настройкам модели. Сверка не запущена; измените лимит или настройки."})
        if cap <= 0 or len(material.encode("utf-8")) > cap * 0.9:
            raise HTTPException(409, {"code": "disclosure_preflight_not_started",
                "message": "Не удалось подтвердить, что сцена и выбранный лимит поместятся в контекст модели. Сверка не запущена; оценка может быть излишне строгой."})


@router.post("/projects/{project_id}/scenes/{scene_id}/anchor-disclosures", status_code=202)
def start(project_id: str, scene_id: str, body: Request,
          idempotency_key: str = Header(min_length=1, max_length=128), db: Session = Depends(get_db)):
    from .jobs import accepted_scene_anchor_evidence, scene_context
    from .settings import policies
    from .anchor_disclosure_worker import contract_sha256

    literature.project(db, project_id, True)
    body_hash = digest(body.model_dump())
    old = db.scalar(select(DisclosureTask).where(DisclosureTask.project_id == project_id,
                                                  DisclosureTask.request_key == idempotency_key))
    if old:
        if old.scene_id != scene_id or old.body_hash != body_hash:
            raise HTTPException(409, "Ключ запроса уже использован для другого решения")
        return public(old)
    scene = literature.scene(db, project_id, scene_id)
    revision = db.get(literature.Revision, body.expected_revision_id)
    branch = main_branch(db, project_id)
    anchor = db.get(AssertionTimeAnchor, body.anchor_id)
    if (scene.revision_id != body.expected_revision_id or branch.canon_head_id != body.expected_canon_head_id
        or not revision or revision.scene_id != scene_id or not anchor or anchor.project_id != project_id
        or anchor.scene_id != scene_id or anchor.revision_id != revision.id
        or anchor.version != body.expected_anchor_version or anchor.fingerprint != body.expected_fingerprint):
        raise HTTPException(409, "Версия сцены, канона или привязки изменилась")
    evidence = accepted_scene_anchor_evidence(db, project_id, scene_id, revision.id)
    entry = next((item for item in evidence if item["anchor_id"] == anchor.id), None)
    current_source = scene_context(db, project_id, scene_id)
    unresolved = next((item for item in current_source.get("accepted_scene_anchor_evidence", [])
                       if item["anchor_id"] == anchor.id), None)
    if (not entry or not unresolved or not unresolved["redacted_fields"]
        or len(set(body.fields)) != len(body.fields) or set(body.fields) != set(entry["redacted_fields"])):
        raise HTTPException(409, "Для полной сверки выберите все скрытые поля подтверждённой привязки")
    if (not body.reason.strip() or len(set(body.supporting_quotes)) != len(body.supporting_quotes)
        or any(not quote.strip() or len(quote) > 4000 or revision.text.count(quote) != 1 for quote in body.supporting_quotes)):
        raise HTTPException(422, "Для каждого основания нужна уникальная дословная цитата сцены")
    fact = db.get(literature.Fact, anchor.fact_id)
    values = {key: getattr(fact, key) for key in ("subject", "value", "holder")
              if key in body.fields or key in entry}
    values["predicate"] = entry["predicate"]
    if any(not isinstance(value, str) or not value.strip() for value in values.values()):
        raise HTTPException(409, "Разрешённое поле отсутствует")
    # Avoid concurrent paid jobs for the same anchor, regardless of key.
    active = db.scalar(select(DisclosureTask.id).where(
        DisclosureTask.project_id == project_id, DisclosureTask.scene_id == scene_id,
        DisclosureTask.revision_id == revision.id, DisclosureTask.anchor_id == anchor.id,
        DisclosureTask.status.in_(["queued", "running", "unknown_remote_outcome"])).limit(1))
    if active:
        raise HTTPException(409, "Сверка этой привязки выполняется или её исход неизвестен")
    snapshot = {"operator": body.operator, "approval": "declared_unverified",
                "fields": sorted(body.fields), "reason": body.reason, "canon_head_id": branch.canon_head_id,
                "worker_contract_sha256": contract_sha256(),
                "base_manifest_hash": literature.manifest_hash(scene_context(db, project_id, scene_id, include_disclosure=False)),
                "requested_bindings": [target.model_dump() for target in body.reviewers],
                "bindings": freeze_bindings(db, [target.model_dump() for target in body.reviewers]),
                "policy": policies(db)["values"],
                "payload": {"scene_text": revision.text, "revision_id": revision.id,
                            "anchor_id": anchor.id, "anchor_version": anchor.version,
                            "fingerprint": anchor.fingerprint, "anchor_quote": fact.quote,
                            "predicate": entry["predicate"],
                            "fields": values, "supporting_quotes": body.supporting_quotes}}
    from .anchor_disclosure_worker import V3_CONTRACT_SHA256
    if snapshot["worker_contract_sha256"] != V3_CONTRACT_SHA256:
        from .anchor_disclosure_v4 import citation_manifest, V4_CONTRACT_SHA256
        if snapshot["worker_contract_sha256"] != V4_CONTRACT_SHA256:
            raise HTTPException(409, "Версия проверки не поддерживается")
        snapshot["payload"]["citations"] = citation_manifest(revision.text, body.supporting_quotes)
    preflight_new_disclosure(snapshot)
    task = DisclosureTask(id=literature.uid(), project_id=project_id, scene_id=scene_id,
                          revision_id=revision.id, anchor_id=anchor.id, request_key=idempotency_key,
                          body_hash=body_hash, status="queued", phase="first", snapshot=snapshot,
                          snapshot_hash=digest(snapshot), created_at=providers.now())
    db.add(task)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "Конкурирующий запрос изменил состояние сверки")
    return public(task)


@router.get("/projects/{project_id}/scenes/{scene_id}/anchor-disclosures/{task_id}")
def get_task(project_id: str, scene_id: str, task_id: str, db: Session = Depends(get_db)):
    literature.project(db, project_id)
    literature.scene(db, project_id, scene_id)
    task = db.get(DisclosureTask, task_id)
    if not task or task.project_id != project_id or task.scene_id != scene_id:
        raise HTTPException(404, "Сверка не найдена")
    if task.status == "succeeded":
        from .jobs import scene_context
        try:
            source = scene_context(db, project_id, scene_id)
        except HTTPException:
            return public(task, False, db=db)
        proof_ids = {item.get("disclosure_proof", {}).get("task_id")
                     for item in source.get("accepted_scene_anchor_evidence", [])}
        return public(task, task.id in proof_ids, db=db)
    return public(task, db=db)


@router.get("/projects/{project_id}/scenes/{scene_id}/anchor-disclosures")
def preview(project_id: str, scene_id: str, db: Session = Depends(get_db)):
    """Owner-only preview. Reading a value here never sends it to a model."""
    from .jobs import scene_context

    literature.project(db, project_id, True)
    scene = literature.scene(db, project_id, scene_id)
    branch = main_branch(db, project_id)
    evidence = scene_context(db, project_id, scene_id).get("accepted_scene_anchor_evidence", [])
    proof_ids = {entry.get("disclosure_proof", {}).get("task_id") for entry in evidence}
    anchors = []
    for entry in evidence:
        if not entry["redacted_fields"]:
            continue
        fact = db.get(literature.Fact, entry["fact_id"])
        fields = {name: getattr(fact, name) for name in entry["redacted_fields"]
                  if name in {"subject", "value", "holder"}}
        transmitted = {name: getattr(fact, name) for name in ("subject", "value", "holder")
                       if name in fields or name in entry}
        if "predicate" in entry:
            transmitted["predicate"] = entry["predicate"]
        anchors.append({"anchor_id": entry["anchor_id"], "anchor_version": entry["anchor_version"],
                        "fingerprint": entry["fingerprint"], "quote": entry["quote"],
                        "redacted_fields": entry["redacted_fields"], "field_values": fields,
                        "transmitted_fields": transmitted})
    models = []
    for connection, model in db.execute(select(providers.Connection, providers.Catalog).join(
        providers.Catalog, providers.Catalog.connection_id == providers.Connection.id
    ).where(providers.Connection.enabled.is_(True), providers.Catalog.state == "available")).all():
        if connection.provider not in {"openai", "gigachat", "deepseek", "ollama"}:
            continue
        target = {"connection_id": connection.id, "model": model.model}
        try:
            _, _, family = providers.get_binding(db, target)
            providers.require_operation(connection, model, family, "continuity_reviewer", operation="structured")
        except HTTPException:
            continue
        models.append({"connection_id": connection.id, "connection_name": connection.name,
                       "provider": connection.provider, "model": model.model, "family": family})
    models.sort(key=lambda item: (item["provider"], item["connection_name"], item["model"]))
    problem = None if len({model["provider"] for model in models}) >= 2 else "Нужны структурно проверенные модели двух разных провайдеров"
    tasks = db.scalars(select(DisclosureTask).where(
        DisclosureTask.project_id == project_id, DisclosureTask.scene_id == scene_id,
    ).order_by(DisclosureTask.created_at.desc(), DisclosureTask.id.desc()).limit(20)).all()
    return {"revision_id": scene.revision_id, "canon_head_id": branch.canon_head_id,
            "anchors": anchors, "models": models,
            "model_problem": problem, "tasks": [public(task, task.id in proof_ids, db=db) if task.status == "succeeded"
                                                  else public(task, db=db) for task in tasks]}


def current(db, task, base_source=None):
    """Check every input again while the caller holds the project lock."""
    from .jobs import scene_context
    from .anchor_disclosure_worker import contract_sha256, contract_sha256_v3, V3_CONTRACT_SHA256
    from .anchor_disclosure_v4 import V4_CONTRACT_SHA256
    snap = task.snapshot
    if not isinstance(snap, dict) or digest(snap) != task.snapshot_hash:
        return False
    stored_contract = snap.get("worker_contract_sha256")
    supported = ((stored_contract == V4_CONTRACT_SHA256 and (task.status == "succeeded" or contract_sha256() == V4_CONTRACT_SHA256))
                 or (stored_contract == V3_CONTRACT_SHA256 and (task.status == "succeeded" or contract_sha256_v3() == V3_CONTRACT_SHA256))
                 or (stored_contract == LEGACY_V2_CONTRACT_SHA256 and task.status == "succeeded"))
    if not supported:
        return False
    if snap.get("continuation"):
        from .anchor_disclosure_continuation import lineage_valid

        if not lineage_valid(db, task):
            return False
    try:
        project = db.get(literature.Project, task.project_id)
        scene = literature.scene(db, task.project_id, task.scene_id)
        revision = db.get(literature.Revision, task.revision_id)
        anchor = db.get(AssertionTimeAnchor, task.anchor_id)
        branch = main_branch(db, task.project_id)
        payload = snap["payload"]
        if (not project or project.status != "active" or scene.revision_id != task.revision_id or not revision or revision.scene_id != task.scene_id
            or revision.text != payload["scene_text"] or revision.sha256 != literature.digest(revision.text)
            or branch.canon_head_id != snap["canon_head_id"] or not anchor
            or anchor.project_id != task.project_id or anchor.scene_id != task.scene_id
            or anchor.revision_id != task.revision_id or anchor.id != payload["anchor_id"]
            or anchor.version != payload["anchor_version"] or anchor.fingerprint != payload["fingerprint"]):
            return False
        base_source = base_source if base_source is not None else scene_context(
            db, task.project_id, task.scene_id, include_disclosure=False)
        if literature.manifest_hash(base_source) != snap["base_manifest_hash"]:
            return False
        return freeze_bindings(db, snap["requested_bindings"]) == snap["bindings"]
    except (HTTPException, KeyError, TypeError, ValueError):
        return False


def locked(db, task_id):
    # Project first: normal canon/scene updates serialize on the same lock.
    preliminary = db.get(DisclosureTask, task_id)
    if not preliminary:
        return None
    literature.project(db, preliminary.project_id, lock=True)
    return db.scalar(select(DisclosureTask).where(DisclosureTask.id == task_id)
                     .with_for_update().execution_options(populate_existing=True))


def claim(db, task_id):
    task = locked(db, task_id)
    if not task or task.status != "queued":
        return None
    if not current(db, task):
        task.status, task.error, task.lease = "paused_stale", "Исходные данные или настройки изменились", 0
        return None
    if task.phase not in {"first", "second"} or (task.phase == "second" and not task.first_result):
        task.status, task.error = "paused_review", "Не подтверждён предыдущий этап"
        return None
    task.status, task.lease, task.fence = "running", providers.now() + 900, task.fence + 1
    payload_text = encoded(task.snapshot["payload"])
    return {"fence": task.fence, "phase": task.phase,
            "worker_contract_sha256": task.snapshot["worker_contract_sha256"],
            "binding": task.snapshot["bindings"][0 if task.phase == "first" else 1],
            "payload": task.snapshot["payload"], "payload_text": payload_text,
            "payload_sha256": hashlib.sha256(payload_text.encode()).hexdigest()}


RESULT_REJECTIONS = {
    "result_missing": "Ответ или его структура отсутствует",
    "transport_unverified": "Не подтверждён реальный транспорт провайдера",
    "route_mismatch": "Ответ не соответствует закреплённому подключению и модели",
    "actual_model_missing": "Провайдер не сообщил фактическую модель",
    "actual_model_mismatch": "Фактическая модель отличается от закреплённой",
    "response_id_missing": "Провайдер не сообщил идентификатор ответа",
    "source_hash_mismatch": "Ответ относится к другому снимку запроса",
    "anchor_mismatch": "Ответ относится к другой версии привязки или цитате",
    "verdict_incomplete": "Не указаны корректный статус или объяснение",
    "supporting_quotes_invalid": "Не подтверждены цитаты из сцены",
    "field_coverage_invalid": "Проверены не все поля или есть повторения",
    "field_evidence_invalid": "Не подтверждены выводы или цитаты отдельных полей",
    "field_status_invalid": "Для поля указан некорректный статус проверки",
    "field_reason_missing": "Для поля не указано объяснение проверки",
    "field_quote_not_input": "Цитата поля отсутствует среди исходных разрешённых цитат",
    "field_quote_ambiguous": "Цитата поля неоднозначна в тексте сцены",
    "field_verdict_conflict": "Общий положительный вывод противоречит оценке поля",
    "contract_obsolete": "Версия незавершённой проверки устарела",
    "citation_manifest_invalid": "Нарушена связь разрешённых цитат с текстом сцены",
    "citation_ids_invalid": "Оценка ссылается на неподтверждённый или повторный идентификатор цитаты",
}


def result_rejection(task, result, binding):
    """Use each version's frozen verifier; never persist raw diagnostic text."""
    from .anchor_disclosure_worker import V3_CONTRACT_SHA256
    from .anchor_disclosure_v4 import V4_CONTRACT_SHA256, result_rejection_v4
    version = task.snapshot.get("worker_contract_sha256")
    if version == LEGACY_V2_CONTRACT_SHA256:
        if task.status != "succeeded":
            return "contract_obsolete"
        from .anchor_disclosure_v2 import result_rejection_v2
        return result_rejection_v2(task, result, binding)
    if version == V3_CONTRACT_SHA256:
        from .anchor_disclosure_v3 import result_rejection_v3
        return result_rejection_v3(task, result, binding)
    if version == V4_CONTRACT_SHA256:
        return result_rejection_v4(task, result, binding)
    return "contract_obsolete"


def verified_result(task, result, binding):
    return result_rejection(task, result, binding) is None


def complete(db, task_id, fence, result=None, error=None):
    from .literature import distinct_scene_reviewers

    task = locked(db, task_id)
    if not task or task.status != "running" or task.fence != fence:
        return
    task.lease = 0
    # A concurrent edit cannot turn an uncertain paid request into a safe
    # retryable stale outcome: preserve uncertainty before checking freshness.
    if error == "unknown_remote_outcome":
        task.status, task.error = "unknown_remote_outcome", "Исход запроса и его стоимость неизвестны"
        return
    if not current(db, task):
        task.status, task.error = "paused_stale", "Исходные данные или настройки изменились"
        return
    if error:
        if error == "local_capacity":
            task.status, task.due, task.error = "queued", providers.now() + 5, None
            return
        task.status = ("unknown_remote_outcome" if error == "unknown_remote_outcome" else
                       "paused_stale" if error == "route_changed" else "paused_provider")
        task.error = "Проверка модели не завершена: " + str(error)[:400]
        return
    binding = task.snapshot["bindings"][0 if task.phase == "first" else 1]
    rejected = result_rejection(task, result, binding)
    if rejected:
        task.status, task.error = "paused_review", f"{RESULT_REJECTIONS[rejected]} ({rejected})"
        return
    if task.phase == "first":
        task.first_result = result
        if result["output"]["status"] != "PASS":
            task.status, task.error = "paused_review", "Первый проверяющий не подтвердил утверждение"
        else:
            task.phase, task.status, task.due = "second", "queued", 0
        return
    first = task.first_result
    if (not verified_result(task, first, task.snapshot["bindings"][0])
        or first["provider"] == result["provider"] or not distinct_scene_reviewers(first, result)):
        task.status, task.error = "paused_review", "Не подтверждена независимость двух моделей"
        return
    task.second_result = result
    if result["output"]["status"] == "PASS":
        task.status, task.error = "succeeded", None
    else:
        task.status, task.error = "paused_review", "Второй проверяющий не подтвердил утверждение"


def apply_verified(db, project_id, scene_id, base_source):
    """Overlay only still-valid, two-provider proofs onto this exact base snapshot."""
    from .literature import distinct_scene_reviewers

    entries = base_source.get("accepted_scene_anchor_evidence", [])
    if not entries:
        return base_source
    tasks = db.scalars(select(DisclosureTask).where(
        DisclosureTask.project_id == project_id, DisclosureTask.scene_id == scene_id,
        DisclosureTask.revision_id == base_source.get("scene_revision_id"),
        DisclosureTask.status == "succeeded",
    ).order_by(DisclosureTask.created_at.desc(), DisclosureTask.id.desc())).all()
    result = dict(base_source)
    result["accepted_scene_anchor_evidence"] = [dict(item) for item in entries]
    for item in result["accepted_scene_anchor_evidence"]:
        for task in tasks:
            if task.anchor_id != item["anchor_id"]:
                continue
            first, second = task.first_result, task.second_result
            from .anchor_local_certificate import LocalCertificate, valid_certificate

            certificate = db.scalar(select(LocalCertificate).where(LocalCertificate.task_id == task.id))
            if certificate and not valid_certificate(db, certificate, task):
                continue
            if current(db, task, base_source):
                verified = (verified_result(task, first, task.snapshot["bindings"][0])
                    and verified_result(task, second, task.snapshot["bindings"][1])
                    and first["provider"] != second["provider"] and distinct_scene_reviewers(first, second)
                    and first["output"]["status"] == "PASS" and second["output"]["status"] == "PASS")
                certificate = None  # Issuance alone must not change the existing full-review snapshot.
            else:
                verified = bool(certificate)
            if not verified or set(task.snapshot["fields"]) != set(item["redacted_fields"]):
                continue
            for field in task.snapshot["fields"]:
                item[field] = task.snapshot["payload"]["fields"][field]
            item["redacted_fields"] = []
            item["disclosure_proof"] = {"task_id": task.id, "snapshot_hash": task.snapshot_hash,
                                        "operator": task.snapshot["operator"],
                                        "first_provider": first["provider"], "first_model": first["actual_model"],
                                        "first_result_sha256": digest(first),
                                        "second_provider": second["provider"], "second_model": second["actual_model"],
                                        "second_result_sha256": digest(second)}
            if certificate:
                item["disclosure_proof"]["local_certificate"] = {
                    "id": certificate.id, "sha256": certificate.certificate_sha256,
                }
            break
    return result
