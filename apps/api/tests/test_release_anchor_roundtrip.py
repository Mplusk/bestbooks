"""Synthetic accepted canon and audit reports, real release and archive HTTP routes."""

import io
import zipfile

import pytest
from test_literature import client, make_scene

from bookfactory import archive_full, assertion_anchors, book_audits, jobs, literature
from bookfactory.branches import BranchHead, CanonCommit, main_branch


def stage(db, p, b, s, anchored):
    sid, rid = s["id"], s["revision_id"]
    branch = main_branch(db, p)
    facts = []
    if anchored:
        proposal = dict(
            subject="Ёж",
            predicate="location",
            value="сад",
            quote="Ёж",
            modality="narrated_observation",
            holder=None,
            basis_event_id=None,
        )
        facts = literature.save_ai_extractions(db, p, sid, rid, [proposal])["ids"]
        fact = db.get(literature.Fact, facts[0])
        fact.status = "accepted"
        revision = db.get(literature.Revision, rid)
        db.add(
            assertion_anchors.AssertionTimeAnchor(
                project_id=p,
                scene_id=sid,
                revision_id=rid,
                fact_id=fact.id,
                fingerprint=assertion_anchors.assertion_fingerprint(fact, revision),
                at=9007199254740993,
                calendar_id="story",
                layer="memory",
                justification="Воспоминание",
            )
        )
    db.get(literature.Scene, sid).accepted_revision_id = rid
    db.get(BranchHead, (branch.id, sid)).accepted_revision_id = rid
    db.flush()
    validation = literature.Validation(
        project_id=p,
        scene_id=sid,
        revision_id=rid,
        status="PASS",
        issues=[],
        coverage={
            "kind": "final_validation",
            "not_run": [],
            "source_manifest_hash": literature.manifest_hash(
                jobs.scene_context(db, p, sid)
            ),
        },
    )
    db.add(validation)
    db.flush()
    commit = CanonCommit(
        project_id=p,
        branch_id=branch.id,
        scene_id=sid,
        revision_id=rid,
        parent_id=branch.canon_head_id,
        validation_id=validation.id,
        snapshot={},
        fact_ids=facts,
    )
    db.add(commit)
    db.flush()
    branch.canon_head_id = commit.id
    db.flush()
    manifest = book_audits.build_book_manifest(db, p, b)
    digest = literature.manifest_hash(manifest)
    coverage = {"status": "PASS", "reason": "Проверено"}
    report = {"summary": "Подтверждено", "manifest_sha256": digest, "problems": [], "findings": [],
              "chapter_coverage": coverage, "series_coverage": coverage, "anchor_coverage": [],
              "method": "complete_text", "calls": [{"model": "first"}]}
    audit = book_audits.BookAudit(
        project_id=p,
        book_id=b,
        status="PASS",
        binding={"routing_version": 1, "preset": "custom"},
        audit_phase="complete", primary_status="PASS", verification_status="PASS",
        verification_binding={"independent_review_method": "blind-source-only-v1", "model": "second", "provider": "fixture"},
        manifest=manifest,
        manifest_sha256=digest,
        report=report, primary_report=report,
        verification_report={"independent_review_method": "blind-source-only-v1", **report, "calls": [{"model": "second"}]},
    )
    db.add(audit)
    db.flush()
    return audit.id


def test_archive_preserves_reviewed_edit_source_and_rejects_unknown_source(client):
    project, _, scene = make_scene(client)
    with client.factory.begin() as db:
        db.get(literature.Revision, scene["revision_id"]).source = "reviewed_edit"
    base = "/api/v1/projects/" + project["id"]
    for _ in range(2):
        archived = client.get(base + "/archive-export?include_history_payload=true")
        assert archived.status_code == 200
        data = archive_full.Archive.model_validate_json(
            zipfile.ZipFile(io.BytesIO(archived.content)).read("project.json")
        )
        assert data.revisions[0].source == "reviewed_edit"
        archive_full.validate_archive(data)
        data.revisions[0].source = "unexpected"
        with pytest.raises(ValueError, match="Неизвестный источник ревизии"):
            archive_full.validate_archive(data)
        restored = client.post(
            "/api/v1/archives/import",
            files={"file": ("project.zip", archived.content, "application/zip")},
        )
        assert restored.status_code == 201, restored.text
        base = "/api/v1/projects/" + restored.json()["id"]


def test_release_inherits_and_restores_checked_chronology(client, monkeypatch):
    from bookfactory import independent_audits, providers, lqe_publication
    # Synthetic validation fixture exercises release and archive chronology.
    monkeypatch.setattr(literature, "require_current_scene_review_method", lambda *_: None)
    monkeypatch.setattr(independent_audits, 'current', lambda *_: True)
    monkeypatch.setattr(providers, 'effective', lambda *_: {'version': 1, 'preset': 'custom', 'bindings': {'series_auditor': {}}})
    monkeypatch.setattr(lqe_publication, '_route_current', lambda *_: True)
    monkeypatch.setattr(jobs, "scene_context", lambda db, p, s: {"scene_id": s})
    project, first, scene = make_scene(client)
    p = project["id"]
    base = f"/api/v1/projects/{p}"
    for index in range(2):
        if not index:
            b = first["id"]
        else:
            b = client.post(
                base + "/books", json={"title": "Продолжение", "order": 1}
            ).json()["id"]
            scene = client.post(
                base + f"/books/{b}/scenes", json={"title": "Финал", "text": "Сад."}
            ).json()
        with client.factory.begin() as db:
            audit_id = stage(db, p, b, scene, index == 0)
        path = base + f"/books/{b}/releases"
        assert client.post(path, json={"audit_id": audit_id}).status_code == 409
        with client.factory.begin() as db:
            audit = db.get(book_audits.BookAudit, audit_id)
            (anchor,) = book_audits.manifest_anchors(audit.manifest)
            audit.report = {
                **audit.report,
                "anchor_coverage": [
                    {
                        "anchor_id": anchor["id"],
                        "revision_id": anchor["revision_id"],
                        "quote": "Ёж",
                        "status": "PASS",
                        "reason": "Время проверено",
                    }
                ],
            }
            audit.primary_report = audit.report
            audit.verification_report = {'independent_review_method': 'blind-source-only-v1', **audit.report, 'calls': [{'model': 'second'}]}
        result = client.post(path, json={"audit_id": audit_id})
        assert result.status_code == 201, result.text
    last = anchor["fingerprint"]
    for _ in range(2):
        archived = client.get(base + "/archive-export")
        assert archived.status_code == 200, archived.text
        data = archive_full.Archive.model_validate_json(
            zipfile.ZipFile(io.BytesIO(archived.content)).read("project.json")
        )
        archive_full.validate_archive(data)
        release = next(
            r for r in data.releases if r.manifest.get("assertion_time_anchors")
        )
        release.manifest.pop("assertion_time_anchors")
        release.manifest_sha256 = literature.manifest_hash(release.manifest)
        with pytest.raises(ValueError):
            archive_full.validate_archive(data)
        restored = client.post(
            "/api/v1/archives/import",
            files={"file": ("project.zip", archived.content, "application/zip")},
        )
        assert restored.status_code == 201, restored.text
        base = "/api/v1/projects/" + restored.json()["id"]
        first_id = next(
            x["id"]
            for x in client.get(base + "/books").json()
            if x["title"] == first["title"]
        )
        row = client.get(base + f"/books/{first_id}/releases").json()[0]
        assert row["publication"] is None
        (anchor,) = row["manifest"]["assertion_time_anchors"]
        assert anchor["at"] == "9007199254740993" and anchor["layer"] == "memory"
        assert anchor["fingerprint"] != last
        assert (
            row["manifest"]["audit_report"]["anchor_coverage"][0]["anchor_id"]
            == anchor["id"]
        )
        last = anchor["fingerprint"]
