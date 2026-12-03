"""Scene-local observations. Only their evidence and registered scope are formal.

Two separate review calls assess literary meaning. An observation cannot update
the world-state projection, replace a state predicate or certify a transition.
"""

from .semantic import entity_name_key, project_state

PREDICATE = "scene_occurrence"


def assess_occurrence(fact, actor, frame, entities, events, source, selected):
    missing, issues, assessments = [], [], {}
    if (
        actor.kind != "character"
        or fact.modality != "narrated_observation"
        or fact.value != fact.quote
        or fact.holder is not None
        or fact.basis_event_id is not None
        or not frame
        or frame.get("at") is None
        or frame.get("reading_order") is None
        or frame.get("layer") != "reality"
        or source.get("minor_details") != "allow_after_review"
    ):
        return ["occurrence_scope"], [], {}
    if any(e.kind == "rule" for e in entities):
        # A rule on another predicate may apply implicitly to the action.
        missing.append("occurrence_rule_scope")
    names = {entity_name_key(v) for v in [actor.name, *(actor.aliases or [])]}
    statuses = [
        f["value"]
        for f in source.get("canon", [])
        if entity_name_key(f["subject"]) in names
        and f["predicate"].strip().casefold() == "status"
    ]
    state = project_state(
        [e for e in events if e.entity_id == actor.id and e.predicate == "status"],
        frame["at"],
        frame["layer"],
        frame["reading_order"],
        frame.get("calendar_id") or "story",
    )
    statuses.extend(item["value"] for item in state["items"])
    if state["uncertain"] or any(
        value.strip().casefold() not in {"жив", "жива", "живой", "живая", "alive"}
        for value in statuses
    ):
        missing.append("occurrence_actor_status")
    for role in ("continuity_reviewer", "style_reviewer"):
        step = selected.get(role, {})
        rows = [
            v
            for v in step.get("output", {}).get("occurrence_assessments", [])
            if isinstance(v, dict)
            and v.get("quote") == fact.quote
            and v.get("subject") == fact.subject
        ]
        if len(rows) != 1 or any(
            not isinstance(rows[0].get(k), str) or not rows[0][k].strip()
            for k in ("actor_reason", "scope_reason")
        ):
            missing.append(role + "_occurrence_evidence")
            continue
        row = rows[0]
        if row.get("status") == "FAIL":
            issues.append(
                {
                    "category": "OCCURRENCE_SCOPE",
                    "severity": "major",
                    "quote": fact.quote,
                    "description": row["actor_reason"] + " " + row["scope_reason"],
                    "fact_id": fact.id,
                }
            )
        elif row.get("status") != "PASS":
            missing.append(role + "_occurrence_scope")
        assessments[role] = {
            "assessment": row,
            "provider": step.get("provider"),
            "model": step.get("actual_model") or step.get("model"),
            "response_id": step.get("response_id"),
        }
    if missing or issues:
        return missing, issues, {}
    return (
        [],
        [],
        {
            "fact_id": fact.id,
            "actor_id": actor.id,
            "quote_sha256": fact.quote_sha256,
            "scope": "scene_only",
            "meaning_check": "probabilistic",
            "reviews": assessments,
        },
    )
