import os
from types import SimpleNamespace

os.environ.setdefault("DATABASE_URL", "sqlite://")

from bookfactory.lqe_edits import repeated, repeated_reason, targets, repair_limit_reason
from bookfactory.lqe_metrics import KEYS
from bookfactory.lqe_quality import IncompleteFinding, assess
import pytest


def run_with(current_quote, current_category, old_quote, old_category):
    return SimpleNamespace(source={"scene_revision_id": "new"}, steps=[
        {"role": "editor", "status": "succeeded", "revision_id": "old",
         "target_quotes": [old_quote], "target_categories": [old_category]},
        {"role": "continuity_reviewer", "status": "succeeded", "revision_id": "new",
         "output": {"findings": [{"severity": "major", "quote": current_quote,
                                   "category": current_category, "message": "Неясно"}]}},
    ])


def test_minor_paraphrase_with_same_category_stops_another_repair():
    old = "Тим осторожно положил письмо в сумку поверх остальных писем"
    new = "Тим бережно положил письмо в сумку поверх остальных писем"
    reason = repeated_reason(run_with(new, "continuity", old, "continuity"))
    assert reason and "похожей цитатой" in reason


def test_identical_quote_and_explanation_preserve_distinct_categories():
    quote = "Тим осторожно положил письмо в сумку поверх остальных писем"
    findings = [{"severity": "major", "quote": quote, "message": "Неясный момент", "category": category}
                for category in ("continuity", "style", "continuity")]
    run = SimpleNamespace(source={"scene_revision_id": "new"}, steps=[
        {"role": "continuity_reviewer", "status": "succeeded", "revision_id": "new",
         "output": {"findings": findings}}
    ])
    assert {item["category"] for item in targets(run)} == {"continuity", "style"}
    assert len(targets(run)) == 2


def test_different_recommendations_for_the_same_fragment_stop_automatic_repair():
    quote = "Тим осторожно положил письмо в сумку поверх остальных писем"
    findings = [{"severity": "major", "quote": quote, "message": "Неясный момент",
                 "category": "continuity", "suggestion": suggestion}
                for suggestion in ("Уточнить адресата", "Уточнить отправителя")]
    run = SimpleNamespace(source={"scene_revision_id": "new"}, steps=[
        {"role": "continuity_reviewer", "status": "succeeded", "revision_id": "new",
         "output": {"findings": findings}}
    ])
    assert len(targets(run)) == 2
    assert "разные действия" in repeated_reason(run)


def test_changed_category_or_substantially_different_passage_does_not_match():
    old = "Тим осторожно положил письмо в сумку поверх остальных писем"
    new = "Тим бережно положил письмо в сумку поверх остальных писем"
    assert not repeated(run_with(new, "style", old, "continuity"))
    assert not repeated(run_with("Ася осторожно взяла письмо и спрятала его под старый мостик", "continuity", old, "continuity"))
    assert not repeated(run_with("Тим не положил письмо в сумку поверх остальных писем", "continuity", old, "continuity"))


def test_negation_relocation_is_not_treated_as_same_finding():
    old = "Тим не обещал Асе что вернётся домой к ней сегодня вечером"
    new = "Тим обещал Асе что не вернётся домой к ней сегодня вечером"
    assert not repeated(run_with(new, "continuity", old, "continuity"))
    assert repeated(run_with(old, "continuity", old, "continuity"))


def test_short_and_legacy_entries_only_use_exact_match():
    assert not repeated(run_with("Тим взял конверт", "style", "Тим поднял конверт", "style"))
    assert not repeated(run_with("Тим бережно положил письмо в сумку поверх остальных писем", "style", "Тим осторожно положил письмо в сумку поверх остальных писем", ""))
    assert repeated(run_with("Тим взял письмо", "style", "Тим взял письмо", ""))


@pytest.mark.parametrize("configured,attempts,blocked", [(5, 2, False), (5, 3, True), (1, 1, True), (0, 0, True)])
def test_automatic_scene_limit_counts_failed_attempts_and_clamps_policy(configured, attempts, blocked):
    run = SimpleNamespace(routing={"configuration": {"policies": {"values": {"repair_rounds": configured}}}},
                          steps=[{"role": "editor", "status": "failed"} for _ in range(attempts)])
    reason = repair_limit_reason(run)
    assert bool(reason) is blocked
    if reason:
        assert str(min(configured, 3)) in reason and "этапов редактора" in reason


def test_finding_requires_an_explanation_and_next_step_or_missing_information():
    text = "Тим задумался у окна."
    finding = {"criterion": "style", "severity": "LOW", "quote": text,
               "explanation": "Неясно, что вызвало паузу.",
               "recommendation": "Уточнить причину, если она важна для сцены."}
    report = {"spelling": "CLEAR", "punctuation": "CLEAR", "contradictions": "CLEAR",
              "coverage": [{"criterion": key, "status": "CHECKED", "quote": text,
                            "reason": "Оценено"} for key in KEYS], "findings": [finding]}
    assert assess(text, report, {})["evidence"]
    for field in ("explanation", "recommendation"):
        with pytest.raises(IncompleteFinding, match="объяснение и действие"):
            assess(text, {**report, "findings": [{**finding, field: "  "}]}, {})
    assert assess(text, {**report, "findings": [{**finding,
        "recommendation": "Недостаточно данных: уточнить причину паузы."}]}, {})["evidence"]
