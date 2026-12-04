"""Synthetic tests; the action contract is not connected to acceptance."""
import os
import hashlib
from types import SimpleNamespace
import pytest
os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import main  # noqa: F401
from bookfactory.action_contracts import check_action_contract
from bookfactory.semantic import WorldEvent


def setup_case():
    text = "Тим взял письмо."
    actor = SimpleNamespace(id="tim", project_id="p", kind="character", name="Тим")
    item = SimpleNamespace(id="letter", project_id="p", kind="item", name="Письмо")
    proposal = {"kind": "classify_event", "time_status": "author_declared", "entity_id": "tim",
        "quote": text, "consequences": "known", "timing": {"at": "101", "calendar_id": "story", "layer": "reality",
            "quote": text, "start_offset": 0, "end_offset": len(text), "quote_sha256": hashlib.sha256(text.encode()).hexdigest(), "justification": "Указано автором"},
        "contract": {"kind": "holder_transition", "target_entity_id": "letter", "target_quote": "письмо",
                     "before": "никто", "after": "Тим", "before_tick": "100", "after_tick": "102", "effects_complete": True}}
    def event(id, value, at):
        return WorldEvent(id=id, project_id="p", entity_id="letter", layer="reality", predicate="holder",
                          value=value, at=at, reading_order=1, holder_id=None, source="автор", timing=None)
    return proposal, SimpleNamespace(text=text), {"calendar_id": "story", "layer": "reality"}, [actor, item], [event("before", "никто", 100), event("after", "Тим", 102)]


def check(case): return check_action_contract("p", *case)


def test_known_typed_transition_uses_both_recorded_states():
    case = setup_case()
    proof, error = check(case)
    assert not error and proof["before_event_id"] == "before" and proof["after_event_id"] == "after"
    assert proof["limitations"]


def test_unrelated_quote_cannot_identify_target():
    case = setup_case()
    proposal, _, _, entities, _ = case
    entities[1].name = "Ключ"
    assert check(case) == (None, "action_contract_target_identity")
    entities[1].aliases = ["письмо"]
    assert check(case)[0] is not None


def test_formal_event_result_is_explicitly_partial_and_cannot_clear_gate():
    from bookfactory.decision_review import formal_event_checks
    proposal, revision, scoped, entities, events = setup_case()
    checks, incomplete = formal_event_checks([proposal], scoped, entities, events,
                                              project_id="p", revision=revision)
    assert checks[0]["status"] == "PARTIAL"
    assert checks[0]["before_event_id"] == "before"
    assert checks[0]["after_event_id"] == "after"
    assert incomplete == ["decision_event_effect_completeness_unverified"]
    proposal["consequences"] = "unknown"
    checks, incomplete = formal_event_checks([proposal], scoped, entities, events,
                                              project_id="p", revision=revision)
    assert not checks and incomplete == ["action_contract_incomplete"]


@pytest.mark.parametrize("change", ["unknown_effects", "bad_target", "wrong_prior", "bad_clock", "no_source", "not_actor", "incomplete", "bad_time_evidence", "transition_before_action", "wrong_holder"])
def test_unsupported_or_unproven_transition_stays_inconclusive(change):
    case = setup_case()
    p, revision, scoped, entities, events = case
    if change == "unknown_effects": p["consequences"] = "unknown"
    if change == "bad_target": p["contract"]["target_entity_id"] = "other"
    if change == "wrong_prior": p["contract"]["before"] = "кто-то"
    if change == "bad_clock": p["contract"]["after_tick"] = "99"
    if change == "no_source": events[0].source = ""
    if change == "not_actor": entities[0].kind = "other"
    if change == "incomplete": p["contract"]["effects_complete"] = False
    if change == "bad_time_evidence": p["timing"]["quote_sha256"] = "wrong"
    if change == "transition_before_action":
        p["timing"]["at"] = "102"
        events[1].at = 101
    if change == "wrong_holder":
        p["contract"]["after"] = "Соня"
        events[1].value = "Соня"
    assert check(case)[0] is None
