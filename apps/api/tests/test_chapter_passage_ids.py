"""Synthetic model replies; no external provider calls."""

import copy
from types import SimpleNamespace
import pytest

from bookfactory import chapter_quotes, lqe_chapters
from bookfactory.lqe_metrics import KEYS


def manifest():
    return {"scenes": [{"revision_id": "revision", "scene_id": "scene",
                        "source": {"text": "Ася открыла рот, потом закрыла его."}}],
            "policy": {"values": {}}}


def output():
    return {"spelling": "CLEAR", "punctuation": "CLEAR", "contradictions": "CLEAR",
            "coverage": [{"criterion": criterion, "status": "CHECKED", "quote": "S1P1", "reason": "Проверено"}
                         for criterion in KEYS],
            "findings": [{"criterion": "style", "severity": "INFO", "quote": "S1P1",
                          "explanation": "В тексте ошибочно написано «закрыл».",
                          "recommendation": "Исправить глагол."}], "transitions": []}


def test_fabricated_claim_stays_blocked_with_exact_quote():
    source = output()
    resolved = chapter_quotes.resolve(manifest(), source)
    resolved.update(_passage_method=chapter_quotes.METHOD, _passage_response=source)
    report = lqe_chapters.assess(manifest(), resolved)
    assert report["quality"]["evidence"][0]["quote"] == "Ася открыла рот, потом закрыла его."
    assert "passage_findings_require_review" in report["quality"]["blockers"]
    assert "закрыл»" in report["quality"]["evidence"][0]["explanation"]


def test_fabricated_quote_is_not_corrected_or_resolved():
    response = output()
    response["findings"][0]["quote"] = "Ася открыла рот, потом закрыл его."
    with pytest.raises(ValueError):
        chapter_quotes.resolve(manifest(), response)


def test_substituted_resolved_quote_and_cross_revision_are_rejected():
    source = output()
    resolved = chapter_quotes.resolve(manifest(), source)
    resolved.update(_passage_method=chapter_quotes.METHOD, _passage_response=source)
    substituted = copy.deepcopy(resolved)
    substituted["findings"][0]["quote"] = "Ася открыла рот, потом закрыл его."
    with pytest.raises(ValueError):
        lqe_chapters.assess(manifest(), substituted)
    transition = output()
    transition["transitions"] = [{"left_revision_id": "other", "left_quote": "S1P1",
                                   "right_revision_id": "revision", "right_quote": "S1P1"}]
    with pytest.raises(ValueError):
        chapter_quotes.resolve(manifest(), transition)


def test_invalid_passage_never_schedules_automatic_retry(monkeypatch):
    bad = output()
    bad["findings"][0]["quote"] = "S9P999"
    marked = {**bad, "_passage_method": chapter_quotes.METHOD, "_passage_response": bad}
    row = SimpleNamespace(manifest=manifest(), report=None, status="running", error=None, lease=9, due=0)
    lqe_chapters.finish(row, marked)
    assert row.status == "INCONCLUSIVE"
    assert row.report["output"]["_passage_response"]["findings"][0]["quote"] == "S9P999"

    source = output()
    resolved = chapter_quotes.resolve(manifest(), source)
    resolved.update(_passage_method=chapter_quotes.METHOD, _passage_response=source)
    def invalid_quote(*args):
        raise lqe_chapters.lqe_quality.InvalidQuote("invalid")
    monkeypatch.setattr(lqe_chapters.lqe_quality, "assess", invalid_quote)
    row = SimpleNamespace(manifest=manifest(), report=None, status="running", error=None, lease=9, due=0)
    lqe_chapters.finish(row, resolved)
    assert row.status == "INCONCLUSIVE"
