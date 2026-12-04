"""Narrow explicit author contracts for typed state transitions.

Not connected to acceptance. A matching contract only proves consistency with
registered states and rules; it cannot prove that free prose has no other
unrecorded effects. All actions remain INCONCLUSIVE in final validation.
"""

import hashlib

from .formal_rules import evaluate_rules
from .literature import normalized
from .semantic import project_state


def check_action_contract(project_id, proposal, revision, scoped, entities, events):
    """Return evidence or a reason; never infer targets, time, or completeness."""
    contract = proposal.get("contract")
    timing = proposal.get("timing")
    if (proposal.get("kind") != "classify_event" or proposal.get("time_status") != "author_declared"
        or proposal.get("consequences") != "known" or not isinstance(contract, dict)
        or not isinstance(timing, dict) or not isinstance(scoped, dict)
        or contract.get("effects_complete") is not True):
        return None, "action_contract_incomplete"
    predicates = {"holder_transition": "holder", "opened_transition": "opened"}
    predicate = predicates.get(contract.get("kind"))
    actor = next((e for e in entities if e.id == proposal.get("entity_id") and e.project_id == project_id), None)
    target = next((e for e in entities if e.id == contract.get("target_entity_id") and e.project_id == project_id), None)
    target_quote, quote = contract.get("target_quote"), proposal.get("quote")
    time_quote, start, end = timing.get("quote"), timing.get("start_offset"), timing.get("end_offset")
    if (not predicate or not actor or actor.kind != "character" or not target
        or (predicate == "holder" and target.kind != "item")
        or (predicate == "opened" and target.kind not in {"item", "place"})
        or not isinstance(quote, str) or not quote or revision.text.count(quote) != 1
        or not isinstance(target_quote, str) or not target_quote or target_quote not in quote
        or revision.text.count(target_quote) != 1 or timing.get("calendar_id") != "story"
        or not isinstance(time_quote, str) or not time_quote or type(start) is not int or type(end) is not int
        or start < 0 or end > len(revision.text) or end <= start or revision.text[start:end] != time_quote
        or revision.text.count(time_quote) != 1
        or hashlib.sha256(time_quote.encode("utf-8")).hexdigest() != timing.get("quote_sha256")
        or not isinstance(timing.get("justification"), str) or not timing["justification"].strip()
        or (scoped.get("calendar_id") or "story") != "story"
        or timing.get("layer") != scoped.get("layer", "reality")
        or any(getattr(e, "timing", None) for e in events)):
        return None, "action_contract_scope"
    # A unique substring is not enough to identify the target: without this,
    # an unrelated noun in the quotation could be tied to any registered item.
    target_names = [target.name, *(getattr(target, "aliases", None) or [])]
    if normalized(target_quote).casefold().strip() not in {
        normalized(name).casefold().strip() for name in target_names if isinstance(name, str) and name.strip()
    }:
        return None, "action_contract_target_identity"
    before, after = contract.get("before"), contract.get("after")
    if (not isinstance(before, str) or not before.strip() or not isinstance(after, str) or not after.strip()
        or normalized(before).casefold().strip() == normalized(after).casefold().strip()):
        return None, "action_contract_values"
    # This narrow transition only represents the actor taking possession.
    # Transfers to another holder need a different, explicit contract type.
    if predicate == "holder" and normalized(after).casefold().strip() != normalized(actor.name).casefold().strip():
        return None, "action_contract_actor_target_unresolved"
    try:
        first, last, action_at = int(contract["before_tick"]), int(contract["after_tick"]), int(timing["at"])
        if (not all(isinstance(contract[k], str) and str(int(contract[k])) == contract[k]
                    for k in ("before_tick", "after_tick"))
            or not isinstance(timing["at"], str) or str(action_at) != timing["at"]
            or not -(2**63) <= first < last <= 2**63 - 1 or not first < action_at <= last):
            raise ValueError("invalid ticks")
    except (KeyError, TypeError, ValueError, OverflowError):
        return None, "action_contract_time"
    related = {"holder", "lost"} if predicate == "holder" else {predicate}
    relevant = [e for e in events if e.project_id == project_id and e.entity_id == target.id
                and e.layer == timing["layer"] and e.predicate in related]
    # No unreviewed intervening transition may precede the declared action.
    if any(e.at is not None and first < e.at < action_at for e in relevant):
        return None, "action_contract_temporal_order"
    used = []
    for index, (at, expected) in enumerate(((first, before), (last, after))):
        violations, incomplete = evaluate_rules(entities, events, target.name, predicate, expected, at, timing["layer"])
        state = project_state(relevant, at, timing["layer"], scoped.get("reading_order"), "story")
        matching = [item for item in state["items"] if item["predicate"] == predicate]
        if (violations or incomplete or state["uncertain"] or len(matching) != 1 or not matching[0].get("source")
            or normalized(matching[0]["value"]).casefold().strip() != normalized(expected).casefold().strip()):
            return None, "action_contract_state"
        if index == 1 and (matching[0].get("at") is None or matching[0]["at"] < action_at):
            return None, "action_contract_temporal_order"
        used.append(matching[0]["id"])
    return {"predicate": predicate, "before_event_id": used[0], "after_event_id": used[1],
            "limitations": ["Соответствие контракта художественному тексту и полнота эффектов требуют отдельной оценки."]}, None
