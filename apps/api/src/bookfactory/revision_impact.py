"""Conservative, local revision comparison; never authorizes proof reuse.

Offsets are Python character offsets into the original strings, not normalized
text.  This is a mechanical preview, not a semantic or canon comparison.
"""

import hashlib

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from . import literature
from .db import get_db
from .literature import digest, normalized
from . import semantic_signals

METHOD = "revision-impact-v1"
router = APIRouter(tags=["revision-impact"])


def _raw_hash(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def analyze(before, after):
    """Compare a revision with itself or its direct child, without changing state.

    Callers are responsible for authorizing the project/scene and loading the
    stored immutable revisions. Hashes and parent identity are checked again.
    The result deliberately does not enable any checkpoint or validation reuse.
    """
    for rev in (before, after):
        if (not isinstance(getattr(rev, "id", None), str) or not rev.id
            or not isinstance(getattr(rev, "scene_id", None), str) or not rev.scene_id
            or not isinstance(getattr(rev, "text", None), str)
            or getattr(rev, "sha256", None) != digest(rev.text)):
            raise ValueError("Invalid revision or content hash")
    if before.scene_id != after.scene_id:
        raise ValueError("Revisions belong to different scenes")
    if before.id == after.id:
        if before.text != after.text:
            raise ValueError("Conflicting immutable revision")
    elif getattr(after, "parent_id", None) != before.id:
        raise ValueError("Revisions are not direct parent and child")

    old, new = before.text, after.text
    start = 0
    while start < min(len(old), len(new)) and old[start] == new[start]:
        start += 1
    old_end, new_end = len(old), len(new)
    while old_end > start and new_end > start and old[old_end - 1] == new[new_end - 1]:
        old_end -= 1
        new_end -= 1
    identical = old == new
    # This enclosing interval can include unchanged text between separate edits.
    changed = max(old_end - start, new_end - start)
    return {
        "method": METHOD,
        "scene_id": before.scene_id,
        "before_revision_id": before.id,
        "after_revision_id": after.id,
        "before_sha256": before.sha256,
        "after_sha256": after.sha256,
        "before_raw_sha256": _raw_hash(old),
        "after_raw_sha256": _raw_hash(new),
        "text_identical": identical,
        "normalized_text_identical": normalized(old) == normalized(new),
        "change": None if identical else {
            "before_start": start, "before_end": old_end,
            "after_start": start, "after_end": new_end,
            "enclosing_changed_characters": changed,
            "enclosing_fraction_of_before": changed / max(len(old), 1),
        },
        "semantic_impact": "not_checked",
        "semantic_signals": semantic_signals.analyze(old, new),
        "can_reuse_checks": False,
        "limitations": ["Различие текста не определяет, изменились ли факты, намерения или смысл.",
                        "Диапазон охватывает все изменения и может включать неизменённый текст.",
                        "План, канон, оформление и настройки здесь не сравниваются."],
    }


@router.get("/projects/{project_id}/scenes/{scene_id}/revision-impact")
def compare_revisions(
    project_id: str,
    scene_id: str,
    before_revision_id: str = Query(min_length=1, max_length=36),
    after_revision_id: str = Query(min_length=1, max_length=36),
    db: Session = Depends(get_db),
):
    """Private mechanical comparison; always requires later independent checks."""
    literature.project(db, project_id)
    literature.scene(db, project_id, scene_id)
    before = db.get(literature.Revision, before_revision_id)
    after = db.get(literature.Revision, after_revision_id)
    if not before or not after or before.scene_id != scene_id or after.scene_id != scene_id:
        raise HTTPException(404, "Ревизия этой сцены не найдена")
    try:
        comparison = analyze(before, after)
        # A theoretical dependency projection, never run history. The endpoint
        # does not accept or infer semantic evidence, even if an old task or
        # restored archive happens to exist for these revisions.
        comparison['advisory_dependency_plan'] = None
        if not comparison['text_identical']:
            from .pipeline_impact_plan import plan
            advisory = plan(project_id, scene_id, before.id, after.id)
            advisory['limitations'] = [
                'Это справочный граф одного возможного прохода редактуры, а не исполненный или полный граф задачи.',
                'Смысл изменения, актуальность маршрутов и доказательств не проверены.',
                'План не меняет состояние, не запускает этапы и не разрешает повторное использование результатов.',
            ]
            comparison['advisory_dependency_plan'] = advisory
        return comparison
    except (ValueError, UnicodeEncodeError) as exc:
        raise HTTPException(409, "Не подтверждены ревизии или их связь") from exc
