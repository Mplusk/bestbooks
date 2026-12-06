"""Synthetic correspondence checks; no external model or provider transport."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from bookfactory.canon_fact_correspondence import match, match_carried
from bookfactory.literature import digest


def pair():
    quote = "Письмо лежало на столе."
    original = quote + " Потом Тим вышел." + "x" * 100
    updated = "Утром " + original
    before = SimpleNamespace(id="old", scene_id="scene", text=original)
    after = SimpleNamespace(id="new", scene_id="scene", parent_id="old", text=updated)
    fact = SimpleNamespace(id="accepted", project_id="project", source_revision_id="old",
        source_type="model_extraction", status="accepted", subject="Письмо", predicate="location",
        value="стол", modality="narrated_observation", holder=None, basis_event_id=None,
        quote=quote, quote_sha256=digest(quote), start_offset=0, end_offset=len(quote))
    proposal = deepcopy(fact)
    proposal.id, proposal.source_revision_id, proposal.status = "proposal", "new", "proposal"
    proposal.start_offset, proposal.end_offset = 6, 6 + len(quote)
    return before, after, fact, proposal


def test_correspondence_keeps_old_fact_and_exact_quotes_on_both_revisions():
    before, after, fact, proposal = pair()
    original, candidate = deepcopy(fact), deepcopy(proposal)
    result = match("project", before, after, [fact], [proposal])
    assert result[0]["fact_id"] == fact.id and result[0]["proposal_id"] == proposal.id
    assert result[0]["before"]["start_offset"] == 0
    assert result[0]["after"]["start_offset"] == 6
    assert fact == original and proposal == candidate


@pytest.mark.parametrize("field,value,reason", [
    ("value", "шкаф", "facts_changed"),
    ("modality", "narrated_intention", "unsupported_fact_semantics"),
    ("holder", "Тим", "unsupported_fact_semantics"),
    ("basis_event_id", "event", "unsupported_fact_semantics"),
    ("source_revision_id", "old", "fact_scope_mismatch"),
    ("status", "accepted", "fact_scope_mismatch"),
    ("start_offset", 0, "invalid_quote"),
    ("quote_sha256", "0" * 64, "invalid_quote"),
])
def test_rejects_modified_assertions_and_invalid_evidence(field, value, reason):
    before, after, fact, proposal = pair()
    setattr(proposal, field, value)
    with pytest.raises(ValueError, match=reason):
        match("project", before, after, [fact], [proposal])


def test_rejects_missing_duplicate_and_ambiguous_evidence():
    before, after, fact, proposal = pair()
    with pytest.raises(ValueError, match="facts_changed"):
        match("project", before, after, [fact], [])
    with pytest.raises(ValueError, match="ambiguous_fact"):
        match("project", before, after, [fact, deepcopy(fact)], [proposal])
    after.text += proposal.quote
    with pytest.raises(ValueError, match="invalid_quote"):
        match("project", before, after, [fact], [proposal])


def test_rejects_changed_quote_even_if_each_quote_is_present():
    before, after, fact, proposal = pair()
    proposal.quote = "Письмо лежало на столе"
    proposal.quote_sha256 = digest(proposal.quote)
    proposal.end_offset = proposal.start_offset + len(proposal.quote)
    with pytest.raises(ValueError, match="quote_changed"):
        match("project", before, after, [fact], [proposal])


def test_second_revision_retains_original_fact_through_checked_predecessor():
    before, after, fact, proposal = pair()
    predecessor = match('project', before, after, [fact], [proposal])
    third = SimpleNamespace(id='third', scene_id=after.scene_id, parent_id=after.id, text=after.text[:-1]+'y')
    third_proposal = deepcopy(proposal)
    third_proposal.id, third_proposal.source_revision_id = 'third-proposal', 'third'
    pairs = match_carried('project', after, third, [fact], [proposal], [third_proposal], predecessor)
    assert pairs[0]['fact_id'] == fact.id and pairs[0]['proposal_id'] == third_proposal.id
    assert pairs[0]['before']['revision_id'] == after.id
    assert pairs[0]['after']['revision_id'] == third.id
    proposal.start_offset += 1
    with pytest.raises(ValueError,match='invalid_quote|invalid_predecessor'):
        match_carried('project', after, third, [fact], [proposal], [third_proposal], predecessor)
