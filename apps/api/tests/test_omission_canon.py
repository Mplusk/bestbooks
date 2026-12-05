"""A reviewed proposal cannot be promoted merely by a fabricated PASS."""
import hashlib
import os
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import main  # noqa: F401 - initialise the model registry
from bookfactory.branches import CanonCommit
from bookfactory.literature import Fact, Revision, Validation, manifest_hash
from bookfactory.omission_canon import stage
from bookfactory.omission_provenance import OmissionProvenance
from bookfactory.semantic import Entity
from test_extraction_decisions import fixture  # noqa: F401


def test_fabricated_pass_cannot_stage_omission():
    quote = "Письмо лежало на столе."
    atom = {"subject_entity_id": "entity", "predicate": "location", "value": "стол", "quote": quote}
    rows = {
        CanonCommit: SimpleNamespace(id="commit", project_id="p", scene_id="s", revision_id="r", validation_id="v", fact_ids=["f"], branch_id="b", parent_id="head"),
        Fact: SimpleNamespace(id="f", project_id="p", source_revision_id="r", status="proposal", source_type="omission_correction", modality="narrated_observation", subject="Письмо", predicate="location", value="стол", quote=quote, start_offset=0, end_offset=len(quote), quote_sha256=hashlib.sha256(quote.encode()).hexdigest(), holder=None, basis_event_id=None),
        OmissionProvenance: SimpleNamespace(id="proof", project_id="p", scene_id="s", revision_id="r"),
        Revision: SimpleNamespace(id="r", scene_id="s", text=quote),
        Validation: SimpleNamespace(id="v", project_id="p", scene_id="s", revision_id="r", status="PASS", coverage={"not_run": [], "base_canon_head_id": "head", "approved_omission_proof_ids": ["proof"], "canon_fact_ids": ["f"]}),
        Entity: SimpleNamespace(id="entity", project_id="p", name="Письмо"),
    }
    class DB:
        added = []
        def get(self, cls, key): return rows.get(cls)
        def add(self, row): self.added.append(row)
        def flush(self): pass
    db = DB()
    with patch("bookfactory.branches.main_branch", return_value=SimpleNamespace(id="b", canon_head_id="head")), \
         patch("bookfactory.omission_provenance.read", return_value={"evidence": {"effective_fact": atom, "effective_fact_hash": manifest_hash(atom)}}):
        with pytest.raises(HTTPException) as error:
            stage(db, "p", "s", "commit", "proof", "f")
    assert error.value.status_code == 409
    assert not db.added


def test_unproven_canonical_omission_never_leaks_into_context_or_search(fixture):
    from bookfactory import context_facts, planning, retrieval, temporal_facts
    from bookfactory.branches import main_branch

    _, factory, project, scene, _, _, _, _ = fixture
    with factory.begin() as db:
        fact = Fact(id="unproven-omission", project_id=project, subject="Тим",
            predicate="intention", value="показать письмо", source_type="omission_correction",
            source_revision_id=scene["revision_id"], status="accepted", modality="narrated_intention",
            holder="Тим")
        db.add(fact)
        db.flush()
        for action in (
            lambda: temporal_facts.temporal_marker(db, project, fact),
            lambda: context_facts.visible_facts(db, project, scene["id"]),
            lambda: planning.planning_facts(db, project, [fact]),
            lambda: retrieval.matched(db, project, main_branch(db, project).id, "письма"),
        ):
            with pytest.raises(HTTPException) as error:
                action()
            assert error.value.status_code == 409


def test_actor_only_visibility_respects_time_layer_branch_and_global_consumers(fixture, monkeypatch):
    """Projection only: provider/bundle verifier is separately tested."""
    from bookfactory import branches, context_facts, omission_canon, planning, retrieval
    from bookfactory.semantic import SceneScope

    client, factory, project, scene, actor, _, _, _ = fixture
    base = f"/api/v1/projects/{project}"
    target = client.post(base + f"/books/{scene['book_id']}/scenes", json={"title": "Позже", "text": "Тим ждал."}).json()
    outsider = client.post(base + "/entities", json={"name": "Соня", "kind": "character"}).json()["id"]
    monkeypatch.setattr(omission_canon, "historical_intention_marker",
                        lambda db, p, f: ("story", "reality", 101, "proof", actor))
    with factory.begin() as db:
        branch = branches.main_branch(db, project)
        db.get(branches.BranchHead, (branch.id, scene["id"])).accepted_revision_id = scene["revision_id"]
        db.add(SceneScope(project_id=project, scene_id=scene["id"], at=1, reading_order=1, calendar_id="story", layer="reality"))
        frame = SceneScope(project_id=project, scene_id=target["id"], at=100, reading_order=2,
                           calendar_id="story", layer="reality", pov_id=actor)
        db.add(frame)
        fact = Fact(id="private-intention", project_id=project, subject="Тим", predicate="intention",
                    value="показать письмо", source_type="omission_correction", status="accepted",
                    source_revision_id=scene["revision_id"], modality="narrated_intention", holder="Тим")
        db.add(fact); db.flush()
        def ids(branch_id=None): return {item["id"] for item in context_facts.visible_facts(db, project, target["id"], branch_id)}
        assert fact.id not in ids()
        frame.at = 101; db.flush(); assert fact.id in ids()
        frame.pov_id = outsider; db.flush(); assert fact.id not in ids()
        frame.pov_id = actor; frame.layer = "dream"; db.flush(); assert fact.id not in ids()
        frame.layer = "reality"; frame.calendar_id = "other"; db.flush(); assert fact.id not in ids()
        frame.calendar_id = "story"; db.flush()
        other = branches.Branch(id="other-branch", project_id=project, title="Ветка", is_main=False, parent_id=branch.id, parent_snapshot={})
        db.add(other); db.flush()
        db.add(branches.BranchHead(branch_id=other.id, scene_id=scene["id"],
                                   accepted_revision_id=scene["revision_id"], draft_revision_id=scene["revision_id"]))
        db.flush()
        assert fact.id not in ids(other.id)
        assert planning.planning_facts(db, project, [fact]) == []
        assert retrieval.matched(db, project, branch.id, scene["text"][:4]) == []


def test_historical_marker_checks_saved_bundle_and_commit_ancestry(monkeypatch):
    """Simulated provider verifiers isolate stale-head and tampering checks."""
    from bookfactory import omission_canon, portable_review_bundle, intentions, anchor_local_certificate

    quote = "Тим решил показать письмо Соне."
    timing = {"at": "101", "calendar_id": "story", "layer": "reality", "justification": "Утром",
              "quote": quote, "start_offset": 0, "end_offset": len(quote),
              "quote_sha256": hashlib.sha256(quote.encode()).hexdigest()}
    intent = {"actor_entity_id": "actor", "object_entity_id": "letter", "recipient_entity_id": "sonya",
              "actor_quote": "Тим", "object_quote": "письмо", "recipient_quote": "Соне", "action_quote": "показать",
              "modality": "narrated_intention", "visibility": "actor_only"}
    atom = {"subject_entity_id": "actor", "predicate": "intention", "value": "показать письмо Соне",
            "quote": quote, "timing": timing, "intention": intent}
    reviewed = {"effective_fact": atom, "effective_fact_hash": manifest_hash(atom),
                "base_canon_head_id": "oldhead", "source_manifest_hash": "source"}
    proof = SimpleNamespace(id="proof", proposal_id="proposal", project_id="p", scene_id="s", revision_id="r",
                            evidence=reviewed, evidence_hash=manifest_hash(reviewed))
    run = {"id": "run", "project_id": "p", "source": {"fixed": "source"}}
    bundle = {"proof_id": "proof", "record": {"id": "proposal"}, "proof": {"evidence": reviewed}}
    evidence = {"proof_id": "proof", "fact_id": "f", "commit_id": "commit", "report_id": "v", "reviewed_evidence_hash": proof.evidence_hash,
                "proof_bundle": bundle, "intention_review_run_id": "run", "intention_review_run": run}
    link = SimpleNamespace(project_id="p", scene_id="s", revision_id="r", commit_id="commit", proof_id="proof",
                           evidence=evidence, evidence_hash=manifest_hash(evidence))
    fact = SimpleNamespace(id="f", project_id="p", source_revision_id="r", source_type="omission_correction",
        status="accepted", predicate="intention", modality="narrated_intention", holder="Тим", basis_event_id=None,
        subject="Тим", value=atom["value"], quote=quote, start_offset=0, end_offset=len(quote),
        quote_sha256=hashlib.sha256(quote.encode()).hexdigest())
    approval = {"proof_id": "proof", "fact_id": "f", "intention_review_run_id": "run",
                "intention_review_source_hash": manifest_hash(run["source"]), "actor_entity_id": "actor",
                "object_entity_id": "letter", "recipient_entity_id": "sonya", "effective_fact_hash": manifest_hash(atom),
                "proof_bundle": bundle, "intention_review_run": run}
    report = SimpleNamespace(id="v", project_id="p", scene_id="s", revision_id="r", status="PASS", issues=[], coverage={
        "kind": "omission_acceptance_v1", "not_run": [], "approved_omission_proof_ids": ["proof"],
        "canon_fact_ids": ["f"], "approved_omissions": [approval], "base_canon_head_id": "oldhead", "source_manifest_hash": "source"})
    report.coverage["evidence_hash"] = manifest_hash(report.coverage)
    commit = SimpleNamespace(id="commit", project_id="p", scene_id="s", revision_id="r", branch_id="branch", parent_id="oldhead", validation_id="v", fact_ids=["f"])
    revision = SimpleNamespace(id="r", scene_id="s", text=quote)
    actor = SimpleNamespace(id="actor", project_id="p", name="Тим")
    rows = {OmissionProvenance: proof, CanonCommit: commit, Revision: revision, Validation: report, Entity: actor}
    class DB:
        def scalars(self, *_): return SimpleNamespace(all=lambda: [link])
        def get(self, cls, key): return rows.get(cls)
    monkeypatch.setattr(portable_review_bundle, "verify", lambda *a: True)
    monkeypatch.setattr(portable_review_bundle, "verify_intention", lambda *a: {"fact_hash": manifest_hash(atom)})
    monkeypatch.setattr(intentions, "validate_entities", lambda *a: intent)
    monkeypatch.setattr(anchor_local_certificate, "chain_to_scene", lambda *a, **k: (commit, commit))
    with patch("bookfactory.branches.main_branch", return_value=SimpleNamespace(id="branch", canon_head_id="later")):
        assert omission_canon.historical_intention_marker(DB(), "p", fact)[:3] == ("story", "reality", 101)
        approval["recipient_entity_id"] = "foreign"
        report.coverage["evidence_hash"] = manifest_hash({k: v for k, v in report.coverage.items() if k != "evidence_hash"})
        with pytest.raises(HTTPException): omission_canon.historical_intention_marker(DB(), "p", fact)
        approval["recipient_entity_id"] = "sonya"
        report.coverage["evidence_hash"] = manifest_hash({k: v for k, v in report.coverage.items() if k != "evidence_hash"})
        monkeypatch.setattr(anchor_local_certificate, "chain_to_scene", lambda *a, **k: None)
        with pytest.raises(HTTPException): omission_canon.historical_intention_marker(DB(), "p", fact)


def test_acceptance_verifier_rejects_repeated_proof_or_fact(monkeypatch):
    """Structural test only; provider and portable verifiers are simulated."""
    from bookfactory import branches, omission_canon, intention_review, intention_source, omission_provenance, portable_review_bundle
    from bookfactory.jobs import Run
    from bookfactory.literature import Scene
    from bookfactory.omission_proposals import OmissionProposal

    fact = {"subject_entity_id": "actor", "predicate": "intention", "quote": "Тим решил.",
            "intention": {"actor_entity_id": "actor", "object_entity_id": "letter", "recipient_entity_id": "sonya"}}
    proof = SimpleNamespace(project_id="p", scene_id="s", revision_id="r", proposal_id="proposal")
    run = SimpleNamespace(project_id="p", scene_id="s", source={"intention_review_context": {"proposal_id": "proposal"}})
    revision = SimpleNamespace(id="r", scene_id="s", text="Тим решил.")
    original = SimpleNamespace(id="v", project_id="p", scene_id="s", revision_id="r", status="FAIL", coverage={"extraction_snapshot_v1": {}}, issues=[])
    rows = {Scene: SimpleNamespace(project_id="p", revision_id="r", accepted_revision_id="r"),
            Revision: revision, branches.BranchHead: SimpleNamespace(accepted_revision_id="r", draft_revision_id="r"),
            OmissionProvenance: proof, Run: run, OmissionProposal: SimpleNamespace(), Validation: original}
    class DB:
        def get(self, cls, key): return None if cls is Fact else rows.get(cls)
    monkeypatch.setattr(branches, "main_branch", lambda *_: SimpleNamespace(id="b", canon_head_id="head"))
    monkeypatch.setattr(omission_provenance, "read", lambda *a: {"evidence": {"effective_fact": fact,
        "effective_fact_hash": manifest_hash(fact), "original_validation_id": "v"}})
    monkeypatch.setattr(intention_source, "build", lambda *a: (run.source, (revision, fact)))
    monkeypatch.setattr(intention_review, "verify", lambda *a: {"fact_hash": manifest_hash(fact)})
    monkeypatch.setattr("bookfactory.omission_proposals.encode", lambda *_: {})
    monkeypatch.setattr(portable_review_bundle, "capture", lambda *a: {"bundle": "synthetic"})
    monkeypatch.setattr(portable_review_bundle, "capture_intention", lambda *a: {"run": "synthetic"})
    item = {"proof_id": "proof", "fact_id": "new-fact", "intention_review_run_id": "run"}
    result = omission_canon.verify_acceptance(DB(), "p", "s", "r", "head", [item])
    assert result[0]["effective_fact_hash"] == manifest_hash(fact)
    with pytest.raises(HTTPException):
        omission_canon.verify_acceptance(DB(), "p", "s", "r", "head", [item, item])
    with pytest.raises(HTTPException):
        omission_canon.verify_acceptance(DB(), "p", "s", "r", "stale-head", [item])
