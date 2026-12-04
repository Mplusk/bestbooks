"""Narrow checks of proposed omissions; never authorise canonical writes."""

from .literature import manifest_hash


def assess(db, project_id, effective_facts, scoped, entities, events):
    """Check only already registered state, not the completeness of effects.

    Callers must separately verify snapshot and model provenance. A checked
    state is PARTIAL because this check does not establish modality, hidden
    knowledge, narrative causality, or absence of other consequences.
    """
    from .decision_review import formal_proposal_checks

    if not isinstance(effective_facts, list):
        return [], ["omission_formal_evidence_invalid"], []
    checks, incomplete, issues = [], [], []
    for item in effective_facts:
        if not isinstance(item, dict):
            return [], ["omission_formal_evidence_invalid"], []
        if "source_omission_hash" not in item:
            continue
        if item.get("predicate") == "intention":
            # The exact quote and registered identities are useful evidence,
            # but neither proves coreference or that the action occurred.
            # A caller must separately supply the immutable revision text.
            incomplete.append("intention_coreference_and_visibility_unverified")
            continue
        if (not isinstance(item.get("source_omission_hash"), str)
            or not isinstance(item.get("subject_entity_id"), str)
            or not isinstance(item.get("predicate"), str)
            or not isinstance(item.get("value"), str)
            or not isinstance(item.get("quote"), str)
            or not isinstance(item.get("timing"), dict)):
            incomplete.append("omission_formal_evidence_invalid")
            continue
        proposal = {"kind": "correct_assertion", "time_status": "author_declared",
                    "entity_id": item["subject_entity_id"], "predicate": item["predicate"],
                    "value": item["value"], "quote": item["quote"], "timing": item["timing"]}
        proved, missing, findings = formal_proposal_checks(
            db, project_id, [proposal], scoped, entities, events
        )
        incomplete.extend(missing)
        issues.extend(findings)
        if len(proved) == 1:
            checks.append({"effective_fact_hash": manifest_hash(item), "status": "PARTIAL",
                           "world_event_id": proved[0]["world_event_id"]})
        # A registered state does not establish that the prose has no other
        # effects; preserve the mandatory independent effects gate.
        incomplete.append("omission_effect_completeness_unverified")
    return checks, sorted(set(incomplete)), issues
