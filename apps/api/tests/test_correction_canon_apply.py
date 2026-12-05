"""Synthetic transaction tests; successful-case guards are mocked, no models used."""

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from test_candidate_resolutions import prepared  # noqa: F401
from test_private_workspace import site  # noqa: F401
from bookfactory import decision_canon, literature, revalidation, temporal_facts
from bookfactory.branches import CanonCommit, main_branch
from bookfactory.correction_canon_apply import apply
from bookfactory.semantic import Entity


def setup(db, project, scene, original_id):
    branch = main_branch(db, project)
    entity = Entity(id=literature.uid(), project_id=project, name="Письмо", kind="item", description="", aliases=[])
    db.add(entity)
    new_id = literature.uid()
    proposal = {"kind": "correct_assertion", "decision_id": "decision", "original_fact_id": original_id,
                "entity_id": entity.id, "predicate": "location", "value": "рядом", "quote": "Письмо лежало рядом."}
    report = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene["id"],
        revision_id=scene["revision_id"], status="PASS", issues=[], coverage={"not_run": [],
        "base_canon_head_id": branch.canon_head_id, "canon_fact_ids": [new_id], "decision_proposals": [proposal]})
    db.add(report); db.flush()
    return branch.canon_head_id, report.id, {"fact_id": new_id, "decision_id": "decision", "original_fact_id": original_id}


def test_atomic_append_preserves_old_ids(prepared, monkeypatch):
    _, factory, _, project, scene, _, original_id, _, accepted_id = prepared
    # This isolates commit construction only; independent provenance and time
    # validation are intentionally mocked and are tested elsewhere.
    calls = []
    def stage_pending(db, project_id, commit_id, original_id, decision_id, validation_id, fact_id, **kwargs):
        from bookfactory.retrieval import correction_hidden_revisions
        assert kwargs["pending"] is True
        assert db.get(literature.Fact, fact_id).status == "proposal"
        assert correction_hidden_revisions(db, project_id, main_branch(db, project_id).id) == set()
        calls.append(fact_id)
    monkeypatch.setattr(decision_canon, "stage_correction_provenance", stage_pending)
    monkeypatch.setattr(temporal_facts, "assert_no_temporal_conflicts", lambda *a: None)
    monkeypatch.setattr(temporal_facts, "fact_identity_factory", lambda *a: (lambda f: f.id, None, None))
    monkeypatch.setattr(revalidation, "enqueue_snapshot_change", lambda *a: None)
    with factory.begin() as db:
        old_head, check, item = setup(db, project, scene, original_id)
        # Seven accepted IDs model the preservation requirement; their values
        # and all reviewer evidence in this fixture remain synthetic.
        parent = db.get(CanonCommit, old_head)
        first = db.get(literature.Fact, accepted_id)
        existing_ids = [accepted_id]
        for i in range(6):
            fact = literature.Fact(id=literature.uid(), project_id=project, subject=first.subject,
                predicate=f"detail_{i}", value=first.value, source_type=first.source_type,
                status="accepted", source_revision_id=scene["revision_id"], quote=first.quote,
                quote_sha256=first.quote_sha256, start_offset=first.start_offset,
                end_offset=first.end_offset, modality=first.modality)
            db.add(fact)
            existing_ids.append(fact.id)
        parent.fact_ids = existing_ids.copy()
        db.flush()
        new_head = apply(db, project, scene["id"], scene["revision_id"], old_head, check, "synthetic", [item])
        commit = db.get(CanonCommit, new_head)
        assert commit.parent_id == old_head
        assert set(commit.fact_ids) == {*existing_ids, item["fact_id"]}
        assert all(db.get(literature.Fact, fid).status == "accepted" for fid in existing_ids)
        assert calls == [item["fact_id"]]
        assert db.get(literature.Fact, item["fact_id"]).status == "accepted"
        assert main_branch(db, project).canon_head_id == new_head


def test_stage_failure_rolls_back_fact_commit_and_head(prepared, monkeypatch):
    _, factory, _, project, scene, _, original_id, _, accepted_id = prepared
    def reject(*args, **kwargs):
        raise HTTPException(409, "Нет независимой проверки")
    monkeypatch.setattr(decision_canon, "stage_correction_provenance", reject)
    with factory.begin() as db:
        old_head, check, item = setup(db, project, scene, original_id)
        count = len(db.scalars(select(CanonCommit).where(CanonCommit.project_id == project)).all())
        with pytest.raises(HTTPException):
            apply(db, project, scene["id"], scene["revision_id"], old_head, check, "synthetic", [item])
        assert main_branch(db, project).canon_head_id == old_head
        assert db.get(literature.Fact, item["fact_id"]) is None
        assert db.get(literature.Fact, accepted_id).status == "accepted"
        assert len(db.scalars(select(CanonCommit).where(CanonCommit.project_id == project)).all()) == count


def test_fabricated_pass_cannot_change_canon_without_real_review_provenance(prepared):
    """Use the real staging guard; a database PASS alone is not model evidence."""
    _, factory, _, project, scene, _, original_id, _, accepted_id = prepared
    with factory.begin() as db:
        old_head, check, item = setup(db, project, scene, original_id)
        before = set(db.scalars(select(CanonCommit.id).where(CanonCommit.project_id == project)))
        with pytest.raises(HTTPException) as error:
            apply(db, project, scene["id"], scene["revision_id"], old_head, check, "missing-review", [item])
        assert error.value.status_code == 409
        assert main_branch(db, project).canon_head_id == old_head
        assert db.get(literature.Fact, item["fact_id"]) is None
        assert db.get(literature.Fact, accepted_id).status == "accepted"
        assert set(db.scalars(select(CanonCommit.id).where(CanonCommit.project_id == project))) == before


def test_temporal_conflict_rolls_back_even_after_head_changed(prepared, monkeypatch):
    _, factory, _, project, scene, _, original_id, _, accepted_id = prepared
    monkeypatch.setattr(decision_canon, "stage_correction_provenance", lambda *a, **k: None)
    seen = []
    def conflict(db, project_id, facts):
        seen.append(main_branch(db, project_id).canon_head_id)
        raise HTTPException(409, "Временной конфликт")
    monkeypatch.setattr(temporal_facts, "assert_no_temporal_conflicts", conflict)
    with factory.begin() as db:
        old_head, check, item = setup(db, project, scene, original_id)
        with pytest.raises(HTTPException):
            apply(db, project, scene["id"], scene["revision_id"], old_head, check, "synthetic", [item])
        assert len(seen) == 1 and seen[0] != old_head
        assert main_branch(db, project).canon_head_id == old_head
        assert db.get(literature.Fact, item["fact_id"]) is None
        assert db.get(literature.Fact, accepted_id).status == "accepted"


def test_stale_head_cannot_append(prepared):
    _, factory, _, project, scene, _, original_id, _, accepted_id = prepared
    with factory.begin() as db:
        old_head, check, item = setup(db, project, scene, original_id)
        with pytest.raises(HTTPException):
            apply(db, project, scene["id"], scene["revision_id"], "stale", check, "synthetic", [item])
        assert main_branch(db, project).canon_head_id == old_head
        assert db.get(literature.Fact, item["fact_id"]) is None


def test_missing_old_canon_fact_prevents_append(prepared):
    _, factory, _, project, scene, _, original_id, _, accepted_id = prepared
    with factory.begin() as db:
        old_head, check, item = setup(db, project, scene, original_id)
        db.get(literature.Fact, accepted_id).status = "superseded"
        db.flush()
        with pytest.raises(HTTPException):
            apply(db, project, scene["id"], scene["revision_id"], old_head, check, "synthetic", [item])
        assert main_branch(db, project).canon_head_id == old_head
        assert db.get(literature.Fact, item["fact_id"]) is None
