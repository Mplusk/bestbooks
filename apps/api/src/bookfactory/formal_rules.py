"""A small, data-only rule evaluator. Unrecognized specifications stay unverified."""

import json


def known_health_conflict(first, second):
    """Only definite, explicitly mapped contradictions; unknown wording is not guessed."""
    healthy = {"здоровая правая рука", "правая рука здорова", "healthy right arm"}
    fractured = {
        "перелом правой руки",
        "перелом правого предплечья",
        "сломана правая рука",
        "fractured right arm",
    }
    a, b = first.strip().casefold(), second.strip().casefold()
    return (a in healthy and b in fractured) or (a in fractured and b in healthy)


def _spec(value):
    try:
        data = json.loads(value)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def evaluate_rules(entities, events, subject, predicate, value, at, layer):
    """Return (violating rule IDs, incomplete reasons).

    Rule events use a strictly defined JSON document, never executable expressions:
    {"type":"forbidden_values","subject":...,"predicate":...,"values":[...]}.
    An exception references its rule event by basis_id and is scoped to the same
    subject/predicate, with an inclusive start and end in the rule's world layer.
    """
    rule_ids = {entity.id for entity in entities if entity.kind == "rule"}
    rules = [
        event for event in events if event.entity_id in rule_ids and event.predicate == "ability"
    ]
    incomplete = []
    violations = []
    if rule_ids - {event.entity_id for event in rules}:
        incomplete.append("uncompiled_hard_rules")
    for rule in rules:
        spec = _spec(rule.value)
        if (
            not spec
            or set(spec) != {"type", "subject", "predicate", "values"}
            or spec.get("type") != "forbidden_values"
            or not isinstance(spec.get("subject"), str)
            or not isinstance(spec.get("predicate"), str)
            or not isinstance(spec.get("values"), list)
            or not spec["values"]
            or not all(isinstance(v, str) and v for v in spec["values"])
            or not rule.source
        ):
            incomplete.append("uncompiled_hard_rules")
            continue
        if (
            spec["subject"].strip().casefold() != subject.strip().casefold()
            or spec["predicate"].strip().casefold() != predicate
        ):
            continue
        if rule.layer != layer:
            continue
        if at is None or rule.at is None:
            incomplete.append("rule_time_unknown")
            continue
        if rule.at > at or value.strip().casefold() not in {
            v.strip().casefold() for v in spec["values"]
        }:
            continue
        exceptions = [
            event
            for event in events
            if event.predicate == "exception" and event.basis_id == rule.id and event.layer == layer
        ]
        permitted = False
        for exception in exceptions:
            payload = _spec(exception.value)
            if (
                not payload
                or set(payload) != {"subject", "predicate", "until"}
                or not isinstance(payload.get("subject"), str)
                or not isinstance(payload.get("predicate"), str)
                or type(payload.get("until")) is not int
                or exception.at is None
                or not exception.source
                or payload["until"] < exception.at
            ):
                incomplete.append("invalid_rule_exception")
                continue
            if (
                payload["subject"].strip().casefold() == subject.strip().casefold()
                and payload["predicate"].strip().casefold() == predicate
                and exception.at <= at <= payload["until"]
            ):
                permitted = True
        if not permitted:
            violations.append(rule.id)
    return violations, incomplete
