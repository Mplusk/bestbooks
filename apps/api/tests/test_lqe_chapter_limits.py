"""Synthetic manuscripts, no external transport."""

from types import SimpleNamespace

import pytest
from test_literature import client, make_scene  # noqa: F401

from bookfactory import branches, campaigns, lqe_edits
from bookfactory import literature as lit
from bookfactory.lqe_chapter_limits import measure


def prepare(client):  # noqa: F811
    p, b, first = make_scene(client)
    path = f"/api/v1/projects/{p['id']}/books/{b['id']}"
    second = client.post(
        path + "/scenes", json={"title": "Ещё", "text": "раз два три четыре"}
    ).json()
    with client.factory() as db:
        chapter = campaigns.Chapter(project_id=p["id"], book_id=b["id"], title="Лес")
        db.add(chapter)
        db.flush()
        for s in [first, second]:
            db.add(campaigns.ChapterScene(chapter_id=chapter.id, scene_id=s["id"]))
        branches.main_branch(db, p["id"])
        db.commit()
    return SimpleNamespace(
        project_id=p["id"],
        scene_id=first["id"],
        kind="write",
        source={"scene_revision_id": first["revision_id"], "protected": []},
        routing={
            "configuration": {
                "policies": {"values": {"repair_rounds": 1, "lqe_step_percent": 100}}
            }
        },
    ), second


def test_preview_and_recheck_after_other_scene_spends_round(client):  # noqa: F811
    run, second = prepare(client)
    with client.factory() as db:
        preview = measure(db, run, "Кот")
        assert preview["step_percent"] == preview["cumulative_percent"] == 20
        assert preview["rounds"] == 1 and not preview["reasons"]
        lit.save_ai_draft(
            db,
            run.project_id,
            second["id"],
            second["revision_id"],
            "раз два три пять",
            "fake",
        )
        db.flush()
        record = {"output": {"edits": [{"original": "Ёж", "replacement": "Кот"}]}}
        report = lqe_edits.stage(db, run, record, [{"quote": "Ёж", "message": "Имя"}])
        assert report["status"] == "REVIEW"
        assert report["chapter_limits"]["rounds"] == 2
        run.source["scene_revision_id"] = lit.save_ai_draft(
            db,
            run.project_id,
            run.scene_id,
            run.source["scene_revision_id"],
            "Кот",
            "fake",
        )
        db.flush()
        final = measure(db, run)
        assert final["rounds"] == 2 and len(final["reasons"]) == 2
        assert final["step_percent"] == 20 and final["cumulative_percent"] == 40


def test_author_comparison_counts_words_but_no_auto_round_and_wrong_branch_fails(
    client,  # noqa: F811
):
    run, second = prepare(client)
    with client.factory() as db:
        lit.save_ai_draft(
            db,
            run.project_id,
            second["id"],
            second["revision_id"],
            "раз два три пять",
            "fake",
            revision_source="reviewed_edit",
        )
        db.flush()
        result = measure(db, run, "Кот")
        assert result["rounds"] == 1 and result["cumulative_percent"] == 40
        branch = branches.Branch(project_id=run.project_id, title="Ветка")
        db.add(branch)
        db.flush()
        run.source["branch_id"] = branch.id
        with pytest.raises(ValueError, match="версии всех сцен"):
            measure(db, run, "Кот")
