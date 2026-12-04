"""Synthetic transaction isolation; no actual model response is implied."""
import copy
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from test_candidate_resolutions import prepared  # noqa: F401
from test_private_workspace import site  # noqa: F401
from bookfactory import literature, omission_canon_apply as admission
from bookfactory.branches import CanonCommit, main_branch
from bookfactory.omission_canon import OmissionCanonProvenance
from bookfactory.omission_proposals import OmissionProposal
from bookfactory.omission_provenance import OmissionProvenance
from bookfactory.semantic import Entity


def prepare(db, project, scene, actor):
    branch = main_branch(db, project)
    revision = db.get(literature.Revision, scene["revision_id"])
    quote = revision.text
    original = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene["id"],
        revision_id=revision.id, status="INCONCLUSIVE", issues=[], coverage={})
    db.add(original); db.flush()
    proposal = OmissionProposal(id=literature.uid(), project_id=project, scene_id=scene["id"],
        revision_id=revision.id, validation_id=original.id, snapshot_hash="a" * 64, omission_hash="b" * 64,
        version=1, payload={}, evidence={}, evidence_hash="c" * 64)
    db.add(proposal); db.flush()
    proof = OmissionProvenance(id=literature.uid(), project_id=project, scene_id=scene["id"],
        revision_id=revision.id, proposal_id=proposal.id, review_report_id=original.id,
        evidence={"effective_fact": {"quote": quote, "value": "показать письмо"}}, evidence_hash="d" * 64)
    db.add(proof); db.flush()
    new_id = literature.uid()
    item = {"proof_id": proof.id, "fact_id": new_id, "intention_review_run_id": "synthetic-run",
            "actor_entity_id": actor.id, "object_entity_id": "object", "recipient_entity_id": "recipient",
            "effective_fact_hash": "e" * 64, "intention_review_source_hash": "f" * 64,
            "proof_bundle": {"synthetic": True}, "intention_review_run": {"synthetic": True}}
    coverage = {"kind": "omission_acceptance_v1", "not_run": [], "base_canon_head_id": branch.canon_head_id,
                "approved_omission_proof_ids": [proof.id], "canon_fact_ids": [new_id], "approved_omissions": [item]}
    coverage["evidence_hash"] = literature.manifest_hash(coverage)
    report = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene["id"],
        revision_id=revision.id, status="PASS", issues=[], coverage=coverage)
    db.add(report); db.flush()
    return branch.canon_head_id, report.id, item


def test_public_admission_remains_closed():
    with pytest.raises(HTTPException) as error:
        admission.apply()
    assert error.value.status_code == 409


def test_scoped_report_is_exact_and_never_opens_public_write(prepared, monkeypatch):
    """The provider verifier is simulated; this checks report binding only."""
    _, factory, _, project, scene, _, _, _, _ = prepared
    with factory.begin() as db:
        branch = main_branch(db, project)
        source = [{"proof_id": "proof", "fact_id": "new-fact", "intention_review_run_id": "run",
                   "proof_bundle": {"synthetic": True}, "intention_review_run": {"synthetic": True}}]
        monkeypatch.setattr(admission, "verify_acceptance", lambda *a: copy.deepcopy(source))
        inputs = [{k: source[0][k] for k in ("proof_id", "fact_id", "intention_review_run_id")}]
        report = admission.stage_scoped_report(db, project, scene["id"], scene["revision_id"], branch.canon_head_id, inputs)
        assert report.status == "PASS"
        assert report.coverage["kind"] == "omission_acceptance_v1"
        assert report.coverage["approved_omissions"] == source
        assert report.coverage["canon_fact_ids"] == ["new-fact"]
        assert literature.manifest_hash({k: v for k, v in report.coverage.items() if k != "evidence_hash"}) == report.coverage["evidence_hash"]
        with pytest.raises(HTTPException): admission.stage_scoped_report(db, project, scene["id"], scene["revision_id"], branch.canon_head_id, inputs)
        with pytest.raises(HTTPException): admission.apply()
        with pytest.raises(HTTPException): admission.stage_scoped_report(db, project, scene["id"], scene["revision_id"], "stale-head", inputs)


def test_failed_combined_transaction_does_not_leave_scoped_pass(prepared, monkeypatch):
    """An append failure rolls back the scoped report as well as canon work."""
    _, factory, _, project, scene, _, _, _, _ = prepared
    with factory.begin() as db:
        branch = main_branch(db, project)
        checked = [{"proof_id": "proof", "fact_id": "new-fact", "intention_review_run_id": "run",
                    "proof_bundle": {"synthetic": True}, "intention_review_run": {"synthetic": True}}]
        monkeypatch.setattr(admission, "verify_acceptance", lambda *a: copy.deepcopy(checked))
        def fail(*_): raise HTTPException(409, "synthetic failure after scoped report")
        monkeypatch.setattr(admission, "_stage_verified_intentions", fail)
        before = set(db.scalars(select(literature.Validation.id).where(literature.Validation.project_id == project)))
        inputs = [{k: checked[0][k] for k in ("proof_id", "fact_id", "intention_review_run_id")}]
        with pytest.raises(HTTPException):
            admission._stage_report_and_intentions(db, project, scene["id"], scene["revision_id"], branch.canon_head_id, inputs)
        after = set(db.scalars(select(literature.Validation.id).where(literature.Validation.project_id == project)))
        assert after == before


@pytest.mark.parametrize("fail_after_head", [False, True])
def test_private_transaction_preserves_canon_and_rolls_back(prepared, monkeypatch, fail_after_head):
    _, factory, _, project, scene, _, _, _, accepted_id = prepared
    monkeypatch.setattr(admission, "verify_acceptance", lambda db, p, s, r, h, items: copy.deepcopy(expected))
    monkeypatch.setattr(admission, "enqueue_snapshot_change", lambda *a: None, raising=False)
    from bookfactory import revalidation
    monkeypatch.setattr(revalidation, "enqueue_snapshot_change", lambda *a: None)
    def marker(*_):
        if fail_after_head:
            raise HTTPException(409, "synthetic refusal")
        return ("story", "reality", 101, "proof", "actor")
    monkeypatch.setattr(admission, "historical_intention_marker", marker)
    with factory.begin() as db:
        actor = Entity(id=literature.uid(), project_id=project, name="Тим", kind="character", description="", aliases=[])
        db.add(actor); db.flush()
        old_head, report_id, item = prepare(db, project, scene, actor)
        expected = [item]
        if fail_after_head:
            with pytest.raises(HTTPException):
                admission._stage_verified_intentions(db, project, scene["id"], scene["revision_id"], old_head, report_id)
            assert db.get(literature.Fact, item["fact_id"]) is None
            assert main_branch(db, project).canon_head_id == old_head
        else:
            new_head = admission._stage_verified_intentions(db, project, scene["id"], scene["revision_id"], old_head, report_id)
            commit = db.get(CanonCommit, new_head)
            assert set(commit.fact_ids) == {accepted_id, item["fact_id"]}
            fact = db.get(literature.Fact, item["fact_id"])
            assert fact.status == "accepted" and fact.modality == "narrated_intention" and fact.holder == "Тим"
            assert db.scalar(select(OmissionCanonProvenance).where(OmissionCanonProvenance.fact_id == fact.id))
