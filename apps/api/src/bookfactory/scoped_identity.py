"""Quote-specific identity decisions require a newly evidenced canonical spelling."""

from collections import defaultdict

from fastapi import HTTPException
from sqlalchemy import select

from .semantic import Entity, entity_index, entity_name_key

FIELDS = (
    "subject",
    "predicate",
    "value",
    "quote",
    "modality",
    "holder",
    "basis_event_id",
)


def hints(db, project_id, decisions):
    result = []
    for d in decisions:
        if d["kind"] != "resolve_entity":
            continue
        entity = db.get(Entity, d["payload"]["entity_id"])
        if not entity or entity.project_id != project_id or entity.kind == "secret":
            continue
        result.append(
            {
                "decision_id": d["id"],
                "quote": d["evidence_snapshot"]["quote"],
                "target": d["payload"]["target"],
                "name": entity.name,
            }
        )
    return result


def links(db, project_id, decisions, facts):
    """Never reinterpret another predicate, modality, value or quote.

    The original extraction stays immutable. A subsequent extraction must
    independently produce the corrected spelling on the very same evidence,
    and its new fact still passes every ordinary formal check.
    """
    entities = db.scalars(select(Entity).where(Entity.project_id == project_id)).all()
    names = entity_index(entities)
    grouped = defaultdict(list)
    for d in decisions:
        if d["kind"] != "resolve_entity":
            return None
        grouped[d["fact_id"]].append(d)
    result, used = [], set()
    for original, rows in sorted(grouped.items()):
        expected = {key: rows[0]["evidence_snapshot"][key] for key in FIELDS}
        if expected["modality"] != "narrated_observation":
            return None
        seen = set()
        for d in rows:
            target = d["payload"]["target"]
            entity = db.get(Entity, d["payload"]["entity_id"])
            if (
                target not in ("subject", "holder")
                or target in seen
                or not expected[target]
                or not entity
                or entity.project_id != project_id
                or entity.kind == "secret"
                or (target == "holder" and entity.kind != "character")
                or set(names.get(entity_name_key(entity.name), {})) != {entity.id}
            ):
                return None
            candidates = names.get(entity_name_key(expected[target]), {})
            if candidates and entity.id not in candidates:
                return None
            seen.add(target)
            expected[target] = entity.name
        matching = [
            f
            for f in facts
            if f.id != original
            and f.project_id == project_id
            and f.source_revision_id == rows[0]["revision_id"]
            and f.source_type == "model_extraction"
            and all(getattr(f, k) == v for k, v in expected.items())
            and all(
                getattr(f, k) == rows[0]["evidence_snapshot"][k]
                for k in ("start_offset", "end_offset", "quote_sha256")
            )
        ]
        if len(matching) != 1 or matching[0].id in used:
            return None
        used.add(matching[0].id)
        result.append(
            {
                "original_fact_id": original,
                "fact_id": matching[0].id,
                "decision_ids": sorted(d["id"] for d in rows),
            }
        )
    return result


def require_links(db, project_id, decisions, coverage, facts):
    if not decisions and not coverage.get("identity_links"):
        return
    current = links(db, project_id, decisions, facts)
    if (
        not current
        or current != coverage.get("identity_links")
        or sorted(d["id"] for d in decisions)
        != sorted(coverage.get("approved_decision_ids", []))
    ):
        raise HTTPException(409, "Связи сущностей требуют новой проверки")
