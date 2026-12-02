"""The formal rule language stays data-only, scoped and fail-closed."""

import json
from types import SimpleNamespace
from bookfactory.formal_rules import evaluate_rules


def event(id, entity_id, predicate, value, at=1, layer="reality", basis_id=None, source="Автор"):
    return SimpleNamespace(
        id=id,
        entity_id=entity_id,
        predicate=predicate,
        value=value,
        at=at,
        layer=layer,
        basis_id=basis_id,
        source=source,
    )


def test_rule_scopes_exception_to_rule_character_layer_and_time():
    entities = [SimpleNamespace(id="rule", kind="rule")]
    rule = event(
        "r",
        "rule",
        "ability",
        json.dumps(
            {
                "type": "forbidden_values",
                "subject": "Марк",
                "predicate": "ability",
                "values": ["телепортация"],
            }
        ),
    )
    exception = event(
        "e",
        "rule",
        "exception",
        json.dumps({"subject": "Марк", "predicate": "ability", "until": 5}),
        at=3,
        basis_id="r",
    )
    args = (entities, [rule, exception], "Марк", "ability", "телепортация")
    assert evaluate_rules(*args, 2, "reality") == (["r"], [])
    assert evaluate_rules(*args, 4, "reality") == ([], [])
    assert evaluate_rules(*args, 6, "reality") == (["r"], [])
    assert evaluate_rules(*args, 4, "dream") == ([], [])
    assert evaluate_rules(
        entities, [rule, exception], "Лина", "ability", "телепортация", 4, "reality"
    ) == ([], [])
    exception.basis_id = "another-rule"
    assert evaluate_rules(*args, 4, "reality") == (["r"], [])


def test_invalid_rule_or_exception_cannot_silently_pass():
    entities = [SimpleNamespace(id="rule", kind="rule")]
    assert evaluate_rules(entities, [], "Марк", "ability", "x", 4, "reality")[1] == [
        "uncompiled_hard_rules"
    ]
    rule = event(
        "r",
        "rule",
        "ability",
        json.dumps(
            {"type": "forbidden_values", "subject": "Марк", "predicate": "ability", "values": ["x"]}
        ),
    )
    bad = event("bad", "rule", "exception", '{"until":"tomorrow"}', basis_id="r")
    violations, incomplete = evaluate_rules(
        entities, [rule, bad], "Марк", "ability", "x", 4, "reality"
    )
    assert violations == ["r"] and incomplete == ["invalid_rule_exception"]
    rule.at = None
    assert evaluate_rules(entities, [rule], "Марк", "ability", "x", 4, "reality")[1] == [
        "rule_time_unknown"
    ]
