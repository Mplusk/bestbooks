"""Synthetic state evidence; no API calls and no canonical writes."""

import os
from types import SimpleNamespace

os.environ.setdefault("DATABASE_URL", "sqlite://")

from bookfactory import formal_rules, omission_formal
from bookfactory.semantic import WorldEvent


def test_omission_state_requires_registered_event_and_never_approves_effects(monkeypatch):
    monkeypatch.setattr(formal_rules, "evaluate_rules", lambda *args: ([], []))
    entity = SimpleNamespace(id="item", project_id="p", name="Письмо")
    event = WorldEvent(id="e", project_id="p", entity_id="item", layer="reality",
        predicate="location", value="полка", at=100, reading_order=1, holder_id=None,
        source="Указано автором", timing=None)
    item = {"source_omission_hash": "a" * 64, "subject_entity_id": "item",
            "predicate": "location", "value": "полка", "quote": "Письмо лежало на полке.",
            "timing": {"at": "101", "calendar_id": "story", "layer": "reality"}}
    frame = {"calendar_id": "story", "layer": "reality", "reading_order": 1}
    checks, missing, issues = omission_formal.assess(None, "p", [item], frame, [entity], [event])
    assert checks[0]["status"] == "PARTIAL" and checks[0]["world_event_id"] == "e"
    assert "omission_effect_completeness_unverified" in missing and not issues
    checks, missing, _ = omission_formal.assess(None, "p", [item], frame, [entity], [])
    assert not checks and "decision_formal_state_unresolved" in missing
    item["predicate"] = "intention"
    checks, missing, _ = omission_formal.assess(None, "p", [item], frame, [entity], [event])
    # Intentions are not physical state changes. They require a separate
    # review of identity, coreference and private visibility even when a
    # matching world-state event happens to exist.
    assert not checks and missing == ["intention_coreference_and_visibility_unverified"]
