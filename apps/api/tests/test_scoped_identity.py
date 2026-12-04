"""Synthetic author disambiguation, fresh extraction, review and acceptance."""

import pytest
from test_extraction_decisions import fixture, preflight  # noqa: F401

from bookfactory import jobs, literature
from bookfactory.branches import main_branch


@pytest.mark.parametrize(
    "case", ["ok", "missing_review", "changed_value", "missing_fact"]
)
def test_quote_local_identity(fixture, case):  # noqa: F811
    client, factory, p, scene, actor, _, _, _ = fixture
    sid, rev, quote = scene["id"], scene["revision_id"], scene["text"]
    base = f"/api/v1/projects/{p}"
    for kind in ("style", "plan"):
        doc = client.post(
            base + "/documents", json={"kind": kind, "title": kind, "content": "Тест"}
        ).json()
        assert client.post(base + f"/documents/{doc['id']}/approve").status_code == 200
    assert (
        client.put(
            base + f"/scenes/{sid}/scope",
            json={
                "plan_id": doc["id"],
                "at": 1,
                "reading_order": 1,
                "layer": "reality",
            },
        ).status_code
        == 200
    )
    raw = {
        "subject": "почтальон",
        "predicate": "scene_occurrence",
        "value": quote,
        "quote": quote,
        "modality": "narrated_observation",
        "holder": None,
        "basis_event_id": None,
    }

    def extraction(db, facts):
        source = jobs.scene_context(db, p, sid)
        common = {
            "status": "succeeded",
            "target_revision_id": rev,
            "source_manifest_hash": literature.manifest_hash(source),
        }
        evidence = literature.save_ai_extractions(db, p, sid, rev, facts)
        step = dict(
            **common, role="extractor", output={"facts": facts}, extraction=evidence
        )
        run = jobs.Run(
            id=literature.uid(),
            project_id=p,
            scene_id=sid,
            kind="review",
            body_hash="fixture",
            status="paused_review",
            stage=3,
            source=source,
            routing={},
            instructions="",
            steps=[step],
        )
        db.add(run)
        return run, common

    with factory.begin() as db:
        original, _ = extraction(db, [raw])
        fid = original.steps[0]["extraction"]["ids"][0]
        path = base + f"/scenes/{sid}/extractions/{original.id}/{fid}/decisions"
    response = client.post(
        path,
        json={
            **preflight(client, path),
            "kind": "resolve_entity",
            "reason": "Тим назван",
            "target": "subject",
            "entity_id": actor,
        },
    )
    assert response.status_code == 201, response.text
    decision = response.json()["id"]
    with factory.begin() as db:
        updated = dict(raw, subject="Тим")
        if case == "changed_value":
            updated["value"] = "другое"
        run, common = extraction(db, [] if case == "missing_fact" else [updated])
        assert run.source["identity_hints"][0]["name"] == "Тим"
        review = {
            "findings": [],
            "occurrence_assessments": []
            if case == "missing_fact"
            else [
                {
                    "subject": "Тим",
                    "quote": quote,
                    "status": "PASS",
                    "actor_reason": "Назван",
                    "scope_reason": "Утренние дела",
                }
            ],
            "decision_assessments": [
                {
                    "decision_id": decision,
                    "quote": quote,
                    "status": "PASS",
                    "reason": "Имя совпадает",
                    "atom_assessments": [],
                }
            ],
        }
        steps = [
            *run.steps,
            dict(
                **common,
                role="continuity_reviewer",
                output=dict(
                    review,
                    plan_compliance={
                        "status": "PASS",
                        "reason": "План выполнен",
                        "quote": quote,
                    },
                    extraction_coverage={"status": "PASS", "reason": "Проверено"},
                ),
            ),
            dict(
                **common,
                role="style_reviewer",
                output=dict(review, decision_assessments=[])
                if case == "missing_review"
                else review,
            ),
        ]
        # Fabricated provider records for the in-process provenance test.
        for item, name in zip(steps, ("extractor", "reviewer-a", "reviewer-b"), strict=True):
            item.update(provider="fixture", model=name, actual_model=name, transport="provider")
        run.routing = {"bindings": {item["role"]: {"provider": item["provider"], "model": item["model"]} for item in steps}}
        result = literature.final_validate(db, p, sid, rev, run.source, steps, run=run)
        assert result["status"] == ("PASS" if case == "ok" else "INCONCLUSIVE"), result
        from fastapi.encoders import jsonable_encoder
        run.steps = steps + [{"role": "final_validate", "status": result["status"], "output": jsonable_encoder(result)}]
        head = main_branch(db, p).canon_head_id
    response = client.post(
        base + f"/scenes/{sid}/accept",
        json={
            "check_id": result["id"],
            "expected_revision_id": rev,
            "expected_canon_head_id": head,
        },
    )
    assert response.status_code == (200 if case == "ok" else 409), response.text
    if case == "ok":
        link = result["coverage"]["identity_links"][0]
        assert link["decision_ids"] == [decision] and link["original_fact_id"] == fid
        with factory() as db:
            assert db.get(literature.Fact, fid).status == "proposal"
            accepted = db.get(literature.Fact, link["fact_id"])
            assert (accepted.subject, accepted.status) == ("Тим", "accepted")
        _archive_identity(client, p, decision)


def _archive_identity(client, project, original_id):
    import hashlib
    import io
    import json
    import zipfile

    from bookfactory import archive_full

    for generation in range(2):
        archive = client.get(f"/api/v1/projects/{project}/archive-export")
        assert archive.status_code == 200, archive.text
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
            data = json.loads(z.read("project.json"))
            manifest = json.loads(z.read("manifest.json"))
        decision = data["archived_decisions"][0]
        assert decision["provenance"]["decision"]["id"] == original_id
        assert (decision["id"] == original_id) == (generation == 0)
        commit = data["canon_commits"][0]
        coverage = next(
            r["coverage"]
            for r in data["validations"]
            if r["id"] == commit["validation_id"]
        )
        link = coverage["identity_links"][0]
        assert link["decision_ids"] == [decision["id"]]
        assert link["original_fact_id"] == decision["fact_id"]
        assert link["fact_id"] in commit["fact_ids"]
        assert coverage["scene_occurrences"][0]["actor_id"] in {
            e["id"] for e in data["entities"]
        }
        restored = client.post(
            "/api/v1/archives/import", files={"file": ("book.zip", archive.content)}
        )
        assert restored.status_code == 201, restored.text
        assert (
            restored.json()["restored_unverified"]
            and restored.json()["content_hash_verified"]
        )
        project = restored.json()["id"]

    for obj, key, bad in [
        (coverage, "identity_links", []),
        (coverage, "scene_occurrences", []),
        (decision["provenance"]["local_identity"], "entity_id", "absent"),
        (coverage["decision_reviews"], "style_reviewer", []),
        (link, "fact_id", decision["fact_id"]),
        (data, "archived_decisions", []),
    ]:
        before = obj[key]
        obj[key] = bad
        payload = json.dumps(data).encode()
        manifest["sha256"] = hashlib.sha256(payload).hexdigest()
        manifest["content_sha256"] = archive_full.content_hash(
            archive_full.Archive.model_validate(data)
        )
        altered = io.BytesIO()
        with zipfile.ZipFile(altered, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("project.json", payload)
            z.writestr("manifest.json", json.dumps(manifest))
        invalid = client.post(
            "/api/v1/archives/import", files={"file": ("bad.zip", altered.getvalue())}
        )
        assert invalid.status_code == 422, invalid.text
        obj[key] = before
