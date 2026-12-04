"""Synthetic HTTP regression: repeated acceptance must not drop canon facts."""

import copy

from test_candidate_resolutions import prepared  # noqa: F401
from test_private_workspace import site, P  # noqa: F401
from sqlalchemy import select

from bookfactory import jobs, literature
from bookfactory.branches import CanonCommit, main_branch


def test_fresh_pass_cannot_reaccept_revision_and_replace_accepted_facts(prepared, monkeypatch):
    client, factory, _, project, scene, _, proposed_id, _, accepted_id = prepared
    # This fixture has a genuine earlier accepted commit and a newer synthetic
    # proposal for the same revision. A fresh PASS naming no new canon facts
    # previously allowed another commit omitting the already accepted fact.
    monkeypatch.setattr(literature, "require_current_scene_review_method", lambda *_: None)
    from bookfactory import lqe_independent
    monkeypatch.setattr(lqe_independent, "require_latest_for_acceptance", lambda *_: None)
    with factory.begin() as db:
        branch = main_branch(db, project)
        old_commit = db.get(CanonCommit, branch.canon_head_id)
        assert accepted_id in old_commit.fact_ids
        old_head = branch.canon_head_id
        context = jobs.scene_context(db, project, scene["id"])
        report = literature.Validation(
            id=literature.uid(), project_id=project, scene_id=scene["id"],
            revision_id=scene["revision_id"], status="PASS", issues=[],
            coverage={"kind": "final_validation", "branch_id": None, "not_run": [],
                      "base_canon_head_id": old_head, "source_manifest_hash": literature.manifest_hash(context),
                      "canon_fact_ids": []},
        )
        db.add(report)
        db.flush()
        check_id = report.id
        before = (copy.deepcopy(old_commit.snapshot), list(old_commit.fact_ids),
                  db.get(literature.Fact, accepted_id).status,
                  db.get(literature.Fact, proposed_id).status,
                  len(db.scalars(select(CanonCommit).where(CanonCommit.project_id == project)).all()))

    result = client.post(P + f"/projects/{project}/scenes/{scene['id']}/accept", json={
        "check_id": check_id, "expected_revision_id": scene["revision_id"],
        "expected_canon_head_id": old_head,
    })
    assert result.status_code == 409, result.text
    assert "уже принята" in result.json()["detail"]
    with factory() as db:
        old_commit = db.get(CanonCommit, old_head)
        after = (old_commit.snapshot, old_commit.fact_ids,
                 db.get(literature.Fact, accepted_id).status,
                 db.get(literature.Fact, proposed_id).status,
                 len(db.scalars(select(CanonCommit).where(CanonCommit.project_id == project)).all()))
        assert main_branch(db, project).canon_head_id == old_head
        assert after == before
