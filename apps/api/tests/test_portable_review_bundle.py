"""Synthetic frozen provider records; no network or production data."""

import copy
import hashlib
import json
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import corrected_span_coverage, correction_snapshot, fact_span_coverage
from bookfactory.literature import digest, manifest_hash
from bookfactory.portable_review_bundle import verify


def bundle_fixture(text="Тим нашёл письмо.", intention=None):
    rev = SimpleNamespace(id="r", scene_id="s", text=text, sha256=digest(text))
    source = {"project_id": "p", "scene_id": "s", "scene_revision_id": "r", "text": text}
    source_hash = manifest_hash(source)
    raw = {"facts": [{"subject": "Тим", "predicate": "location", "value": "почта", "quote": text}]}
    extraction = {"ids": ["fact"], "rejected": []}
    extractor = {"role": "extractor", "status": "succeeded", "target_revision_id": "r", "source_manifest_hash": source_hash,
                 "provider": "openai", "model": "producer", "actual_model": "producer", "transport": "provider",
                 "output": raw, "extraction": extraction}
    issue = {"category": "EXTRACTION_OMISSION", "quote": text, "start_offset": 0, "end_offset": len(text),
             "quote_sha256": hashlib.sha256(text.encode()).hexdigest(), "reviewer_role": "continuity_reviewer"}
    snapshot = correction_snapshot.build("p", "s", "original", rev, source_hash, extractor, [], [issue])
    timing = {"at": "101", "calendar_id": "story", "layer": "reality", "justification": "Утром", "quote": text,
              "start_offset": 0, "end_offset": len(text), "quote_sha256": hashlib.sha256(text.encode()).hexdigest()}
    proposal = {"source_omission_hash": manifest_hash(issue), "subject_entity_id": "tim", "predicate": "location", "value": "почта", "quote": text, "timing": timing}
    if intention is not None:
        proposal.update(predicate="intention", value="показать письмо Соне", intention=intention)
    derived = corrected_span_coverage.build_effective_snapshot(snapshot, rev, [proposal])
    original_report = {"id": "original-report", "project_id": "p", "scene_id": "s", "revision_id": "r", "status": "FAIL", "issues": [], "coverage": {"extraction_snapshot_v1": snapshot}}
    original = {"id": "original", "project_id": "p", "scene_id": "s", "kind": "review", "status": "paused_review", "source": source,
                "routing": {"bindings": {"extractor": {"provider": "openai", "model": "producer"}}},
                "steps": [extractor, {"role": "final_validate", "output": {"id": "original-report", "coverage": original_report["coverage"]}}], "instructions": ""}
    def run(id, snap, derivative=False):
        src = {**source, "correction_snapshot": snap}
        if derivative: src["corrected_span_method"] = corrected_span_coverage.METHOD
        bindings, steps = {}, []
        for role, provider, model in (("snapshot_reviewer_a", "openai", "first"), ("snapshot_reviewer_b", "deepseek", "second")):
            bindings[role] = {"provider": provider, "model": model}
            output = {"snapshot_hash": snap["snapshot_hash"]}
            if derivative:
                facts = snap["effective_facts"]
                output.update(effective_facts_hash=manifest_hash(facts), effective_fact_assessments=[
                    {"item_hash": manifest_hash(f), "quote": f["quote"], "status": "PASS", "reason": "Подтверждено"} for f in facts],
                    extraction_span_assessments=[{"span_id": c["id"], "status": "COVERED", "reason": "Подтверждено", "extracted_quotes": [text], "omissions": []} for c in fact_span_coverage.spans(text)])
            else:
                output["items"] = [{"item_hash": manifest_hash(issue), "quote": text, "status": "PASS", "reason": "Подтверждено"}]
            step = {"role": role, "status": "succeeded", "target_revision_id": "r", "source_manifest_hash": manifest_hash(src),
                    "provider": provider, "model": model, "actual_model": model, "transport": "provider", "output": output}
            if derivative: step.update(extraction_span_method=fact_span_coverage.METHOD, extraction_span_manifest=fact_span_coverage.manifest(text))
            steps.append(step)
        return {"id": id, "project_id": "p", "scene_id": "s", "kind": "correction_review", "status": "succeeded", "source": src, "routing": {"bindings": bindings}, "steps": steps, "instructions": ""}
    parent, derivative = run("parent", snapshot), run("derivative", derived, True)
    span_result = corrected_span_coverage.verify(SimpleNamespace(**derivative), derived, rev)
    proposal_evidence = {"snapshot_hash": snapshot["snapshot_hash"], "validation_id": "original-report", "omission": issue, "payload": proposal}
    record = {"id": "proposal", "project_id": "p", "scene_id": "s", "revision_id": "r", "validation_id": "original-report",
              "version": 1, "snapshot_hash": snapshot["snapshot_hash"], "evidence": proposal_evidence,
              "evidence_hash": manifest_hash(proposal_evidence), "omission_hash": manifest_hash(issue), "payload": proposal}
    evidence = {"kind": "reviewed_omission_evidence_v1", "project_id": "p", "scene_id": "s", "revision_id": "r", "proposal_id": "proposal",
                "proposal_version": 1, "proposal_evidence_hash": record["evidence_hash"], "original_validation_id": "original-report", "review_report_id": "report",
                "snapshot_hash": snapshot["snapshot_hash"], "derivative_hash": derived["snapshot_hash"], "parent_review_run_id": "parent",
                "derivative_review_run_id": "derivative", "source_manifest_hash": source_hash, "base_canon_head_id": "head",
                "effective_fact": derived["effective_facts"][-1], "effective_fact_hash": manifest_hash(derived["effective_facts"][-1])}
    cov = {"kind": "correction_candidate_validation_v1", "original_validation_id": "original-report", "snapshot_hash": snapshot["snapshot_hash"],
           "derivative_snapshot_hash": derived["snapshot_hash"], "snapshot_review_run_id": "parent", "derivative_review_run_id": "derivative",
           "source_manifest_hash": source_hash, "base_canon_head_id": "head", "corrected_span_coverage": span_result}
    cov["evidence_hash"] = manifest_hash(cov)
    report = {"id": "report", "project_id": "p", "scene_id": "s", "revision_id": "r", "status": "INCONCLUSIVE", "coverage": cov}
    return {"proof_id": "proof", "record": record, "snapshot": snapshot, "original_report": original_report,
            "proof": {"evidence": evidence, "evidence_hash": manifest_hash(evidence), "review_report": report},
            "extractor_run": original, "origin_run": None, "parent_run": parent, "derivative_run": derivative}, text


@pytest.mark.parametrize("text", ["Тим нашёл письмо.", "Тим нашёл письмо.\r\nПора домой.", "Тим нашёл е\u0308лку."])
def test_frozen_review_bundle_requires_both_independent_provider_calls(text):
    bundle, text = bundle_fixture(text)
    assert verify(bundle, text)
    # Export encoding must retain the exact, independently verifiable calls.
    assert verify(json.loads(json.dumps(bundle, ensure_ascii=False)), text)
    for damage in ("transport", "response", "original", "model", "context"):
        bad = copy.deepcopy(bundle)
        if damage == "transport": bad["parent_run"]["steps"][0]["transport"] = "test"
        if damage == "response": bad["derivative_run"]["steps"][0]["output"]["snapshot_hash"] = "0" * 64
        if damage == "original": bad["extractor_run"]["steps"][0]["output"]["facts"] = []
        if damage == "model": bad["derivative_run"]["steps"][1]["actual_model"] = "first"
        if damage == "context": bad["derivative_run"]["source"]["world"] = {"states": []}
        with pytest.raises(ValueError): verify(bad, text)


def test_export_fails_closed_for_canonical_omission_before_roundtrip_exists(monkeypatch):
    from fastapi import HTTPException
    from bookfactory import archive_full

    class DB:
        def begin_nested(self):
            from contextlib import nullcontext
            return nullcontext()
        def scalars(self, query):
            return SimpleNamespace(all=lambda: [])
        def scalar(self, query): return "stored-canonical-omission"

    monkeypatch.setattr(archive_full, "project", lambda *a, **k: object())
    with pytest.raises(HTTPException) as error:
        archive_full.export_archive("p", DB())
    assert error.value.status_code == 409


def test_export_reports_a_busy_semantic_journal_as_conflict(monkeypatch):
    from fastapi import HTTPException
    from sqlalchemy.exc import OperationalError
    from bookfactory import archive_full

    class BusyDB:
        def begin_nested(self):
            raise OperationalError('select journal', {}, Exception('busy'))

    monkeypatch.setattr(archive_full, 'project', lambda *a, **k: object())
    with pytest.raises(HTTPException) as error:
        archive_full.export_archive('p', BusyDB())
    assert error.value.status_code == 409


def test_capture_and_restore_verify_all_saved_synthetic_calls(monkeypatch):
    from bookfactory import jobs, literature, omission_provenance
    from bookfactory.portable_review_bundle import capture

    expected, text = bundle_fixture()
    runs = {value["id"]: SimpleNamespace(**value) for value in (
        expected["extractor_run"], expected["parent_run"], expected["derivative_run"])}
    report_data = {**expected["proof"]["review_report"], "issues": []}
    original_report = {**expected["original_report"], "status": "FAIL", "issues": []}
    # Rebind the original final output to the archived report's coverage.
    report = SimpleNamespace(**report_data)
    row = SimpleNamespace(id="proof", project_id="p", scene_id="s", review_report_id="report",
                          evidence=expected["proof"]["evidence"], evidence_hash=expected["proof"]["evidence_hash"])
    class DB:
        def get(self, cls, key):
            if cls is jobs.Run: return runs.get(key)
            if cls is literature.Validation and key == "report": return report
            return None
    # Isolate export capture from live provenance; portable verify below still
    # revalidates the full synthetic sources, response identities and hashes.
    monkeypatch.setattr(omission_provenance, "read", lambda *a: {})
    archived = capture(DB(), row, expected["record"], expected["snapshot"], original_report,
                       SimpleNamespace(text=text))
    restored = json.loads(json.dumps(archived, ensure_ascii=False))
    assert verify(restored, text)
    restored["derivative_run"]["steps"][0]["output"]["effective_facts_hash"] = "0" * 64
    with pytest.raises(ValueError): verify(restored, text)


def test_reused_extraction_requires_frozen_original_provider_run():
    from bookfactory import jobs

    bundle, text = bundle_fixture()
    current = bundle["extractor_run"]
    origin = copy.deepcopy(current)
    origin["id"] = "origin"
    step = origin["steps"][0]
    schema = jobs.strict_schema(jobs.Extraction)
    del schema["$defs"]["Assertion"]["properties"]["source_quote_id"]
    schema["$defs"]["Assertion"]["required"].remove("source_quote_id")
    current["routing"].setdefault("configuration", {})["output_schemas"] = {"Extraction": schema}
    origin["routing"] = copy.deepcopy(current["routing"])
    system = jobs.EDITORIAL_INSTRUCTION + jobs.PROMPTS["extractor"] + "\n"
    step.update(extractor_input_version=1,
        source_hash=hashlib.sha256(jobs.extractor_payload(origin["source"], "").encode()).hexdigest(),
        prompt_sha256=hashlib.sha256(system.encode()).hexdigest(),
        schema_sha256=hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest())
    snapshot = bundle["snapshot"]
    snapshot["origin_run_id"] = "origin"
    snapshot["snapshot_hash"] = manifest_hash({k: v for k, v in snapshot.items() if k != "snapshot_hash"})
    bundle["record"]["snapshot_hash"] = snapshot["snapshot_hash"]
    bundle["record"]["evidence"]["snapshot_hash"] = snapshot["snapshot_hash"]
    bundle["record"]["evidence_hash"] = manifest_hash(bundle["record"]["evidence"])
    current["steps"][0] = dict(step, status="reused", origin_run_id="origin", reused_for_manifest_hash=manifest_hash(current["source"]))
    current["steps"][1]["output"]["coverage"]["extraction_snapshot_v1"] = snapshot
    bundle["original_report"]["coverage"]["extraction_snapshot_v1"] = snapshot
    bundle["origin_run"] = origin
    proposal = bundle["record"]["payload"]
    rev = SimpleNamespace(id="r", scene_id="s", text=text, sha256=hashlib.sha256(text.encode()).hexdigest())
    derived = corrected_span_coverage.build_effective_snapshot(snapshot, rev, [proposal])
    for key, snap in (("parent_run", snapshot), ("derivative_run", derived)):
        run = bundle[key]
        run["source"]["correction_snapshot"] = snap
        for item in run["steps"]:
            item["source_manifest_hash"] = manifest_hash(run["source"])
            item["output"]["snapshot_hash"] = snap["snapshot_hash"]
    result = corrected_span_coverage.verify(SimpleNamespace(**bundle["derivative_run"]), derived, rev)
    evidence = bundle["proof"]["evidence"]
    evidence.update(snapshot_hash=snapshot["snapshot_hash"], derivative_hash=derived["snapshot_hash"],
                    proposal_evidence_hash=bundle["record"]["evidence_hash"],
                    effective_fact=derived["effective_facts"][-1], effective_fact_hash=manifest_hash(derived["effective_facts"][-1]))
    bundle["proof"]["evidence_hash"] = manifest_hash(evidence)
    coverage = bundle["proof"]["review_report"]["coverage"]
    coverage.update(snapshot_hash=snapshot["snapshot_hash"], derivative_snapshot_hash=derived["snapshot_hash"], corrected_span_coverage=result)
    coverage["evidence_hash"] = manifest_hash({k: v for k, v in coverage.items() if k != "evidence_hash"})
    assert verify(bundle, text)
    for damage in ("cycle", "input", "transport"):
        bad = copy.deepcopy(bundle)
        if damage == "cycle": bad["origin_run"]["id"] = bad["extractor_run"]["id"]
        if damage == "input": bad["origin_run"]["steps"][0]["source_hash"] = "0" * 64
        if damage == "transport": bad["origin_run"]["steps"][0]["transport"] = "test"
        with pytest.raises(ValueError): verify(bad, text)


def intention_bundle_fixture():
    from bookfactory.intention_review import METHOD
    from bookfactory.portable_review_bundle import verify_intention

    intent = {"actor_entity_id": "tim", "actor_quote": "Тим", "action_quote": "решил показать",
              "object_entity_id": "letter", "object_quote": "письмо", "recipient_entity_id": "sonya",
              "recipient_quote": "Соне", "modality": "narrated_intention", "visibility": "actor_only"}
    bundle, text = bundle_fixture("Тим решил показать письмо Соне.", intent)
    fact = bundle["derivative_run"]["source"]["correction_snapshot"]["effective_facts"][-1]
    evidence = {"method": METHOD, "revision_id": "r", "fact_hash": manifest_hash(fact),
                "quote": text, "intention_hash": manifest_hash(intent)}
    entities = {"actor": {"id": "tim", "name": "Тим", "kind": "character", "aliases": []},
                "object": {"id": "letter", "name": "письмо", "kind": "item", "aliases": []},
                "recipient": {"id": "sonya", "name": "Соня", "kind": "character", "aliases": []}}
    source = {**bundle["extractor_run"]["source"], "intention_evidence": evidence, "intention_fact": fact,
              "intention_entities": entities, "intention_review_context": {"validation_id": "original-report",
              "parent_review_run_id": "parent", "derivative_run_id": "derivative", "proposal_id": "proposal"}}
    bindings, steps = {}, []
    for role, provider, model in (("intention_reviewer_a", "openai", "first"), ("intention_reviewer_b", "deepseek", "second")):
        bindings[role] = {"provider": provider, "model": model}
        output = {key: evidence[key] for key in ("fact_hash", "quote", "intention_hash")}
        output.update({key: "PASS" for key in ("actor_coreference", "object_identity", "recipient_identity",
                     "narrated_intention", "actor_only_visibility", "action_not_shown_completed")})
        output["reason"] = "Подтверждено"
        steps.append({"role": role, "status": "succeeded", "target_revision_id": "r", "source_manifest_hash": manifest_hash(source),
                      "provider": provider, "model": model, "actual_model": model, "transport": "provider", "output": output})
    run = {"id": "intent-run", "project_id": "p", "scene_id": "s", "kind": "intention_review", "status": "succeeded",
           "source": source, "routing": {"bindings": bindings}, "steps": steps, "instructions": ""}
    return bundle, text, run


def test_portable_intention_review_requires_exact_entities_and_models():
    from bookfactory.portable_review_bundle import verify_intention
    bundle, text, run = intention_bundle_fixture()
    assert verify_intention(bundle, run, text)["status"] == "reviewed"
    for damage in ("recipient", "object", "model", "transport"):
        bad = copy.deepcopy(run)
        if damage == "recipient": bad["source"]["intention_entities"]["recipient"]["id"] = "other"
        if damage == "object": bad["source"]["intention_entities"]["object"]["kind"] = "character"
        if damage == "model": bad["steps"][1]["actual_model"] = "first"
        if damage == "transport": bad["steps"][0]["transport"] = "test"
        with pytest.raises(ValueError): verify_intention(bundle, bad, text)


@pytest.mark.parametrize("intention,text", [
    (False, "Тим нашёл письмо."), (True, "Тим нашёл письмо."),
    (False, "Тим нашёл письмо.\r\nПора домой."), (False, "Тим нашёл е\u0308лку."),
])
def test_reviewed_omission_archive_roundtrip_rechecks_original_answers(isolated_engine, monkeypatch, intention, text, tmp_path):
    """Provider-shaped data are synthetic; no remote transport is contacted."""
    import io
    import zipfile
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker
    from bookfactory import archive_full, jobs, literature, omission_proposals, omission_provenance
    from bookfactory.branches import BranchHead, main_branch
    from bookfactory.db import get_db
    from bookfactory.semantic import Entity

    if intention:
        bundle, text, intention_run = intention_bundle_fixture()
    else:
        bundle, text = bundle_fixture(text)
        intention_run = None
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    with factory.begin() as db:
        db.add(literature.Project(id="p", title="Синтетический проект", wizard_config={}))
        db.flush()
        db.add(literature.Book(id="b", project_id="p", title="Книга"))
        db.flush()
        db.add(literature.Scene(id="s", project_id="p", book_id="b", title="Сцена", revision_id="r"))
        db.flush()
        db.add(literature.Revision(id="r", scene_id="s", text=text, sha256=literature.digest(text)))
        db.add(Entity(id="tim", project_id="p", name="Тим", kind="character", aliases=[]))
        if intention:
            db.add(Entity(id="letter", project_id="p", name="письмо", kind="item", aliases=[]))
            db.add(Entity(id="sonya", project_id="p", name="Соня", kind="character", aliases=[]))
        db.flush()
        branch = main_branch(db, "p")
        assert db.get(BranchHead, (branch.id, "s")) is not None
        for item in (bundle["original_report"], bundle["proof"]["review_report"]):
            db.add(literature.Validation(**{**item, "issues": item.get("issues", [])}))
        db.add(literature.Fact(id="fact", project_id="p", subject="Тим", predicate="location", value="почта",
            quote=text, quote_sha256=hashlib.sha256(text.encode()).hexdigest(), start_offset=0,
            end_offset=len(text), source_type="model_extraction", source_revision_id="r", status="proposal"))
        for name in ("extractor_run", "parent_run", "derivative_run"):
            db.add(jobs.Run(**{**bundle[name], "body_hash": "synthetic", "stage": 0}))
        if intention_run:
            db.add(jobs.Run(**{**intention_run, "body_hash": "synthetic", "stage": 0}))
        db.add(omission_proposals.OmissionProposal(**bundle["record"]))
        db.flush()
        proof = bundle["proof"]
        db.add(omission_provenance.OmissionProvenance(id="proof", project_id="p", scene_id="s", revision_id="r",
            proposal_id="proposal", review_report_id="report", evidence=proof["evidence"], evidence_hash=proof["evidence_hash"]))

    # Isolate current-live checks; capture's portable verifier still checks
    # every synthetic output, route, quote, hash and independent identity.
    monkeypatch.setattr(omission_provenance, "read", lambda *a: {})
    if intention_run:
        from bookfactory import intention_source
        monkeypatch.setattr(intention_source, "build", lambda *a: (intention_run["source"],
            (SimpleNamespace(id="r", scene_id="s", text=text), intention_run["source"]["intention_fact"])))
    # The opt-in history format preserves reviewed proof bundles without
    # reactivating them. Only live provider reads above use synthetic fixtures.
    from test_restore_original_ids import client_for, post_archive
    from sqlalchemy.orm import Session
    with factory() as db:
        preserved = archive_full.export_archive("p", db, include_evidence=True).body
    with zipfile.ZipFile(io.BytesIO(preserved)) as z:
        expected_original = json.loads(z.read("project.json"))["archived_omission_proposals"][0]["original"]
        assert expected_original["review_bundles"][0]["parent_run"]["steps"] == bundle["parent_run"]["steps"]
        assert expected_original["review_bundles"][0]["derivative_run"]["steps"] == bundle["derivative_run"]["steps"]
    for n in range(2):
        target, engine = client_for(tmp_path / f"preserve-{n}.db")
        try:
            response = post_archive(target, preserved)
            assert response.status_code == 201, response.text
            assert response.json()["restored_unverified"]
            with Session(engine) as db:
                assert db.query(jobs.Run).count() == 0
                assert db.query(omission_provenance.OmissionProvenance).count() == 0
            exported_again = target.get("/api/v1/projects/p/archive-export")
            assert exported_again.status_code == 200, exported_again.text
            preserved = exported_again.content
            with zipfile.ZipFile(io.BytesIO(preserved)) as z:
                restored_original = json.loads(z.read("project.json"))["archived_omission_proposals"][0]["original"]
                assert restored_original == expected_original
        finally:
            target.close()
            engine.dispose()
    # Legacy remapping remains guarded. Exercise its internal checks separately.
    from sqlalchemy import false, literal
    real_select = archive_full.select
    def select_without_review_guard(*items):
        if len(items) == 1 and items[0] is omission_provenance.OmissionProvenance.id:
            return real_select(literal(None)).where(false())
        return real_select(*items)
    monkeypatch.setattr(archive_full, "select", select_without_review_guard)
    app = FastAPI()
    app.include_router(archive_full.router, prefix="/api/v1")
    app.include_router(omission_proposals.router, prefix="/api/v1")
    def database():
        with factory() as db:
            yield db
    app.dependency_overrides[get_db] = database
    with TestClient(app) as client:
        exported = client.get("/api/v1/projects/p/archive-export")
        assert exported.status_code == 200, exported.text
        restored = client.post("/api/v1/archives/import", files={"file": ("project.zip", exported.content, "application/zip")})
        assert restored.status_code == 201, restored.text
        new_project = restored.json()["id"]
        from sqlalchemy import select
        from bookfactory.archived_omission_proposals import ArchivedOmissionProposal
        with factory() as db:
            row = db.scalar(select(ArchivedOmissionProposal).where(ArchivedOmissionProposal.project_id == new_project))
            assert row and row.original["review_bundles"][0]["proof_id"] == "proof"
            assert row.original["review_bundles"][0]["parent_run"]["steps"][0]["output"]
            if intention:
                assert row.object_entity_id != "letter" and row.recipient_entity_id != "sonya"
                assert row.original["intention_runs"][0]["run"]["id"] == "intent-run"
            new_scene = row.scene_id
        history = client.get(f"/api/v1/projects/{new_project}/scenes/{new_scene}/omission-proposal-history")
        assert history.status_code == 200, history.text
        assert history.json()["items"][0]["status"] == "restored_unverified"
        second = client.get(f"/api/v1/projects/{new_project}/archive-export")
        assert second.status_code == 200, second.text
        restored_again = client.post("/api/v1/archives/import", files={"file": ("again.zip", second.content, "application/zip")})
        assert restored_again.status_code == 201, restored_again.text
        with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
            parts = {name: archive.read(name) for name in archive.namelist()}
        payload = json.loads(parts["project.json"])
        payload["archived_omission_proposals"][0]["original"]["review_bundles"][0]["parent_run"]["steps"][0]["output"]["snapshot_hash"] = "0" * 64
        parts["project.json"] = json.dumps(payload, ensure_ascii=False).encode()
        manifest_data = json.loads(parts["manifest.json"])
        manifest_data["sha256"] = hashlib.sha256(parts["project.json"]).hexdigest()
        manifest_data["content_sha256"] = archive_full.content_hash(archive_full.Archive.model_validate(payload))
        parts["manifest.json"] = json.dumps(manifest_data, ensure_ascii=False).encode()
        altered = io.BytesIO()
        with zipfile.ZipFile(altered, "w", zipfile.ZIP_DEFLATED) as z:
            for name, value in parts.items(): z.writestr(name, value)
        rejected = client.post("/api/v1/archives/import", files={"file": ("bad.zip", altered.getvalue(), "application/zip")})
        assert rejected.status_code == 422, rejected.text
        if intention:
            with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
                parts = {name: archive.read(name) for name in archive.namelist()}
            payload = json.loads(parts["project.json"])
            payload["archived_omission_proposals"][0]["original"]["intention_runs"][0]["run"]["steps"][0]["output"]["recipient_identity"] = "FAIL"
            parts["project.json"] = json.dumps(payload, ensure_ascii=False).encode()
            manifest_data = json.loads(parts["manifest.json"])
            manifest_data["sha256"] = hashlib.sha256(parts["project.json"]).hexdigest()
            manifest_data["content_sha256"] = archive_full.content_hash(archive_full.Archive.model_validate(payload))
            parts["manifest.json"] = json.dumps(manifest_data, ensure_ascii=False).encode()
            altered = io.BytesIO()
            with zipfile.ZipFile(altered, "w", zipfile.ZIP_DEFLATED) as z:
                for name, value in parts.items(): z.writestr(name, value)
            rejected = client.post("/api/v1/archives/import", files={"file": ("bad-intent.zip", altered.getvalue(), "application/zip")})
            assert rejected.status_code == 422, rejected.text


def test_reviewed_intention_public_export_remains_guarded(isolated_engine):
    """Synthetic provider-shaped answers do not bypass the public guard."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import sessionmaker
    from bookfactory import archive_full
    from bookfactory.db import get_db
    from test_omission_canon_e2e import _prepare

    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    with factory.begin() as db:
        _prepare(db, source_type="author_declaration")
    app = FastAPI()
    app.include_router(archive_full.router, prefix="/api/v1")

    def database():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = database
    with TestClient(app) as client:
        exported = client.get("/api/v1/projects/p/archive-export")
        assert exported.status_code == 409, exported.text


def test_canonical_export_rejects_legacy_remap(isolated_engine, monkeypatch):
    """Synthetic provider records: unsafe local remaps never become history."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy import false, literal
    from sqlalchemy.orm import sessionmaker
    from bookfactory import archive_full, omission_canon, omission_provenance
    from bookfactory.db import get_db
    from test_omission_canon_e2e import _prepare, _admit

    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    with factory.begin() as db:
        _admit(db, _prepare(db, source_type="author_declaration"))
    app = FastAPI()
    app.include_router(archive_full.router, prefix="/api/v1")
    def database():
        with factory() as db:
            yield db
    app.dependency_overrides[get_db] = database
    with TestClient(app) as client:
        assert client.get("/api/v1/projects/p/archive-export").status_code == 409
        real_select = archive_full.select
        def select_without_guard(*items):
            if len(items) == 1 and any(items[0] is field for field in (omission_canon.OmissionCanonProvenance.id, omission_provenance.OmissionProvenance.id)):
                return real_select(literal(None)).where(false())
            return real_select(*items)
        monkeypatch.setattr(archive_full, "select", select_without_guard)
        # Even with the endpoint guards bypassed, incomplete remapping fails closed.
        assert client.get("/api/v1/projects/p/archive-export").status_code == 409


def test_canonical_intention_portable_evidence_rechecks_full_chain(isolated_engine):
    from sqlalchemy.orm import sessionmaker
    from bookfactory import literature, omission_canon
    from bookfactory.branches import CanonCommit
    from bookfactory.portable_review_bundle import (canonical_passport,
        verify_canonical, verify_canonical_passport, verify_local_canonical_view)
    from bookfactory.archive_full import remap_refs
    from test_omission_canon_e2e import _prepare, _admit

    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    with factory.begin() as db:
        approval = _prepare(db)
        commit_id = _admit(db, approval)
        link = db.query(omission_canon.OmissionCanonProvenance).filter_by(fact_id=approval["fact_id"]).one()
        fact = db.get(literature.Fact, approval["fact_id"])
        commit = db.get(CanonCommit, commit_id)
        report = db.get(literature.Validation, commit.validation_id)
        def values(row, keys): return {key: copy.deepcopy(getattr(row, key)) for key in keys}
        original = {"link": values(link, ("id", "project_id", "scene_id", "revision_id", "commit_id", "proof_id", "fact_id", "evidence", "evidence_hash")),
            "fact": {**values(fact, ("id", "project_id", "subject", "predicate", "value", "source_type", "status", "source_revision_id", "quote", "quote_sha256", "start_offset", "end_offset", "modality", "holder", "basis_event_id")), "source_scene_id": "s"},
            "commit": values(commit, ("id", "project_id", "branch_id", "parent_id", "scene_id", "revision_id", "validation_id", "snapshot", "fact_ids")),
            "acceptance_report": values(report, ("id", "project_id", "scene_id", "revision_id", "status", "coverage", "issues"))}
        text = db.get(literature.Revision, "r").text
    assert verify_canonical(json.loads(json.dumps(original, ensure_ascii=False)), text)
    passport = canonical_passport(original, text)
    from bookfactory import canonical_chain_snapshot as chain
    from bookfactory.semantic import Entity
    with factory.begin() as db:
        envelope = chain.capture_passport_chain(db, passport, text)
        records = envelope["data"]["chain"]["data"]["records"]
        identifiers = {key for rows in records.values() for key in rows}
        identifiers |= set(envelope["data"]["entities"]) | {"p"}
        mapping = {value: value for value in identifiers}
        assert chain.verify_passport_chain_mapping(db, "p", envelope, mapping, text)
        tim = db.get(Entity, "tim")
        tim.name = "Подменённый персонаж"
        db.flush()
        with pytest.raises(ValueError):
            chain.verify_passport_chain_mapping(db, "p", envelope, mapping, text)
        tim.name = "Тим"
        db.flush()
        damaged = copy.deepcopy(envelope)
        damaged["data"]["entities"]["tim"]["name"] = "Подменённый персонаж"
        with pytest.raises(ValueError):
            chain.verify_passport_chain_mapping(db, "p", damaged, mapping, text)
    restored = json.loads(json.dumps(passport, ensure_ascii=False))
    assert verify_canonical_passport(restored, text)
    assert canonical_passport(restored["evidence"], text)["id"] == passport["id"]
    for field in ("id", "evidence_sha256", "format"):
        changed = copy.deepcopy(restored)
        changed[field] = "altered"
        with pytest.raises(ValueError):
            verify_canonical_passport(changed, text)
    changed = copy.deepcopy(restored)
    changed["evidence"]["fact"]["value"] = "изменённый факт"
    with pytest.raises(ValueError):
        verify_canonical_passport(changed, text)
    with pytest.raises(ValueError):
        verify_canonical_passport(restored, text + " изменено")
    roots = {original["fact"]["id"], original["commit"]["id"],
             original["acceptance_report"]["id"], original["link"]["project_id"],
             original["link"]["scene_id"], original["link"]["revision_id"],
             original["commit"]["branch_id"]}
    roots.discard(None)
    first_ids = {item: "first-" + item for item in roots}
    rows = {name: original[name] for name in ("fact", "commit", "acceptance_report")}
    first = {name: remap_refs(value, first_ids) for name, value in rows.items()}
    assert verify_local_canonical_view(passport, text, first_ids, first)
    second_ids = {value: "second-" + value for value in first_ids.values()}
    second = {name: remap_refs(value, second_ids) for name, value in first.items()}
    composed = {old: second_ids[new] for old, new in first_ids.items()}
    assert verify_local_canonical_view(passport, text, composed, second)
    for section, field, replacement in (("commit", "snapshot", {}),
                                         ("acceptance_report", "coverage", {}),
                                         ("acceptance_report", "issues", [{"severity": "blocker"}]),
                                         ("fact", "value", "изменённый факт")):
        damaged = copy.deepcopy(second)
        damaged[section][field] = replacement
        with pytest.raises(ValueError):
            verify_local_canonical_view(passport, text, composed, damaged)
    with pytest.raises(ValueError):
        verify_local_canonical_view(passport, text, {key: "same" for key in roots}, second)
    with pytest.raises(ValueError):
        verify_local_canonical_view(passport, text, {}, second)
    for damage in ("model", "holder", "commit", "intent", "commit_project", "blocking_issue", "duplicate_approval", "wrong_mapping", "outer_project", "outer_scene", "outer_revision"):
        bad = copy.deepcopy(original)
        if damage == "model": bad["link"]["evidence"]["intention_review_run"]["steps"][0]["transport"] = "test"
        if damage == "holder": bad["fact"]["holder"] = "Соня"
        if damage == "commit": bad["commit"]["fact_ids"] = []
        if damage == "intent": bad["link"]["evidence"]["intention_review_run"]["source"]["intention_entities"]["recipient"]["name"] = "Другая"
        if damage == "commit_project": bad["commit"]["project_id"] = "another-project"
        if damage == "blocking_issue": bad["acceptance_report"]["issues"] = [{"severity": "blocker"}]
        if damage == "outer_project":
            for part in ("link", "fact", "commit", "acceptance_report"):
                bad[part]["project_id"] = "another-project"
        if damage == "outer_scene":
            for part in ("link", "commit", "acceptance_report"):
                bad[part]["scene_id"] = "another-scene"
            bad["fact"]["source_scene_id"] = "another-scene"
            bad["commit"]["snapshot"]["another-scene"] = bad["commit"]["snapshot"].pop("s")
        if damage == "outer_revision":
            for part in ("link", "commit", "acceptance_report"):
                bad[part]["revision_id"] = "another-revision"
            bad["fact"]["source_revision_id"] = "another-revision"
            bad["commit"]["snapshot"]["s"]["accepted_revision_id"] = "another-revision"
        if damage in {"duplicate_approval", "wrong_mapping"}:
            coverage = bad["acceptance_report"]["coverage"]
            if damage == "duplicate_approval":
                coverage["approved_omissions"].append(copy.deepcopy(coverage["approved_omissions"][0]))
                coverage["approved_omission_proof_ids"].append(coverage["approved_omission_proof_ids"][0])
                coverage["canon_fact_ids"].append(coverage["canon_fact_ids"][0])
            else:
                coverage["approved_omission_proof_ids"] = ["wrong-proof"]
            coverage["evidence_hash"] = manifest_hash({k: v for k, v in coverage.items() if k != "evidence_hash"})
        if damage in {"model", "intent"}: bad["link"]["evidence_hash"] = manifest_hash(bad["link"]["evidence"])
        with pytest.raises(ValueError): verify_canonical(bad, text)
