"""Synthetic anchored review, acceptance and subsequent fresh review."""

import copy
import hashlib
import json

from test_assertion_anchors import client, make_assertion  # noqa: F401


def test_anchored_review_then_revalidate_is_auditable(client, monkeypatch):  # noqa: F811
    from bookfactory import independent_audits
    monkeypatch.setattr(independent_audits, "current", lambda *_: True)
    from bookfactory import jobs, literature
    from bookfactory.branches import main_branch
    from bookfactory.providers import now

    project, scene, fact_id = make_assertion(client)
    p, sid, revision = project["id"], scene["id"], scene["revision_id"]
    base = f"/api/v1/projects/{p}"
    entity = client.post(
        base + "/entities", json={"name": "конверт", "kind": "item"}
    ).json()
    docs = {}
    for kind in ("plan", "style"):
        doc = client.post(
            base + "/documents",
            json={"kind": kind, "title": kind, "content": "Для теста"},
        ).json()
        assert client.post(base + f"/documents/{doc['id']}/approve").status_code == 200
        docs[kind] = doc["id"]
    assert (
        client.put(
            base + f"/scenes/{sid}/scope",
            json={
                "plan_id": docs["plan"],
                "at": 1,
                "reading_order": 1,
                "calendar_id": "story",
                "layer": "reality",
            },
        ).status_code
        == 200
    )

    binding = {
        "provider": "fixture",
        "model": "offline",
        "family": "fixture",
        "fallbacks": [],
    }
    legacy_schema = jobs.strict_schema(jobs.Extraction)
    del legacy_schema["$defs"]["Assertion"]["properties"]["source_quote_id"]
    legacy_schema["$defs"]["Assertion"]["required"].remove("source_quote_id")
    routing = {
        "bindings": {"extractor": binding,
                     "continuity_reviewer": {"provider": "fixture", "model": "reviewer-a"},
                     "style_reviewer": {"provider": "fixture", "model": "reviewer-b"}},
        "configuration": {"output_schemas": {"Extraction": legacy_schema}},
        "sequence": ["extractor", "continuity_reviewer", "style_reviewer"],
    }
    with client.factory.begin() as db:
        source = jobs.scene_context(db, p, sid)
        fact = db.get(literature.Fact, fact_id)
        output = {
            k: getattr(fact, k)
            for k in (
                "subject",
                "predicate",
                "value",
                "quote",
                "modality",
                "holder",
                "basis_event_id",
            )
        }
        step = {
            "role": "extractor",
            "status": "succeeded",
            "extractor_input_version": 1,
            "provider": "fixture",
            "model": "offline",
            "actual_model": "extractor",
            "transport": "provider",
            "fallback_index": None,
            "target_revision_id": revision,
            "source_manifest_hash": literature.manifest_hash(source),
            "source_hash": hashlib.sha256(
                jobs.extractor_payload(source, "").encode()
            ).hexdigest(),
            "prompt_sha256": hashlib.sha256(
                (jobs.EDITORIAL_INSTRUCTION + jobs.PROMPTS["extractor"] + "\n").encode()
            ).hexdigest(),
            "schema_sha256": hashlib.sha256(
                json.dumps(legacy_schema, sort_keys=True).encode()
            ).hexdigest(),
            "output": {"facts": [output]},
            "extraction": {"ids": [fact_id], "rejected": []},
        }
        original = jobs.Run(
            id=literature.uid(),
            project_id=p,
            scene_id=sid,
            kind="review",
            body_hash="synthetic",
            status="paused_review",
            stage=3,
            source=source,
            routing=routing,
            instructions="",
            steps=[step],
            created_at=now(),
        )
        db.add(original)
        old_run = original.id

    anchor = {
        "expected_revision_id": revision,
        "fact_id": fact_id,
        "at": 9,
        "calendar_id": "story",
        "layer": "reality",
        "justification": "После передачи",
    }
    assert (
        client.put(
            base + f"/scenes/{sid}/assertion-time-anchor", json=anchor
        ).status_code
        == 200
    )
    assert (
        client.post(
            base + "/timeline",
            json={
                "entity_id": entity["id"],
                "predicate": "holder",
                "value": "Тим",
                "at": 9,
                "layer": "reality",
                "source": "Подтверждено текстом сцены",
            },
        ).status_code
        == 201
    )

    def perform_review(db):
        current_source = jobs.scene_context(db, p, sid)
        run = jobs.Run(
            id=literature.uid(),
            project_id=p,
            scene_id=sid,
            kind="review",
            body_hash="synthetic2",
            status="queued",
            stage=1,
            source=current_source,
            routing=copy.deepcopy(routing),
            instructions="",
            steps=[],
        )
        original = db.get(jobs.Run, old_run)
        old_step = jobs.reusable_extraction(db, original, run)
        assert old_step is not None
        reused = dict(
            old_step,
            status="reused",
            origin_run_id=old_run,
            reused_for_manifest_hash=literature.manifest_hash(current_source),
        )
        assert reused["source_manifest_hash"] == literature.manifest_hash(
            original.source
        )
        common = {
            "status": "succeeded",
            "target_revision_id": revision,
            "source_manifest_hash": literature.manifest_hash(current_source),
        }
        anchor_assessments = [
            {key: anchor[key] for key in ("anchor_id", "anchor_version", "fingerprint", "quote")}
            | {"status": "PASS", "reason": "Факт и время подтверждены в фикстуре"}
            for anchor in current_source.get("accepted_scene_anchor_evidence", [])
        ]
        reports = [
            reused,
            {
                **common,
                "role": "continuity_reviewer",
                "provider": "fixture", "model": "reviewer-a", "actual_model": "reviewer-a", "transport": "provider",
                "output": {
                    "findings": [],
                    "anchor_assessments": anchor_assessments,
                    "plan_compliance": {
                        "status": "PASS",
                        "reason": "Подтверждено",
                        "quote": output["quote"],
                    },
                    "extraction_coverage": {"status": "PASS", "reason": "Подтверждено"},
                },
            },
            {**common, "role": "style_reviewer", "provider": "fixture", "model": "reviewer-b", "actual_model": "reviewer-b", "transport": "provider", "output": {"findings": [], "anchor_assessments": anchor_assessments}},
        ]
        result = literature.final_validate(
            db, p, sid, revision, current_source, reports, run=run
        )
        assert result["status"] == "PASS", result
        from fastapi.encoders import jsonable_encoder
        run.status = "succeeded"
        run.steps = reports + [{"role": "final_validate", "status": "PASS", "output": jsonable_encoder(result)}]
        db.add(run)
        db.flush()
        return result

    with client.factory.begin() as db:
        check = perform_review(db)
        old_head = main_branch(db, p).canon_head_id
    accepted = client.post(
        base + f"/scenes/{sid}/accept",
        json={
            "check_id": check["id"],
            "expected_revision_id": revision,
            "expected_canon_head_id": old_head,
        },
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["accepted_revision_id"] == revision
    with client.factory.begin() as db:
        fresh = perform_review(db)
        assert fresh["status"] == "PASS"
        from bookfactory.book_audits import (
            accepted_anchor_manifest,
            validate_anchor_coverage,
        )

        current = db.get(literature.Scene, sid)
        anchors = accepted_anchor_manifest(db, p, [current])
        assert len(anchors) == 1 and anchors[0]["fact_id"] == fact_id
        assert anchors[0]["at"] == "9"
        assert validate_anchor_coverage(anchors, []) == (
            ["ANCHOR_COVERAGE_INCOMPLETE"],
            False,
        )
        coverage = [
            {
                "anchor_id": anchors[0]["id"],
                "revision_id": revision,
                "quote": output["quote"],
                "status": "PASS",
                "reason": "Подтверждено",
            }
        ]
        assert validate_anchor_coverage(anchors, coverage) == ([], False)
    from bookfactory.book_audits import (
        BookAudit,
        build_book_manifest,
        complete_book_audit,
    )

    with client.factory.begin() as db:
        manifest = build_book_manifest(db, p, scene["book_id"])
        assert manifest["assertion_time_anchors"][0]["at"] == "9"

        def audit(coverage_value):
            item = BookAudit(
                id=literature.uid(),
                project_id=p,
                book_id=scene["book_id"],
                status="running",
                fence=1,
                binding={"provider": "fixture", "model": "offline"},
                verification_binding={"independent_review_method": "blind-source-only-v1", "provider": "fixture", "model": "second"},
                manifest=manifest,
                manifest_sha256=literature.manifest_hash(manifest),
            )
            db.add(item)
            db.flush()
            report = {
                "summary": "Синтетический тест",
                "findings": [],
                "anchor_coverage": coverage_value,
                "chapter_coverage": {"status": "PASS", "reason": "Проверено"},
                "series_coverage": {"status": "PASS", "reason": "Проверено"},
                "method": "complete_text", "calls": [{"model": "first"}],
            }
            result = complete_book_audit(db, item.id, 1, report=report)
            if result["status"] == "queued":
                item.status, item.fence = "running", 2
                report["calls"] = [{"model": "second"}]
                result = complete_book_audit(db, item.id, 2, report=report)
            return result

        assert audit([])["status"] == "INCONCLUSIVE"
        assert audit(coverage)["status"] == "PASS"
