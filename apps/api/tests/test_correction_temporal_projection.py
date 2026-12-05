"""Synthetic temporal projection of a proven author correction; no API model calls."""

import copy

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from test_extraction_decisions import fixture, preflight  # noqa: F401
from bookfactory import jobs, literature

REAL_REVIEW_GUARD = literature.require_current_scene_review_method
from bookfactory.branches import BranchHead, CanonCommit, main_branch
from bookfactory.context_facts import visible_facts
from bookfactory.decision_canon import DecisionCanonProvenance
from bookfactory.semantic import SceneScope
from bookfactory.temporal_facts import temporal_marker


@pytest.fixture
def correction(fixture, monkeypatch):  # noqa: F811
    # Isolate temporal projection tests from provider provenance, tested below.
    monkeypatch.setattr(literature, "require_current_scene_review_method", lambda *_, **__: None)
    client, factory, project, scene, actor, run_id, fact_id, path = fixture
    atom = {"subject_entity_id": actor, "predicate": "opened", "value": "ставни",
            "quote": scene["text"], "holder_entity_id": None, "basis_event_id": None,
            "timing": {"at": "101", "calendar_id": "story", "layer": "reality",
                       "justification": "Утро", "quote": scene["text"]}}
    res = client.post(path, json={**preflight(client, path), "kind": "correct_assertion",
                                  "reason": "Из текста", "corrections": [atom]})
    assert res.status_code == 201, res.text
    decision_id = res.json()["id"]
    atom = res.json()["payload"]["corrections"][0]
    with factory.begin() as db:
        original = db.get(literature.Fact, fact_id)
        fact = literature.Fact(id=literature.uid(), project_id=project, subject="Тим", predicate="opened",
            value="ставни", source_type="author_correction", status="accepted", source_revision_id=scene["revision_id"],
            quote=original.quote, quote_sha256=original.quote_sha256, start_offset=original.start_offset,
            end_offset=original.end_offset, modality="narrated_observation", holder=None, basis_event_id=None)
        old = literature.Fact(id=literature.uid(), project_id=project, subject="Тим", predicate="status", value="жив",
            source_type="manual", status="accepted", source_revision_id=None, modality="narrated_observation")
        proposal = {"decision_id": decision_id, "original_fact_id": fact_id, "kind": "correct_assertion",
            "entity_id": actor, "atom_hash": literature.manifest_hash(atom), "predicate": atom["predicate"], "value": atom["value"], "quote": atom["quote"],
            "holder_entity_id": None, "basis_event_id": None, "time_status": "author_declared", "timing": atom["timing"]}
        check = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene["id"],
            revision_id=scene["revision_id"], status="PASS", issues=[], coverage={"kind": "final_validation",
            "not_run": [], "approved_decision_ids": [decision_id], "canon_fact_ids": [fact.id],
            "decision_proposals": [proposal], "verified_decision_proposals": [{"proposal_hash": literature.manifest_hash(proposal), "status": "PASS"}]})
        db.add_all([fact, old, check]); db.flush()
        branch = main_branch(db, project)
        commit = CanonCommit(id=literature.uid(), project_id=project, branch_id=branch.id, parent_id=branch.canon_head_id,
            scene_id=scene["id"], revision_id=scene["revision_id"], validation_id=check.id,
            snapshot={scene["id"]: {"accepted_revision_id": scene["revision_id"], "draft_revision_id": scene["revision_id"]}},
            fact_ids=[old.id, fact.id])
        db.add(commit); db.flush()
        evidence = {"decision": decision_id, "validation": check.id, "correction": atom,
            "original": res.json()["evidence_snapshot"], "quote_sha256": fact.quote_sha256,
            "start": fact.start_offset, "end": fact.end_offset, "verified_proposal": proposal}
        proof = DecisionCanonProvenance(id=literature.uid(), project_id=project, scene_id=scene["id"],
            revision_id=scene["revision_id"], commit_id=commit.id, original_fact_id=fact_id,
            decision_id=decision_id, validation_id=check.id, accepted_fact_id=fact.id,
            evidence=evidence, evidence_hash=literature.manifest_hash(evidence))
        db.add(proof)
        head = db.get(BranchHead, (branch.id, scene["id"]))
        head.accepted_revision_id = scene["revision_id"]
        db.get(literature.Scene, scene["id"]).accepted_revision_id = scene["revision_id"]
        branch.canon_head_id = commit.id
        db.add(SceneScope(project_id=project, scene_id=scene["id"], at=1, reading_order=1,
                          calendar_id="story", layer="reality"))
        db.flush()
        result = (client, factory, project, scene, fact.id, old.id, proof.id, commit.id)
    return result


def test_temporal_marker_and_historical_commit_are_proven(correction):
    _, factory, project, scene, fid, old_id, proof_id, commit_id = correction
    with factory() as db:
        marker = temporal_marker(db, project, db.get(literature.Fact, fid))
        assert marker[:3] == ("story", "reality", 101)
        assert set(db.get(CanonCommit, commit_id).fact_ids) == {fid, old_id}
        assert db.get(literature.Fact, old_id).status == "accepted"
        with pytest.raises(HTTPException) as exc:
            temporal_marker(db, "other-project", db.get(literature.Fact, fid))
        assert exc.value.status_code == 409


@pytest.mark.parametrize("corruption", ["hash", "timing", "missing", "project", "fact"])
def test_unverified_correction_fails_closed(correction, corruption):
    client, factory, project, _, fid, old_id, proof_id, _ = correction
    other = client.post("/api/v1/projects", json={"title": "Другой проект"}).json()["id"] if corruption == "project" else None
    with factory.begin() as db:
        proof = db.get(DecisionCanonProvenance, proof_id)
        if corruption == "missing": db.delete(proof)
        elif corruption == "hash": proof.evidence_hash = "0" * 64
        elif corruption == "project": proof.project_id = other
        elif corruption == "fact": db.get(literature.Fact, fid).value = "подмена"
        else:
            payload = copy.deepcopy(proof.evidence)
            payload["correction"]["timing"]["at"] = "1"
            proof.evidence = payload
            proof.evidence_hash = literature.manifest_hash(payload)
        db.flush()
        with pytest.raises(HTTPException) as exc:
            temporal_marker(db, project, db.get(literature.Fact, fid))
        assert exc.value.status_code == 409
        assert db.get(literature.Fact, old_id).status == "accepted"


def test_visibility_before_and_at_time_and_other_branch(correction):
    client, factory, project, scene, fid, old_id, _, _ = correction
    base = f"/api/v1/projects/{project}"
    target = client.post(base + f"/books/{scene['book_id']}/scenes", json={"title": "Позже", "text": "Сцена."}).json()
    branch = client.post(base + "/branches", json={"title": "Другая ветка"}).json()
    with factory.begin() as db:
        db.add(SceneScope(project_id=project, scene_id=target["id"], at=100, reading_order=2,
                          calendar_id="story", layer="reality")); db.flush()
        ids = lambda branch_id=None: {x["id"] for x in visible_facts(db, project, target["id"], branch_id)}
        assert fid not in ids() and old_id in ids()
        frame = db.get(SceneScope, target["id"]); frame.at = 101; db.flush()
        assert fid in ids() and old_id in ids()
        assert fid not in ids(branch["id"]) and old_id in ids(branch["id"])
        frame.calendar_id = "other"; db.flush(); assert fid not in ids()
        frame.calendar_id = "story"; frame.layer = "dream"; db.flush(); assert fid not in ids()


def test_search_never_returns_a_correction_before_its_time_or_with_invalid_proof(correction):
    from bookfactory import assertion_anchors, retrieval

    client, factory, project, scene, fid, _, proof_id, _ = correction
    with factory.begin() as db:
        main = main_branch(db, project)
        query = scene["text"][:4]
        # A revision can contain both an independently anchored original
        # extraction and a correction with its own separate provenance.
        proof = db.get(DecisionCanonProvenance, proof_id)
        original = db.get(literature.Fact, proof.original_fact_id)
        revision = db.get(literature.Revision, scene["revision_id"])
        db.add(assertion_anchors.AssertionTimeAnchor(
            project_id=project, scene_id=scene["id"], revision_id=revision.id,
            fact_id=original.id,
            fingerprint=assertion_anchors.assertion_fingerprint(original, revision),
            at=90, calendar_id="story", layer="reality", justification="Утро", version=1,
        ))
        db.flush()
        assert not retrieval.matched(db, project, main.id, query, clock=100, reader=2)
        assert [x["scene_id"] for x in retrieval.matched(
            db, project, main.id, query, clock=101, reader=2)] == [scene["id"]]
        assert not retrieval.matched(db, project, main.id, query, clock=101, reader=2, layer="dream")
        db.get(DecisionCanonProvenance, proof_id).evidence_hash = "0" * 64
        db.flush()
        with pytest.raises(HTTPException) as error:
            retrieval.matched(db, project, main.id, query, clock=101, reader=2)
        assert error.value.status_code == 409
        with pytest.raises(HTTPException) as owner_error:
            retrieval.matched(db, project, main.id, query)
        assert owner_error.value.status_code == 409


def test_omission_correction_is_not_silently_excluded_from_book_audit(correction):
    from bookfactory.decision_canon import require_correction_audit_support

    _, factory, project, scene, fid, _, _, _ = correction
    with factory.begin() as db:
        fact = db.get(literature.Fact, fid)
        fact.source_type = "omission_correction"
        db.flush()
        with pytest.raises(HTTPException) as error:
            require_correction_audit_support(db, project, [scene["revision_id"]])
        assert error.value.status_code == 409
        # A book audit which does not include this revision need not be blocked.
        require_correction_audit_support(db, project, ["another-revision"])


def test_unsupported_correction_cannot_be_ignored_by_chapter_audits_or_canon_changes(correction):
    from bookfactory import branches, campaigns, chapter_audits, changes, lqe_chapters

    client, factory, project, scene, fid, _, _, _ = correction
    client.app.include_router(campaigns.router, prefix="/api/v1")
    client.app.include_router(branches.router, prefix="/api/v1")
    base = f"/api/v1/projects/{project}"
    response = client.post(base + f"/books/{scene['book_id']}/chapters", json={"title": "Глава"})
    assert response.status_code == 201, response.text
    chapter = response.json()
    later = client.post(base + f"/books/{scene['book_id']}/scenes",
                        json={"title": "Другая глава", "text": "Позже Тим встретил друга."})
    assert later.status_code == 201, later.text
    # A correction from an earlier scene may be used in this chapter's
    # context even though it is not one of its own scenes.
    assert client.post(base + f"/chapters/{chapter['id']}/scenes",
                       json={"scene_id": later.json()["id"], "order": 0}).status_code == 201
    branch = client.post(base + "/branches", json={"title": "Ветка"}).json()
    with factory.begin() as db:
        for action in (
            lambda: changes.identity(db, project),
            lambda: lqe_chapters.snapshot(db, project, chapter["id"]),
            lambda: chapter_audits.build_manifest(db, project, chapter["id"], branch["id"]),
        ):
            with pytest.raises(HTTPException) as error:
                action()
            assert error.value.status_code == 409
            assert "исправлен" in error.value.detail.lower()
        assert db.get(literature.Fact, fid).status == "accepted"



@pytest.mark.parametrize("bad_provenance", ["test_transport", "same_model"])
def test_synthetic_or_nonindependent_reviews_cannot_establish_correction(correction, monkeypatch, bad_provenance):
    """Fabricated calls test rejection only; no external provider is contacted."""
    _, factory, project, scene, fid, _, proof_id, _ = correction
    monkeypatch.setattr(literature, "require_current_scene_review_method", REAL_REVIEW_GUARD)
    with factory.begin() as db:
        proof = db.get(DecisionCanonProvenance, proof_id)
        report = db.get(literature.Validation, proof.validation_id)
        run = db.scalar(select(jobs.Run).where(jobs.Run.project_id == project, jobs.Run.scene_id == scene["id"]))
        source_hash = literature.manifest_hash(run.source)
        coverage = dict(report.coverage, independent_review="PASS", scene_review_method="two-actual-reviewers-v1",
                        source_manifest_hash=source_hash)
        report.coverage = coverage
        steps = []
        bindings = {}
        for role, name in (("extractor", "producer"), ("continuity_reviewer", "reviewer-a"),
                           ("style_reviewer", "reviewer-b")):
            item = {"role": role, "status": "succeeded", "target_revision_id": scene["revision_id"],
                    "source_manifest_hash": source_hash, "provider": "openai", "model": name,
                    "actual_model": name, "transport": "provider", "output": {"facts": []}}
            steps.append(item)
            bindings[role] = {"provider": "openai", "model": name}
        if bad_provenance == "test_transport":
            steps[1]["transport"] = "test"
        else:
            steps[2]["actual_model"] = "reviewer-a"
        run.routing = {"bindings": bindings}
        steps.append({"role": "final_validate", "status": "PASS", "output": {
            "id": report.id, "status": "PASS", "scene_id": scene["id"],
            "revision_id": scene["revision_id"], "coverage": coverage, "issues": []}})
        run.steps = steps
        db.flush()
        with pytest.raises(HTTPException) as error:
            temporal_marker(db, project, db.get(literature.Fact, fid))
        assert error.value.status_code == 409


def test_legacy_review_without_span_coverage_cannot_authorize_correction(correction, monkeypatch):
    """Simulate a legacy review; this fixture does not call real providers."""
    _, factory, project, scene, _, _, proof_id, _ = correction
    monkeypatch.setattr(literature, "independent_scene_review", lambda *_: True)
    with factory.begin() as db:
        proof = db.get(DecisionCanonProvenance, proof_id)
        report = db.get(literature.Validation, proof.validation_id)
        run = db.scalar(select(jobs.Run).where(jobs.Run.project_id == project, jobs.Run.scene_id == scene["id"]))
        source_hash = literature.manifest_hash(run.source)
        coverage = dict(report.coverage, independent_review="PASS", scene_review_method="two-actual-reviewers-v1",
                        source_manifest_hash=source_hash, canon_fact_ids=[])
        report.coverage = coverage
        run.routing = {}
        run.steps = [{"role": role, "status": "succeeded", "target_revision_id": scene["revision_id"],
                      "source_manifest_hash": source_hash, "actual_model": name}
                     for role, name in (("extractor", "producer"), ("continuity_reviewer", "reviewer-a"),
                                        ("style_reviewer", "reviewer-b"))] + [{
            "role": "final_validate", "status": "PASS", "output": {"id": report.id,
                "status": "PASS", "scene_id": scene["id"], "revision_id": scene["revision_id"],
                "coverage": coverage, "issues": report.issues}}]
        run.steps[0]["extraction"] = {"ids": [], "rejected": []}
        run.steps[0]["output"] = {"facts": []}
        db.flush()
        REAL_REVIEW_GUARD(db, project, scene["id"], report)
        with pytest.raises(HTTPException) as error:
            REAL_REVIEW_GUARD(db, project, scene["id"], report, require_span=True)
        assert error.value.status_code == 409
