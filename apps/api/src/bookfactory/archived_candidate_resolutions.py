"""Read-only unverified candidate-declaration history restored from archives."""

from sqlalchemy import JSON, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from .literature import uid

RECORD_FIELDS = ("id", "project_id", "scene_id", "revision_id", "run_id", "fact_id", "version",
                 "supersedes_id", "operator", "disposition", "reason", "snapshot", "snapshot_hash",
                 "record_hash", "created_at")


def export_original(row):
    result = {key: getattr(row, key) for key in RECORD_FIELDS}
    result["created_at"] = row.created_at.isoformat()
    return result


def validate_original(original, text):
    """Check preserved hashes and literal scene evidence, never turn it into active proof."""
    from datetime import datetime
    from types import SimpleNamespace
    from .candidate_resolutions import _record_hash
    from .literature import digest, manifest_hash
    import hashlib
    import json

    if not isinstance(original, dict) or set(original) != set(RECORD_FIELDS):
        raise ValueError("Неполная история разбора кандидата")
    snapshot = original["snapshot"]
    if not isinstance(snapshot, dict) or manifest_hash(snapshot) != original["snapshot_hash"]:
        raise ValueError("Повреждён исходный снимок разбора")
    if (type(original["version"]) is not int or original["version"] < 1
        or original["operator"] not in {"owner", "delegated_codex"}
        or original["disposition"] not in {"retain", "exclude_noncanonical", "revoke"}
        or not isinstance(original["reason"], str) or not original["reason"].strip()):
        raise ValueError("Некорректная запись разбора")
    if any(snapshot.get(k) != original.get(k) for k in ("project_id", "scene_id", "revision_id", "run_id", "fact_id")):
        raise ValueError("Нарушена принадлежность исходного разбора")
    try:
        record = SimpleNamespace(**(original | {"created_at": datetime.fromisoformat(original["created_at"])}))
        candidate = snapshot["candidate"]
        start, end, quote = candidate["start_offset"], candidate["end_offset"], candidate["quote"]
        fields = [original["revision_id"], candidate["subject"], candidate["predicate"], candidate["value"],
                  candidate["modality"], candidate["holder"], candidate["basis_event_id"],
                  candidate["quote_sha256"], start, end]
        fingerprint = hashlib.sha256(json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        if (candidate.get("id") != original["fact_id"] or candidate.get("basis_event_id") is not None
            or type(start) is not int or type(end) is not int or not isinstance(quote, str)
            or start < 0 or end <= start or text[start:end] != quote or text.count(quote) != 1
            or snapshot.get("revision_sha256") != digest(text)
            or snapshot.get("revision_raw_sha256") != hashlib.sha256(text.encode("utf-8")).hexdigest()
            or snapshot.get("candidate_fingerprint") != fingerprint
            or hashlib.sha256(quote.encode()).hexdigest() != candidate["quote_sha256"]
            or _record_hash(record) != original["record_hash"]):
            raise ValueError("Повреждены запись или цитата разбора")
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("Повреждены запись или цитата разбора") from exc


class ArchivedCandidateResolution(Base):
    __tablename__ = "archived_candidate_resolutions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"), index=True)
    revision_id: Mapped[str] = mapped_column(ForeignKey("literature_revisions.id"), index=True)
    fact_id: Mapped[str] = mapped_column(ForeignKey("literature_facts.id"), index=True)
    # Original IDs and hashes remain evidence only; never active resolution input.
    original: Mapped[dict] = mapped_column(JSON)
