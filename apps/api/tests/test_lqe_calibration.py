"""Artificial labels exercise the importer only. No human calibration or network."""

import json
import sys

import pytest

from bookfactory import lqe_calibration as c

CASE = c.Case(
    id="fiction",
    split="development",
    genre="сказка",
    audience="6+",
    context="тест",
    text="Река текла вверх. Река текла вниз.",
)


def gold(**changes):
    row = c.template(CASE)
    row.update(
        reviewer="synthetic-test-only",
        reviewed_at="2026-01-01",
        human_review_confirmed=True,
        scores=dict.fromkeys(c.KEYS, 85),
        findings=[
            {
                "criterion": "plot",
                "severity": "CRITICAL",
                "quote": "Река текла вверх.",
                "explanation": "тест",
            }
        ],
        decisions=[{"candidate_sha256": "a" * 64, "accepted": False, "worsened": True}],
    )
    return c.Gold.model_validate({**row, **changes})


def run(id, model="fixture", findings=None, **changes):
    output = {
        "spelling": "CLEAR",
        "punctuation": "CLEAR",
        "contradictions": "CLEAR",
        "coverage": [
            {"criterion": k, "status": "CHECKED", "quote": CASE.text, "reason": "тест"}
            for k in c.KEYS
        ],
        "findings": findings or [],
    }
    return c.Observation.model_validate(
        {
            "case_id": CASE.id,
            "fingerprint": CASE.fingerprint(),
            "run_id": id,
            "provider": "fixture",
            "model": model,
            "configuration": "0" * 64,
            "transport": "test",
            "output": output,
            "error": None,
        }
        | changes
    )


def test_corpus_contains_no_gold_and_template_is_not_human():
    cases = c.load(c.default_corpus(), c.Case)
    assert len(cases) >= 12
    assert {x.split for x in cases} == {"development", "holdout"}
    assert len({x.genre for x in cases}) >= 5
    for case in cases:
        assert set(case.source()) == {"genre", "context", "audience", "text"}
        with pytest.raises(ValueError):
            c.Gold.model_validate(c.template(case))
    with pytest.raises(ValueError):
        gold(human_review_confirmed=1)


def test_measures_false_alarms_critical_misses_agreement_and_author_choices():
    correct = {
        "criterion": "plot",
        "severity": "CRITICAL",
        "quote": "Река текла вверх.",
        "explanation": "тест",
        "recommendation": "тест",
    }
    extra = {**correct, "criterion": "style", "severity": "LOW"}
    report = c.summarize(
        [CASE],
        [gold()],
        [run("one", findings=[correct, extra]), run("two"), run("three", "second")],
        "development",
    )
    first, second = report["models"]
    assert first["status"] == "TEST_ONLY"
    assert (
        first["precision"]
        == first["false_finding_rate"]
        == first["recall"]
        == first["missed_critical_rate"]
        == 0.5
    )
    assert first["repeat_pairs"] == 1 and first["repeat_mae"] == 10.2
    assert second["precision"] is None and second["repeat_mae"] is None
    assert second["missed_critical_rate"] == 1
    assert report["agreement"][0]["mae"] == 5.1
    assert report["author_acceptance_rate"] == 0 and report["regression_rate"] == 1
    assert second["human_by_criterion"]["plot"]["bias"] == 15


def test_incomplete_and_unlabelled_have_no_inferred_success():
    report = c.summarize(
        [CASE],
        [],
        [run("one", output={}), run("two", output=None, error="network")],
        "development",
    )
    model = report["models"][0]
    assert model["failures"] == {"invalid_or_incomplete": 1, "unavailable": 1}
    assert model["missing_cases"] == [CASE.id]
    assert model["recall"] is None and model["missed_critical_rate"] is None
    assert report["human_labels"] == 0 and report["regression_rate"] is None


def test_mismatched_versions_duplicate_runs_ambiguous_quotes_and_split():
    invalid = gold().model_dump()
    invalid["findings"][0]["quote"] = "Река"
    for labels, runs in [
        ([gold(fingerprint="f" * 64)], []),
        ([gold(), gold()], []),
        ([c.Gold.model_validate(invalid)], []),
        ([], [run("a"), run("a")]),
        ([], [run("a", fingerprint="e" * 64)]),
    ]:
        with pytest.raises(ValueError):
            c.summarize([CASE], labels, runs, "development")
    held = CASE.model_copy(update={"id": "held", "text": "Снег.", "split": "holdout"})
    report = c.summarize([CASE, held], [gold()], [run("one")], "holdout")
    assert report["models"] == [] and report["unlabelled"] == ["held"]


def test_one_prediction_cannot_satisfy_two_labels():
    first = gold().findings[0]
    second = first.model_copy(update={"quote": "Река текла вверх"})
    spans = [{"criterion": "plot", "start": 0, "end": len(first.quote)}]
    assert len(c.matches(CASE.text, [first, second], spans)) == 1


def test_cli_import(tmp_path, monkeypatch, capsys):
    files = []
    for name, rows in [("cases", [CASE]), ("labels", [gold()]), ("runs", [run("one")])]:
        path = tmp_path / name
        path.write_text(json.dumps([x.model_dump() for x in rows]), encoding="utf-8")
        files.append(str(path))
    cases, labels, runs = files
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "calibrate",
            "--corpus",
            cases,
            "report",
            "--split",
            "development",
            "--labels",
            labels,
            "--runs",
            runs,
        ],
    )
    c.main()
    result = json.loads(capsys.readouterr().out)
    assert result["human_labels"] == 1 and result["models"][0]["status"] == "TEST_ONLY"
    (tmp_path / "labels").write_text(
        '[{"reviewer":"a","reviewer":"b"}]', encoding="utf-8"
    )
    with pytest.raises(SystemExit):
        c.main()


def test_collect_requires_explicit_send(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["calibrate", "collect", "--split", "development"])
    with pytest.raises(SystemExit):
        c.main()
