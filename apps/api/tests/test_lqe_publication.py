"""Synthetic persisted reviews only. No external model requests."""

from types import SimpleNamespace
import pytest
from fastapi import HTTPException

from test_literature import client, make_scene  # noqa: F401

from bookfactory import (
    book_audits,
    jobs,
    literature,
    lqe_quality,
    providers,
    settings,
)
from bookfactory import (
    lqe_publication as gate,
)
from bookfactory.branches import BranchHead, CanonCommit, main_branch
from bookfactory.lqe_metrics import KEYS


def setup(client):  # noqa: F811
    client.app.include_router(gate.router)
    p, b, s = make_scene(client)
    return p["id"], b["id"], s, f"/projects/{p['id']}/books/{b['id']}/lqe/publication"


def test_unaccepted_and_scope(client):  # noqa: F811
    p, _, _, path = setup(client)
    response = client.get(path)
    assert response.status_code == 200
    result = response.json()
    assert result["status"] == "BLOCKED" and result["scenes"][0]["blockers"]
    other = client.post("/api/v1/projects", json={"title": "Другой"}).json()["id"]
    assert client.get(path.replace(p, other)).status_code == 404


def test_current_quality_and_audit_required(client, monkeypatch):  # noqa: F811
    from bookfactory import independent_audits
    monkeypatch.setattr(independent_audits, "current", lambda *_: True)
    p, b, s, path = setup(client)
    sid, rev = s["id"], s["revision_id"]
    binding = {
        "connection_id": "test",
        "model": "model",
        "family": "responses",
        "provider": "openai",
        "credential_generation": 1,
        "resolved_model": "model",
    }
    independent_binding = {"connection_id": "test2", "model": "critic", "family": "responses", "provider": "gemini", "credential_generation": 1, "resolved_model": "critic"}
    profile = {"bindings": {"series_auditor": binding, "style_reviewer": binding, "writer": independent_binding}}
    resolved = {"model": "model", "critic": "critic"}
    monkeypatch.setattr(providers, "effective", lambda *_: profile)
    monkeypatch.setattr(
        providers,
        "get_binding",
        lambda db, b: (
            SimpleNamespace(id=b["connection_id"], provider=b["provider"], generation=1),
                SimpleNamespace(model=b["model"], probes={"resolved/responses": resolved[b["model"]]}),
            "responses",
        ),
    )
    with client.factory.begin() as db:
        branch = main_branch(db, p)
        db.get(literature.Scene, sid).accepted_revision_id = rev
        db.get(BranchHead, (branch.id, sid)).accepted_revision_id = rev
        source = jobs.scene_context(db, p, sid)
        db.add(
            literature.Validation(
                id="validation",
                project_id=p,
                scene_id=sid,
                revision_id=rev,
                status="PASS",
                issues=[],
                coverage={
                    "kind": "final_validation",
                    "not_run": [],
                    "source_manifest_hash": literature.manifest_hash(source),
                },
            )
        )
        db.flush()
        db.add(
            CanonCommit(
                id="commit",
                project_id=p,
                branch_id=branch.id,
                scene_id=sid,
                revision_id=rev,
                validation_id="validation",
                snapshot={},
                fact_ids=[],
            )
        )
        branch.canon_head_id = "commit"
        db.flush()
        # A stored PASS without the original independent reviewer calls cannot
        # enter the book manifest or publication.
        with pytest.raises(HTTPException, match="независимая проверка"):
            book_audits.build_book_manifest(db, p, b)
        # The rest of this test isolates later publication gates.
        monkeypatch.setattr(literature, "require_current_scene_review_method", lambda *_: None)
        manifest = book_audits.build_book_manifest(db, p, b)
        digest = literature.manifest_hash(manifest)
        coverage = {"status": "PASS", "reason": "Проверено"}
        audit_report = {"summary": "Подтверждено", "manifest_sha256": digest, "problems": [], "findings": [],
                        "chapter_coverage": coverage, "series_coverage": coverage,
                        "anchor_coverage": [], "method": "complete_text", "calls": [{"model": "first"}]}
        verification = {**audit_report, "calls": [{"model": "second"}]}
        db.add(
            book_audits.BookAudit(
                id="audit",
                project_id=p,
                book_id=b,
                status="PASS",
                manifest=manifest,
                manifest_sha256=digest,
                binding=binding,
                audit_phase="complete", primary_status="PASS", verification_status="PASS",
                verification_binding={"independent_review_method": "blind-source-only-v1", "model": "second", "provider": "gemini"},
                report=audit_report, primary_report=audit_report, verification_report={**verification, "independent_review_method": "blind-source-only-v1"},
            )
        )
    assert client.get(path).json()["status"] == "BLOCKED"
    with client.factory.begin() as db:
        source = jobs.scene_context(db, p, sid)
        config = settings.snapshot(db)
        output = {
            "coverage": [
                {
                    "criterion": k,
                    "status": "CHECKED",
                    "quote": source["text"],
                    "reason": "Проверено",
                }
                for k in KEYS
            ],
            "findings": [],
            "spelling": "CLEAR",
            "punctuation": "CLEAR",
            "contradictions": "CLEAR",
        }
        report = lqe_quality.assess(
            source["text"], output, config["policies"]["values"]
        )
        step = {
            "role": "quality",
            "status": "succeeded",
            "target_revision_id": rev,
            "source_manifest_hash": literature.manifest_hash(source),
            "quality": report,
            "output": output,
            "provider": "openai",
            "model": "model",
            "actual_model": "model",
        }
        checker = {"role": "quality_verifier", "status": "succeeded", "target_revision_id": rev,
                   "source_manifest_hash": literature.manifest_hash(source), "verification_quality": report,
                   "verified_quality_hash": literature.manifest_hash(step), "output": output,
                   "provider": "gemini", "model": "critic", "actual_model": "critic"}
        db.add(
            jobs.Run(
                id="run",
                project_id=p,
                scene_id=sid,
                kind="quality",
                body_hash="test",
                status="succeeded",
                source=source,
                routing={"configuration": config, "bindings": {"quality": binding, "quality_verifier": independent_binding}, "quality_verifier_role": "writer"},
                steps=[step, checker],
            )
        )
    # Historical reviewers saw the first report; they must not unlock publication.
    assert client.get(path).json()["status"] == "BLOCKED"
    from bookfactory.lqe_independent import BLIND_REVIEW_METHOD
    checker = {**checker, "independent_review_method": BLIND_REVIEW_METHOD}
    with client.factory.begin() as db:
        run = db.get(jobs.Run, "run")
        run.routing = {**run.routing, "quality_verifier_method": BLIND_REVIEW_METHOD}
        run.steps = [run.steps[0], checker]
    response = client.get(path).json()
    assert response["status"] == "READY", response
    assert response["book_audit_id"] == response["series_audit_id"] == "audit"
    with client.factory.begin() as db:
        run = db.get(jobs.Run, "run")
        saved_routing = run.routing
        run.routing = {k: v for k, v in run.routing.items() if k != "quality_verifier_method"}
    assert client.post(path + "/prepare", json={"fingerprint": response["fingerprint"]}).status_code == 409
    with client.factory.begin() as db:
        db.get(jobs.Run, "run").routing = saved_routing
    resolved["critic"] = "different-version"
    assert client.get(path).json()["status"] == "BLOCKED"
    resolved["critic"] = "critic"
    with client.factory.begin() as db:
        run = db.get(jobs.Run, "run")
        saved = run.steps
        run.steps = [saved[0]]
    assert client.get(path).json()["status"] == "BLOCKED"
    with client.factory.begin() as db:
        db.get(jobs.Run, "run").steps = [saved[0], {**saved[1], "actual_model": "model", "provider": "openai"}]
    assert client.get(path).json()["status"] == "BLOCKED"
    with client.factory.begin() as db:
        db.get(jobs.Run, "run").steps = saved
    with client.factory.begin() as db:
        audit = db.get(book_audits.BookAudit, "audit")
        saved_verification = audit.verification_report
        audit.verification_report = {"manifest_sha256": audit.manifest_sha256, "calls": [{"model": "second"}]}
    assert client.get(path).json()["status"] == "BLOCKED"
    releases = f"/api/v1/projects/{p}/books/{b}/releases"
    assert client.post(releases, json={"audit_id": "audit"}).status_code == 409
    with client.factory.begin() as db:
        db.get(book_audits.BookAudit, "audit").verification_report = saved_verification
    releases = f"/api/v1/projects/{p}/books/{b}/releases"
    prepare = path + "/prepare"
    body = {"fingerprint": response["fingerprint"]}
    with monkeypatch.context() as policy:
        policy.setenv("BOOKFACTORY_REQUIRE_GPTZERO", "true")
        blocked = client.get(path).json()
        assert blocked["status"] == "BLOCKED"
        assert any("GPTZero" in reason for reason in blocked["blockers"])
        assert client.post(prepare, json=body).status_code == 409
    assert client.post(prepare, json={"fingerprint": "0" * 64}).status_code == 409
    assert client.get(releases).json() == []
    prepared = client.post(prepare, json=body)
    assert prepared.status_code == 201, prepared.text
    proof = prepared.json()
    assert proof["readiness"] == response
    assert proof["readiness"]["scenes"][0]["review_sha256"]
    assert proof["readiness"]["audit_sha256"]
    release = client.get(releases).json()[0]
    assert release["publication"] == proof
    assert release["id"] == proof["release_id"]
    assert release["manifest_sha256"] == proof["release_sha256"]
    # A new independent role makes the old pass stale even if the book-level
    # routing version did not change (the assignment may be inherited).
    from bookfactory import lqe_specialists as specialists

    profile["bindings"]["dialogue_expert"] = binding
    assert client.get(path).json()["status"] == "BLOCKED"
    expert = dict(
        role="dialogue_expert",
        status="succeeded",
        provider="openai",
        model="model",
        actual_model="model",
        target_revision_id=rev,
        source_manifest_hash=literature.manifest_hash(source),
        output={
            "coverage": next(
                c for c in output["coverage"] if c["criterion"] == "dialogue"
            ),
            "checks": [],
            "findings": [],
        },
    )
    with client.factory.begin() as db:
        run = db.get(jobs.Run, "run")
        original_routing = run.routing
        run.routing = {
            **run.routing,
            "bindings": {**run.routing["bindings"], "dialogue_expert": binding},
            "specialists": specialists.contract(
                profile["bindings"], jobs.strict_schema
            ),
        }
        combined = {
                **step,
                "reviewer_role": "style_reviewer",
                "reviewer_output": output,
                "specialist_hashes": [literature.manifest_hash(expert)],
            }
        run.steps = [expert, combined, {**checker, "verified_quality_hash": literature.manifest_hash(combined)}]
    state = client.get(path).json()
    assert state["status"] == "READY", state
    with client.factory.begin() as db:
        run = db.get(jobs.Run, "run")
        run.steps = [{**expert, "model": "changed"}, *run.steps[1:]]
    assert client.get(path).json()["status"] == "BLOCKED"
    del profile["bindings"]["dialogue_expert"]
    with client.factory.begin() as db:
        run = db.get(jobs.Run, "run")
        run.routing, run.steps = original_routing, [step, checker]
        audit = db.get(book_audits.BookAudit, "audit")
        audit.report = {
            **audit.report,
            "series_coverage": {"status": "FAIL", "reason": "Конфликт"},
        }
    assert client.get(path).json()["status"] == "BLOCKED"
    assert client.post(prepare, json=body).status_code == 409
    assert [row["publication"] for row in client.get(releases).json()] == [proof]
    with client.factory.begin() as db:
        audit = db.get(book_audits.BookAudit, "audit")
        audit.report = {**audit.report, "series_coverage": coverage}
        run = db.get(jobs.Run, "run")
        run.steps = [{**step, "source_manifest_hash": "stale"}]
    assert client.get(path).json()["scenes"][0]["blockers"]
    with client.factory.begin() as db:
        db.get(jobs.Run, "run").steps = [step]
        db.add(settings.ConfigRevision(name="policies", payload={"lqe_minimum": 95}))
    assert client.get(path).json()["scenes"][0]["blockers"]
