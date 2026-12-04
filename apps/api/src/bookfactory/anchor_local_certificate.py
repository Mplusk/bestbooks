"""Append-only carry-forward of scene-local disclosure evidence, never canon."""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, ForeignKey, Integer, String, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import literature, providers
from .assertion_anchors import AssertionTimeAnchor, assertion_fingerprint
from .branches import BranchHead, CanonCommit, main_branch
from .db import Base, get_db

router = APIRouter(tags=["Локальные сертификаты сверки"])

# Executed from the unmodified worker at git ac06c1e. Both historical response
# validators remain fixed independently of future prompts and output schemas.
V3_CONTRACT_SHA256 = "f49241a43992f5c8759ad9c60575ed132c3546c22e3824e5e1abb7ac2f8c1c59"


class LocalCertificate(Base):
    __tablename__ = "anchor_disclosure_local_certificates"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("anchor_disclosure_tasks.id"), unique=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"), index=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"))
    anchor_id: Mapped[str] = mapped_column(ForeignKey("world_assertion_time_anchors.id"), index=True)
    source_canon_head_id: Mapped[str] = mapped_column(ForeignKey("literature_canon_commits.id"))
    payload: Mapped[dict] = mapped_column(JSON)
    certificate_sha256: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[int] = mapped_column(Integer)


class CreateCertificate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_canon_head_id: str = Field(min_length=1, max_length=36)
    expected_snapshot_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


def commit_hash(commit):
    return literature.manifest_hash({key: getattr(commit, key) for key in (
        "id", "project_id", "branch_id", "parent_id", "scene_id", "revision_id",
        "validation_id", "snapshot", "fact_ids",
    )})


def proof_valid(task, *, db=None, historical=False):
    """Evaluate only frozen supported contracts, never current model settings."""
    from .anchor_disclosure import LEGACY_V2_CONTRACT_SHA256, digest
    from .anchor_disclosure_v2 import result_rejection_v2
    from .anchor_disclosure_v3 import result_rejection_v3
    from .anchor_disclosure_v4 import result_rejection_v4, V4_CONTRACT_SHA256

    if task.status != "succeeded" or not isinstance(task.snapshot, dict) or digest(task.snapshot) != task.snapshot_hash:
        return False
    version = task.snapshot.get("worker_contract_sha256")
    validator = (result_rejection_v2 if version == LEGACY_V2_CONTRACT_SHA256 else
                 result_rejection_v3 if version == V3_CONTRACT_SHA256 else
                 result_rejection_v4 if version == V4_CONTRACT_SHA256 else None)
    if not validator:
        return False
    if task.snapshot.get("continuation"):
        if db is None:
            return False
        from .anchor_disclosure_continuation import lineage_valid

        if not lineage_valid(db, task, historical=historical):
            return False
    try:
        bindings = task.snapshot["bindings"]
        first, second = task.first_result, task.second_result
        return bool(len(bindings) == 2 and validator(task, first, bindings[0]) is None
                    and validator(task, second, bindings[1]) is None
                    and first["output"]["status"] == second["output"]["status"] == "PASS"
                    and first["provider"] != second["provider"]
                    and literature.distinct_scene_reviewers(first, second))
    except (AttributeError, KeyError, TypeError, ValueError, IndexError):
        return False


def local_state(db, task):
    """Resolve exact current accepted evidence without trusting inference."""
    project = db.get(literature.Project, task.project_id)
    scene = db.get(literature.Scene, task.scene_id)
    revision = db.get(literature.Revision, task.revision_id)
    anchor = db.get(AssertionTimeAnchor, task.anchor_id)
    if not project or project.status != "active" or project.restored_unverified or not scene or not revision or not anchor:
        return None
    branch = main_branch(db, task.project_id)
    head = db.get(BranchHead, (branch.id, task.scene_id))
    fact = db.get(literature.Fact, anchor.fact_id)
    if (scene.project_id != task.project_id or revision.scene_id != scene.id
        or scene.revision_id != revision.id or scene.accepted_revision_id != revision.id
        or not head or head.draft_revision_id != revision.id or head.accepted_revision_id != revision.id
        or revision.sha256 != literature.digest(revision.text)
        or anchor.project_id != task.project_id or anchor.scene_id != scene.id or anchor.revision_id != revision.id
        or not fact or fact.project_id != task.project_id or fact.source_revision_id != revision.id
        or fact.status != "accepted" or not fact.quote or revision.text.count(fact.quote) != 1
        or assertion_fingerprint(fact, revision) != anchor.fingerprint):
        return None
    payload = task.snapshot.get("payload", {})
    fields, quotes = payload.get("fields"), payload.get("supporting_quotes")
    if (payload.get("scene_text") != revision.text or payload.get("revision_id") != revision.id
        or payload.get("anchor_id") != anchor.id or payload.get("anchor_version") != anchor.version
        or payload.get("fingerprint") != anchor.fingerprint or payload.get("anchor_quote") != fact.quote
        or not isinstance(fields, dict) or not fields or not set(task.snapshot.get("fields", [])) <= set(fields)
        or any(key not in {"subject", "value", "holder", "predicate"} for key in fields)
        or any(value != (fact.predicate.strip().casefold() if key == "predicate" else getattr(fact, key))
               for key, value in fields.items())
        or not isinstance(quotes, list) or not quotes
        or any(not isinstance(quote, str) or not quote or revision.text.count(quote) != 1 for quote in quotes)
        or len(quotes) != len(set(quotes))):
        return None
    return branch, scene, revision, anchor, fact


def chain_to_scene(db, branch, scene_id, revision_id, fact_id, *, required_head=None):
    """All commits since the original scene acceptance must preserve its fact."""
    current, visited, source_seen = branch.canon_head_id, set(), required_head is None
    source = None
    while current and current not in visited:
        visited.add(current)
        node = db.get(CanonCommit, current)
        if (not node or node.project_id != branch.project_id or node.branch_id != branch.id
            or not isinstance(node.snapshot, dict) or not isinstance(node.fact_ids, list)
            or node.snapshot.get(scene_id, {}).get("accepted_revision_id") != revision_id):
            return None
        if current == required_head:
            source_seen, source = True, node
        if node.scene_id == scene_id:
            validation = db.get(literature.Validation, node.validation_id)
            if (node.revision_id != revision_id or fact_id not in node.fact_ids
                or not validation or validation.project_id != branch.project_id
                or validation.scene_id != scene_id or validation.revision_id != revision_id
                or validation.status != "PASS"):
                return None
            if source_seen:
                return (source or node), node
        current = node.parent_id
    return None


def local_payload(db, task, state, source, origin):
    from .anchor_disclosure import digest

    branch, scene, revision, anchor, fact = state
    validation = db.get(literature.Validation, origin.validation_id)
    if not validation:
        raise ValueError("Missing source validation")
    validation_content = {key: getattr(validation, key) for key in (
        "id", "project_id", "scene_id", "revision_id", "status", "coverage", "issues")}
    return {
        "method": "scene-local-proof-v1", "task_id": task.id, "task_snapshot_hash": task.snapshot_hash,
        "first_result_sha256": digest(task.first_result), "second_result_sha256": digest(task.second_result),
        "project_id": task.project_id, "scene_id": scene.id, "revision_id": revision.id,
        "scene_text_sha256": revision.sha256, "branch_id": branch.id,
        "source_canon_head_id": source.id, "source_head_sha256": commit_hash(source),
        "source_scene_commit_id": origin.id, "source_scene_commit_sha256": commit_hash(origin),
        "source_validation_id": validation.id, "source_validation_sha256": digest(validation_content),
        "anchor_id": anchor.id, "anchor_version": anchor.version, "anchor_fingerprint": anchor.fingerprint,
        "anchor_fact_id": fact.id, "at": str(anchor.at), "calendar_id": anchor.calendar_id,
        "layer": anchor.layer, "anchor_justification_sha256": digest(anchor.justification),
        "operator": task.snapshot["operator"], "disclosed_fields": task.snapshot["fields"],
        "disclosure_payload_sha256": digest(task.snapshot["payload"]),
        "worker_contract_sha256": task.snapshot["worker_contract_sha256"],
    }


def valid_certificate(db, certificate, task):
    """Fail closed if provenance, lineage or any local dependency changed."""
    from .anchor_disclosure import digest

    try:
        if (not certificate or certificate.task_id != task.id or certificate.project_id != task.project_id
            or certificate.scene_id != task.scene_id or certificate.revision_id != task.revision_id
            or certificate.anchor_id != task.anchor_id or not isinstance(certificate.payload, dict)
            or digest(certificate.payload) != certificate.certificate_sha256 or not proof_valid(task, db=db, historical=True)):
            return False
        state = local_state(db, task)
        if not state:
            return False
        branch, scene, revision, anchor, fact = state
        source_id = certificate.source_canon_head_id
        chain = chain_to_scene(db, branch, scene.id, revision.id, fact.id, required_head=source_id)
        if not chain:
            return False
        source, origin = chain
        return certificate.payload == local_payload(db, task, state, source, origin)
    except (HTTPException, AttributeError, KeyError, TypeError, ValueError, IndexError):
        return False


def public(db, certificate, task):
    return {"id": certificate.id, "task_id": task.id,
            "source_canon_head_id": certificate.source_canon_head_id,
            "certificate_sha256": certificate.certificate_sha256,
            "current": valid_certificate(db, certificate, task)}


def availability(db, task):
    """Owner UI hint; issuance always repeats checks while holding the project lock."""
    from .anchor_disclosure import current
    try:
        certificate = db.scalar(select(LocalCertificate).where(LocalCertificate.task_id == task.id))
        if certificate:
            return False, public(db, certificate, task)
        if task.status != "succeeded" or not proof_valid(task, db=db) or not current(db, task):
            return False, None
        state = local_state(db, task)
        if not state or state[0].canon_head_id != task.snapshot.get("canon_head_id"):
            return False, None
        branch, scene, revision, _, fact = state
        chain = chain_to_scene(db, branch, scene.id, revision.id, fact.id,
                               required_head=task.snapshot.get("canon_head_id"))
        return bool(chain), None
    except (HTTPException, AttributeError, KeyError, TypeError, ValueError, IndexError):
        return False, None


@router.post("/projects/{project_id}/scenes/{scene_id}/anchor-disclosures/{task_id}/local-certificate", status_code=201)
def create(project_id: str, scene_id: str, task_id: str, body: CreateCertificate, db: Session = Depends(get_db)):
    from .anchor_disclosure import current, digest, locked

    task = locked(db, task_id)
    if not task or task.project_id != project_id or task.scene_id != scene_id:
        raise HTTPException(404, "Сверка не найдена")
    existing = db.scalar(select(LocalCertificate).where(LocalCertificate.task_id == task_id))
    if existing:
        if existing.source_canon_head_id != body.expected_canon_head_id or task.snapshot_hash != body.expected_snapshot_hash:
            raise HTTPException(409, "Снимок решения изменился")
        return public(db, existing, task)
    if (task.snapshot_hash != body.expected_snapshot_hash or not proof_valid(task, db=db) or not current(db, task)
        or task.snapshot.get("canon_head_id") != body.expected_canon_head_id):
        raise HTTPException(409, "Для сертификата нужна актуальная полностью подтверждённая сверка")
    try:
        state = local_state(db, task)
        if not state or state[0].canon_head_id != body.expected_canon_head_id:
            raise HTTPException(409, "Принятый снимок изменился")
        branch, scene, revision, anchor, fact = state
        chain = chain_to_scene(db, branch, scene.id, revision.id, fact.id, required_head=body.expected_canon_head_id)
        if not chain:
            raise HTTPException(409, "Не подтверждена история принятого факта")
        source, origin = chain
        payload = local_payload(db, task, state, source, origin)
    except (AttributeError, KeyError, TypeError, ValueError, IndexError) as exc:
        raise HTTPException(409, "Не подтверждены локальные доказательства") from exc
    certificate = LocalCertificate(id=literature.uid(), task_id=task.id, project_id=project_id,
        scene_id=scene_id, revision_id=task.revision_id, anchor_id=task.anchor_id,
        source_canon_head_id=source.id, payload=payload, certificate_sha256=digest(payload), created_at=providers.now())
    db.add(certificate)
    db.flush()
    result = public(db, certificate, task)
    if not result["current"]:
        raise HTTPException(409, "Локальные доказательства изменились")
    db.commit()
    return result


@router.get("/projects/{project_id}/scenes/{scene_id}/anchor-disclosures/{task_id}/local-certificate")
def get_certificate(project_id: str, scene_id: str, task_id: str, db: Session = Depends(get_db)):
    from .anchor_disclosure import DisclosureTask

    literature.project(db, project_id, lock=True)
    task = db.get(DisclosureTask, task_id)
    if not task or task.project_id != project_id or task.scene_id != scene_id:
        raise HTTPException(404, "Сверка не найдена")
    certificate = db.scalar(select(LocalCertificate).where(LocalCertificate.task_id == task_id))
    if not certificate:
        raise HTTPException(404, "Сертификат не найден")
    return public(db, certificate, task)
