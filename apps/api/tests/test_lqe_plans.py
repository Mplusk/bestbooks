"""Synthetic blocked edits through normal private HTTP routes. No model calls."""

import pytest
from test_literature import client  # noqa: F401
from test_lqe_chapter_limits import prepare

from bookfactory import jobs, lqe_edits, lqe_history
from bookfactory import literature as lit


def blocked(client):  # noqa: F811
    from bookfactory.lqe_plans import router

    client.app.include_router(router, prefix="/api/v1")
    source, second = prepare(client)
    source.routing["configuration"]["policies"]["values"]["lqe_step_percent"] = 10
    with client.factory() as db:
        record = {
            "role": "editor",
            "output": {"edits": [{"original": "Ёж", "replacement": "Кот"}]},
        }
        report = lqe_edits.stage(
            db, source, record, [{"quote": "Ёж", "message": "Имя героя"}]
        )
        assert report["status"] == "REVIEW"
        row = jobs.Run(
            **vars(source), body_hash="a" * 64, status="paused_review", steps=[record]
        )
        db.add(row)
        db.commit()
        chapter = report["chapter_limits"]["chapter_id"]
        return (
            f"/api/v1/projects/{source.project_id}/chapters/{chapter}/revision-plans",
            row.id,
            second,
        )


@pytest.mark.parametrize("action", ["approve_plan", "reject_plan"])
def test_specific_decision_never_promotes_or_bypasses_limits(client, action):  # noqa: F811
    path, rid, _ = blocked(client)
    (item,) = client.get(path).json()
    assert item["current"] and not item["decision"]
    assert item["rounds"][0]["targets"] == ["Имя героя"]
    assert item["rounds"][0]["edits"][0]["replacement"] == "Кот"
    body = {
        "snapshot": item["snapshot"],
        "action": action,
        "reason": "Сверить имя с предыдущей главой",
    }
    url = path + "/" + rid
    assert client.post(url, json={**body, "reason": " "}).status_code == 422
    assert client.post(url, json={**body, "snapshot": "0" * 64}).status_code == 409
    assert client.post(url, json=body).status_code == 200
    assert client.post(url, json=body).status_code == 409
    assert client.get(path).json()[0]["decision"]["action"] == action
    with client.factory() as db:
        row = db.get(jobs.Run, rid)
        assert row.status == "paused_review"
        assert row.steps[0]["regression"]["status"] == "REVIEW"
        assert (
            db.get(lit.Scene, row.scene_id).revision_id
            == item["expected"][row.scene_id]
        )
        assert lqe_history.decisions(db, rid)[0]["result_id"] is None


def test_other_scene_change_invalidates_whole_plan(client):  # noqa: F811
    path, rid, second = blocked(client)
    (item,) = client.get(path).json()
    with client.factory() as db:
        lit.save_ai_draft(
            db,
            item["project"],
            second["id"],
            second["revision_id"],
            "Новая версия",
            "fake",
        )
        db.commit()
    assert not client.get(path).json()[0]["current"]
    assert (
        client.post(
            path + "/" + rid,
            json={
                "snapshot": item["snapshot"],
                "action": "approve_plan",
                "reason": "Проверено",
            },
        ).status_code
        == 409
    )


def test_critic_rejection_cannot_be_approved_as_plan(client):  # noqa: F811
    path, rid, _ = blocked(client)
    with client.factory() as db:
        row = db.get(jobs.Run, rid)
        row.steps = [
            *row.steps,
            {"role": "regression_previous", "regression": row.steps[0]["regression"]},
        ]
        db.commit()
    assert client.get(path).json() == []
