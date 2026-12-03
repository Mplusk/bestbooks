"""Synthetic evidence only. No external model calls."""

import pytest

from bookfactory import lqe_specialists as roles, lqe_quality
from bookfactory.lqe_metrics import KEYS

TEXT = "Кот помолчал. Потом улыбнулся."


def covered(key):
    return dict(criterion=key, status="CHECKED", quote=TEXT, reason="Проверено")


def final():
    return dict(
        coverage=[covered(k) for k in KEYS],
        findings=[],
        spelling="CLEAR",
        punctuation="CLEAR",
        contradictions="CLEAR",
    )


@pytest.mark.parametrize("role", roles.FOCUS)
def test_exact_focus_and_required_checks(role):
    criterion = roles.FOCUS[role][0]
    report = dict(
        coverage=covered(criterion),
        findings=[],
        checks=[dict(name=k, status="CLEAR") for k in roles.CHECKS.get(role, [])],
    )
    roles.validate(role, TEXT, report, {})
    with pytest.raises(lqe_quality.InvalidQuote):
        roles.validate(
            role,
            TEXT,
            {**report, "coverage": {**report["coverage"], "quote": "нет цитаты"}},
            {},
        )
    with pytest.raises(ValueError):
        roles.validate(role, TEXT, {**report, "coverage": covered("originality")}, {})
    if report["checks"]:
        with pytest.raises(ValueError):
            roles.validate(role, TEXT, {**report, "checks": []}, {})


def test_combination_keeps_severe_evidence_and_no_double_penalty():
    issue = dict(
        criterion="vocabulary",
        severity="HIGH",
        quote="помолчал",
        explanation="Ошибка",
        recommendation="Проверить",
    )
    expert = dict(
        role="linguist",
        output=dict(
            coverage=covered("vocabulary"),
            findings=[issue],
            checks=[
                dict(name="spelling", status="ISSUES"),
                dict(name="punctuation", status="CLEAR"),
            ],
        ),
    )
    raw = {**final(), "findings": [{**issue, "severity": "LOW"}]}
    combined = roles.combine(TEXT, raw, [expert], {})
    assert raw["spelling"] == "CLEAR"
    assert combined["spelling"] == "ISSUES" and combined["findings"] == [issue]
    report = lqe_quality.assess(TEXT, combined, {})
    assert "spelling" in report["blockers"] and report["scores"]["vocabulary"] == 80


def test_applicability_conflict_needs_resolution():
    expert = dict(
        role="dialogue_expert",
        output=dict(
            checks=[],
            findings=[],
            coverage={**covered("dialogue"), "status": "NOT_APPLICABLE", "quote": ""},
        ),
    )
    with pytest.raises(ValueError, match="применимости"):
        roles.combine(TEXT, final(), [expert], {})


def test_default_combined_critic_and_separate_final_reviewer():
    assert roles.contract({}, lambda _: {}) is None
    assert roles.terminal({}) == "style_reviewer"
    bindings = dict(literary_critic={})
    assert roles.terminal(bindings) == "literary_critic" and not roles.passes(bindings)
    bindings["final_reviewer"] = {}
    assert roles.terminal(bindings) == "final_reviewer"
    assert roles.passes(bindings) == ["literary_critic"]
