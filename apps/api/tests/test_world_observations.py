"""Synthetic reviewer responses, real application validation and transactional HTTP writes."""

import pytest
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from test_assertion_anchors import client, make_assertion  # noqa: F401

from bookfactory import (
    assertion_anchors,
    jobs,
    literature as lit,
    semantic,
    world_observations,
)


@pytest.fixture
def case(client, request):  # noqa: F811
    client.app.include_router(world_observations.router, prefix="/api/v1")
    project, scene, _ = make_assertion(client)
    p, s, r = project["id"], scene["id"], scene["revision_id"]
    base = f"/api/v1/projects/{p}"
    for name, kind in [("конверт", "item"), ("Тим", "character"), ("почта", "place")]:
        assert (
            client.post(base + "/entities", json=dict(name=name, kind=kind)).status_code
            == 201
        )
    assert (
        client.put(
            base + f"/scenes/{s}/scope", json=dict(at=9, reading_order=2)
        ).status_code
        == 200
    )
    with client.factory.begin() as db:
        if getattr(request, "param", None):
            entity = db.scalar(
                select(semantic.Entity).where(semantic.Entity.name == "конверт")
            )
            semantic.stage_event(
                p,
                semantic.WorldBody(
                    entity_id=entity.id,
                    predicate="holder",
                    value=request.param,
                    at=1,
                    layer="reality",
                    source="Прошлая сцена",
                ),
                db,
            )
            db.flush()
        source = jobs.scene_context(db, p, s)
        first, second = "Сначала конверт лежал.", "Потом Тим взял письмо."

        def fact(subject, predicate, value, quote, modality="narrated_observation"):
            return dict(
                subject=subject,
                predicate=predicate,
                value=value,
                quote=quote,
                modality=modality,
                holder=None,
                basis_event_id=None,
            )

        facts = [
            fact("конверт", "holder", "Тим", second),
            fact("Тим", "scene_occurrence", second, second),
            fact("почта", "decorative_detail", "конверт лежал", first),
            fact("Тим", "status", "ответил", second, "dialogue"),
        ]
        evidence = lit.save_ai_extractions(db, p, s, r, facts)
        common = dict(
            status="succeeded",
            target_revision_id=r,
            source_manifest_hash=lit.manifest_hash(source),
            model="fixture",
            provider="fixture",
        )
        steps = [
            dict(
                **common, role="extractor", output={"facts": facts}, extraction=evidence
            )
        ]
        for role in ("continuity_reviewer", "style_reviewer"):
            output = dict(
                findings=[],
                summary="Проверено",
                occurrence_assessments=[
                    dict(
                        subject="Тим",
                        quote=second,
                        status="PASS",
                        actor_reason="Имя",
                        scope_reason="Разово",
                    )
                ],
            )
            if role == "continuity_reviewer":
                output.update(
                    plan_compliance=dict(status="PASS", reason="По плану", quote=first),
                    extraction_coverage=dict(status="PASS", reason="Полно"),
                    creative_details=[
                        dict(status="PASS", reason="Деталь", quote=first)
                    ],
                )
            steps.append(
                dict(
                    **common,
                    role=role,
                    output=output,
                    validation_id=lit.save_ai_review(db, p, s, r, role, output),
                )
            )
        report = lit.final_validate(db, p, s, r, source, steps)
        steps.append(
            dict(
                role="final_validate",
                status=report["status"],
                output=jsonable_encoder(report),
            )
        )
        run = jobs.Run(
            id=lit.uid(),
            project_id=p,
            scene_id=s,
            kind="review",
            body_hash="fixture",
            status="paused_review",
            stage=3,
            source=source,
            routing={},
            steps=steps,
        )
        db.add(run)
        path = base + f"/scenes/{s}/reviews/{run.id}/world-observations"
    response = client.get(path)
    assert response.status_code == 200, response.text
    view = response.json()
    mode = {"Тим": "anchor", "Соня": "transition"}.get(
        getattr(request, "param", None), "event"
    )
    # A different claim sharing the disputed quote stays blocked until re-review.
    other = None if mode == "transition" else "anchor"
    assert [x["mode"] for x in view["rows"]] == [mode, other, "anchor", None]
    rows = [
        dict(
            fact_id=x["fact_id"],
            entity_id=x["entities"][0]["id"],
            quote=x["quote"],
            at="9007199254740993",
            reason="Проверено по хронологии",
            mode=x["mode"] or "event",
        )
        for x in view["rows"]
    ]
    return (
        client,
        path,
        dict(expected_revision_id=r, snapshot=view["snapshot"], rows=rows),
    )


def test_explicit_observations_only(case):
    c, path, body = case
    body["rows"].pop()
    result = c.post(path, json=body)
    assert result.status_code == 201, result.text
    assert result.json() == dict(registered=3, anchors=3, events=1)
    with c.factory() as db:
        event = db.scalars(select(semantic.WorldEvent)).one()
        assert event.at == 9007199254740993 and event.predicate == "holder"
        assert (
            body["rows"][0]["quote"] in event.source
            and body["snapshot"] in event.source
        )
        assert len(db.scalars(select(assertion_anchors.AssertionTimeAnchor)).all()) == 3
        assert all(
            db.get(lit.Fact, r["fact_id"]).status == "proposal" for r in body["rows"]
        )
    assert c.post(path, json=body).status_code == 409


@pytest.mark.parametrize("case", ["Тим", "Соня"], indirect=True)
def test_existing_holder_requires_exact_confirmation_or_unchanged_anchor(case):
    c, path, body = case
    body["rows"] = body["rows"][:1]
    row = body["rows"][0]
    previous = c.get(path).json()["rows"][0]["previous"]
    transition = previous["value"] != "Тим"
    if transition:
        assert c.post(path, json=body).status_code == 409
        row["mode"] = "anchor"
        assert c.post(path, json=body).status_code == 409
        row.update(mode="transition", expected_prior=previous, confirm_transition=True)
    else:
        row["mode"] = "transition"
        assert c.post(path, json=body).status_code == 409
        row["mode"] = "anchor"
    result = c.post(path, json=body)
    assert result.status_code == 201, result.text
    assert result.json()["events"] == int(transition)
    with c.factory() as db:
        events = db.scalars(
            select(semantic.WorldEvent).order_by(semantic.WorldEvent.at)
        ).all()
        assert len(events) == 1 + int(transition)
        assert (
            events[0].id == previous["reference"]
            and events[0].value == previous["value"]
        )
        if transition:
            assert events[0].id in events[1].source


@pytest.mark.parametrize(
    "change",
    [
        "wrong_entity",
        "quote",
        "event",
        "duplicate",
        "speech",
        "snapshot",
        "revision",
        "stale_world",
        "incomplete",
    ],
)
def test_rollback_and_stale_guard(case, change):
    c, path, body = case
    rows = body["rows"]
    if change != "speech":
        rows.pop()
    if change == "wrong_entity":
        rows[1]["entity_id"] = rows[0]["entity_id"]
    elif change == "quote":
        rows[1]["quote"] = "Другая цитата"
    elif change == "event":
        rows[1]["mode"] = "event"
    elif change == "duplicate":
        rows.append(rows[0])
    elif change == "snapshot":
        body["snapshot"] = "0" * 64
    elif change == "revision":
        body["expected_revision_id"] = "wrong"
    elif change == "stale_world":
        c.post(
            path.split("/scenes/")[0] + "/entities",
            json=dict(name="Двор", kind="place"),
        )
    elif change == "incomplete":
        with c.factory.begin() as db:
            run = db.scalars(select(jobs.Run)).one()
            run.steps = [s for s in run.steps if s["role"] != "style_reviewer"]
    assert c.post(path, json=body).status_code == 409
    with c.factory() as db:
        assert not db.scalar(select(semantic.WorldEvent))
        assert not db.scalar(select(assertion_anchors.AssertionTimeAnchor))
