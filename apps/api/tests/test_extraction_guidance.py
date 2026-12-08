"""Synthetic scene and local test transport only. No external model requests."""
import hashlib
import json
import os
from types import SimpleNamespace

from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import jobs, literature
from bookfactory.adapters import Result
from bookfactory.extraction_guidance import GUIDANCE, retry_feedback


def test_real_extractor_request_includes_completeness_and_exact_quote_contract(monkeypatch):
    class Transport:
        def count_tokens(self, *_): return 1
        def generate(self, model, family, instruction, payload, output, schema, stream=False):
            self.instruction = instruction
            self.payload = json.loads(payload)
            return Result(json.dumps({"facts": []}), model, "fixture")
        def close(self): pass

    transport = Transport()
    monkeypatch.setattr(jobs, "adapter", lambda _: transport)
    record = jobs.call(
        {"family": "responses", "model": "fixture", "input_limit": 10000},
        SimpleNamespace(provider="openai"), "extractor", {"text": "В саду лежал ключ."},
        "", [], {"prompts": {"retry_extraction_quotes": ["В саду лежал ключ."]}},
    )
    assert GUIDANCE in transport.instruction
    assert "В саду лежал ключ." not in transport.instruction
    assert transport.payload["цитаты_прежних_пропусков"] == ["В саду лежал ключ."]
    for requirement in (
        "признаки отсутствия", "не является scene_occurrence", "не объединяй",
        "намерен сделать", "личных знаний", "запрете или правиле",
        "не меняй местоимение", "не вставляй и не исправляй знаки",
        "указаний времени и хронологии", "локаций и перемещений",
        "состояний персонажей, среды",
    ):
        assert requirement in transport.instruction.lower()
    assert record["transport"] == "test"


def test_reviewer_prompts_define_coverage_and_empty_decisions():
    continuity = jobs.PROMPTS["continuity_reviewer"]
    assert "extraction_coverage" in continuity
    assert "unclassified" in continuity
    assert "не поводом для INCONCLUSIVE" in continuity
    for role in ("continuity_reviewer", "style_reviewer"):
        assert "Если авторские решения об извлечении не переданы, верни []" in jobs.PROMPTS[role]


def test_quotes_with_changed_punctuation_or_repaired_pronouns_are_rejected(isolated_engine):
    with Session(isolated_engine) as db:
        project = literature.create_project(literature.ProjectCreate(title="Мир"), db)["id"]
        book = literature.create_book(project, literature.BookCreate(title="Книга"), db)["id"]
        text = "Лиса нашла ключ. Он лежал под столом!"
        scene = literature.create_scene(project, book, literature.SceneCreate(title="Сцена", text=text), db)
        base = {"subject": "Ключ", "predicate": "location", "value": "под столом",
                "modality": "narrated_observation", "holder": None, "basis_event_id": None}
        proposals = [
            {**base, "quote": "Он лежал под столом!"},
            {**base, "quote": "Он лежал под столом."},
            {**base, "quote": "Ключ лежал под столом!"},
            {**base, "quote": text},
        ]
        result = literature.save_ai_extractions(db, project, scene["id"], scene["revision_id"], proposals)
        assert len(result["ids"]) == 2
        assert [x["index"] for x in result["rejected"]] == [1, 2]
        assert all(x["reason"] == "INVALID_OR_AMBIGUOUS_EVIDENCE" for x in result["rejected"])
        facts = [db.get(literature.Fact, item) for item in result["ids"]]
        assert all(f.status == "proposal" for f in facts)
        assert [f.quote for f in facts] == [proposals[0]["quote"], text]


def test_retry_selects_exact_omission_without_echoing_model_instructions():
    quote = "Он оставил ключ."
    text = "Лиса остановилась. " + quote
    valid = {
        "category": "EXTRACTION_OMISSION",
        "evidence_status": "verified_quote",
        "quote": quote,
        "start_offset": text.index(quote),
        "end_offset": len(text),
        "quote_sha256": hashlib.sha256(quote.encode()).hexdigest(),
        "suggestion": "Произвольное указание модели",
    }
    assert retry_feedback(text, [
        {**valid, "start_offset": 0},
        {**valid, "quote_sha256": "wrong"},
        {**valid, "evidence_status": "unverified"},
    ]) == []
    assert retry_feedback(text, [valid, valid]) == [quote]


def test_retry_requires_unchanged_revision_and_linked_saved_review(isolated_engine):
    with Session(isolated_engine) as db:
        project = literature.create_project(literature.ProjectCreate(title="Мир"), db)["id"]
        book = literature.create_book(project, literature.BookCreate(title="Книга"), db)["id"]
        text = "Ключ остался в саду."
        scene = literature.create_scene(project, book, literature.SceneCreate(title="Сцена", text=text), db)
        source = {"scene_revision_id": scene["revision_id"], "text": text}
        issues = [{
            "category": "EXTRACTION_OMISSION", "evidence_status": "verified_quote",
            "quote": text, "start_offset": 0, "end_offset": len(text),
            "quote_sha256": hashlib.sha256(text.encode()).hexdigest(),
        }]
        coverage = {"kind": "final_validation", "source_manifest_hash": literature.manifest_hash(source)}
        report = literature.Validation(
            project_id=project, scene_id=scene["id"], revision_id=scene["revision_id"],
            status="FAIL", issues=issues, coverage=coverage,
        )
        db.add(report)
        db.flush()
        output = {"id": report.id, "issues": issues, "coverage": coverage}
        run = SimpleNamespace(
            kind="review", project_id=project, scene_id=scene["id"], source=source,
            steps=[{"role": "final_validate", "status": "FAIL", "output": output}],
        )
        feedback = jobs.review_retry_feedback(db, project, scene["id"], source, run)
        assert feedback == [text]
        assert jobs.review_retry_feedback(db, project, scene["id"], {**source, "scene_revision_id": "new"}, run) == []
        output["issues"] = []
        assert jobs.review_retry_feedback(db, project, scene["id"], source, run) == []
