"""Unit tests for zero-token structured JSON repair, quote snapping, preflight, and qualification guards."""

from typing import Literal

import pytest
from pydantic import BaseModel, ConfigDict, ValidationError

from bookfactory import qualification as q
from bookfactory import scene_pipeline_preflight as preflight
from bookfactory.structured_repair import (
    parse_and_validate,
    repair_json_text,
    snap_output_quotes,
    snap_verbatim_quote,
)


class _Item(BaseModel):
    model_config = ConfigDict(extra="forbid")
    severity: Literal["info", "minor", "major", "blocker"]
    quote: str


class _Report(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["PASS", "FAIL"]
    findings: list[_Item]


def test_repair_json_text_handles_fences_commas_newlines_and_truncation():
    raw = 'Вот ответ:\n```json\n{"status": "PASS", "findings": [{"severity": "major", "quote": "строка 1\nстрока 2",},],}\n```'
    repaired = repair_json_text(raw)
    parsed = parse_and_validate(repaired, _Report)
    assert parsed["status"] == "PASS"
    assert parsed["findings"][0]["quote"] == "строка 1\nстрока 2"

    truncated = '{"status": "pass", "findings": [{"severity": "Major", "quote": "текст"'
    parsed_trunc = parse_and_validate(truncated, _Report)
    assert parsed_trunc["status"] == "PASS"
    assert parsed_trunc["findings"][0]["severity"] == "major"


def test_parse_and_validate_coerces_null_list_and_drops_extra_keys_without_fabricating():
    raw = '{"status": "pass", "findings": null, "extra_debug_note": "ignored"}'
    parsed = parse_and_validate(raw, _Report)
    assert parsed == {"status": "PASS", "findings": []}

    with pytest.raises((ValidationError, ValueError)):
        parse_and_validate('{"findings": []}', _Report)


def test_snap_verbatim_quote_fixes_paragraph_breaks_and_stays_fail_closed_on_ambiguity():
    scene = (
        "Мира остановилась у перил.\n\n"
        "Завтра она вернётся до темноты — и привяжет «жёлтую тесёмку» к столбу.\n"
        "Повтор фразы. Повтор фразы."
    )
    # Paragraph newline collapsed to space + straight quotes + hyphen + е/ё drift:
    drifted = 'Мира остановилась у перил. Завтра она вернется до темноты - и привяжет "желтую тесемку" к столбу.'
    snapped = snap_verbatim_quote(drifted, scene)
    assert scene.count(snapped) == 1
    assert snapped.startswith("Мира остановилась у перил.\n\nЗавтра")

    # Ambiguous phrase must NOT be guessed.
    ambiguous = "Повтор фразы."
    assert snap_verbatim_quote(ambiguous, scene) == ambiguous

    out = {"findings": [{"quote": drifted, "severity": "major"}], "plan_compliance": {"quote": drifted}}
    snap_output_quotes(out, scene)
    assert out["findings"][0]["quote"] == snapped
    assert out["plan_compliance"]["quote"] == snapped


def test_foreign_script_preflight_catches_cjk_in_cyrillic_and_preserves_clean_output():
    clean_text = "Мира вышла на старый Птичий мост в сумерках, когда ветер уже стих над рекой и зажглись первые огни."
    clean_source = {
        "project_id": "p1",
        "scene_id": "s1",
        "scene_revision_id": "r1",
        "text": clean_text,
        "protected": [],
    }
    clean_rec = preflight.build(clean_source, "p1", "s1", 1)
    assert clean_rec["status"] == "succeeded"
    assert "foreign_script_artifacts" not in clean_rec["output"]

    corrupted = clean_text + " Свет 渐渐 погас у перил."
    bad_rec = preflight.build({**clean_source, "text": corrupted}, "p1", "s1", 1)
    assert bad_rec["status"] == "failed"
    assert bad_rec["output"]["foreign_script_artifacts"] == ["渐渐"]


def test_qualification_key_ignores_non_check_roles_and_limits_but_rotates_on_reviewers():
    base = {
        "bindings": {
            "writer": {"provider": "ollama", "model": "glm-5.4"},
            "editor": {"provider": "ollama", "model": "glm-5.4"},
            "planner": {"provider": "ollama", "model": "glm-5.4"},
            "extractor": {"provider": "openai", "model": "gpt-6.2-sol"},
            "continuity_reviewer": {"provider": "openai", "model": "gpt-6.2-astra"},
            "style_reviewer": {"provider": "openai", "model": "gpt-6-astra"},
        },
        "settings": {
            "limits": {"version": 1, "values": {"context_tokens": 128000, "writer_output": 32000}},
            "policies": {"version": 1, "values": {"mode": "autopilot"}},
            "prompts": {"version": 1, "values": {"writer": "old", "continuity_reviewer": "check"}},
        },
        "versions": {"jobs.py": "abc"},
    }
    key1 = q.qualification_key(base)
    # Changing writer, planner, writer prompt, or context_tokens must NOT invalidate key.
    changed_writer = {
        **base,
        "bindings": {**base["bindings"], "writer": {"provider": "openai", "model": "gpt-6.1-terra"}},
        "settings": {
            **base["settings"],
            "limits": {"version": 2, "values": {"context_tokens": 1048576, "writer_output": 128000}},
            "prompts": {"version": 2, "values": {"writer": "new", "continuity_reviewer": "check"}},
        },
    }
    assert q.qualification_key(changed_writer) == key1

    # Changing continuity_reviewer MUST invalidate key.
    changed_checker = {
        **base,
        "bindings": {**base["bindings"], "continuity_reviewer": {"provider": "deepseek", "model": "deepseek-flash"}},
    }
    assert q.qualification_key(changed_checker) != key1


def test_qualification_early_stop_triggers_once_threshold_unreachable():
    cases = [{"id": f"H-{i}", "label": "state"} for i in range(20)] + [
        {"id": f"C-{i}", "label": "correct"} for i in range(30)
    ]
    # 2 missed positives -> recall still reachable (18/20 = 0.90)
    two_missed = [{"gold": "state", "result": "correct"}] * 2 + [{"gold": "state", "result": "conflict"}] * 5
    assert q._early_stop_reason(two_missed, cases) is None

    # 3 missed positives -> max recall is 17/20 = 0.85 < 0.90 -> early stop immediately!
    three_missed = [{"gold": "state", "result": "correct"}] * 3 + [{"gold": "state", "result": "conflict"}] * 5
    assert q._early_stop_reason(three_missed, cases) == "early_stop_recall_unreachable"

    # 4 false positives on 30 clean -> FPR = 4/30 > 0.10 -> early stop!
    four_fp = [{"gold": "correct", "result": "conflict"}] * 4
    assert q._early_stop_reason(four_fp, cases) == "early_stop_fpr_exceeded"

    # 3 inconclusive on 50 cases -> 6% > 4% -> early stop!
    three_inc = [{"gold": "correct", "result": "inconclusive"}] * 3
    assert q._early_stop_reason(three_inc, cases) == "early_stop_inconclusive_exceeded"


def test_review_triage_autopilot_softens_non_canon_minor_notes_while_strict_mode_stays_hard():
    from bookfactory import review_triage

    scene = "Мира нашла жёлтую тесёмку на перилах и заметила низкую ступень."
    minor_note = {
        "category": "Мотивация поступка",
        "severity": "minor",
        "quote": "Мира нашла жёлтую тесёмку",
        "description": "Выбор места можно пояснить яснее.",
        "reviewer_role": "continuity_reviewer",
    }
    minor_clarity = {
        "category": "Временная и причинная ясность",
        "severity": "minor",
        "quote": "заметила низкую ступень",
        "description": "Уточнить оттенок фразы.",
        "reviewer_role": "style_reviewer",
    }
    real_canon = {
        "category": "CANON",
        "severity": "minor",
        "quote": "Мира нашла жёлтую тесёмку",
        "description": "Противоречие канону.",
        "reviewer_role": "continuity_reviewer",
    }
    # Strict default mode keeps free-form minor labels blocking.
    strict_res = review_triage.build([minor_note, minor_clarity], [], [], scene)
    assert len(strict_res["hard_blockers"]) == 2 and strict_res["soft_warnings"] == []

    # Explicit autopilot_ignore_minor softens non-canon minor craft notes and round-trips verified_warnings.
    auto_res = review_triage.build([minor_note, minor_clarity], [], [], scene, autopilot_ignore_minor=True)
    assert auto_res["hard_blockers"] == [] and len(auto_res["soft_warnings"]) == 2
    assert review_triage.status(False, auto_res) == "PASS"
    verified = review_triage.verified_warnings(
        {"triage": auto_res, "not_run": [], "blocked_facts": []},
        [minor_note, minor_clarity],
        scene,
    )
    assert len(verified) == 2

    # Real canon/safety issues remain hard blockers even under autopilot_ignore_minor=True.
    canon_res = review_triage.build([real_canon], [], [], scene, autopilot_ignore_minor=True)
    assert len(canon_res["hard_blockers"]) == 1 and review_triage.status(False, canon_res) == "FAIL"


def test_qualifies_for_automatic_acceptance_accepts_scoped_qualification_key(monkeypatch):
    from types import SimpleNamespace

    cfg = {
        "bindings": {
            "writer": {"model": "gpt-6.1-terra", "provider": "openai", "resolved": "gpt-6.1-terra"},
            "extractor": {"model": "gpt-6.2-sol", "provider": "openai", "resolved": "gpt-6.2-sol"},
            "continuity_reviewer": {"model": "gpt-6.2-astra", "provider": "openai", "resolved": "gpt-6.2-astra"},
            "style_reviewer": {"model": "gpt-6-astra", "provider": "openai", "resolved": "gpt-6-astra"},
            "literary_critic": {"model": "o3", "provider": "openai", "resolved": "o3-2025-04-16"},
        },
        "settings": {"limits": {"version": 4, "values": {"context_tokens": 1048576}}},
        "versions": {"jobs.py": "abc"},
    }
    monkeypatch.setattr(q, "configuration", lambda *a: cfg)
    monkeypatch.setattr(q, "current", lambda *a: {"status": "qualified", "configuration_hash": q.qualification_key(cfg)})
    run = SimpleNamespace(
        status="succeeded",
        project_id="p",
        routing={"qualification_hash": q.qualification_key(cfg)},
        steps=[
            {"role": "writer", "model": "gpt-6.1-terra", "actual_model": "gpt-6.1-terra", "provider": "openai", "transport": "provider", "status": "succeeded"},
            {"role": "extractor", "model": "gpt-6.2-sol", "actual_model": "gpt-6.2-sol", "provider": "openai", "transport": "provider", "status": "succeeded"},
            {"role": "continuity_reviewer", "model": "gpt-6.2-astra", "actual_model": "gpt-6.2-astra", "provider": "openai", "transport": "provider", "status": "succeeded"},
            {"role": "style_reviewer", "model": "gpt-6-astra", "actual_model": "gpt-6-astra", "provider": "openai", "transport": "provider", "status": "succeeded"},
            {"role": "final_validate", "status": "PASS"},
        ],
    )
    assert q.qualifies_for_automatic_acceptance(None, run, "b") is True


