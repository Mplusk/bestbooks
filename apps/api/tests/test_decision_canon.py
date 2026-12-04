"""Synthetic checks for staging reviewed corrections; no live provider calls."""

import hashlib
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "sqlite://")

from bookfactory import main  # noqa: F401 - initialise the application model registry
from bookfactory.branches import CanonCommit
from bookfactory.decision_canon import stage_correction_provenance
from bookfactory.extraction_decisions import ExtractionDecision
from bookfactory.literature import Fact, Revision, Validation, manifest_hash
from bookfactory.semantic import Entity


def fixture_data():
    text = "Тим взял письмо."
    atom = {"subject_entity_id": "e", "predicate": "holder", "value": "Тим",
            "quote": text, "holder_entity_id": None, "basis_event_id": None,
            "timing": {"at": "1001", "calendar_id": "story", "layer": "reality"}}
    proposal = {"decision_id": "d", "original_fact_id": "f1", "kind": "correct_assertion",
                "entity_id": "e", "predicate": "holder", "value": "Тим", "quote": text,
                "holder_entity_id": None, "basis_event_id": None,
                "time_status": "author_declared", "timing": atom["timing"]}
    common = {"project_id": "p"}
    commit = SimpleNamespace(id="c", scene_id="s", revision_id="r", validation_id="v",
        fact_ids=["f2"], branch_id="b", parent_id="head", **common)
    original = SimpleNamespace(id="f1", source_revision_id="r", **common)
    decision = SimpleNamespace(id="d", scene_id="s", revision_id="r", fact_id="f1",
        run_id="run", kind="correct_assertion", active=True, payload={"corrections": [atom]},
        evidence_snapshot={"quote": text}, **common)
    context = {"revision": "r"}
    validation = SimpleNamespace(id="v", scene_id="s", revision_id="r", status="PASS",
        coverage={"kind": "final_validation", "not_run": [], "approved_decision_ids": ["d"],
            "canon_fact_ids": ["f2"], "branch_id": None, "base_canon_head_id": "head",
            "source_manifest_hash": manifest_hash(context), "decision_proposals": [proposal],
            "verified_decision_proposals": [{"proposal_hash": manifest_hash(proposal), "status": "PASS"}]}, issues=[], **common)
    accepted = SimpleNamespace(id="f2", source_revision_id="r", source_type="author_correction",
        status="accepted", modality="narrated_observation", subject="Письмо", predicate="holder",
        value="Тим", quote=text, quote_sha256=hashlib.sha256(text.encode()).hexdigest(),
        start_offset=0, end_offset=len(text), holder=None, basis_event_id=None, **common)
    revision = SimpleNamespace(id="r", scene_id="s", text=text)
    entity = SimpleNamespace(id="e", name="Письмо", **common)
    rows = {CanonCommit: commit, Fact: {"f1": original, "f2": accepted}, ExtractionDecision: decision,
            Validation: validation, Revision: revision, Entity: entity}

    class DB:
        def __init__(self): self.added = []
        def get(self, cls, key):
            row = rows.get(cls)
            return row.get(key) if isinstance(row, dict) else row
        def add(self, row): self.added.append(row)
        def flush(self): pass
    return DB(), rows, context


def invoke(db, context):
    with patch("bookfactory.extraction_decisions._checked_decision"), \
         patch("bookfactory.literature.require_current_scene_review_method"), \
         patch("bookfactory.correction_snapshot_review.require"), \
         patch("bookfactory.extraction_decisions.latest_decisions", return_value=[{"id": "d"}]), \
         patch("bookfactory.branches.main_branch", return_value=SimpleNamespace(id="b", canon_head_id="head")), \
         patch("bookfactory.jobs.scene_context", return_value=context):
        return stage_correction_provenance(db, "p", "c", "f1", "d", "v", "f2")


def test_scoped_correction_stages_without_committing():
    db, rows, context = fixture_data()
    result = invoke(db, context)
    assert db.added == [result]
    assert result.evidence_hash == manifest_hash(result.evidence)


def test_staging_rejects_pass_without_independent_provider_evidence():
    db, rows, context = fixture_data()
    # This fixture has no provider calls; its fabricated PASS must not suffice.
    with patch("bookfactory.literature.require_current_scene_review_method",
               side_effect=HTTPException(409, "Нет независимой проверки")) as guard:
        with pytest.raises(HTTPException) as error:
            stage_correction_provenance(db, "p", "c", "f1", "d", "v", "f2")
    assert error.value.status_code == 409
    guard.assert_called_once_with(db, "p", "s", rows[Validation], require_span=True)
    assert not db.added


def test_event_staging_also_requires_independent_coverage():
    from bookfactory.decision_canon import stage_event_provenance

    db, rows, _ = fixture_data()
    rows[ExtractionDecision].kind = "classify_event"
    with patch("bookfactory.literature.require_current_scene_review_method",
               side_effect=HTTPException(409, "Нет независимой проверки")) as guard:
        with pytest.raises(HTTPException) as error:
            stage_event_provenance(db, "p", "c", "f1", "d", "v", "atom")
    assert error.value.status_code == 409
    guard.assert_called_once_with(db, "p", "s", rows[Validation], require_span=True)
    assert not db.added


def test_staging_rejects_missing_snapshot_review_without_writing():
    db, rows, _ = fixture_data()
    with patch("bookfactory.literature.require_current_scene_review_method"), \
         patch("bookfactory.correction_snapshot_review.require",
               side_effect=HTTPException(409, "Нет проверки снимка")) as guard:
        with pytest.raises(HTTPException):
            stage_correction_provenance(db, "p", "c", "f1", "d", "v", "f2")
    guard.assert_called_once()
    assert not db.added


@pytest.mark.parametrize("change", ["project", "review", "revision", "quote", "stale", "atom", "time", "formal", "holder", "basis"])
def test_rejects_mismatched_correction_without_writing(change):
    db, rows, context = fixture_data()
    if change == "project": rows[Fact]["f2"].project_id = "other"
    if change == "review": rows[Validation].status = "INCONCLUSIVE"
    if change == "revision": rows[ExtractionDecision].revision_id = "other"
    if change == "quote": rows[Fact]["f2"].quote = "подмена"
    if change == "stale": rows[Validation].coverage["source_manifest_hash"] = "wrong"
    if change == "atom": rows[Fact]["f2"].value = "другое"
    if change == "time": rows[Validation].coverage["decision_proposals"][0]["time_status"] = "unresolved"
    if change == "formal": rows[Validation].coverage["verified_decision_proposals"] = []
    if change == "holder": rows[Validation].coverage["decision_proposals"][0]["holder_entity_id"] = "other"
    if change == "basis": rows[Validation].coverage["decision_proposals"][0]["basis_event_id"] = "other"
    with pytest.raises(HTTPException): invoke(db, context)
    assert not db.added


def test_event_provenance_needs_verified_atom_and_known_consequences():
    from bookfactory.decision_canon import stage_event_provenance
    db, rows, context = fixture_data()
    rows[Entity].kind = "character"
    decision = rows[ExtractionDecision]
    original = rows[Fact]["f1"]
    original.quote = "Тим взял письмо."
    quote = original.quote
    timing = {"at": "101", "calendar_id": "story", "layer": "reality",
              "justification": "После находки", "quote": quote, "start_offset": 0,
              "end_offset": len(quote), "quote_sha256": hashlib.sha256(quote.encode()).hexdigest()}
    atom = {"actor_entity_id": "e", "action": "взял", "quote": quote,
            "consequences": "none", "consequences_reason": "Проверено", "timing": timing}
    decision.kind, decision.payload = "classify_event", {"atoms": [atom]}
    proposal = {"decision_id": "d", "original_fact_id": "f1", "kind": "classify_event",
        "atom_hash": manifest_hash(atom), "entity_id": "e", "quote": quote, "action": "взял",
        "consequences": "none", "consequences_reason": "Проверено", "time_status": "author_declared", "timing": timing}
    coverage = rows[Validation].coverage
    coverage["decision_proposals"] = [proposal]
    coverage["verified_decision_events"] = [{"proposal_hash": manifest_hash(proposal), "status": "PASS"}]
    def run():
        with patch("bookfactory.extraction_decisions._checked_decision"), \
             patch("bookfactory.literature.require_current_scene_review_method"), \
             patch("bookfactory.correction_snapshot_review.require"), \
             patch("bookfactory.extraction_decisions.latest_decisions", return_value=[{"id": "d"}]), \
             patch("bookfactory.branches.main_branch", return_value=SimpleNamespace(id="b", canon_head_id="head")), \
             patch("bookfactory.jobs.scene_context", return_value=context):
            return stage_event_provenance(db, "p", "c", "f1", "d", "v", manifest_hash(atom))
    row = run()
    assert row.at == 101 and row.evidence_hash == manifest_hash(row.evidence)
    db.added.clear()
    rows[Entity].kind = "place"
    with pytest.raises(HTTPException): run()
    assert not db.added
    rows[Entity].kind = "character"
    atom["consequences"] = "known"
    with pytest.raises(HTTPException): run()
    assert not db.added
    atom["consequences"] = "unknown"
    with pytest.raises(HTTPException): run()
    assert not db.added


def test_known_event_cannot_stage_without_effect_review():
    """A fabricated PASS is never enough; no providers are contacted."""
    from bookfactory.decision_canon import stage_event_provenance
    db, rows, context = fixture_data()
    rows[Entity].kind = "character"
    quote = "Тим взял письмо."
    rows[Fact]["f1"].quote = quote
    decision = rows[ExtractionDecision]
    timing = {"at": "101", "calendar_id": "story", "layer": "reality",
              "justification": "После находки", "quote": quote, "start_offset": 0,
              "end_offset": len(quote), "quote_sha256": hashlib.sha256(quote.encode()).hexdigest()}
    atom = {"actor_entity_id": "e", "action": "взял", "quote": quote, "consequences": "known",
            "consequences_reason": "Перемещение", "timing": timing,
            "contract": {"kind": "holder_transition", "target_entity_id": "item", "after": "Тим"}}
    decision.kind, decision.payload = "classify_event", {"atoms": [atom]}
    proposal = {"decision_id": "d", "original_fact_id": "f1", "kind": "classify_event",
        "atom_hash": manifest_hash(atom), "entity_id": "e", "quote": quote, "action": "взял",
        "consequences": "known", "consequences_reason": atom["consequences_reason"],
        "time_status": "author_declared", "timing": timing, "contract": atom["contract"]}
    coverage = rows[Validation].coverage
    coverage["decision_proposals"] = [proposal]
    coverage["verified_decision_events"] = [{"proposal_hash": manifest_hash(proposal), "status": "PASS"}]
    with patch("bookfactory.extraction_decisions._checked_decision"), \
         patch("bookfactory.literature.require_current_scene_review_method"), \
         patch("bookfactory.correction_snapshot_review.require"), \
         patch("bookfactory.extraction_decisions.latest_decisions", return_value=[{"id": "d"}]), \
         patch("bookfactory.branches.main_branch", return_value=SimpleNamespace(id="b", canon_head_id="head")), \
         patch("bookfactory.jobs.scene_context", return_value=context):
        with pytest.raises(HTTPException) as error:
            stage_event_provenance(db, "p", "c", "f1", "d", "v", manifest_hash(atom))
    assert error.value.status_code == 409 and not db.added
    # Even provided run IDs cannot bypass an inconclusive effect review.
    from bookfactory.jobs import Run
    original_get = db.get
    derivative = SimpleNamespace(source={"correction_snapshot": {"synthetic": True},
                                         "omission_proposal_versions": []})
    effect_run = SimpleNamespace(id="effect")
    db.get = lambda cls, key: ({"derivative": derivative, "effect": effect_run}.get(key)
                               if cls is Run else original_get(cls, key))
    db.scalars = lambda *_: SimpleNamespace(all=lambda: [])
    coverage["extraction_snapshot_v1"] = {"synthetic": True}
    context["world"] = {"frame": {}}
    coverage["source_manifest_hash"] = manifest_hash(context)
    with patch("bookfactory.extraction_decisions._checked_decision"), \
         patch("bookfactory.literature.require_current_scene_review_method"), \
         patch("bookfactory.correction_snapshot_review.require"), \
         patch("bookfactory.extraction_decisions.latest_decisions", return_value=[{"id": "d"}]), \
         patch("bookfactory.branches.main_branch", return_value=SimpleNamespace(id="b", canon_head_id="head")), \
         patch("bookfactory.jobs.scene_context", return_value=context), \
         patch("bookfactory.omission_proposals.latest_for_snapshot", return_value=([], [])), \
         patch("bookfactory.corrected_span_coverage.build_effective_snapshot", return_value={"synthetic": True}), \
         patch("bookfactory.event_effect_review.verify", side_effect=HTTPException(409, "Не подтверждено")) as verify:
        with pytest.raises(HTTPException):
            stage_event_provenance(db, "p", "c", "f1", "d", "v", manifest_hash(atom),
                                   derivative_review_run_id="derivative", effect_review_run_id="effect")
    assert verify.call_count == 1 and not db.added
    # Even simulated success stays blocked until portable evidence can retain
    # and revalidate the two original provider responses.
    with patch("bookfactory.extraction_decisions._checked_decision"), \
         patch("bookfactory.literature.require_current_scene_review_method"), \
         patch("bookfactory.correction_snapshot_review.require"), \
         patch("bookfactory.extraction_decisions.latest_decisions", return_value=[{"id": "d"}]), \
         patch("bookfactory.branches.main_branch", return_value=SimpleNamespace(id="b", canon_head_id="head")), \
         patch("bookfactory.jobs.scene_context", return_value=context), \
         patch("bookfactory.omission_proposals.latest_for_snapshot", return_value=([], [])), \
         patch("bookfactory.corrected_span_coverage.build_effective_snapshot", return_value={"synthetic": True}), \
         patch("bookfactory.event_effect_review.verify", return_value={"status": "reviewed_complete"}):
        with pytest.raises(HTTPException) as error:
            stage_event_provenance(db, "p", "c", "f1", "d", "v", manifest_hash(atom),
                                   derivative_review_run_id="derivative", effect_review_run_id="effect")
    assert "Сохранение доказательств" in error.value.detail and not db.added
