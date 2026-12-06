"""Verify two independent reviews of a scene-local narrated story event.

This verifies evidence only. It does not derive world state, grant knowledge,
resolve chronology, or write a canon commit.
"""

import hashlib

from .literature import distinct_scene_reviewers, manifest_hash, normalized, scene_step_identity
from .semantic import entity_name_key

PREDICATE = "story_event"
METHOD = "independent-story-event-v1"


def assess_story_event(fact, actor, frame, source, selected, run):
    missing, issues, reviews, identities = [], [], {}, []
    quote = fact.quote
    text = source.get("text")
    actor_names = {entity_name_key(name) for name in [actor.name, *(actor.aliases or [])] if name}
    if (
        fact.predicate.strip().casefold() != PREDICATE
        or fact.modality != "narrated_observation"
        or fact.holder is not None or fact.basis_event_id is not None
        or actor.kind != "character"
        or actor.project_id != source.get("project_id") or fact.project_id != source.get("project_id")
        or entity_name_key(fact.subject) not in actor_names
        or not isinstance(text, str) or not isinstance(quote, str)
        or not quote.strip() or text.count(quote) != 1
        or hashlib.sha256(quote.encode("utf-8")).hexdigest() != fact.quote_sha256
        or not isinstance(fact.value, str) or not normalized(fact.value).strip()
        or not frame or frame.get("at") is None or frame.get("reading_order") is None
        or frame.get("layer") != "reality"
        or not run or run.project_id != source.get("project_id")
        or run.scene_id != source.get("scene_id") or run.source != source
        or fact.source_revision_id != source.get("scene_revision_id")
    ):
        return ["story_event_scope"], [], {}

    digest = manifest_hash(source)
    for role in ("continuity_reviewer", "style_reviewer"):
        step = selected.get(role) or {}
        output = step.get("output") if isinstance(step, dict) else None
        rows = output.get("story_event_assessments") if isinstance(output, dict) else None
        matches = [row for row in rows if isinstance(row, dict)
                   and row.get("subject") == fact.subject and row.get("quote") == quote
                   and row.get("value") == fact.value] if isinstance(rows, list) else []
        identity = scene_step_identity(run, role, step)
        if (
            len(matches) != 1 or not identity
            or step.get("target_revision_id") != fact.source_revision_id
            or step.get("source_manifest_hash") != digest
            or any(not isinstance(matches[0].get(key), str) or not matches[0][key].strip()
                   for key in ("actor_reason", "event_reason", "consequence_reason"))
        ):
            missing.append(role + "_story_event_evidence")
            continue
        assessment = matches[0]
        if assessment.get("status") == "FAIL":
            issues.append({"category": "STORY_EVENT", "severity": "major", "quote": quote,
                           "description": assessment["event_reason"], "fact_id": fact.id})
        elif assessment.get("status") != "PASS":
            missing.append(role + "_story_event_scope")
        identities.append(identity)
        reviews[role] = {"assessment": assessment, "provider": identity["provider"],
                         "model": identity["actual_model"], "response_id": step.get("response_id")}
    if len(identities) == 2 and not distinct_scene_reviewers(*identities):
        missing.append("story_event_independence")
    if missing or issues:
        return sorted(set(missing)), issues, {}
    return [], [], {
        "method": METHOD, "fact_id": fact.id, "actor_id": actor.id,
        "quote_sha256": fact.quote_sha256, "source_hash": digest,
        "scene_id": source["scene_id"], "revision_id": fact.source_revision_id,
        "scope": "scene_only", "reviews": reviews,
    }
