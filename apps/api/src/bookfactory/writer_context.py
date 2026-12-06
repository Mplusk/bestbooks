"""Bounded, opt-in continuity context for a new writer call.

This never removes or replaces the authoritative canon in the ordinary scene
snapshot. Unknown ordering, branches, POV and world states remain unknown.
"""

import copy
import re

from sqlalchemy import select

from . import literature, semantic
from .branches import BranchHead, CanonCommit, main_branch

METHOD = "writer-context-v1"
TRIM_METHOD = "writer-context-trim-v1"


def trimmed_variants(context):
    """Yield smaller optional contexts without changing the frozen source.

    A disclosure-bearing context retains its original all-or-nothing contract:
    its portable proof currently reconstructs only those two payloads.
    """
    if not isinstance(context, dict) or context.get("method") != METHOD:
        return
    known = {"method", "active_entities", "previous_scene", "prior_scene_summaries", "open_storylines",
             "fact_reference_guidance", "limitations", "approved_voice_examples"}
    if set(context) - known:
        return
    previous = context.get("previous_scene")
    if isinstance(previous, dict) and "text" in previous:
        return
    pending = [context]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            if "disclosure_proof" in value:
                return
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    working = copy.deepcopy(context)
    removed = []
    summaries = working.get("prior_scene_summaries")
    if isinstance(summaries, list):
        while summaries:
            summaries.pop()  # Builder stores the most recent scene first.
            removed.append("prior_scene_summaries:oldest")
            yield copy.deepcopy(working), list(removed)
    for key in ("approved_voice_examples", "open_storylines", "active_entities", "previous_scene"):
        if key in working and working[key] not in (None, [], {}):
            del working[key]
            removed.append(key)
            yield copy.deepcopy(working), list(removed)


def _accepted_revision(db, project_id, branch, scene):
    head = db.get(BranchHead, (branch.id, scene.id))
    if not head or not head.accepted_revision_id or head.accepted_revision_id != scene.accepted_revision_id:
        return None
    revision = db.get(literature.Revision, head.accepted_revision_id)
    if not revision or revision.scene_id != scene.id or revision.sha256 != literature.digest(revision.text):
        return None
    current, visited = branch.canon_head_id, set()
    while current and current not in visited:
        visited.add(current)
        commit = db.get(CanonCommit, current)
        if (not commit or commit.project_id != project_id or commit.branch_id != branch.id
            or not isinstance(commit.snapshot, dict)):
            return None
        entry = commit.snapshot.get(scene.id)
        if not isinstance(entry, dict) or entry.get("accepted_revision_id") != revision.id:
            return None
        if commit.scene_id == scene.id:
            report = db.get(literature.Validation, commit.validation_id)
            if (commit.revision_id == revision.id and report and report.project_id == project_id
                and report.scene_id == scene.id and report.revision_id == revision.id and report.status == "PASS"
                and (report.coverage or {}).get("kind") == "final_validation"):
                return revision
            return None
        current = commit.parent_id
    return None


def build(db, project_id, scene_id, branch_id, source, *, include_disclosure=True):
    scene = literature.scene(db, project_id, scene_id)
    project = literature.project(db, project_id)
    entities = db.scalars(select(semantic.Entity).where(semantic.Entity.project_id == project_id)).all()
    names = semantic.entity_index(entities)
    plan = source.get("plan")
    active = []
    if not project.restored_unverified and isinstance(plan, dict) and isinstance(plan.get("content"), str):
        if plan.get("sha256") != literature.digest(plan["content"]):
            raise ValueError("Утверждённый план изменился")
        text = literature.normalized(plan["content"]).casefold()
        for entity in entities:
            if entity.kind not in {"character", "place", "item", "organization"}:
                continue
            for name in [entity.name, *(entity.aliases or [])]:
                key = semantic.entity_name_key(name)
                if key and len(names.get(key, {})) == 1 and re.search(r"(?<!\w)" + re.escape(key) + r"(?!\w)", text):
                    active.append({"id": entity.id, "name": name, "kind": entity.kind})
                    break
    frame = source.get("world", {}).get("frame") or {}
    previous = None
    summaries = []
    unavailable = []
    branch = main_branch(db, project_id)
    if branch_id and branch_id != branch.id:
        unavailable.append("История рабочей ветки не подтверждена")
    elif project.restored_unverified:
        unavailable.append("История восстановленного проекта не подтверждена")
    elif not frame.get("pov_id") or frame.get("at") is None or frame.get("reading_order") is None:
        unavailable.append("Не указаны точка зрения, время или порядок сцены")
    else:
        scenes = db.scalars(select(literature.Scene).where(
            literature.Scene.project_id == project_id, literature.Scene.book_id == scene.book_id)).all()
        if len({s.order for s in scenes}) != len(scenes):
            unavailable.append("Порядок сцен книги неоднозначен")
        else:
            prior = sorted((s for s in scenes if s.order < scene.order), key=lambda s: s.order, reverse=True)
            canon = source.get("canon") or []
            for index, old in enumerate(prior[:5]):
                scope = db.get(semantic.SceneScope, old.id)
                if (not scope or scope.project_id != project_id or scope.pov_id != frame["pov_id"]
                    or scope.at is None or scope.at > frame["at"] or scope.reading_order is None
                    or scope.reading_order >= frame["reading_order"] or scope.layer != frame.get("layer")
                    or (scope.calendar_id or "story") != (frame.get("calendar_id") or "story")):
                    unavailable.append("Предыдущая сцена имеет неподтверждённый порядок или другую точку зрения")
                    continue
                revision = _accepted_revision(db, project_id, branch, old)
                if not revision:
                    unavailable.append("Предыдущая сцена не принята или её доказательство повреждено")
                    continue
                confirmed = [item for item in canon if item.get("source_revision_id") == revision.id]
                summaries.append({"scene_id": old.id, "revision_id": revision.id,
                                  "sha256": revision.sha256, "fact_ids": [item["id"] for item in confirmed],
                                  "not_a_complete_summary": True})
                # Full prose may reveal a secret or another character's private
                # knowledge even if its scene has an earlier POV/time. Without
                # a disclosure proof, provide confirmed visible facts only.
                if index == 0:
                    previous = {"scene_id": old.id, "revision_id": revision.id,
                                "sha256": revision.sha256, "fact_ids": [item["id"] for item in confirmed],
                                "text_unavailable": "Полный текст не раскрывается без проверки приватности"}
    if previous and include_disclosure:
        from .scene_disclosure import previous_text_for_writer
        if disclosed := previous_text_for_writer(db, project_id, scene_id, source, previous):
            previous = {key: value for key, value in previous.items() if key != "text_unavailable"}
            previous.update(disclosed)
    # scene_memory has already filtered secret/POV visibility; use only names
    # that appear there, and resolve opened/resolved chronology conservatively.
    visible = {state.get("id") for state in source.get("world", {}).get("states", [])}
    lines = []
    if (not project.restored_unverified and frame.get("at") is not None and frame.get("reading_order") is not None
        and (frame.get("calendar_id") or "story") == "story"):
        for entity in entities:
            if entity.kind != "thread" or len(names.get(semantic.entity_name_key(entity.name), {})) != 1:
                continue
            events = db.scalars(select(semantic.WorldEvent).where(
                semantic.WorldEvent.project_id == project_id, semantic.WorldEvent.entity_id == entity.id,
                semantic.WorldEvent.predicate.in_(["opened", "resolved"]),
                semantic.WorldEvent.layer == frame.get("layer"))).all()
            if not events or any(e.at is None or e.reading_order is None or e.timing for e in events):
                continue
            past = [e for e in events if e.at <= frame["at"] and e.reading_order < frame["reading_order"]]
            if not past:
                continue
            latest = max(e.reading_order for e in past)
            tied = [e for e in past if e.reading_order == latest]
            if len(tied) == 1 and tied[0].predicate == "opened" and tied[0].id in visible:
                lines.append({"entity_id": entity.id, "name": entity.name, "event_id": tied[0].id})
    result = {"method": METHOD, "active_entities": sorted(active, key=lambda x: x["id"]),
              "previous_scene": previous, "prior_scene_summaries": summaries,
              "open_storylines": sorted(lines, key=lambda x: x["entity_id"]),
              "fact_reference_guidance": "Идентификаторы фактов указывают на полные записи в каноне; это не полный пересказ сцен.",
              "limitations": sorted(set(unavailable))}
    if summaries:
        from .voice_signals import approved_previous_examples
        if examples := approved_previous_examples(db, project_id, scene_id, source, summaries):
            result["approved_voice_examples"] = examples
    return result
