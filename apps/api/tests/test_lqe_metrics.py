from hashlib import sha256

import pytest

from bookfactory import lqe_metrics as m


def issue(**changes):
    return {
        "criterion": "style",
        "severity": "MEDIUM",
        "start": 2,
        "end": 6,
        "quote": "эхом",
        "explanation": "Лишний повтор",
        "recommendation": "Уточнить",
        **changes,
    }


TEXT = "🪶 эхом"


def test_score_evidence_offsets_and_unrounded_redistribution():
    report = m.score_text(TEXT, [issue()], {"dialogue": "Нет прямой речи"})
    assert report["scores"]["dialogue"] is None
    assert report["status_by_criterion"]["dialogue"] == "NOT_APPLICABLE"
    assert report["scores"]["style"] == 93
    assert report["total"] == 100 - 7 * 12 / 90
    assert report["evidence"][0]["quote_sha256"] == sha256("эхом".encode()).hexdigest()
    assert not report["blockers"]


def test_weight_zero_does_not_disable_threshold_or_major_issue():
    report = m.score_text(
        TEXT, [issue(severity="HIGH")], weights={**m.DEFAULT_WEIGHTS, "style": 0}
    )
    assert report["total"] == 100
    assert report["blockers"] == ["HIGH:style:2", "style"]


@pytest.mark.parametrize(
    "change",
    [
        {"start": 3},
        {"end": 7},
        {"quote": "Эхом"},
        {"recommendation": " "},
        {"severity": "UNKNOWN"},
        {"quote_sha256": "bad"},
        {"start": True},
        {"criterion": "unknown"},
    ],
)
def test_reject_unverified(change):
    with pytest.raises(ValueError):
        m.score_text(TEXT, [issue(**change)])


def test_incomplete_and_duplicate():
    for findings, na in (
        ([issue(), issue()], {}),
        ([issue()], {"style": "нет"}),
        ([], {"dialogue": " "}),
    ):
        with pytest.raises(ValueError):
            m.score_text(TEXT, findings, na)
    with pytest.raises(ValueError):
        m.weighted_score({"plot": 100})
    with pytest.raises(ValueError):
        m.weighted_score(dict.fromkeys(m.KEYS, None))
    for value in (-1, 101, False, 1.5, "3"):
        with pytest.raises(ValueError):
            m.validate_weights({**m.DEFAULT_WEIGHTS, "plot": value})


def test_descriptive_refrain_and_dialogue(monkeypatch):
    monkeypatch.setattr(m, "_morph", lambda: None)
    text = "— Тише, тише, спит река!\nТише, тише, спит река?\nСпит."
    result = m.analyze_text(text)
    assert result["sentence_length_histogram"] == {"4": 2, "1": 1}
    assert result["questions"] == result["exclamations"] == 1
    assert result["dialogue_line_word_fraction"] == 4 / 9
    assert result["repeated_ngrams"]["4"] == {"тише тише спит река": 2}
    assert result["repeated_ngrams"]["5"] == {}
    assert result["repeated_openings"] == {"тише": 2}
    assert result["morphology"]["status"] == "UNAVAILABLE"
    assert m.score_text(text, [])["total"] == 100


def test_length_adjustment_and_empty():
    assert m.analyze_text("?!")["mattr"] is None
    result = m.analyze_text("go " * 50 + "stop")
    assert result["mattr"] == 1.5 / 50
    assert result["burstiness"] is None
    assert result["russian_flesch_estimate"] is None
