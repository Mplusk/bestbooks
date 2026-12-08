"""Synthetic prose and mock transports; these are not model-quality evaluations."""

import copy
import json
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import fact_span_coverage as coverage, jobs
from bookfactory.adapters import ProviderError, Result


TEXT = "Лиса нашла ключ.\n\nСолнце согрело стол.\n\nЛиса спрятала ключ."
FACTS = [
    {"predicate": "holder", "quote": "Лиса нашла ключ."},
    {"predicate": "scene_occurrence", "quote": "Лиса спрятала ключ."},
]


def rows():
    return [
        {"span_id": "S1", "status": "COVERED", "reason": "Находка учтена",
         "extracted_quotes": ["Лиса нашла ключ."], "omissions": []},
        {"span_id": "S2", "status": "NO_SIGNIFICANT_FACTS", "reason": "Деталь фона",
         "extracted_quotes": [], "omissions": []},
        {"span_id": "S3", "status": "MISSING", "reason": "Важный предмет изменил положение",
         "extracted_quotes": ["Лиса спрятала ключ."], "omissions": [{"quote": "Лиса спрятала ключ.",
         "description": "Место ключа ошибочно записано как бытовое действие",
         "suggestion": "Отдельно сохранить изменение положения ключа"}]},
    ]


def reviewed(assessments=None):
    return {role: {"extraction_span_method": coverage.METHOD,
                   "extraction_span_manifest": coverage.manifest(TEXT),
                   "output": {"extraction_span_assessments": copy.deepcopy(assessments or rows())}}
            for role in ("continuity_reviewer", "style_reviewer")}


def test_missing_significant_event_is_quoted_and_not_automatically_saved():
    selected = reviewed()
    before = copy.deepcopy(FACTS)
    incomplete, issues, summary = coverage.assess(TEXT, FACTS, selected, coverage.manifest(TEXT))
    assert not incomplete
    assert len(issues) == 2 and all(i["severity"] == "major" for i in issues)
    assert all(TEXT[i["start_offset"]:i["end_offset"]] == "Лиса спрятала ключ." for i in issues)
    assert {i["reviewer_role"] for i in issues} == set(selected)
    assert FACTS == before and summary["span_count"] == 3


def test_invalid_context_cannot_hide_a_valid_reported_omission():
    selected = reviewed()
    selected["style_reviewer"]["output"]["extraction_span_assessments"][2]["extracted_quotes"] = ["Поддельная цитата"]
    incomplete, issues, _ = coverage.assess(TEXT, FACTS, selected, coverage.manifest(TEXT))
    assert "style_reviewer_extraction_span_coverage" in incomplete
    assert any(i["reviewer_role"] == "style_reviewer" and i["quote"] == "Лиса спрятала ключ." for i in issues)


@pytest.mark.parametrize("change", ["partial", "duplicate", "contradictory", "missing_reason"])
def test_partial_or_malformed_review_keeps_valid_omission_and_fails_closed(change):
    selected = reviewed()
    assessments = selected["style_reviewer"]["output"]["extraction_span_assessments"]
    if change == "partial":
        assessments[:] = assessments[2:]
    elif change == "duplicate":
        assessments.insert(2, copy.deepcopy(assessments[2]))
    elif change == "contradictory":
        assessments[2]["status"] = "NO_SIGNIFICANT_FACTS"
    else:
        assessments[2]["reason"] = ""
    incomplete, issues, _ = coverage.assess(TEXT, FACTS, selected, coverage.manifest(TEXT))
    assert "style_reviewer_extraction_span_coverage" in incomplete
    assert any(i["reviewer_role"] == "style_reviewer" and i["quote"] == "Лиса спрятала ключ." for i in issues)


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "invented", "wrong_manifest", "uncertain", "wrong_category"])
def test_incomplete_or_false_evidence_does_not_pass(mutation):
    selected = reviewed()
    step = selected["style_reviewer"]
    assessments = step["output"]["extraction_span_assessments"]
    if mutation == "missing":
        assessments.pop()
    elif mutation == "duplicate":
        assessments[2]["span_id"] = "S1"
    elif mutation == "invented":
        assessments[2]["omissions"][0]["quote"] = "Несуществующая цитата"
    elif mutation == "wrong_manifest":
        step["extraction_span_manifest"] = "0" * 64
    elif mutation == "uncertain":
        assessments[2].update(status="INCONCLUSIVE", omissions=[])
    else:
        assessments[2].update(status="COVERED", extracted_quotes=["Лиса спрятала ключ."], omissions=[])
    incomplete, _, _ = coverage.assess(TEXT, FACTS, selected, coverage.manifest(TEXT))
    assert "style_reviewer_extraction_span_coverage" in incomplete


def test_complete_evidence_requires_a_formal_fact_in_each_relevant_span():
    facts = FACTS + [{"predicate": "holder", "quote": "Лиса спрятала ключ."}]
    assessments = rows()
    assessments[2].update(status="COVERED", extracted_quotes=["Лиса спрятала ключ."], omissions=[])
    missing, issues, result = coverage.assess(TEXT, facts, reviewed(assessments), coverage.manifest(TEXT))
    assert not missing and not issues and result["span_count"] == 3
    assert coverage.assess(TEXT + " Изменено.", facts, reviewed(assessments), coverage.manifest(TEXT))[0]


@pytest.mark.parametrize("predicate", ["depart", "story_event"])
def test_unknown_narrated_event_does_not_count_as_formal_coverage(predicate):
    facts = FACTS + [{"predicate": predicate, "quote": "Лиса спрятала ключ.",
                      "modality": "narrated_observation"}]
    assessments = rows()
    assessments[2].update(status="COVERED", extracted_quotes=["Лиса спрятала ключ."], omissions=[])
    missing, issues, _ = coverage.assess(TEXT, facts, reviewed(assessments), coverage.manifest(TEXT))
    assert set(missing) == {"continuity_reviewer_extraction_span_coverage", "style_reviewer_extraction_span_coverage"}
    assert not issues


def test_story_event_only_counts_after_independent_confirmation():
    quote = "Лиса спрятала ключ."
    facts = FACTS + [{"predicate": "story_event", "quote": quote, "modality": "narrated_observation"}]
    assessments = rows()
    assessments[2].update(status="COVERED", extracted_quotes=[quote], omissions=[])
    missing, issues, _ = coverage.assess(TEXT, facts, reviewed(assessments), coverage.manifest(TEXT), [quote])
    assert not missing and not issues


def test_spans_cover_unicode_newlines_and_long_words_and_are_bounded():
    text = "Первое!\r\n" + "Ж" * 810 + "  Конец?"
    chunks = coverage.spans(text)
    assert all(text[c["start"]:c["end"]] == c["text"] and len(c["text"]) <= 800 for c in chunks)
    covered = {i for c in chunks for i in range(c["start"], c["end"])}
    assert all(i in covered for i, char in enumerate(text) if not char.isspace())
    with pytest.raises(ValueError):
        coverage.spans("Да.\n\n" * (coverage.MAX_SPANS + 1))


def test_reviewer_receives_frozen_contract_and_exact_spans_using_test_transport(monkeypatch):
    class Transport:
        def count_tokens(self, *_): return 10
        def close(self): pass
        def generate(self, model, family, instruction, payload, limit, schema, stream=False):
            self.received = (instruction, json.loads(payload), schema)
            output = {"findings": [], "summary": "Тест", "extraction_span_assessments": rows()}
            return Result(json.dumps(output, ensure_ascii=False), model, "fixture")

    transport = Transport()
    monkeypatch.setattr(jobs, "adapter", lambda _: transport)
    cfg = {"extraction_span_method": coverage.METHOD,
           "fact_span_contract": {"method": coverage.METHOD, "instruction": coverage.INSTRUCTION}}
    step = jobs.call({"family": "responses", "model": "model", "input_limit": 10000},
                     SimpleNamespace(provider="openai"), "style_reviewer", {"text": TEXT}, "", [], cfg)
    instruction, payload, schema = transport.received
    assert coverage.INSTRUCTION in instruction and payload["проверяемые_фрагменты"] == coverage.spans(TEXT)
    assert "extraction_span_assessments" in schema["required"]
    assert step["transport"] == "test" and step["extraction_span_manifest"] == coverage.manifest(TEXT)
    cfg["fact_span_contract"]["method"] = "wrong"
    with pytest.raises(ProviderError):
        jobs.call({"family": "responses", "model": "model"}, SimpleNamespace(provider="openai"),
                  "style_reviewer", {"text": TEXT}, "", [], cfg)


@pytest.mark.parametrize("role", ["continuity_reviewer", "style_reviewer"])
def test_new_span_guidance_keeps_omissions_separate_from_prose_targets(isolated_engine, monkeypatch, role):
    from sqlalchemy.orm import Session

    from bookfactory import lqe_edits, settings

    finding = {
        "category": "style", "severity": "major", "quote": "Лиса спрятала ключ.",
        "message": "Отдельное замечание к прозе.", "suggestion": "Уточнить предложение.",
    }
    output = {"findings": [finding], "summary": "Тест", "extraction_span_assessments": rows()}
    if role == "continuity_reviewer":
        output.update(extraction_coverage={"status": "FAIL", "reason": "Несохранённый факт."},
                      plan_compliance={"status": "PASS", "reason": "План выполнен.", "quote": FACTS[0]["quote"]})

    class Transport:
        def count_tokens(self, *_): return 10
        def close(self): pass
        def generate(self, model, family, instruction, payload, limit, schema, stream=False):
            self.received = (instruction, payload, schema)
            return Result(json.dumps(output, ensure_ascii=False), model, "fixture")

    with Session(isolated_engine) as db:
        cfg = {**settings.snapshot(db), "extraction_span_method": coverage.METHOD}
    legacy = {**cfg, "fact_span_contract": {**cfg["fact_span_contract"], "instruction": coverage.INSTRUCTION}}
    captured = []
    for configuration in (legacy, cfg):
        transport = Transport()
        monkeypatch.setattr(jobs, "adapter", lambda _: transport)
        step = jobs.call({"family": "responses", "model": "fixture", "input_limit": 10000},
                         SimpleNamespace(provider="openai"), role, {"text": TEXT}, "", [], configuration)
        assert step["transport"] == "test"
        captured.append(transport.received)
    old_instruction, old_payload, old_schema = captured[0]
    instruction, payload, schema = captured[1]
    assert coverage.REVIEW_ROUTING_GUIDANCE in instruction
    assert instruction.replace(coverage.REVIEW_ROUTING_GUIDANCE, "") == old_instruction
    assert payload == old_payload and schema == old_schema

    selected = reviewed()
    selected[role] = step
    _, omissions, _ = coverage.assess(TEXT, FACTS, selected, coverage.manifest(TEXT))
    assert len(omissions) == 2 and all(item["category"] == "EXTRACTION_OMISSION" for item in omissions)
    run = SimpleNamespace(source={"scene_revision_id": "r"}, steps=[{**step, "revision_id": "r"}])
    assert lqe_edits.targets(run) == [finding]
