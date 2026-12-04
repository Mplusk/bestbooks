"""Synthetic report binding and fail-closed behavior; no model calls."""

import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import correction_final_report as reports
from bookfactory.jobs import Run
from bookfactory.literature import Revision, Validation, manifest_hash
from test_private_workspace import site  # noqa: F401


def fixture():
    source = {"scene_revision_id": "revision", "text": "Точный текст."}
    original = SimpleNamespace(id="original", project_id="project", scene_id="scene", revision_id="revision",
        status="FAIL", issues=[{"description": "Пропущено событие"}], coverage={
            "base_canon_head_id": "head", "source_manifest_hash": manifest_hash(source),
            "extraction_snapshot_v1": {"snapshot_hash": "snapshot"}})
    revision = SimpleNamespace(id="revision", scene_id="scene")
    run = SimpleNamespace(id="review", project_id="project", scene_id="scene", source={})
    branch = SimpleNamespace(archived=False, canon_head_id="head")
    scene = SimpleNamespace(revision_id="revision")

    class DB:
        def __init__(self): self.added = []; self.scalar_results = [branch, scene]; self.runs = {"review": run}
        def scalar(self, query): return self.scalar_results.pop(0)
        def scalars(self, query): return SimpleNamespace(all=lambda: [])
        def get(self, cls, key):
            return {(Validation, "original"): original, (Revision, "revision"): revision,
                    **{(Run, run_id): row for run_id, row in self.runs.items()}}.get((cls, key))
        def add(self, row): self.added.append(row)
        def flush(self): pass
    return DB(), source, original, branch


def test_reviewed_snapshot_creates_separate_inconclusive_report():
    db, source, original, branch = fixture()
    with patch.object(reports, "project"), patch.object(reports, "scene_context", return_value=source), \
         patch("bookfactory.correction_snapshot_review.require", return_value="snapshot") as review:
        result = reports.stage(db, "project", "scene", "revision", "head", "original", "review")
    assert result.status == "INCONCLUSIVE" and result.id != original.id
    assert result.coverage["original_validation_id"] == original.id
    assert result.coverage["snapshot_hash"] == "snapshot"
    assert result.coverage["snapshot_review_run_id"] == "review"
    assert "corrected_extraction_span_coverage" in result.coverage["not_run"]
    assert "formal_event_effects" in result.coverage["not_run"]
    assert original.status == "FAIL" and original.issues
    assert db.added == [result]
    assert result.coverage["evidence_hash"] == manifest_hash({
        k: v for k, v in result.coverage.items() if k != "evidence_hash"})
    review.assert_called_once()


def test_even_verified_span_coverage_alone_cannot_allow_acceptance():
    db, source, original, branch = fixture()
    derivative = {"parent_snapshot_hash": "snapshot", "snapshot_hash": "derivative",
                  "effective_omission_proposals": []}
    db.runs["derivative-run"] = SimpleNamespace(project_id="project", scene_id="scene", source={
        **source, "correction_snapshot": derivative, "corrected_span_method": "independent-corrected-spans-v1",
        "omission_proposal_versions": []})
    with patch.object(reports, "project"), patch.object(reports, "scene_context", return_value=source), \
         patch("bookfactory.correction_snapshot_review.require", return_value="snapshot"), \
         patch("bookfactory.omission_proposals.latest_for_snapshot", return_value=([], [])), \
         patch("bookfactory.corrected_span_coverage.build_effective_snapshot", return_value=derivative), \
         patch("bookfactory.corrected_span_coverage.verify", return_value={"method": "tested"}):
        result = reports.stage(db, "project", "scene", "revision", "head", "original", "review",
                               derivative_review_run_id="derivative-run")
    assert result.status == "INCONCLUSIVE"
    assert result.coverage["corrected_span_coverage"] == {"method": "tested"}
    assert result.coverage["derivative_snapshot_hash"] == "derivative"
    assert result.coverage["derivative_review_run_id"] == "derivative-run"
    assert "formal_event_effects" in result.coverage["not_run"]
    assert "corrected_extraction_span_coverage" not in result.coverage["not_run"]


def test_intention_reviews_are_bound_to_this_derivative_and_remain_noncanonical():
    db, source, original, branch = fixture()
    fact = {"predicate": "intention", "quote": "Точный текст."}
    derivative = {"parent_snapshot_hash": "snapshot", "snapshot_hash": "derivative",
                  "effective_omission_proposals": [], "effective_facts": [fact]}
    db.runs["derivative-run"] = SimpleNamespace(project_id="project", scene_id="scene", source={
        **source, "correction_snapshot": derivative, "corrected_span_method": "independent-corrected-spans-v1",
        "omission_proposal_versions": []})
    context = {"validation_id": "original", "parent_review_run_id": "review",
               "derivative_run_id": "derivative-run", "proposal_id": "proposal"}
    intention_source = {**source, "intention_review_context": context}
    db.runs["intention-run"] = SimpleNamespace(project_id="project", scene_id="scene", source=intention_source)
    proof = {"status": "reviewed", "fact_hash": manifest_hash(fact)}
    with patch.object(reports, "project"), patch.object(reports, "scene_context", return_value=source), \
         patch("bookfactory.correction_snapshot_review.require", return_value="snapshot"), \
         patch("bookfactory.omission_proposals.latest_for_snapshot", return_value=([], [])), \
         patch("bookfactory.corrected_span_coverage.build_effective_snapshot", return_value=derivative), \
         patch("bookfactory.corrected_span_coverage.verify", return_value={"method": "synthetic"}), \
         patch("bookfactory.intention_source.build", return_value=(intention_source, ("revision", fact))), \
         patch("bookfactory.intention_review.verify", return_value=proof) as verify:
        result = reports.stage(db, "project", "scene", "revision", "head", "original", "review",
            derivative_review_run_id="derivative-run", intention_review_run_ids=["intention-run"])
    assert result.status == "INCONCLUSIVE"
    assert result.coverage["intention_reviews"] == [{"run_id": "intention-run", **proof}]
    assert "intention_review_unverified" not in result.coverage["not_run"]
    assert "atomic_canon_acceptance_contract" in result.coverage["not_run"]
    verify.assert_called_once()


def test_intention_review_for_different_snapshot_cannot_be_recorded():
    db, source, original, branch = fixture()
    derivative = {"parent_snapshot_hash": "snapshot", "snapshot_hash": "derivative",
                  "effective_omission_proposals": [], "effective_facts": [{"predicate": "intention"}]}
    db.runs["derivative-run"] = SimpleNamespace(project_id="project", scene_id="scene", source={
        **source, "correction_snapshot": derivative, "corrected_span_method": "independent-corrected-spans-v1",
        "omission_proposal_versions": []})
    db.runs["intention-run"] = SimpleNamespace(project_id="project", scene_id="scene", source={
        "intention_review_context": {"validation_id": "different"}})
    with patch.object(reports, "project"), patch.object(reports, "scene_context", return_value=source), \
         patch("bookfactory.correction_snapshot_review.require", return_value="snapshot"), \
         patch("bookfactory.omission_proposals.latest_for_snapshot", return_value=([], [])), \
         patch("bookfactory.corrected_span_coverage.build_effective_snapshot", return_value=derivative), \
         patch("bookfactory.corrected_span_coverage.verify", return_value={"method": "synthetic"}):
        with pytest.raises(HTTPException):
            reports.stage(db, "project", "scene", "revision", "head", "original", "review",
                derivative_review_run_id="derivative-run", intention_review_run_ids=["intention-run"])
    assert not db.added


@pytest.mark.parametrize("damage", ["parent", "derivative", "source", "run_scope", "version"])
def test_derivative_must_rebuild_from_exact_original_snapshot(damage):
    db, source, original, branch = fixture()
    expected = {"parent_snapshot_hash": "snapshot", "snapshot_hash": "derivative",
                "effective_omission_proposals": []}
    derivative = dict(expected)
    run_source = {**source, "correction_snapshot": derivative,
                  "corrected_span_method": "independent-corrected-spans-v1", "omission_proposal_versions": []}
    run = SimpleNamespace(project_id="project", scene_id="scene", source=run_source)
    db.runs["derivative-run"] = run
    if damage == "parent": derivative["parent_snapshot_hash"] = "other"
    if damage == "derivative": derivative["snapshot_hash"] = "other"
    if damage == "source": run_source["text"] = "Изменено"
    if damage == "run_scope": run.project_id = "other"
    if damage == "version": run_source["omission_proposal_versions"] = [{"version": 1}]
    with patch.object(reports, "project"), patch.object(reports, "scene_context", return_value=source), \
         patch("bookfactory.correction_snapshot_review.require", return_value="snapshot"), \
         patch("bookfactory.omission_proposals.latest_for_snapshot", return_value=([], [])), \
         patch("bookfactory.corrected_span_coverage.build_effective_snapshot", return_value=expected), \
         patch("bookfactory.corrected_span_coverage.verify") as verify:
        with pytest.raises(HTTPException):
            reports.stage(db, "project", "scene", "revision", "head", "original", "review",
                          derivative_review_run_id="derivative-run")
    assert not db.added
    verify.assert_not_called()


def test_full_derivative_verifier_is_used_but_report_stays_inconclusive():
    # Provider metadata is synthetic, and parent review verification is mocked.
    from test_corrected_span_coverage import build_input, scenario

    run, derivative, revision = scenario()
    _, parent, _ = build_input()
    source = {k: v for k, v in run.source.items()
              if k not in {"corrected_span_method", "correction_snapshot"}}
    run.source["omission_proposal_versions"] = []
    # Synthetic reviewer records are rebound to the complete frozen source.
    for step in run.steps:
        step["source_manifest_hash"] = manifest_hash(run.source)
    original = SimpleNamespace(id="original", project_id="p", scene_id="s", revision_id="r",
        coverage={"base_canon_head_id": "head", "source_manifest_hash": manifest_hash(source),
                  "extraction_snapshot_v1": parent})
    initial = SimpleNamespace(id="parent-run", project_id="p", scene_id="s")
    run.id = "derivative-run"
    class DB:
        def __init__(self):
            self.results = [SimpleNamespace(archived=False, canon_head_id="head"), SimpleNamespace(revision_id="r")]
            self.added = []
        def scalar(self, query): return self.results.pop(0)
        def scalars(self, query): return SimpleNamespace(all=lambda: [])
        def get(self, cls, key):
            return {(Revision, "r"): revision, (Validation, "original"): original,
                    (Run, "parent-run"): initial, (Run, "derivative-run"): run}.get((cls, key))
        def add(self, row): self.added.append(row)
        def flush(self): pass
    db = DB()
    with patch.object(reports, "project"), patch.object(reports, "scene_context", return_value=source), \
         patch("bookfactory.correction_snapshot_review.require", return_value=parent["snapshot_hash"]), \
         patch("bookfactory.omission_proposals.latest_for_snapshot", return_value=([], [])):
        result = reports.stage(db, "p", "s", "r", "head", "original", "parent-run",
                               derivative_review_run_id="derivative-run")
    assert result.status == "INCONCLUSIVE"
    assert result.coverage["derivative_snapshot_hash"] == derivative["snapshot_hash"]
    assert result.coverage["corrected_span_coverage"]["span_coverage"]["span_count"] == 1
    assert "formal_event_effects" in result.coverage["not_run"]


@pytest.mark.parametrize("damage", ["head", "source", "review", "branch"])
def test_stale_or_unverified_candidate_never_creates_report(damage):
    db, source, original, branch = fixture()
    if damage == "head": branch.canon_head_id = "changed"
    if damage == "source": source["text"] = "Изменено"
    if damage == "branch": original.coverage["branch_id"] = "another-branch"
    failure = HTTPException(409, "Нет независимой проверки") if damage == "review" else None
    with patch.object(reports, "project"), patch.object(reports, "scene_context", return_value=source), \
         patch("bookfactory.correction_snapshot_review.require", side_effect=failure, return_value="snapshot"):
        with pytest.raises(HTTPException):
            reports.stage(db, "project", "scene", "revision", "head", "original", "review")
    assert not db.added


def test_http_report_requires_owner_and_csrf_and_rejects_duplicate(site, monkeypatch):
    """The HTTP transaction is real; reviewer evidence is explicitly simulated."""
    from test_private_workspace import login
    from bookfactory.branches import main_branch
    from bookfactory import jobs, literature

    client, mailbox, factory = site
    body = {"expected_revision_id": "revision", "expected_canon_head_id": None,
            "original_validation_id": "original", "snapshot_review_run_id": "parent",
            "derivative_review_run_id": "derivative"}
    url = "/api/v1/projects/p/scenes/s/correction-validation-reports"
    assert client.post(url, json=body).status_code == 401
    login(client, mailbox)
    project = client.post("/api/v1/projects", json={"title": "Мир"}).json()["id"]
    book = client.post(f"/api/v1/projects/{project}/books", json={"title": "Книга"}).json()["id"]
    scene = client.post(f"/api/v1/projects/{project}/books/{book}/scenes",
                        json={"title": "Сцена", "text": "Точный текст."}).json()
    url = f"/api/v1/projects/{project}/scenes/{scene['id']}/correction-validation-reports"
    assert client.post(url, json=body, headers={"X-CSRF-Token": "wrong"}).status_code == 403
    parent = {"snapshot_hash": "parent-hash"}
    derivative = {"parent_snapshot_hash": "parent-hash", "snapshot_hash": "derived-hash",
                  "effective_omission_proposals": []}
    with factory.begin() as db:
        branch = main_branch(db, project)
        source = jobs.scene_context(db, project, scene["id"])
        report = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene["id"],
            revision_id=scene["revision_id"], status="FAIL", issues=[], coverage={
                "base_canon_head_id": branch.canon_head_id, "source_manifest_hash": manifest_hash(source),
                "extraction_snapshot_v1": parent})
        parent_run = jobs.Run(id=literature.uid(), project_id=project, scene_id=scene["id"],
            kind="review", body_hash="0" * 64, source=source, routing={}, status="succeeded", steps=[])
        derived_run = jobs.Run(id=literature.uid(), project_id=project, scene_id=scene["id"],
            kind="review", body_hash="0" * 64, source={**source, "correction_snapshot": derivative,
                "corrected_span_method": "independent-corrected-spans-v1", "omission_proposal_versions": []},
            routing={}, status="succeeded", steps=[])
        db.add_all([report, parent_run, derived_run]); db.flush()
        body = {"expected_revision_id": scene["revision_id"], "expected_canon_head_id": branch.canon_head_id,
                "original_validation_id": report.id, "snapshot_review_run_id": parent_run.id,
                "derivative_review_run_id": derived_run.id}
    monkeypatch.setattr("bookfactory.correction_snapshot_review.require", lambda *a: "parent-hash")
    monkeypatch.setattr("bookfactory.omission_proposals.latest_for_snapshot", lambda *a: ([], []))
    monkeypatch.setattr("bookfactory.corrected_span_coverage.build_effective_snapshot", lambda *a: derivative)
    monkeypatch.setattr("bookfactory.corrected_span_coverage.verify", lambda *a: {"method": "synthetic"})
    incomplete = {key: value for key, value in body.items() if key != "derivative_review_run_id"}
    assert client.post(url, json=incomplete).status_code == 422
    result = client.post(url, json=body)
    assert result.status_code == 201, result.text
    assert result.json()["status"] == "INCONCLUSIVE"
    assert "formal_event_effects" in result.json()["coverage"]["not_run"]
    assert client.post(url, json=body).status_code == 409
