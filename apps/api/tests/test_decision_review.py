import os

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import main  # noqa: F401 - initialise the application model registry

from bookfactory.decision_review import decision_coverage


def assessment(decision_id="decision-1", quote="Точная цитата.", status="PASS", reason="Основано на цитате"):
    return {"decision_id": decision_id, "quote": quote, "status": status, "reason": reason}


def reviewers(first, second):
    return {"continuity_reviewer": {"provider": "openai", "actual_model": "first", "transport": "provider", "output": {"decision_assessments": first}},
            "style_reviewer": {"provider": "openai", "actual_model": "second", "transport": "provider", "output": {"decision_assessments": second}}}


def test_decision_review_requires_distinct_actual_models():
    decisions = [{"id": "decision-1", "evidence_snapshot": {"quote": "Точная цитата."}}]
    selected = reviewers([assessment()], [assessment()])
    selected["style_reviewer"]["actual_model"] = "models/FIRST"
    assert "decision_reviewers_not_independent" in decision_coverage(decisions, selected)[0]
    selected["style_reviewer"]["actual_model"] = None
    assert "decision_reviewers_not_independent" in decision_coverage(decisions, selected)[0]
    selected["style_reviewer"]["provider"] = "deepseek"
    selected["style_reviewer"]["actual_model"] = "first"
    assert "decision_reviewers_not_independent" in decision_coverage(decisions, selected)[0]
    selected["style_reviewer"]["actual_model"] = "second"
    assert decision_coverage(decisions, selected) == ([], [])


def assessment_with_atom(atom):
    from bookfactory.literature import manifest_hash
    result = assessment()
    result["atom_assessments"] = [{"atom_hash": manifest_hash(atom), "quote": atom["quote"],
                                   "status": "PASS", "reason": "Подтверждено"}]
    return result


def test_both_reviewers_must_cover_all_decisions_exactly():
    decisions = [{"id": "decision-1", "evidence_snapshot": {"quote": "Точная цитата."}}]
    assert decision_coverage(decisions, reviewers([assessment()], [assessment()])) == ([], [])
    incomplete, issues = decision_coverage(decisions, reviewers([assessment()], []))
    assert "style_reviewer_decision_coverage" in incomplete and not issues


def test_saved_decision_review_must_match_exact_actual_atoms_and_both_responses():
    import copy
    from bookfactory.decision_review import decision_review_provenance

    atom = {"quote": "Точная цитата.", "subject_entity_id": "entity",
            "predicate": "location", "value": "полка"}
    decision = {"id": "decision-1", "run_id": "run", "fact_id": "fact",
                "kind": "correct_assertion", "evidence_snapshot": {"quote": atom["quote"]},
                "payload": {"corrections": [atom]}}
    source = {"extraction_decisions": [decision]}
    selected = reviewers([assessment_with_atom(atom)], [assessment_with_atom(atom)])
    extracted = {"role": "extractor", "status": "succeeded", "extraction": {"ids": ["fact"]}}
    steps = [extracted]
    coverage = {"approved_decision_ids": ["decision-1"], "decision_reviews": {
        role: copy.deepcopy(selected[role]["output"]["decision_assessments"])
        for role in ("continuity_reviewer", "style_reviewer")}}
    assert decision_review_provenance(source, steps, selected, "run", coverage)
    tampered = copy.deepcopy(selected)
    tampered["style_reviewer"]["output"]["decision_assessments"][0]["atom_assessments"][0]["quote"] = "Подмена"
    assert not decision_review_provenance(source, steps, tampered, "run", coverage)
    tampered = copy.deepcopy(selected)
    tampered["style_reviewer"]["actual_model"] = "first"
    assert not decision_review_provenance(source, steps, tampered, "run", coverage)
    wrong_coverage = copy.deepcopy(coverage)
    wrong_coverage["decision_reviews"]["continuity_reviewer"][0]["reason"] = "Другая причина"
    assert not decision_review_provenance(source, steps, selected, "run", wrong_coverage)
    assert not decision_review_provenance(source, steps, selected, "different-run", coverage)


@pytest.mark.parametrize("bad", [
    [assessment(quote="Неточная цитата.")], [assessment(reason="")],
    [assessment(decision_id="other")], [assessment(), assessment()],
    [assessment(status="INCONCLUSIVE")],
])
def test_missing_or_unproven_coverage_never_counts_as_pass(bad):
    decisions = [{"id": "decision-1", "evidence_snapshot": {"quote": "Точная цитата."}}]
    incomplete, _ = decision_coverage(decisions, reviewers([assessment()], bad))
    assert "style_reviewer_decision_coverage" in incomplete


def test_reviewer_rejection_is_a_major_finding():
    decisions = [{"id": "decision-1", "evidence_snapshot": {"quote": "Точная цитата."}}]
    incomplete, issues = decision_coverage(decisions, reviewers([assessment(status="FAIL")], [assessment()]))
    assert not incomplete and issues[0]["severity"] == "major" and issues[0]["decision_id"] == "decision-1"


def test_effective_proposal_is_reviewed_but_time_remains_unresolved():
    from types import SimpleNamespace
    from bookfactory.decision_review import effective_proposals

    quote = "Точная цитата."
    decision = {"id": "decision-1", "fact_id": "fact-1", "project_id": "p", "revision_id": "r", "kind": "correct_assertion",
        "evidence_snapshot": {"quote": quote}, "payload": {"corrections": [{
            "subject_entity_id": "entity-1", "predicate": "location", "value": "дом",
            "quote": quote, "holder_entity_id": None, "basis_event_id": None}]}}
    entity = SimpleNamespace(id="entity-1", project_id="p")
    class DB:
        def get(self, cls, key): return entity if key == "entity-1" else None
    args = (DB(), "p", SimpleNamespace(id="r", text=quote), [decision])
    atom = decision["payload"]["corrections"][0]
    approved, proposals, incomplete, issues = effective_proposals(
        *args, reviewers([assessment_with_atom(atom)], [assessment_with_atom(atom)]))
    assert approved == ["decision-1"] and not incomplete and not issues
    assert proposals[0]["time_status"] == "unresolved"
    assert proposals[0]["original_fact_id"] == "fact-1"
    entity.project_id = "other"
    assert effective_proposals(*args, reviewers([assessment_with_atom(atom)], [assessment_with_atom(atom)]))[2] == ["decision_entity_scope"]
    entity.project_id = "p"
    assert effective_proposals(*args, reviewers([assessment()], []))[0] == []


def test_author_time_requires_exact_quote_and_is_never_inferred():
    import hashlib
    from types import SimpleNamespace
    from bookfactory.decision_review import effective_proposals

    quote = "Точная цитата."
    atom = {"subject_entity_id": "entity-1", "predicate": "location", "value": "дом",
            "quote": quote, "holder_entity_id": None, "basis_event_id": None,
            "timing": {"at": "1001", "calendar_id": "story", "layer": "reality",
                       "justification": "После пробуждения", "quote": quote, "start_offset": 0,
                       "end_offset": len(quote), "quote_sha256": hashlib.sha256(quote.encode()).hexdigest()}}
    decision = {"id": "decision-1", "fact_id": "fact-1", "project_id": "p", "revision_id": "r",
                "kind": "correct_assertion", "evidence_snapshot": {"quote": quote},
                "payload": {"corrections": [atom]}}
    class DB:
        def get(self, cls, key): return SimpleNamespace(id=key, project_id="p")
    args = (DB(), "p", SimpleNamespace(id="r", text=quote), [decision])
    def checked():
        return effective_proposals(*args, reviewers([assessment_with_atom(atom)], [assessment_with_atom(atom)]))
    result = checked()
    assert result[1][0]["time_status"] == "author_declared"
    assert result[1][0]["timing"]["at"] == "1001"
    atom["timing"]["quote_sha256"] = "tampered"
    assert checked()[2] == ["decision_time_evidence_invalid"]
    atom["timing"] = None
    assert checked()[1][0]["time_status"] == "unresolved"


def test_formal_correction_requires_matching_author_state_at_explicit_time(monkeypatch):
    from types import SimpleNamespace
    from bookfactory.decision_review import formal_proposal_checks
    from bookfactory.literature import manifest_hash
    from bookfactory import formal_rules
    from bookfactory.semantic import WorldEvent

    monkeypatch.setattr(formal_rules, "evaluate_rules", lambda *args: ([], []))
    entity = SimpleNamespace(id="entity", project_id="p", name="Письмо")
    event = WorldEvent(id="event", project_id="p", entity_id="entity", layer="reality",
        predicate="location", value="полка", at=100, reading_order=1, holder_id=None,
        source="Указано автором", timing=None)
    proposal = {"kind": "correct_assertion", "time_status": "author_declared", "entity_id": "entity",
        "predicate": "location", "value": "полка", "quote": "Письмо лежало на полке.",
        "timing": {"at": "101", "calendar_id": "story", "layer": "reality"}}
    scoped = {"calendar_id": "story", "layer": "reality", "reading_order": 1}
    checks, incomplete, issues = formal_proposal_checks(None, "p", [proposal], scoped, [entity], [event])
    assert checks == [{"proposal_hash": manifest_hash(proposal), "status": "PASS", "world_event_id": "event"}]
    assert not incomplete and not issues
    proposal["timing"]["at"] = "99"
    assert formal_proposal_checks(None, "p", [proposal], scoped, [entity], [event])[1] == ["decision_formal_state_unresolved"]
    proposal["timing"]["at"] = "101"
    proposal["kind"] = "resolve_entity"
    assert formal_proposal_checks(None, "p", [proposal], scoped, [entity], [event])[1] == ["decision_formal_state_unresolved"]


def test_formal_holder_check_does_not_ignore_later_loss(monkeypatch):
    from types import SimpleNamespace
    from bookfactory.decision_review import formal_proposal_checks
    from bookfactory import formal_rules
    from bookfactory.semantic import WorldEvent
    monkeypatch.setattr(formal_rules, "evaluate_rules", lambda *args: ([], []))
    entity = SimpleNamespace(id="item", project_id="p", name="Письмо")
    def event(id, predicate, value, tick):
        return WorldEvent(id=id, project_id="p", entity_id="item", layer="reality",
            predicate=predicate, value=value, at=tick, reading_order=1, holder_id=None,
            source="Автор", timing=None)
    events = [event("first", "holder", "Тим", 100), event("second", "lost", "true", 105)]
    proposal = {"kind": "correct_assertion", "time_status": "author_declared", "entity_id": "item",
        "predicate": "holder", "value": "Тим", "quote": "Тим взял письмо.",
        "timing": {"at": "106", "calendar_id": "story", "layer": "reality"}}
    assert formal_proposal_checks(None, "p", [proposal], {"layer": "reality"}, [entity], events)[1] == ["decision_formal_state_unresolved"]


def test_event_requires_both_reviewers_for_each_atom_and_known_consequences():
    from bookfactory.literature import manifest_hash
    atom = {"quote": "Точная цитата.", "action": "открыл", "actor_entity_id": "tim",
            "consequences": "none", "consequences_reason": "Событие завершено", "timing": None}
    decision = {"id": "decision-1", "kind": "classify_event", "evidence_snapshot": {"quote": atom["quote"]},
                "payload": {"atoms": [atom]}}
    valid = assessment_with_atom(atom)
    assert decision_coverage([decision], reviewers([valid], [valid])) == ([], [])
    incomplete, _ = decision_coverage([decision], reviewers([valid], [assessment()]))
    assert "style_reviewer_decision_atom_coverage" in incomplete
    atom["consequences"] = "unknown"
    valid = assessment_with_atom(atom)
    incomplete, _ = decision_coverage([decision], reviewers([valid], [valid]))
    assert "decision_event_consequences_unknown" in incomplete


def test_formal_event_checks_never_infer_no_effects_from_author_or_reviewers():
    from types import SimpleNamespace
    from bookfactory.decision_review import formal_event_checks
    actor = SimpleNamespace(id="tim", kind="character")
    proposal = {"kind": "classify_event", "time_status": "author_declared", "entity_id": "tim",
                "consequences": "none", "timing": {"at": "1001", "calendar_id": "story", "layer": "reality"}}
    scoped = {"calendar_id": "story", "layer": "reality"}
    assert formal_event_checks([proposal], scoped, [actor], [])[1] == ["decision_event_formal_scope_unresolved"]
    proposal["consequences"] = "unknown"
    assert formal_event_checks([proposal], scoped, [actor], [])[1] == ["decision_event_formal_scope_unresolved"]
    proposal["consequences"] = "none"
    assert formal_event_checks([proposal], scoped, [actor, SimpleNamespace(id="rule", kind="rule")], [])[1] == ["decision_event_formal_scope_unresolved"]
