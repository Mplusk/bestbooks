"""Conservative independent coverage checks for immutable author decisions."""


def decision_coverage(decisions, reviewer_steps):
    """Check every reviewer assessed exactly every decision with its exact quote.

    Decisions remain pending until separate canon integration exists; this
    function cannot accept a fact or alter the underlying extractor result.
    """
    from .literature import manifest_hash

    expected, expected_atoms = {}, {}
    incomplete = []
    issues = []
    for decision in decisions:
        if not isinstance(decision, dict):
            return ["decision_evidence_invalid"], []
        evidence = decision.get("evidence_snapshot")
        quote = evidence.get("quote") if isinstance(evidence, dict) else None
        key = decision.get("id")
        if not isinstance(key, str) or not key or key in expected or not isinstance(quote, str) or not quote:
            return ["decision_evidence_invalid"], []
        expected[key] = quote
        payload = decision.get("payload", {})
        kind = decision.get("kind")
        atoms = payload.get("atoms", []) if kind == "classify_event" else payload.get("corrections", []) if kind == "correct_assertion" else []
        if not isinstance(atoms, list) or (kind in {"classify_event", "correct_assertion"} and not atoms):
            return ["decision_atom_evidence_invalid"], []
        hashes = {}
        for atom in atoms:
            if not isinstance(atom, dict) or not isinstance(atom.get("quote"), str) or not atom["quote"]:
                return ["decision_atom_evidence_invalid"], []
            atom_hash = manifest_hash(atom)
            if atom_hash in hashes:
                return ["decision_atom_evidence_invalid"], []
            hashes[atom_hash] = atom["quote"]
            if kind == "classify_event" and atom.get("consequences") == "unknown":
                incomplete.append("decision_event_consequences_unknown")
        expected_atoms[key] = hashes
    if not expected:
        return [], []
    from .literature import distinct_scene_reviewers

    if not distinct_scene_reviewers(reviewer_steps.get("continuity_reviewer") or {},
                                    reviewer_steps.get("style_reviewer") or {}):
        incomplete.append("decision_reviewers_not_independent")
    for role in ("continuity_reviewer", "style_reviewer"):
        step = reviewer_steps.get(role)
        if not step:
            incomplete.append(role + "_decision_coverage")
            continue
        assessments = step.get("output", {}).get("decision_assessments")
        if not isinstance(assessments, list):
            incomplete.append(role + "_decision_coverage")
            continue
        seen = set()
        for item in assessments:
            if not isinstance(item, dict):
                incomplete.append(role + "_decision_coverage")
                continue
            key = item.get("decision_id")
            reason = item.get("reason")
            if (not isinstance(key, str) or key not in expected or key in seen or item.get("quote") != expected.get(key)
                or not isinstance(reason, str) or not reason.strip()
                or item.get("status") not in {"PASS", "FAIL", "INCONCLUSIVE"}):
                incomplete.append(role + "_decision_coverage")
                continue
            seen.add(key)
            required_atoms = expected_atoms[key]
            if required_atoms:
                atom_assessments = item.get("atom_assessments")
                atom_seen = set()
                if not isinstance(atom_assessments, list):
                    incomplete.append(role + "_decision_atom_coverage")
                else:
                    for atom in atom_assessments:
                        if not isinstance(atom, dict):
                            incomplete.append(role + "_decision_atom_coverage")
                            continue
                        atom_hash = atom.get("atom_hash")
                        if (not isinstance(atom_hash, str) or atom_hash not in required_atoms
                            or atom_hash in atom_seen or atom.get("quote") != required_atoms.get(atom_hash)
                            or atom.get("status") not in {"PASS", "FAIL", "INCONCLUSIVE"}
                            or not isinstance(atom.get("reason"), str) or not atom["reason"].strip()):
                            incomplete.append(role + "_decision_atom_coverage")
                            continue
                        atom_seen.add(atom_hash)
                        if atom["status"] == "INCONCLUSIVE":
                            incomplete.append(role + "_decision_atom_coverage")
                        elif atom["status"] == "FAIL":
                            issues.append({"category": "DECISION_ATOM_REVIEW", "severity": "major",
                                "description": atom["reason"], "quote": required_atoms[atom_hash],
                                "decision_id": key, "atom_hash": atom_hash})
                    if atom_seen != set(required_atoms):
                        incomplete.append(role + "_decision_atom_coverage")
            if item["status"] == "INCONCLUSIVE":
                incomplete.append(role + "_decision_coverage")
            elif item["status"] == "FAIL":
                issues.append({"category": "DECISION_REVIEW", "severity": "major",
                               "description": reason, "quote": expected[key], "decision_id": key})
        if seen != set(expected):
            incomplete.append(role + "_decision_coverage")
    return sorted(set(incomplete)), issues


def decision_review_provenance(source, steps, selected, run_id, coverage):
    """Recompute the evidence in a saved report from the actual review steps.

    A copied PASS or a list of approved IDs is not evidence that each reviewer
    assessed each exact decision and atom. This check creates no canonical data.
    """
    from .jobs import relevant_extraction_decisions

    decisions = source.get("extraction_decisions") if isinstance(source, dict) else None
    if (not isinstance(decisions, list) or not decisions
        or any(not isinstance(item, dict) for item in decisions)
        or not isinstance(steps, list) or any(not isinstance(item, dict) for item in steps)
        or not isinstance(selected, dict) or not isinstance(coverage, dict)):
        return False
    applicable = relevant_extraction_decisions(source, steps, run_id)
    if len(applicable) != len(decisions):
        return False
    incomplete, issues = decision_coverage(applicable, selected)
    if incomplete or issues:
        return False
    ids = [row.get("id") for row in applicable]
    approved = coverage.get("approved_decision_ids")
    recorded = coverage.get("decision_reviews")
    if (not all(isinstance(value, str) and value for value in ids)
        or len(set(ids)) != len(ids) or not isinstance(approved, list)
        or not all(isinstance(value, str) for value in approved)
        or len(approved) != len(ids) or set(approved) != set(ids)
        or not isinstance(recorded, dict)):
        return False
    for role in ("continuity_reviewer", "style_reviewer"):
        output = selected.get(role, {}).get("output", {})
        if not isinstance(output, dict) or recorded.get(role) != output.get("decision_assessments"):
            return False
    return True


def effective_proposals(db, project_id, revision, decisions, reviewer_steps):
    """Describe reviewed corrections without asserting that they are canon.

    A reviewer PASS establishes coverage only.  Temporal state, effects,
    conflicts and downstream provenance require further checks; callers must
    never infer a final validation PASS from this result alone.
    """
    import hashlib

    from .literature import manifest_hash
    from .semantic import Entity, WorldEvent

    incomplete, issues = decision_coverage(decisions, reviewer_steps)
    if incomplete or issues:
        return [], [], incomplete, issues
    approved, proposals = [], []
    for decision in decisions:
        if (decision.get("project_id") != project_id or decision.get("revision_id") != revision.id
            or not isinstance(decision.get("fact_id"), str) or not decision["fact_id"]):
            return [], [], ["decision_evidence_invalid"], []
        payload = decision.get("payload")
        evidence = decision.get("evidence_snapshot")
        if not isinstance(payload, dict) or not isinstance(evidence, dict):
            return [], [], ["decision_evidence_invalid"], []
        quote = evidence.get("quote")
        if not isinstance(quote, str) or not quote or revision.text.count(quote) != 1:
            return [], [], ["decision_evidence_invalid"], []
        kind = decision.get("kind")
        atoms = payload.get("corrections", []) if kind == "correct_assertion" else payload.get("atoms", []) if kind == "classify_event" else []
        if kind in {"correct_assertion", "classify_event"} and (not isinstance(atoms, list) or not atoms):
            return [], [], ["decision_evidence_invalid"], []
        for atom in atoms:
            if not isinstance(atom, dict):
                return [], [], ["decision_evidence_invalid"], []
            text = atom.get("quote")
            if not isinstance(text, str) or not text or text not in quote or revision.text.count(text) != 1:
                return [], [], ["decision_evidence_invalid"], []
            entity_id = atom.get("subject_entity_id") if kind == "correct_assertion" else atom.get("actor_entity_id")
            entity = db.get(Entity, entity_id)
            if not entity or entity.project_id != project_id:
                return [], [], ["decision_entity_scope"], []
            entry = {"decision_id": decision["id"], "original_fact_id": decision["fact_id"],
                     "kind": kind, "entity_id": entity.id, "quote": text,
                     "atom_hash": manifest_hash(atom), "start_offset": revision.text.find(text),
                     "time_status": "unresolved"}
            timing = atom.get("timing")
            if timing is not None:
                try:
                    tick = int(timing["at"])
                    time_quote = timing["quote"]
                    start, end = timing["start_offset"], timing["end_offset"]
                    if (not isinstance(timing["at"], str) or str(tick) != timing["at"]
                        or not -(2**63) <= tick <= 2**63 - 1
                        or timing["layer"] not in {"reality", "dream", "memory", "plan"}
                        or not isinstance(timing["calendar_id"], str) or not timing["calendar_id"].strip()
                        or not isinstance(timing["justification"], str) or not timing["justification"].strip()
                        or not isinstance(time_quote, str) or not time_quote
                        or type(start) is not int or type(end) is not int or start < 0 or end > len(revision.text)
                        or end <= start or revision.text[start:end] != time_quote
                        or revision.text.count(time_quote) != 1
                        or hashlib.sha256(time_quote.encode("utf-8")).hexdigest() != timing["quote_sha256"]):
                        raise ValueError("bad time evidence")
                except (KeyError, TypeError, ValueError, OverflowError):
                    return [], [], ["decision_time_evidence_invalid"], []
                entry.update(time_status="author_declared", timing=dict(timing))
            if kind == "correct_assertion":
                from .formal_predicates import FORMAL_PREDICATES

                predicate, value = atom.get("predicate"), atom.get("value")
                holder_id, basis_id = atom.get("holder_entity_id"), atom.get("basis_event_id")
                holder = db.get(Entity, holder_id) if holder_id else None
                basis = db.get(WorldEvent, basis_id) if basis_id else None
                if (not isinstance(predicate, str) or predicate.strip().casefold() not in FORMAL_PREDICATES
                    or not isinstance(value, str) or not value.strip()
                    or (holder_id and (not holder or holder.project_id != project_id or holder.kind != "character"))
                    or (basis_id and (not basis or basis.project_id != project_id))):
                    return [], [], ["decision_correction_unresolved"], []
                entry.update(predicate=predicate, value=value, holder_entity_id=holder_id, basis_event_id=basis_id)
            else:
                if (not isinstance(atom.get("action"), str) or not atom["action"].strip()
                    or atom.get("consequences") not in {"known", "none", "unknown"}
                    or not isinstance(atom.get("consequences_reason"), str) or not atom["consequences_reason"].strip()):
                    return [], [], ["decision_event_unresolved"], []
                entry.update(action=atom["action"], consequences=atom["consequences"],
                             consequences_reason=atom["consequences_reason"], contract=atom.get("contract"))
            proposals.append(entry)
        if kind == "resolve_entity":
            entity = db.get(Entity, payload.get("entity_id"))
            if not entity or entity.project_id != project_id or payload.get("target") not in {"subject", "holder"}:
                return [], [], ["decision_entity_scope"], []
            if payload["target"] == "holder" and entity.kind != "character":
                return [], [], ["decision_entity_scope"], []
            proposals.append({"decision_id": decision["id"], "original_fact_id": decision["fact_id"],
                              "kind": kind, "target": payload["target"], "entity_id": entity.id,
                              "quote": quote, "start_offset": revision.text.find(quote),
                              "time_status": "unresolved"})
        elif kind == "reject_inaccurate":
            proposals.append({"decision_id": decision["id"], "original_fact_id": decision["fact_id"],
                              "kind": kind, "quote": quote, "start_offset": revision.text.find(quote),
                              "time_status": "unresolved"})
        elif kind not in {"correct_assertion", "classify_event"}:
            return [], [], ["decision_evidence_invalid"], []
        approved.append(decision["id"])
    return approved, proposals, [], []


def formal_proposal_checks(db, project_id, proposals, scoped, entities, events):
    """Prove a narrow set of corrections against author-registered state.

    Unknown actions, knowledge, intervals and alternate calendars fail closed.
    This function never creates or accepts facts or events.
    """
    from .formal_rules import evaluate_rules
    from .literature import manifest_hash, normalized
    from .semantic import project_state

    checks, incomplete, issues = [], [], []
    supported = {"status", "health", "location", "owner", "holder", "lost", "opened", "resolved", "ability"}
    by_id = {entity.id: entity for entity in entities if entity.project_id == project_id}
    for proposal in proposals:
        if proposal.get("kind") == "classify_event":
            continue
        if proposal.get("kind") != "correct_assertion" or proposal.get("time_status") != "author_declared":
            incomplete.append("decision_formal_state_unresolved")
            continue
        timing = proposal["timing"]
        predicate = proposal["predicate"].strip().casefold()
        subject = by_id.get(proposal["entity_id"])
        if (not scoped or not subject or predicate not in supported
            or timing["calendar_id"] != "story" or (scoped.get("calendar_id") or "story") != "story"
            or timing["layer"] != scoped.get("layer", "reality")
            or any(getattr(event, "timing", None) for event in events)):
            incomplete.append("decision_formal_state_unresolved")
            continue
        tick = int(timing["at"])
        violations, missing = evaluate_rules(entities, events, subject.name, predicate,
                                              proposal["value"], tick, timing["layer"])
        if missing:
            incomplete.extend(missing)
        if violations:
            issues.append({"category": "FORMAL_RULE", "severity": "major", "quote": proposal["quote"],
                           "description": "Исправление противоречит правилу мира", "source_ids": violations})
            continue
        relevant_predicates = {"holder", "lost"} if predicate in {"holder", "lost"} else {predicate}
        relevant = [e for e in events if e.project_id == project_id and e.entity_id == subject.id
                    and e.layer == timing["layer"] and e.predicate in relevant_predicates]
        state = project_state(relevant, tick, timing["layer"], scoped.get("reading_order"), "story")
        values = [item for item in state["items"] if item["predicate"] == predicate]
        wanted = normalized(proposal["value"]).casefold().strip()
        if (missing or state["uncertain"] or len(values) != 1 or not values[0].get("source")
            or normalized(values[0]["value"]).casefold().strip() != wanted):
            incomplete.append("decision_formal_state_unresolved")
            continue
        checks.append({"proposal_hash": manifest_hash(proposal), "status": "PASS",
                       "world_event_id": values[0]["id"]})
    return checks, sorted(set(incomplete)), issues


def formal_event_checks(proposals, scoped, entities, events, *, project_id=None, revision=None):
    """Check explicit transitions, while retaining the separate effects gate.

    State agreement proves only this named transition, not that an action in
    prose has no additional effects. Partial proof never authorizes canon.
    """
    from .action_contracts import check_action_contract
    from .literature import manifest_hash

    checks, incomplete = [], []
    for proposal in proposals:
        if proposal.get("kind") != "classify_event":
            continue
        if not project_id or revision is None:
            incomplete.append("decision_event_formal_scope_unresolved")
            continue
        proof, reason = check_action_contract(project_id, proposal, revision, scoped, entities, events)
        if reason:
            incomplete.append(reason)
            continue
        checks.append({"proposal_hash": manifest_hash(proposal), "status": "PARTIAL", **proof})
        incomplete.append("decision_event_effect_completeness_unverified")
    return checks, sorted(set(incomplete))
