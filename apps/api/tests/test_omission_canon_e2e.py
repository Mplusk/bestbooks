"""SQLite integration: all model answers below are synthetic; no API is called.

The provider-shaped records exercise real verification code, not actual model
quality or live-provider transport. Never use these records as production proof.
"""
import copy
import hashlib
import os

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import main  # noqa: F401
from bookfactory import (corrected_span_coverage, correction_snapshot, fact_span_coverage,
                         intention_source, jobs, literature, omission_canon,
                         omission_canon_apply, omission_proposals, omission_provenance)
from bookfactory.branches import BranchHead, CanonCommit, main_branch
from bookfactory.literature import manifest_hash
from bookfactory.semantic import Entity


def _review_run(id, source, snapshot, revision, derivative=False):
    bindings, steps = {}, []
    for role, provider, model in (("snapshot_reviewer_a", "openai", "model-a"),
                                  ("snapshot_reviewer_b", "deepseek", "model-b")):
        bindings[role] = {"provider": provider, "model": model}
        out = {"snapshot_hash": snapshot["snapshot_hash"]}
        if derivative:
            facts = snapshot["effective_facts"]
            out.update(effective_facts_hash=manifest_hash(facts),
                effective_fact_assessments=[{"item_hash": manifest_hash(f), "quote": f["quote"],
                    "status": "PASS", "reason": "Синтетический ответ"} for f in facts],
                extraction_span_assessments=[{"span_id": c["id"], "status": "COVERED",
                    "reason": "Синтетический ответ", "extracted_quotes": [revision.text], "omissions": []}
                    for c in fact_span_coverage.spans(revision.text)])
        else:
            out["items"] = [{"item_hash": manifest_hash(i), "quote": i["quote"],
                             "status": "PASS", "reason": "Синтетический ответ"}
                            for i in snapshot["omissions"]]
        step = {"role": role, "status": "succeeded", "target_revision_id": revision.id,
                "source_manifest_hash": manifest_hash(source), "provider": provider,
                "model": model, "actual_model": model, "transport": "provider", "output": out}
        if derivative:
            step.update(extraction_span_method=fact_span_coverage.METHOD,
                        extraction_span_manifest=fact_span_coverage.manifest(revision.text))
        steps.append(step)
    return jobs.Run(id=id, project_id="p", scene_id="s", kind="correction_review", status="succeeded",
        source=source, routing={"bindings": bindings}, steps=steps, instructions="", stage=0, body_hash="synthetic")


def _prepare(db, source_type="author", seed_count=7):
    text = "Тим решил показать письмо Соне."
    digest = hashlib.sha256(text.encode()).hexdigest()
    db.add(literature.Project(id="p", title="Синтетический мир", wizard_config={}))
    db.flush()
    db.add(literature.Book(id="b", project_id="p", title="Книга")); db.flush()
    db.add(literature.Scene(id="s", project_id="p", book_id="b", title="Сцена", revision_id="r", accepted_revision_id="r")); db.flush()
    rev = literature.Revision(id="r", scene_id="s", text=text, sha256=digest)
    db.add(rev)
    for id, name, kind in (("tim", "Тим", "character"), ("letter", "письмо", "item"), ("sonya", "Соня", "character")):
        db.add(Entity(id=id, project_id="p", name=name, kind=kind, aliases=[]))
    db.add(literature.Validation(id="seed-validation", project_id="p", scene_id="s", revision_id="r", status="PASS", coverage={}, issues=[]))
    for i in range(seed_count):
        db.add(literature.Fact(id=f"old-{i}", project_id="p", subject="Тим", predicate=f"seed{i}", value=f"старое {i}",
            source_type=source_type, source_revision_id="r", status="accepted"))
    db.flush()
    branch = main_branch(db, "p")
    head = db.get(BranchHead, (branch.id, "s")); head.draft_revision_id = head.accepted_revision_id = "r"
    db.add(CanonCommit(id="head", project_id="p", branch_id=branch.id, scene_id="s", revision_id="r",
        validation_id="seed-validation", snapshot={"s": {"draft_revision_id": "r", "accepted_revision_id": "r"}},
        fact_ids=[f"old-{i}" for i in range(seed_count)]))
    branch.canon_head_id = "head"; db.flush()
    source = jobs.scene_context(db, "p", "s")
    raw = {"subject": "Тим", "predicate": "location", "value": "почта", "quote": text}
    extraction = literature.save_ai_extractions(db, "p", "s", "r", [raw])
    extractor = {"role": "extractor", "status": "succeeded", "target_revision_id": "r",
        "source_manifest_hash": manifest_hash(source), "provider": "openai", "model": "producer",
        "actual_model": "producer", "transport": "provider", "output": {"facts": [raw]}, "extraction": extraction}
    issue = {"category": "EXTRACTION_OMISSION", "quote": text, "start_offset": 0, "end_offset": len(text),
             "quote_sha256": digest, "reviewer_role": "continuity_reviewer"}
    snapshot = correction_snapshot.build("p", "s", "original", rev, manifest_hash(source), extractor, [], [issue])
    coverage = {"source_manifest_hash": manifest_hash(source), "extraction_snapshot_v1": snapshot}
    db.add(literature.Validation(id="original-report", project_id="p", scene_id="s", revision_id="r", status="FAIL", coverage=coverage, issues=[]))
    db.add(jobs.Run(id="original", project_id="p", scene_id="s", kind="review", status="paused_review", stage=0,
        body_hash="synthetic", source=source, routing={"bindings": {"extractor": {"provider": "openai", "model": "producer"}}},
        steps=[extractor, {"role": "final_validate", "output": {"id": "original-report", "coverage": coverage}}], instructions=""))
    parent = _review_run("parent", {**source, "correction_snapshot": snapshot}, snapshot, rev)
    db.add(parent)
    intention = {"actor_entity_id": "tim", "actor_quote": "Тим", "action_quote": "решил показать",
        "object_entity_id": "letter", "object_quote": "письмо", "recipient_entity_id": "sonya",
        "recipient_quote": "Соне", "modality": "narrated_intention", "visibility": "actor_only"}
    timing = {"at": "101", "calendar_id": "story", "layer": "reality", "justification": "Утром",
              "quote": text, "start_offset": 0, "end_offset": len(text), "quote_sha256": digest}
    proposal = {"source_omission_hash": manifest_hash(issue), "subject_entity_id": "tim", "predicate": "intention",
                "value": "показать письмо Соне", "quote": text, "timing": timing, "intention": intention}
    ev = {"snapshot_hash": snapshot["snapshot_hash"], "validation_id": "original-report", "omission": issue, "payload": proposal}
    row = omission_proposals.OmissionProposal(id="proposal", project_id="p", scene_id="s", revision_id="r",
        validation_id="original-report", version=1, snapshot_hash=snapshot["snapshot_hash"], omission_hash=manifest_hash(issue),
        payload=proposal, evidence=ev, evidence_hash=manifest_hash(ev))
    db.add(row); db.flush()
    proposals, versions = omission_proposals.latest_for_snapshot(db, "p", "s", snapshot)
    derived = corrected_span_coverage.build_effective_snapshot(snapshot, rev, proposals)
    derivative = _review_run("derivative", {**source, "correction_snapshot": derived,
        "corrected_span_method": corrected_span_coverage.METHOD, "omission_proposal_versions": versions}, derived, rev, True)
    db.add(derivative); db.flush()
    span = corrected_span_coverage.verify(derivative, derived, rev)
    cov = {"kind": "correction_candidate_validation_v1", "original_validation_id": "original-report",
        "snapshot_hash": snapshot["snapshot_hash"], "derivative_snapshot_hash": derived["snapshot_hash"],
        "snapshot_review_run_id": "parent", "derivative_review_run_id": "derivative",
        "source_manifest_hash": manifest_hash(source), "base_canon_head_id": "head", "corrected_span_coverage": span}
    cov["evidence_hash"] = manifest_hash(cov)
    db.add(literature.Validation(id="report", project_id="p", scene_id="s", revision_id="r", status="INCONCLUSIVE", coverage=cov, issues=[])); db.flush()
    proof = omission_provenance.stage(db, "p", "s", "proposal", "report")
    context = {"validation_id": "original-report", "parent_review_run_id": "parent", "derivative_run_id": "derivative", "proposal_id": "proposal"}
    intent_source, (_, fact) = intention_source.build(db, "p", "s", context)
    evidence = intent_source["intention_evidence"]
    bindings, steps = {}, []
    for role, provider, model in (("intention_reviewer_a", "openai", "model-a"), ("intention_reviewer_b", "deepseek", "model-b")):
        bindings[role] = {"provider": provider, "model": model}
        out = {k: evidence[k] for k in ("fact_hash", "quote", "intention_hash")}
        out.update({k: "PASS" for k in ("actor_coreference", "object_identity", "recipient_identity", "narrated_intention", "actor_only_visibility", "action_not_shown_completed")})
        out["reason"] = "Синтетический ответ"
        steps.append({"role": role, "status": "succeeded", "target_revision_id": "r", "source_manifest_hash": manifest_hash(intent_source),
            "provider": provider, "model": model, "actual_model": model, "transport": "provider", "output": out})
    db.add(jobs.Run(id="intent-run", project_id="p", scene_id="s", kind="intention_review", status="succeeded", stage=0,
        body_hash="synthetic", source=intent_source, routing={"bindings": bindings}, steps=steps, instructions="")); db.flush()
    approval = {"proof_id": proof.id, "fact_id": "new-fact", "intention_review_run_id": "intent-run"}
    return approval


def _admit(db, approval):
    _, commit_id = omission_canon_apply._stage_report_and_intentions(db, "p", "s", "r", "head", [approval])
    return commit_id


def test_first_omission_can_be_staged_when_accepted_scene_had_no_facts(isolated_engine):
    """Synthetic model records, no network calls. An empty canon is a valid prior state."""
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    with factory.begin() as db:
        approval = _prepare(db, seed_count=0)
        commit_id = _admit(db, approval)
        fact = db.get(literature.Fact, "new-fact")
        assert fact.status == "accepted"
        assert db.get(CanonCommit, commit_id).fact_ids == ["new-fact"]
        assert omission_canon.historical_intention_marker(db, "p", fact)[:3] == ("story", "reality", 101)


@pytest.mark.parametrize("field", ["proof_bundle", "intention_review_run"])
def test_historical_marker_rejects_rehashed_report_with_altered_full_evidence(isolated_engine, field):
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    with factory.begin() as db:
        commit_id = _admit(db, _prepare(db))
        fact = db.get(literature.Fact, "new-fact")
        report = db.get(literature.Validation, db.get(CanonCommit, commit_id).validation_id)
        omission_canon.historical_intention_marker(db, "p", fact)
        coverage = copy.deepcopy(report.coverage)
        coverage["approved_omissions"][0][field] = {"tampered": True}
        coverage["evidence_hash"] = manifest_hash({k: v for k, v in coverage.items() if k != "evidence_hash"})
        report.coverage = coverage
        db.flush()
        with pytest.raises(HTTPException):
            omission_canon.historical_intention_marker(db, "p", fact)


def test_synthetic_provider_records_end_to_end_and_atomicity(isolated_engine):
    """The records only emulate transport; no real providers or Google API are contacted."""
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    with factory.begin() as db:
        approval = _prepare(db)
        with pytest.raises(HTTPException):
            omission_canon.verify_acceptance(db, "p", "s", "r", "wrong-head", [approval])
        assert db.get(literature.Fact, "new-fact") is None
        assert main_branch(db, "p").canon_head_id == "head"
        commit_id = _admit(db, approval)
        fact = db.get(literature.Fact, "new-fact")
        assert fact.status == "accepted" and fact.modality == "narrated_intention" and fact.holder == "Тим"
        assert omission_canon.historical_intention_marker(db, "p", fact)[:3] == ("story", "reality", 101)
        assert set(db.get(CanonCommit, commit_id).fact_ids) == {*(f"old-{i}" for i in range(7)), "new-fact"}


@pytest.mark.parametrize("damage", ["transport", "duplicate_model", "review_answer", "derivative_answer", "stale_entity"])
def test_untrusted_or_changed_evidence_rejects_without_canon_write(isolated_engine, damage):
    """All production guards run; each modified provider-shaped record is synthetic."""
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    with factory.begin() as db:
        approval = _prepare(db)
        if damage == "stale_entity":
            db.get(Entity, "sonya").name = "Другая"
        else:
            run = db.get(jobs.Run, "derivative" if damage == "derivative_answer" else "intent-run")
            steps = copy.deepcopy(run.steps)
            if damage == "transport": steps[0]["transport"] = "test"
            if damage == "duplicate_model": steps[1]["actual_model"] = steps[0]["actual_model"]
            if damage == "review_answer": steps[0]["output"]["actor_only_visibility"] = "FAIL"
            if damage == "derivative_answer": steps[0]["output"]["snapshot_hash"] = "0" * 64
            run.steps = steps
        db.flush()
        with pytest.raises(HTTPException):
            omission_canon.verify_acceptance(db, "p", "s", "r", "head", [approval])
        assert db.get(literature.Fact, "new-fact") is None
        assert main_branch(db, "p").canon_head_id == "head"
        assert db.scalars(select(omission_canon.OmissionCanonProvenance)).all() == []


def test_post_write_verification_failure_rolls_back_fact_commit_and_link(isolated_engine):
    """Invalid report source fails the real historical verifier after staged writes."""
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    with factory.begin() as db:
        approval = _prepare(db)
        checked = omission_canon.verify_acceptance(db, "p", "s", "r", "head", [approval])
        cov = {"kind": "omission_acceptance_v1", "not_run": [], "base_canon_head_id": "head",
               "source_manifest_hash": "0" * 64, "approved_omission_proof_ids": [approval["proof_id"]],
               "canon_fact_ids": ["new-fact"], "approved_omissions": checked}
        cov["evidence_hash"] = manifest_hash(cov)
        db.add(literature.Validation(id="acceptance", project_id="p", scene_id="s", revision_id="r",
                                     status="PASS", coverage=cov, issues=[])); db.flush()
        with pytest.raises(HTTPException):
            omission_canon_apply._stage_verified_intentions(db, "p", "s", "r", "head", "acceptance")
        assert db.get(literature.Fact, "new-fact") is None
        assert main_branch(db, "p").canon_head_id == "head"
        assert db.scalars(select(omission_canon.OmissionCanonProvenance)).all() == []
        assert set(db.scalars(select(CanonCommit.id)).all()) == {"head"}


def test_failed_admission_rolls_back_report_in_same_transaction(isolated_engine):
    """The caller must roll back its report too when staged admission fails."""
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    with factory.begin() as db:
        approval = _prepare(db)
    with pytest.raises(HTTPException):
        with factory.begin() as db:
            checked = omission_canon.verify_acceptance(db, "p", "s", "r", "head", [approval])
            cov = {"kind": "omission_acceptance_v1", "not_run": [], "base_canon_head_id": "head",
                   "source_manifest_hash": "0" * 64, "approved_omission_proof_ids": [approval["proof_id"]],
                   "canon_fact_ids": ["new-fact"], "approved_omissions": checked}
            cov["evidence_hash"] = manifest_hash(cov)
            db.add(literature.Validation(id="acceptance", project_id="p", scene_id="s", revision_id="r",
                                         status="PASS", coverage=cov, issues=[])); db.flush()
            omission_canon_apply._stage_verified_intentions(db, "p", "s", "r", "head", "acceptance")
    with factory() as db:
        assert db.get(literature.Validation, "acceptance") is None
        assert db.get(literature.Fact, "new-fact") is None
        assert db.scalars(select(omission_canon.OmissionCanonProvenance)).all() == []
        assert set(db.scalars(select(CanonCommit.id)).all()) == {"head"}
        assert main_branch(db, "p").canon_head_id == "head"


def test_real_report_and_admission_savepoint_rollback_together(isolated_engine):
    """The real report producer succeeds; broken prior lineage rejects admission."""
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    with factory.begin() as db:
        approval = _prepare(db)
        old_commit = db.get(CanonCommit, "head")
        old_commit.fact_ids = old_commit.fact_ids[:-1]
        db.flush()
        # Verify the report producer succeeds against this same database state.
        # Roll it back so the combined operation below must create its own.
        savepoint = db.begin_nested()
        report = omission_canon_apply.stage_scoped_report(db, "p", "s", "r", "head", [approval])
        assert report.status == "PASS"
        savepoint.rollback()
        with pytest.raises(HTTPException):
            omission_canon_apply._stage_report_and_intentions(db, "p", "s", "r", "head", [approval])
        assert db.get(literature.Fact, "new-fact") is None
        assert db.scalars(select(omission_canon.OmissionCanonProvenance)).all() == []
        assert set(db.scalars(select(CanonCommit.id)).all()) == {"head"}
        assert main_branch(db, "p").canon_head_id == "head"
        reports = db.scalars(select(literature.Validation).where(literature.Validation.project_id == "p")).all()
        assert all((r.coverage or {}).get("kind") != "omission_acceptance_v1" for r in reports)
