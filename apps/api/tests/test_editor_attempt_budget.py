"""Synthetic, persisted history only; never calls an external provider."""

from bookfactory import jobs, literature, lqe_edits
from bookfactory.scene_editor_resume import NEXT_METHOD
from test_literature import client, make_scene  # noqa: F401


QUOTE = "Тим осторожно поднял старый конверт с деревянной скамейки возле калитки"


def review(quote=QUOTE, category="style", revision="revision"):
    return {"role": "style_reviewer", "status": "succeeded", "revision_id": revision,
            "output": {"findings": [{"severity": "major", "quote": quote, "category": category,
                                       "message": "Проверить", "suggestion": "Уточнить"}]}}


def editor(quote=QUOTE, category="style", stage=1):
    return {"role": "editor", "status": "succeeded", "stage_index": stage,
            "target_revision_id": "revision", "target_quotes": [quote], "target_categories": [category]}


def create_run(db, project, scene, *, steps, status="succeeded", stage=0, sequence=None):
    run = jobs.Run(id=literature.uid(), project_id=project, scene_id=scene, kind="write", body_hash="x",
                   source={"scene_revision_id": "revision"}, routing={"sequence": sequence or ["style_reviewer"]},
                   status=status, stage=stage, steps=steps)
    db.add(run)
    db.flush()
    return run


def test_guarded_second_cycle_stops_before_a_third_edit():
    active = jobs.Run(routing={"editor_next_cycle_method": NEXT_METHOD}, steps=[editor()])
    assert lqe_edits.repair_limit_reason(active) is None
    active.steps = [editor(), editor(stage=15)]
    assert "для сцены: 2" in lqe_edits.repair_limit_reason(active)
    active.routing = {}
    assert lqe_edits.repair_limit_reason(active) is None


def test_three_attempts_across_runs_are_counted_once_per_stage(client):  # noqa: F811
    project, book, scene = make_scene(client)
    with client.factory.begin() as db:
        create_run(db, project["id"], scene["id"], steps=[review(), editor(), editor(stage=1)])
        create_run(db, project["id"], scene["id"], steps=[review(), editor()])
        active = create_run(db, project["id"], scene["id"], steps=[review()], status="queued")
        assert lqe_edits.cross_run_repair_reason(db, active) is None  # duplicate stage counts once
        active.steps = [review(), editor(stage=2), review()]
        db.flush()
        assert "трёх попыток" in lqe_edits.cross_run_repair_reason(db, active)


def test_different_scene_category_or_distant_quote_does_not_count(client):  # noqa: F811
    project, book, scene = make_scene(client)
    other = client.post("/api/v1/projects/" + project["id"] + "/books/" + book["id"] + "/scenes",
                        json={"title": "Другая", "text": "Текст"}).json()
    with client.factory.begin() as db:
        for _ in range(3):
            create_run(db, project["id"], other["id"], steps=[review(), editor()])
            create_run(db, project["id"], scene["id"], steps=[review(category="plot"), editor(category="plot")])
        active = create_run(db, project["id"], scene["id"], steps=[review()], status="queued")
        assert lqe_edits.cross_run_repair_reason(db, active) is None
        active.steps = [review("Совсем другой абзац с цветами и дорогой")]
        db.flush()
        assert lqe_edits.cross_run_repair_reason(db, active) is None


def test_near_quote_is_capped_but_changed_negation_is_not_conflated(client):  # noqa: F811
    project, _, scene = make_scene(client)
    with client.factory.begin() as db:
        for _ in range(3):
            create_run(db, project["id"], scene["id"], steps=[review(), editor()])
        active = create_run(db, project["id"], scene["id"],
            steps=[review(QUOTE.replace("старый", "старинный"))], status="queued")
        assert "трёх попыток" in lqe_edits.cross_run_repair_reason(db, active)
        active.steps = [review(QUOTE.replace("осторожно", "неосторожно"))]
        db.flush()
        assert lqe_edits.cross_run_repair_reason(db, active) is None


def test_shortened_overlapping_quote_is_capped_but_short_phrases_are_not(client):  # noqa: F811
    project, _, scene = make_scene(client)
    with client.factory.begin() as db:
        for _ in range(3):
            create_run(db, project["id"], scene["id"], steps=[review(), editor()])
        active = create_run(db, project["id"], scene["id"],
            steps=[review("поднял старый конверт с деревянной скамейки")], status="queued")
        assert "трёх попыток" in lqe_edits.cross_run_repair_reason(db, active)
        active.steps = [review("старый конверт")]
        db.flush()
        assert lqe_edits.cross_run_repair_reason(db, active) is None


def test_unknown_editor_outcome_blocks_possible_repeat_and_unattributable_history(client):  # noqa: F811
    project, _, scene = make_scene(client)
    with client.factory.begin() as db:
        old = create_run(db, project["id"], scene["id"], steps=[review()], status="unknown_remote_outcome",
                         stage=1, sequence=["style_reviewer", "editor"])
        active = create_run(db, project["id"], scene["id"], steps=[review()], status="queued")
        assert "неизвестен" in lqe_edits.cross_run_repair_reason(db, active)
        active.steps = [review("Совсем другой абзац с цветами и дорогой")]
        db.flush()
        assert lqe_edits.cross_run_repair_reason(db, active) is None
        old.steps = []
        db.flush()
        assert "неизвестен" in lqe_edits.cross_run_repair_reason(db, active)


def test_cancelled_unknown_editor_attempt_still_blocks_retry(client):  # noqa: F811
    project, _, scene = make_scene(client)
    with client.factory.begin() as db:
        interrupted = {**editor(), "status": "failed", "error": "unknown_remote_outcome"}
        create_run(db, project["id"], scene["id"], steps=[review(), interrupted], status="cancelled")
        active = create_run(db, project["id"], scene["id"], steps=[review()], status="queued")
        assert "неизвестен" in lqe_edits.cross_run_repair_reason(db, active)


def test_unknown_outcome_stops_before_provider_call(client, monkeypatch):  # noqa: F811
    import pytest
    project, _, scene = make_scene(client)
    with client.factory.begin() as db:
        create_run(db, project["id"], scene["id"], steps=[review()], status="unknown_remote_outcome",
                   stage=1, sequence=["style_reviewer", "editor"])
        active = create_run(db, project["id"], scene["id"], steps=[review()], status="queued", sequence=["editor"])
        run_id = active.id
    monkeypatch.setattr(jobs, "SessionLocal", client.factory)
    monkeypatch.setattr(jobs, "get_binding", lambda *_: pytest.fail("Provider must not be called"))
    jobs.execute.run(run_id)
    with client.factory() as db:
        stopped = db.get(jobs.Run, run_id)
        assert stopped.status == "paused_review" and "неизвестен" in stopped.error


def test_legacy_failed_editor_targets_are_reconstructed(client):  # noqa: F811
    project, _, scene = make_scene(client)
    with client.factory.begin() as db:
        for _ in range(3):
            create_run(db, project["id"], scene["id"], steps=[review(), {
                "role": "editor", "status": "failed", "stage_index": 1, "target_revision_id": "revision"}])
        active = create_run(db, project["id"], scene["id"], steps=[review()], status="queued")
        assert "трёх попыток" in lqe_edits.cross_run_repair_reason(db, active)


def test_history_and_matching_work_are_bounded_fail_closed(client, monkeypatch):  # noqa: F811
    project, _, scene = make_scene(client)
    with client.factory.begin() as db:
        create_run(db, project["id"], scene["id"], steps=[review(), editor()])
        active = create_run(db, project["id"], scene["id"], steps=[review()], status="queued")
        monkeypatch.setattr(lqe_edits, "MAX_PRIOR_EDITOR_RUNS", 1)
        assert "Слишком много" in lqe_edits.cross_run_repair_reason(db, active)
        monkeypatch.setattr(lqe_edits, "MAX_PRIOR_EDITOR_RUNS", 200)
        monkeypatch.setattr(lqe_edits, "MAX_TARGET_COMPARISONS", 0)
        assert "Слишком много" in lqe_edits.cross_run_repair_reason(db, active)
        many = review()
        many["output"]["findings"] *= 41
        active.steps = [many]
        assert "Слишком много данных" in lqe_edits.cross_run_repair_reason(db, active)


def test_corrupt_target_metadata_cannot_be_silently_reconstructed(client):  # noqa: F811
    project, _, scene = make_scene(client)
    with client.factory.begin() as db:
        invalid = {**editor(), "target_categories": []}
        create_run(db, project["id"], scene["id"], steps=[review(), invalid])
        active = create_run(db, project["id"], scene["id"], steps=[review()], status="queued")
        assert "Повреждены" in lqe_edits.cross_run_repair_reason(db, active)


def test_long_nonexact_quote_fails_closed_instead_of_skipping_comparison(client):  # noqa: F811
    project, _, scene = make_scene(client)
    long_quote = " ".join(["слово"] * 101)
    with client.factory.begin() as db:
        create_run(db, project["id"], scene["id"], steps=[review(long_quote), editor(long_quote)])
        active = create_run(db, project["id"], scene["id"],
                            steps=[review(long_quote + " другое")], status="queued")
        assert "Длинную цитату" in lqe_edits.cross_run_repair_reason(db, active)
