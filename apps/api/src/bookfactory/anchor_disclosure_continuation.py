"""One explicit, lineage-bound continuation of an incomplete second reviewer."""

import copy
import re
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import ForeignKey, Integer, String, UniqueConstraint, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import literature, providers
from .anchor_disclosure import DisclosureTask, digest, freeze_bindings, public, verified_result
from .capabilities import explicit_context_limit, generation_limits
from .db import Base, get_db

router = APIRouter(tags=["Сверка временных привязок"])


class Continuation(Base):
    __tablename__ = "anchor_disclosure_continuations"
    __table_args__ = (UniqueConstraint("project_id", "request_key"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"))
    source_task_id: Mapped[str] = mapped_column(ForeignKey("anchor_disclosure_tasks.id"), unique=True)
    child_task_id: Mapped[str] = mapped_column(ForeignKey("anchor_disclosure_tasks.id"), unique=True)
    request_key: Mapped[str] = mapped_column(String(128))
    output_limit: Mapped[int] = mapped_column(Integer)
    operator: Mapped[str] = mapped_column(String(24))
    source_snapshot_hash: Mapped[str] = mapped_column(String(64))
    first_result_hash: Mapped[str] = mapped_column(String(64))
    source_terminal_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[int] = mapped_column(Integer)


class ContinueRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    output_limit: int = Field(strict=True, ge=16, le=128000)
    operator: Literal["owner", "delegated_codex"]


def incomplete_eligible(error):
    """Only a definite incomplete response with no known conflicting cause."""
    prefix = "Проверка модели не завершена: incomplete"
    if error == prefix:
        return True  # Historical responses did not preserve the provider's reason.
    if not isinstance(error, str):
        return False
    match = re.fullmatch(re.escape(prefix) +
        r";finish=(length|unknown)(?:;prompt=([0-9]{1,10}))?(?:;completion=([0-9]{1,10}))?(?:;reasoning=([0-9]{1,10}))?", error)
    return bool(match and all(value is None or int(value) <= 2147483647 for value in match.groups()[1:]))


def terminal_hash(task):
    return digest({"status": task.status, "phase": task.phase, "error": task.error})


def continuation_allowed(db, source, output_limit=16000):
    """Advisory owner UI flag; the POST repeats all checks under project lock."""
    from .anchor_disclosure import current
    try:
        if (source.status != "paused_provider" or source.phase != "second"
            or not incomplete_eligible(source.error) or source.lease != 0
            or source.second_result is not None or source.snapshot.get("continuation")
            or not current(db, source)
            or not verified_result(source, source.first_result, source.snapshot["bindings"][0])
            or source.first_result["output"].get("status") != "PASS"
            or db.scalar(select(Continuation.id).where(Continuation.source_task_id == source.id))
            or db.scalar(select(DisclosureTask.id).where(
                DisclosureTask.project_id == source.project_id, DisclosureTask.scene_id == source.scene_id,
                DisclosureTask.revision_id == source.revision_id, DisclosureTask.anchor_id == source.anchor_id,
                DisclosureTask.status.in_(["queued", "running", "unknown_remote_outcome"])).limit(1))):
            return False
        requested = copy.deepcopy(source.snapshot["requested_bindings"])
        requested[1]["output_limit"] = output_limit
        binding = freeze_bindings(db, requested)
        original = source.snapshot["bindings"]
        old_second, new_second = dict(original[1]), dict(binding[1])
        old_limit = generation_limits(old_second, explicit_context_limit(old_second), 3000)[1]
        old_second.pop("output_limit", None)
        new_second.pop("output_limit", None)
        return bool(binding[0] == original[0] and old_second == new_second and output_limit > old_limit
                    and generation_limits(binding[1], explicit_context_limit(binding[1]), 3000)[1] == output_limit)
    except (HTTPException, AttributeError, KeyError, TypeError, ValueError, IndexError):
        return False


def lineage_valid(db: Session, child: DisclosureTask, *, historical: bool = False) -> bool:
    """Revalidate immutable lineage; historical mode is only for separately validated certificates."""
    try:
        return _lineage_valid(db, child, historical=historical)
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def _lineage_valid(db: Session, child: DisclosureTask, *, historical: bool) -> bool:
    from .anchor_disclosure import current
    lineage = child.snapshot.get("continuation")
    link = db.scalar(select(Continuation).where(Continuation.child_task_id == child.id))
    if lineage is None:
        return link is None
    if not link or not isinstance(lineage, dict):
        return False
    source = db.get(DisclosureTask, link.source_task_id)
    if (not source or source.project_id != child.project_id or source.scene_id != child.scene_id
        or source.revision_id != child.revision_id or source.anchor_id != child.anchor_id
        or source.status != "paused_provider" or source.phase != "second"
        or not incomplete_eligible(source.error) or source.second_result is not None
        or source.snapshot.get("continuation") or digest(source.snapshot) != source.snapshot_hash
        or source.snapshot_hash != link.source_snapshot_hash
        or terminal_hash(source) != link.source_terminal_hash
        or digest(source.first_result) != link.first_result_hash
        or digest(child.first_result) != link.first_result_hash
        or lineage != {"source_task_id": source.id, "source_snapshot_hash": link.source_snapshot_hash,
                       "first_result_hash": link.first_result_hash, "source_terminal_hash": link.source_terminal_hash,
                       "operator": link.operator,
                       "output_limit": link.output_limit}
        or source.snapshot.get("payload") != child.snapshot.get("payload")
        or (not historical and not current(db, source))):
        return False
    before = source.snapshot
    after = child.snapshot
    if any(before.get(key) != after.get(key) for key in (
        "operator", "approval", "fields", "reason", "canon_head_id", "worker_contract_sha256",
        "base_manifest_hash", "policy", "payload")):
        return False
    if (before["requested_bindings"][0] != after["requested_bindings"][0]
        or before["bindings"][0] != after["bindings"][0]):
        return False
    old_target, new_target = dict(before["requested_bindings"][1]), dict(after["requested_bindings"][1])
    old_binding, new_binding = dict(before["bindings"][1]), dict(after["bindings"][1])
    old_target.pop("output_limit", None)
    old_binding.pop("output_limit", None)
    if (new_target.pop("output_limit", None) != link.output_limit
        or new_binding.pop("output_limit", None) != link.output_limit
        or old_target != new_target or old_binding != new_binding):
        return False
    if historical:
        # A certificate must not silently adopt a later validator contract.
        from .anchor_disclosure_v3 import result_rejection_v3
        from .anchor_local_certificate import V3_CONTRACT_SHA256
        from .anchor_disclosure_v4 import V4_CONTRACT_SHA256, result_rejection_v4
        version = source.snapshot.get("worker_contract_sha256")
        validator = result_rejection_v3 if version == V3_CONTRACT_SHA256 else result_rejection_v4 if version == V4_CONTRACT_SHA256 else None
        first_valid = bool(validator and validator(source, source.first_result, source.snapshot["bindings"][0]) is None)
    else:
        first_valid = verified_result(source, source.first_result, source.snapshot["bindings"][0])
    return bool(first_valid and source.first_result["output"].get("status") == "PASS")


@router.post("/projects/{project_id}/scenes/{scene_id}/anchor-disclosures/{task_id}/continue", status_code=202)
def continue_second(project_id: str, scene_id: str, task_id: str, body: ContinueRequest,
                    idempotency_key: str = Header(min_length=1, max_length=128), db: Session = Depends(get_db)):
    """Never retry a first reviewer or an uncertain remote outcome."""
    from .anchor_disclosure import current

    literature.project(db, project_id, True)
    old_link = db.scalar(select(Continuation).where(
        Continuation.project_id == project_id, Continuation.request_key == idempotency_key))
    if old_link:
        old_child = db.get(DisclosureTask, old_link.child_task_id)
        if (old_link.source_task_id != task_id or old_link.operator != body.operator
            or old_link.output_limit != body.output_limit or not old_child or old_child.scene_id != scene_id):
            raise HTTPException(409, "Ключ продолжения уже использован для другого запроса")
        return public(old_child)
    source = db.scalar(select(DisclosureTask).where(DisclosureTask.id == task_id).with_for_update())
    if (not source or source.project_id != project_id or source.scene_id != scene_id):
        raise HTTPException(404, "Сверка не найдена")
    if (source.status != "paused_provider" or source.phase != "second"
        or not incomplete_eligible(source.error) or source.lease != 0
        or source.second_result is not None or source.snapshot.get("continuation")
        or not current(db, source)):
        raise HTTPException(409, "Продолжить можно только незавершённый второй ответ с актуальными данными")
    first = source.first_result
    if not verified_result(source, first, source.snapshot["bindings"][0]) or first["output"].get("status") != "PASS":
        raise HTTPException(409, "Первый результат не подтверждён")
    if db.scalar(select(Continuation.id).where(Continuation.source_task_id == source.id)):
        raise HTTPException(409, "Для этой сверки уже создано единственное продолжение")
    active = db.scalar(select(DisclosureTask.id).where(
        DisclosureTask.project_id == project_id, DisclosureTask.scene_id == scene_id,
        DisclosureTask.revision_id == source.revision_id, DisclosureTask.anchor_id == source.anchor_id,
        DisclosureTask.status.in_(["queued", "running", "unknown_remote_outcome"])).limit(1))
    if active:
        raise HTTPException(409, "Для этой привязки уже идёт сверка или исход неизвестен")
    snap = copy.deepcopy(source.snapshot)
    requested = copy.deepcopy(snap["requested_bindings"])
    requested[1]["output_limit"] = body.output_limit
    binding = freeze_bindings(db, requested)
    if binding[0] != snap["bindings"][0]:
        raise HTTPException(409, "Первая модель изменилась")
    old_second, new_second = dict(snap["bindings"][1]), dict(binding[1])
    old_limit = generation_limits(old_second, explicit_context_limit(old_second), 3000)[1]
    old_second.pop("output_limit", None)
    new_second.pop("output_limit", None)
    if (old_second != new_second or generation_limits(binding[1], explicit_context_limit(binding[1]), 3000)[1] != body.output_limit
        or body.output_limit <= old_limit):
        raise HTTPException(409, "Вторая модель изменилась или новый лимит недоступен")
    link_id, child_id = literature.uid(), literature.uid()
    first_hash = digest(first)
    snap["requested_bindings"], snap["bindings"] = requested, binding
    snap["continuation"] = {"source_task_id": source.id, "source_snapshot_hash": source.snapshot_hash,
                            "first_result_hash": first_hash, "source_terminal_hash": terminal_hash(source),
                            "operator": body.operator,
                            "output_limit": body.output_limit}
    child = DisclosureTask(id=child_id, project_id=project_id, scene_id=scene_id,
                           revision_id=source.revision_id, anchor_id=source.anchor_id,
                           request_key="continuation:" + link_id, body_hash=digest(snap["continuation"]),
                           status="queued", phase="second", snapshot=snap, snapshot_hash=digest(snap),
                           first_result=copy.deepcopy(first), second_result=None, created_at=providers.now())
    link = Continuation(id=link_id, project_id=project_id, source_task_id=source.id, child_task_id=child_id,
                        request_key=idempotency_key, output_limit=body.output_limit, operator=body.operator,
                        source_snapshot_hash=source.snapshot_hash, first_result_hash=first_hash,
                        source_terminal_hash=terminal_hash(source), created_at=providers.now())
    db.add(child)
    db.flush()
    db.add(link)
    db.commit()
    return public(child)
