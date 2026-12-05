"""Frozen provenance for future audits; this is not audit or release approval.

These markers are internal metadata, not global character knowledge.  Callers
must not forward them to a character-specific model context without applying
the actor-only and temporal visibility rules first.
"""

from fastapi import HTTPException
from sqlalchemy import select

from .literature import Fact, Revision
from .omission_canon import OmissionCanonProvenance, historical_intention_marker


def accepted_intention_manifest(db, project_id, scenes):
    """Recheck exact accepted facts and bind their evidence and temporal scope.

    A marker is not a literary finding and does not prove complete coverage.
    The book auditor receives the cited sentence and intended action; this
    manifest must not be used as globally visible character knowledge.
    """
    revisions = {}
    for scene in scenes:
        if scene.project_id != project_id:
            raise HTTPException(409, "Некорректный состав проверяемых сцен")
        rid = scene.accepted_revision_id
        if not rid:
            continue
        if rid in revisions:
            raise HTTPException(409, "Некорректный состав проверяемых сцен")
        rev = db.get(Revision, rid)
        if not rev or rev.scene_id != scene.id:
            raise HTTPException(409, "Некорректная ревизия проверяемой сцены")
        revisions[rid] = scene.id
    if not revisions:
        return []
    facts = list(db.scalars(select(Fact).where(
        Fact.project_id == project_id, Fact.status == "accepted",
        Fact.source_type == "omission_correction",
        Fact.source_revision_id.in_(revisions),
    ).order_by(Fact.id).limit(501)))
    if len(facts) > 500:
        raise HTTPException(409, "Слишком много намерений для проверки")
    result = []
    for fact in facts:
        calendar, layer, tick, evidence_hash, actor_id = historical_intention_marker(db, project_id, fact)
        link = db.scalar(select(OmissionCanonProvenance).where(OmissionCanonProvenance.fact_id == fact.id))
        if not link or link.scene_id != revisions[fact.source_revision_id]:
            raise HTTPException(409, "Нарушена связь намерения со сценой")
        result.append({"fact_id": fact.id, "scene_id": link.scene_id,
                       "revision_id": link.revision_id, "commit_id": link.commit_id,
                       "evidence_hash": evidence_hash, "actor_entity_id": actor_id,
                       "calendar_id": calendar, "layer": layer, "at": str(tick),
                       "visibility": "actor_only", "quote": fact.quote, "value": fact.value})
    return result


def require_current_intentions(db, project_id, scenes, frozen):
    """Reject absent, stale, reordered, altered or cross-project snapshots."""
    if not isinstance(frozen, list) or accepted_intention_manifest(db, project_id, scenes) != frozen:
        raise HTTPException(409, "Снимок доказательств намерений устарел")


def require_supported_chapter_manifest(manifest):
    """Chapter and LQE reports do not yet assess intention evidence."""
    if not isinstance(manifest, dict):
        raise ValueError("Invalid chapter manifest")
    markers = manifest.get("accepted_intentions", [])
    if not isinstance(markers, list) or markers:
        raise ValueError("Intention coverage is not supported by chapter audits")


def manifest_intentions(manifest):
    if not isinstance(manifest, dict) or not isinstance(manifest.get("previous_releases", []), list):
        raise ValueError("Invalid intention manifest")
    sources = [manifest, *(p["manifest"] for p in manifest.get("previous_releases", []))]
    items = []
    for source in sources:
        if not isinstance(source, dict):
            raise ValueError("Invalid intention manifest")
        rows = source.get("accepted_intentions", [])
        scenes = source.get("scenes", [])
        if not isinstance(rows, list) or not isinstance(scenes, list):
            raise ValueError("Invalid intention manifest")
        texts = {}
        for scene in scenes:
            if (not isinstance(scene, dict) or not isinstance(scene.get("scene_id"), str)
                or not scene["scene_id"] or not isinstance(scene.get("revision_id"), str)
                or not scene["revision_id"] or not isinstance(scene.get("text"), str)):
                raise ValueError("Invalid intention scene")
            key = (scene["scene_id"], scene["revision_id"])
            if key in texts:
                raise ValueError("Duplicate intention scene revision")
            texts[key] = scene["text"]
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("Invalid intention manifest")
            text = texts.get((row.get("scene_id"), row.get("revision_id")))
            quote = row.get("quote")
            if not isinstance(text, str) or not isinstance(quote, str) or not quote or text.count(quote) != 1:
                raise ValueError("Intention quote does not match revision")
            items.append(row)
    return items


def validate_intention_coverage(intentions, coverage):
    if not isinstance(intentions, list) or not isinstance(coverage, list):
        return ["INTENTION_COVERAGE_INVALID"], False
    expected = {}
    for row in intentions:
        if (not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k].strip()
            for k in ("fact_id", "revision_id", "evidence_hash", "quote", "value", "actor_entity_id", "calendar_id", "at"))
            or row.get("visibility") != "actor_only" or row.get("layer") not in {"reality", "dream", "memory", "plan"}
            or row["fact_id"] in expected):
            return ["INTENTION_MANIFEST_INVALID"], False
        try:
            if str(int(row["at"])) != row["at"] or not -(2**63) <= int(row["at"]) <= 2**63-1:
                raise ValueError
        except ValueError:
            return ["INTENTION_MANIFEST_INVALID"], False
        expected[row["fact_id"]] = row
    seen, problems, failed = set(), [], False
    for item in coverage:
        if (not isinstance(item, dict) or not isinstance(item.get("fact_id"), str)
            or item.get("fact_id") not in expected):
            problems.append("INTENTION_COVERAGE_INVALID"); continue
        key = item["fact_id"]
        row = expected[key]
        if (key in seen or any(item.get(k) != row[k] for k in ("revision_id", "evidence_hash", "quote"))
            or item.get("status") not in {"PASS", "FAIL", "INCONCLUSIVE"}
            or not isinstance(item.get("reason"), str) or not item["reason"].strip()):
            problems.append("INTENTION_COVERAGE_INVALID"); continue
        seen.add(key)
        if item["status"] == "INCONCLUSIVE": problems.append("INTENTION_COVERAGE_INCOMPLETE")
        if item["status"] == "FAIL": failed = True
    if seen != set(expected): problems.append("INTENTION_COVERAGE_INCOMPLETE")
    return sorted(set(problems)), failed
