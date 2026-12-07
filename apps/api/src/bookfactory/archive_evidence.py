"""Read-only issue history. Never insert restored records into executable tables."""
import hashlib
import json
import re

from sqlalchemy import ForeignKey, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base

HISTORY_WARNING = (
    "Проект с принятыми намерениями восстанавливается только для чтения. "
    "Подтверждение импорта и возврат в работу заблокированы."
)


class RestoredEvidence(Base):
    __tablename__ = "restored_evidence"
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), primary_key=True)
    digest: Mapped[str] = mapped_column(String(64))
    payload: Mapped[str] = mapped_column(Text)


def require_promotable(db, project_id):
    from fastapi import HTTPException
    from .literature import Fact
    restored = db.get(RestoredEvidence, project_id)
    try:
        blocked = restored and decode(restored.payload.encode(), restored.digest)["chains"]
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise HTTPException(409, "Повреждена история доказательств") from exc
    if blocked or db.scalar(select(Fact.id).where(Fact.project_id == project_id,
                                                 Fact.source_type == "omission_correction").limit(1)):
        raise HTTPException(409, "Канонические намерения восстановлены только для чтения")


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(",", ":")).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


_SENSITIVE_KEYS = frozenset({
    'authorization', 'apikey', 'accesskey', 'password', 'secret', 'clientsecret', 'token',
    'accesstoken', 'refreshtoken', 'cookie', 'privatekey', 'credentials', 'headers', 'setcookie', 'ciphertext',
})
_NORMALIZE_KEY = re.compile('[^a-z]')
_SENSITIVE_VALUE = re.compile(
    r"(?i)(?:\bBearer\s+\S+|\bsk-[\w-]{16,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"\b(?:api[_-]?key|password|access_token)\s*[=:]\s*\S+|://[^/\s@:]+:[^/\s@]+@)"
)


def check_sensitive(value):
    # Proof bundles repeat the same text and field names in many snapshots.
    # Share successful checks only within this traversal.
    pending = [value]
    checked_keys, checked_text, checked_containers = set(), set(), set()
    while pending:
        current = pending.pop()
        if isinstance(current, str):
            if current not in checked_text:
                if _SENSITIVE_VALUE.search(current):
                    raise ValueError('В доказательстве обнаружены признаки секрета')
                if len(checked_text) < 1024:
                    checked_text.add(current)
            continue
        if not isinstance(current, (list, dict)) or id(current) in checked_containers:
            continue
        checked_containers.add(id(current))
        if isinstance(current, dict):
            for key in current:
                if key not in checked_keys:
                    if _NORMALIZE_KEY.sub('', key.lower()) in _SENSITIVE_KEYS:
                        raise ValueError('В доказательстве есть закрытые поля')
                    checked_keys.add(key)
            pending.extend(current.values())
        else:
            pending.extend(current)


def capture_issues(db, project_id):
    from . import issue_registry as registry
    from .jobs import Run

    result = []
    for row in db.scalars(select(registry.IssueRecord).where(
            registry.IssueRecord.project_id == project_id).order_by(registry.IssueRecord.id)):
        lineage, _ = registry.read(db, project_id, row.scene_id, row.id)
        runs = []
        links = db.scalars(select(registry.IssueRun).where(
            registry.IssueRun.issue_id == row.id).order_by(registry.IssueRun.run_id))
        for link in links:
            run = db.get(Run, link.run_id)
            if not run or not any(item["id"] == row.id for item in registry.run_issues(db, run)):
                raise ValueError("Повреждена связь замечания с запуском")
            # Only provenance metadata. Provider configuration, request keys,
            # runtime leases, arbitrary instructions and unvalidated outputs stay private.
            runs.append({"id": run.id, "status": run.status, "created_at": run.created_at,
                         "issue_run_id": link.id})
        result.append({"lineage": lineage, "runs": runs})
    return result


def validate(value, data):
    from . import issue_lineage
    if (not isinstance(value, dict) or set(value) != {"format", "project_id", "batches", "proofs", "chains"}
            or value["format"] != "historical-evidence-v1" or not data.source_project_id
            or value["project_id"] != data.source_project_id or not isinstance(value["batches"], list)):
        raise ValueError("Неверный формат истории")
    if value["proofs"] != proof_index(data):
        raise ValueError("История не соответствует доказательствам пропусков")
    expected = {row.id for row in data.archived_omission_proposals if row.canonical_refs}
    if not isinstance(value["chains"], dict) or set(value["chains"]) != expected:
        raise ValueError("Неполный список цепочек канона")
    revisions = {row.id: row for row in data.revisions}
    for batch in value["batches"]:
        if not isinstance(batch, list) or not batch:
            raise ValueError("Неверная группа замечаний")
        seen = set()
        for item in batch:
            if not isinstance(item, dict) or set(item) != {"lineage", "runs"} or not isinstance(item["runs"], list):
                raise ValueError("Неверная история замечания")
            lineage = item["lineage"]
            scene = lineage["root"]["source"]["scene_id"]
            key = issue_lineage.verify(lineage, data.source_project_id, scene, revisions)
            if key in seen:
                raise ValueError("Повтор замечания")
            seen.add(key)
            runs = set()
            for run in item["runs"]:
                if (not isinstance(run, dict) or set(run) != {"id", "status", "created_at", "issue_run_id"}
                    or not isinstance(run["id"], str) or not 0 < len(run["id"]) <= 36 or run["id"] in runs
                    or not isinstance(run["status"], str) or not 0 < len(run["status"]) <= 32
                    or type(run["created_at"]) is not int
                    or run["issue_run_id"] != issue_lineage._hash([key, run["id"]])):
                    raise ValueError("Повреждена история запусков замечания")
                runs.add(run["id"])
    check_sensitive(value)


def proof_index(data):
    # Evidence itself lives once in project.json. Archive validation replays
    # each portable bundle and checks the cited revision before persistence.
    result = {}
    for proposal in data.archived_omission_proposals:
        check_sensitive(proposal.original)
        for bundle in proposal.original.get("review_bundles", []):
            for name in ("extractor_run", "origin_run", "parent_run", "derivative_run"):
                if bundle.get(name) is not None:
                    check_routing(bundle[name]["routing"])
        for item in proposal.original.get("intention_runs", []):
            check_routing(item["run"]["routing"])
        result[proposal.id] = digest(encode(proposal.original))
    return result


def check_routing(routing):
    allowed = {"provider", "model", "connection_id", "family", "output_limit", "input_limit",
               "shared_window", "capability_revision", "credential_generation", "catalog_output_limit",
               "resolved_model", "reasons", "fallbacks", "reasoning_effort", "extraction_output_default"}
    if (not isinstance(routing, dict) or set(routing) - {"bindings", "configuration"}
        or not isinstance(routing.get("bindings"), dict)
        or not isinstance(routing.get("configuration", {}), dict)
        or set(routing.get("configuration", {})) - {"limits", "prompts", "output_schemas"}):
        raise ValueError("Неизвестные поля настроек запуска")
    for binding in routing["bindings"].values():
        if not isinstance(binding, dict) or not isinstance(binding.get("fallbacks", []), list):
            raise ValueError("Неверное назначение модели")
        for index, target in enumerate([binding, *binding.get("fallbacks", [])]):
            if (not isinstance(target, dict) or set(target) - allowed or (index and "fallbacks" in target)
                or any(isinstance(v, (list, dict)) for k, v in target.items() if k not in {"fallbacks", "reasons"})
                or not isinstance(target.get("reasons", []), list)
                or any(not isinstance(reason, str) for reason in target.get("reasons", []))):
                raise ValueError("Неизвестные поля назначения модели")
            if ("reasoning_effort" in target and target["reasoning_effort"] != "high"
                or "extraction_output_default" in target and target["extraction_output_default"] not in (64000, 128000)):
                raise ValueError("Неизвестная политика извлечения")


def chain_digest(db, project_id, row):
    """Rebuild the original proof and the entire parent chain under identical IDs."""
    from .canonical_chain_snapshot import capture_passport_chain
    from .portable_review_bundle import canonical_passport
    from .literature import Revision, Validation
    original = row.original
    record = original["record"]
    revision = db.get(Revision, row.revision_id)
    report = db.get(Validation, row.validation_id)
    if (not revision or revision.scene_id != row.scene_id or not report
        or original["validation"] != {k: getattr(report, k) for k in
            ("id", "project_id", "scene_id", "revision_id", "status", "coverage", "issues")}
        or (record["id"], record["project_id"], record["scene_id"], record["revision_id"], record["validation_id"])
        != (row.id, project_id, row.scene_id, row.revision_id, row.validation_id)):
        raise ValueError("Заменён источник канонического намерения")
    canonical = original["canonical_evidence"]
    if not canonical or len(canonical) != len(row.canonical_refs):
        raise ValueError("Неполная история канонических намерений")
    hashes = []
    for saved, refs in zip(canonical, row.canonical_refs, strict=True):
        link = saved["link"]
        intent = record["payload"]["intention"]
        if (link["project_id"] != project_id or link["scene_id"] != row.scene_id
            or link["revision_id"] != row.revision_id
            or refs != {"fact_id": saved["fact"]["id"], "commit_id": saved["commit"]["id"],
                        "validation_id": saved["acceptance_report"]["id"]}
            or (row.entity_id, row.object_entity_id, row.recipient_entity_id) !=
               (intent["actor_entity_id"], intent["object_entity_id"], intent["recipient_entity_id"])):
            raise ValueError("Заменены ссылки канонического намерения")
        passport = canonical_passport(saved, revision.text)
        hashes.append(capture_passport_chain(db, passport, revision.text)["sha256"])
    return digest(encode(hashes))


def check_restored_chain(db, project_id, row):
    history = db.get(RestoredEvidence, project_id)
    if not history:
        raise ValueError("Нет исходной истории канона")
    old = decode(history.payload.encode(), history.digest)
    if (old["project_id"] != project_id
        or old["proofs"].get(row.id) != digest(encode(row.original))
        or old["chains"].get(row.id) != chain_digest(db, project_id, row)):
        raise ValueError("История канона изменилась")


def build(db, data):
    restored = db.get(RestoredEvidence, data.source_project_id)
    batches = []
    current = proof_index(data)
    chains = {row.id: chain_digest(db, data.source_project_id, row)
              for row in data.archived_omission_proposals if row.canonical_refs}
    if restored:
        old = decode(restored.payload.encode(), restored.digest)
        if old["project_id"] != data.source_project_id or old["chains"] != chains or any(
                current.get(k) != v for k, v in old["proofs"].items()):
            raise ValueError("Исходная история изменилась")
        batches.extend(old["batches"])
    live = capture_issues(db, data.source_project_id)
    if live:
        batches.append(live)
    value = {"format": "historical-evidence-v1", "project_id": data.source_project_id,
             "batches": batches, "proofs": current, "chains": chains}
    validate(value, data)
    return encode(value)


def decode(raw, expected):
    if digest(raw) != expected:
        raise ValueError("Неверная контрольная сумма истории")
    value = json.loads(raw)
    if encode(value) != raw:
        raise ValueError("Неканоническое представление истории")
    return value
