import pytest
from bookfactory.review_triage import build, reviewer_issues_match, status, verified_warnings
from test_private_workspace import P, login, site  # noqa: F401


def test_minor_style_remains_warning_but_invalid_quote_and_canon_cannot_be_downgraded():
    text = "Тим вошёл. Он замолчал."
    result = build([
        {"severity": "minor", "category": "STYLE", "quote": "Он замолчал.", "description": "Ритм", "reviewer_role": "style_reviewer"},
        {"severity": "minor", "category": "FORMAL_CANON", "quote": "Тим вошёл.", "description": "Противоречие"},
        {"severity": "info", "category": "хронология сцены", "quote": "Тим вошёл.", "description": "События перепутаны"},
        {"severity": "info", "category": "STYLE", "quote": "Он ушёл.", "description": "Выдуманная цитата"},
    ], [], [], text)
    assert len(result["soft_warnings"]) == 1
    assert [item["triage_reason"] for item in result["hard_blockers"]] == ["safety_category", "safety_category", "invalid_quote"]


def test_missing_checks_and_blocked_facts_are_never_soft():
    result = build([], ["extractor", "extractor"], [{"fact_id": "f", "reason": "unknown_actor"}], "Текст")
    assert result["soft_warnings"] == []
    assert result["hard_blockers"] == [
        {"source": "missing_check", "code": "extractor"},
        {"source": "blocked_fact", "fact_id": "f", "reason": "unknown_actor"},
    ]


def test_overlapping_duplicate_citation_is_not_a_soft_warning():
    result = build([{"severity": "minor", "category": "STYLE", "quote": "аа"}], [], [], "ааа")
    assert result["hard_blockers"][0]["triage_reason"] == "invalid_quote"


def test_blocked_fact_alone_prevents_pass_and_temporal_category_is_hard():
    blocked = build([], [], [{"fact_id": "f", "reason": "unknown_actor"}], "Текст")
    assert status(False, blocked) == "INCONCLUSIVE"
    assert status(True, blocked) == "STALE"
    temporal = build([{"severity": "minor", "category": "временная последовательность", "quote": "Текст"}], [], [], "Текст")
    assert status(False, temporal) == "FAIL"


def test_generic_category_does_not_hide_a_described_canon_conflict():
    result = build([{"severity": "minor", "category": "STYLE", "quote": "Текст",
                     "message": "Противоречит ранее принятому канону"}], [], [], "Текст")
    assert status(False, result) == "FAIL"
    assert result["hard_blockers"][0]["triage_reason"] == "safety_category"


def test_unknown_category_or_continuity_reviewer_cannot_be_downgraded():
    text = "Тим отдал Соне письмо."
    issues = [
        {"severity": "minor", "category": "PLOT", "quote": text, "message": "Соня уехала вчера и не могла получить письмо.", "reviewer_role": "style_reviewer"},
        {"severity": "minor", "category": "STYLE", "quote": text, "message": "Несовпадение событий", "reviewer_role": "continuity_reviewer"},
        {"severity": "minor", "category": "STYLE", "quote": text, "message": "Ритм"},
    ]
    result = build(issues, [], [], text)
    assert status(False, result) == "FAIL"
    assert not result["soft_warnings"]


def test_reviewer_roles_must_match_the_original_model_steps():
    text = "Тим отдал Соне письмо."
    finding = {"severity": "minor", "category": "STYLE", "quote": text, "message": "Ритм"}
    selected = {"continuity_reviewer": {"output": {"findings": [finding]}},
                "style_reviewer": {"output": {"findings": []}}}
    issue = {**finding, "evidence_status": "verified_quote", "reviewer_role": "continuity_reviewer"}
    assert reviewer_issues_match([issue], selected, text)
    assert not reviewer_issues_match([{**issue, "reviewer_role": "style_reviewer"}], selected, text)
    assert not reviewer_issues_match([], selected, text)


def test_acceptance_rebuilds_warning_evidence_and_refuses_suppression():
    issues = [{"severity": "minor", "category": "STYLE", "quote": "Текст", "message": "Ритм", "reviewer_role": "style_reviewer"}]
    triage = build(issues, [], [], "Текст")
    coverage = {"triage": triage, "not_run": [], "blocked_facts": []}
    assert verified_warnings(coverage, issues, "Текст") == triage["soft_warnings"]
    coverage["triage"] = {**triage, "soft_warnings": []}
    with pytest.raises(ValueError):
        verified_warnings(coverage, issues, "Текст")


def test_final_report_exposes_versioned_triage_without_approving_missing_evidence(site, monkeypatch):
    from types import SimpleNamespace
    from bookfactory import jobs, literature

    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + "/projects", json={"title": "Серия"}).json()["id"]
    book = client.post(P + f"/projects/{project}/books", json={"title": "Книга"}).json()["id"]
    scene = client.post(P + f"/projects/{project}/books/{book}/scenes", json={
        "title": "Сцена", "text": "Тим вошёл. Он замолчал."}).json()
    source = {"scene_revision_id": scene["revision_id"], "text": scene["text"],
              "plan": {"id": "p"}, "style": {"id": "s"},
              "world": {"frame": {"at": 1, "reading_order": 1, "layer": "reality"}}}
    monkeypatch.setattr(jobs, "scene_context", lambda *args: source)
    monkeypatch.setattr(literature, "independent_scene_review", lambda *args: True)
    run = SimpleNamespace(id="synthetic", routing={"triage_method": "triage-v1"})
    digest = literature.manifest_hash(source)
    common = {"status": "succeeded", "target_revision_id": scene["revision_id"], "source_manifest_hash": digest}
    steps = [
        {**common, "role": "extractor", "output": {"facts": []}, "extraction": {"ids": [], "rejected": []}},
        {**common, "role": "continuity_reviewer", "output": {"findings": [],
            "plan_compliance": {"status": "PASS", "reason": "Да", "quote": "Тим вошёл."},
            "extraction_coverage": {"status": "PASS", "reason": "Да"}}},
        {**common, "role": "style_reviewer", "output": {"findings": [
            {"severity": "minor", "category": "STYLE", "quote": "Он замолчал.", "message": "Ритм"}]}},
    ]
    with factory.begin() as db:
        report = literature.final_validate(db, project, scene["id"], scene["revision_id"], source, steps, run=run)
        triage = report["coverage"]["triage"]
        assert triage["version"] == "triage-v1"
        assert len(triage["soft_warnings"]) == 1
        assert not [item for item in triage["hard_blockers"] if item["source"] == "issue"]
        run.routing = {"triage_method": "unknown-version"}
        unknown = literature.final_validate(db, project, scene["id"], scene["revision_id"], source, steps, run=run)
        assert unknown["status"] == "INCONCLUSIVE"
        assert "unsupported_triage_method" in unknown["coverage"]["not_run"]
        run.routing = {"triage_method": "triage-v1"}
        steps[2]["output"]["findings"][0]["quote"] = "Несуществующая цитата"
        broken = literature.final_validate(db, project, scene["id"], scene["revision_id"], source, steps, run=run)
        assert broken["status"] == "FAIL"
        assert broken["coverage"]["triage"]["hard_blockers"][0]["triage_reason"] == "invalid_quote"


def test_compound_russian_style_categories_are_soft_warnings_while_unknown_and_safety_remain_hard():
    text = "И яркая — даже в гаснущем свете её было видно издалека, как виден издалека огонёк."
    result = build([
        {"severity": "info", "category": "стиль/повтор", "quote": text, "message": "Повтор слова «издалека».", "reviewer_role": "style_reviewer"},
        {"severity": "minor", "category": "повтор слов", "quote": text, "message": "Стилистический повтор.", "reviewer_role": "style_reviewer"},
        {"severity": "info", "category": "тавтология", "quote": text, "message": "Лёгкая тавтология.", "reviewer_role": "style_reviewer"},
    ], [], [], text)
    assert status(False, result) == "PASS"
    assert len(result["soft_warnings"]) == 3
    assert result["hard_blockers"] == []

    # Compound label containing a non-style or safety token must remain a hard blocker.
    unsafe = build([
        {"severity": "info", "category": "стиль/канон", "quote": text, "message": "Спорный факт.", "reviewer_role": "style_reviewer"},
        {"severity": "info", "category": "стиль/сюжет", "quote": text, "message": "Нарушен план.", "reviewer_role": "style_reviewer"},
    ], [], [], text)
    assert status(False, unsafe) == "FAIL"
    assert [item["triage_reason"] for item in unsafe["hard_blockers"]] == ["safety_category", "unverified_warning_type"]

