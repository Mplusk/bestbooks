"""Synthetic narrative observations. No external calls or private texts."""

import pytest
from test_assertion_anchors import client  # noqa: F401
from bookfactory import jobs, literature
from bookfactory.branches import main_branch


@pytest.mark.parametrize(
    "case,expected",
    [
        ("ordinary", "PASS"),
        ("missing", "INCONCLUSIVE"),
        ("duplicate", "INCONCLUSIVE"),
        ("conflict", "FAIL"),
        ("uncertain", "INCONCLUSIVE"),
        ("invented", "INCONCLUSIVE"),
        ("unclassified", "INCONCLUSIVE"),
        ("state", "INCONCLUSIVE"),
        ("wrong_actor", "INCONCLUSIVE"),
        ("dead", "INCONCLUSIVE"),
        ("span_missing", "FAIL"),
        ("span_incomplete", "INCONCLUSIVE"),
        ("span_pass", "PASS"),
    ],
)
def test_occurrence_requires_both_reviews_and_never_grants_state(
    client, case, expected
):  # noqa: F811
    p = client.post("/api/v1/projects", json={"title": "Тест"}).json()["id"]
    base = f"/api/v1/projects/{p}"
    book = client.post(base + "/books", json={"title": "Книга"}).json()["id"]
    quote = "Лев разбирал старые открытки."
    scene = client.post(
        base + f"/books/{book}/scenes", json={"title": "Утро", "text": quote}
    ).json()
    sid, rev = scene["id"], scene["revision_id"]
    actor = client.post(
        base + "/entities", json={"kind": "character", "name": "Лев"}
    ).json()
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
    with client.factory.begin() as db:
        if case == "dead":
            db.add(
                literature.Fact(
                    project_id=p,
                    subject="Лев",
                    predicate="status",
                    value="dead",
                    status="accepted",
                )
            )
            db.flush()
        source = jobs.scene_context(db, p, sid)
        predicate = {"state": "holder", "unclassified": "unclassified"}.get(
            case, "scene_occurrence"
        )
        raw = dict(
            subject="Лев",
            predicate=predicate,
            value="Владелец" if case == "invented" else quote,
            quote=quote,
            modality="narrated_observation",
            holder=None,
            basis_event_id=None,
        )
        evidence = literature.save_ai_extractions(db, p, sid, rev, [raw])
        common = dict(
            status="succeeded",
            target_revision_id=rev,
            source_manifest_hash=literature.manifest_hash(source),
        )
        assessment = dict(
            subject="Лев",
            quote=quote,
            status="PASS",
            actor_reason="Лев назван",
            scope_reason="Бытовое действие без передачи открыток",
        )
        second = {
            "missing": [],
            "duplicate": [assessment, assessment],
            "conflict": [dict(assessment, status="FAIL")],
            "uncertain": [dict(assessment, status="INCONCLUSIVE")],
            "wrong_actor": [dict(assessment, subject="Иван")],
        }.get(case, [assessment])
        steps = [
            dict(
                **common, role="extractor", output={"facts": [raw]}, extraction=evidence
            ),
            dict(
                **common,
                role="continuity_reviewer",
                output=dict(
                    findings=[],
                    occurrence_assessments=[assessment]
                    if predicate == "scene_occurrence"
                    else [],
                    plan_compliance=dict(
                        status="PASS", reason="План выполнен", quote=quote
                    ),
                    extraction_coverage=dict(status="PASS", reason="Проверено"),
                ),
            ),
            dict(
                **common,
                role="style_reviewer",
                output=dict(
                    findings=[],
                    occurrence_assessments=second
                    if predicate == "scene_occurrence"
                    else [],
                ),
            ),
        ]
        # Fabricated provider records exercise acceptance/provenance logic;
        # no external service is contacted in this fixture.
        for item, name in zip(steps, ("extractor", "reviewer-a", "reviewer-b"), strict=True):
            item.update(provider="fixture", model=name, actual_model=name, transport="provider")
        run = jobs.Run(id=literature.uid(), project_id=p, scene_id=sid, kind="review", body_hash="synthetic",
                       status="succeeded", source=source, instructions="", steps=[], routing={"bindings": {
                           item["role"]: {"provider": item["provider"], "model": item["model"]} for item in steps}})
        if case in {"span_missing", "span_incomplete", "span_pass"}:
            from bookfactory import fact_span_coverage
            run.routing["extraction_span_method"] = fact_span_coverage.METHOD
            for step in steps[1:]:
                step["extraction_span_method"] = fact_span_coverage.METHOD
                step["extraction_span_manifest"] = fact_span_coverage.manifest(quote)
                row = {"span_id": "S1", "status": "NO_SIGNIFICANT_FACTS", "reason": "Фикстура",
                       "extracted_quotes": [], "omissions": []}
                if case == "span_missing" and step["role"] == "continuity_reviewer":
                    row.update(status="MISSING", omissions=[{"quote": quote,
                        "description": "Пропущено значимое событие", "suggestion": "Сохранить событие"}])
                step["output"]["extraction_span_assessments"] = [] if (
                    case == "span_incomplete" and step["role"] == "style_reviewer") else [row]
        db.add(run)
        result = literature.final_validate(db, p, sid, rev, source, steps, run)
        from fastapi.encoders import jsonable_encoder
        run.steps = steps + [{"role": "final_validate", "status": result["status"], "output": jsonable_encoder(result)}]
        assert result["status"] == expected, result
        if case == "span_missing":
            assert any(issue.get("category") == "EXTRACTION_OMISSION" and issue.get("quote") == quote
                       for issue in result["issues"])
        if case == "span_incomplete":
            assert "style_reviewer_extraction_span_coverage" in result["coverage"]["not_run"]
        if case == "span_pass":
            import copy
            from fastapi import HTTPException
            report = db.get(literature.Validation, result["id"])
            clean_steps = copy.deepcopy(run.steps)
            damaged_steps = copy.deepcopy(clean_steps)
            damaged_steps[1]["extraction_span_manifest"] = "0" * 64
            run.steps = damaged_steps
            with pytest.raises(HTTPException):
                literature.require_current_scene_review_method(db, p, sid, report)
            run.steps = clean_steps
        if case in {"missing", "conflict"}:
            reason = (
                "style_reviewer_occurrence_evidence"
                if case == "missing"
                else "occurrence_review_failed"
            )
            assert {
                "fact_id": evidence["ids"][0],
                "subject": "Лев",
                "predicate": "scene_occurrence",
                "quote": quote,
                "reason": reason,
            } in result["coverage"]["blocked_facts"]
            if case == "conflict":
                assert any(issue.get("category") == "OCCURRENCE_SCOPE"
                           for issue in result["issues"])
        head = main_branch(db, p).canon_head_id
    response = client.post(
        base + f"/scenes/{sid}/accept",
        json=dict(
            check_id=result["id"], expected_revision_id=rev, expected_canon_head_id=head
        ),
    )
    assert response.status_code == (200 if expected == "PASS" else 409), response.text
    if expected == "PASS":
        assert result["coverage"]["scene_occurrences"][0]["actor_id"] == actor["id"]
        with client.factory() as db:
            fact = db.get(literature.Fact, evidence["ids"][0])
            assert (fact.status, fact.predicate, fact.value) == (
                "accepted",
                "scene_occurrence",
                quote,
            )
