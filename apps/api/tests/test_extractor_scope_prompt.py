"""Synthetic transport and isolated DB only: no model or manuscript is contacted."""

import copy
import hashlib
import json
import os
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import jobs, literature
from bookfactory.adapters import Result
from bookfactory.branches import main_branch
from bookfactory.scene_occurrences import assess_occurrence


def test_extractor_receives_scope_instruction_but_no_canon(monkeypatch):
    class Synthetic:
        def count_tokens(self, *_): return 1
        def generate(self, model, family, instruction, payload, output, schema, stream=False):
            self.instruction, self.payload = instruction, json.loads(payload)
            return Result('{"facts": []}', model, "fixture")
        def close(self): pass

    transport = Synthetic()
    monkeypatch.setattr(jobs, "adapter", lambda _: transport)
    source = {"text": "Окно смотрело в сад. Тим передал письмо.",
              "canon": [{"subject": "PRIVATE_OTHER_SCENE"}],
              "accepted_scene_anchor_evidence": [{"subject": "PRIVATE_ANCHOR"}]}
    record = jobs.call({"family": "responses", "model": "synthetic", "input_limit": 10000},
        SimpleNamespace(provider="openai"), "extractor", source, "", [], {})
    assert "не превращай метафору в событие" in transport.instruction
    assert "не угадывая участника или смысл" in transport.instruction
    assert "Сюжетно, причинно или хронологически значимое действие" in transport.instruction
    assert "value должна посимвольно" in transport.instruction
    assert "Лиса нашла пропавший ключ" in transport.instruction
    assert "Лиса положила найденный ключ в карман" in transport.instruction
    assert "Лиса решила показать ключ кроту" in transport.instruction
    assert "Под столом нашёлся ключ" in transport.instruction
    assert "PRIVATE_OTHER_SCENE" not in json.dumps(transport.payload)
    assert "PRIVATE_ANCHOR" not in json.dumps(transport.payload)
    assert record["prompt_sha256"] == hashlib.sha256(transport.instruction.encode()).hexdigest()
    assert record["transport"] == "test"


@pytest.mark.parametrize("quote,actor_kind,second_status,expected", [
    ("Тим помахал лапой.", "character", "PASS", "pass"),
    ("Окно смотрело в сад.", "item", "PASS", "blocked"),
    ("Тим передал письмо Соне.", "character", "FAIL", "issue"),
    ("Он передал письмо.", "character", "INCONCLUSIVE", "blocked"),
    ("Лиса нашла пропавший ключ.", "character", "FAIL", "issue"),
    ("Лиса положила найденный ключ в карман.", "character", "FAIL", "issue"),
    ("Лиса решила показать ключ кроту.", "character", "FAIL", "issue"),
    ("Под столом нашёлся ключ.", "character", "FAIL", "issue"),
])
def test_occurrence_requires_independent_scope_assessment(quote, actor_kind, second_status, expected):
    # Reviewer outcomes are fabricated labels, not proof of real model quality.
    fact = SimpleNamespace(id="fact", subject="Тим", modality="narrated_observation", value=quote,
                           quote=quote, holder=None, basis_event_id=None, quote_sha256="hash")
    actor = SimpleNamespace(id="actor", kind=actor_kind, name="Тим", aliases=[])
    frame = {"at": 1, "reading_order": 1, "layer": "reality"}
    def assessment(status):
        return {"status": "succeeded", "output": {"occurrence_assessments": [
            {"subject": "Тим", "quote": quote, "status": status,
             "actor_reason": "Синтетическая оценка действующего лица",
             "scope_reason": "Синтетическая оценка последствий"}]}}
    selected = {"continuity_reviewer": assessment("PASS"), "style_reviewer": assessment(second_status)}
    missing, issues, accepted = assess_occurrence(fact, actor, frame, [], [],
        {"minor_details": "allow_after_review", "canon": []}, selected)
    assert bool(accepted) == (expected == "pass")
    assert bool(issues) == (expected == "issue")
    assert bool(missing) == (expected == "blocked")


def test_synthetic_extraction_never_changes_accepted_canon_or_revision(isolated_engine):
    with Session(isolated_engine) as db:
        project = literature.create_project(literature.ProjectCreate(title="Мир"), db)["id"]
        book = literature.create_book(project, literature.BookCreate(title="Книга"), db)["id"]
        scene = literature.create_scene(project, book, literature.SceneCreate(title="Сцена",
            text="Окно смотрело в сад. Тим передал письмо Соне."), db)
        accepted = literature.Fact(id=literature.uid(), project_id=project, subject="Соня",
            predicate="status", value="жива", status="accepted")
        db.add(accepted)
        db.flush()
        before = (main_branch(db, project).canon_head_id, scene["revision_id"],
                  copy.deepcopy([(f.id, f.subject, f.predicate, f.value) for f in db.scalars(
                      select(literature.Fact).where(literature.Fact.project_id == project,
                                                    literature.Fact.status == "accepted"))]))
        quote = "Тим передал письмо Соне."
        result = literature.save_ai_extractions(db, project, scene["id"], scene["revision_id"], [{
            "subject": "Тим", "predicate": "unclassified", "value": "передал письмо Соне",
            "quote": quote, "modality": "narrated_observation", "holder": None, "basis_event_id": None}])
        assert result["status"] == "PROPOSED" and len(result["ids"]) == 1
        proposal = db.get(literature.Fact, result["ids"][0])
        assert proposal.status == "proposal" and proposal.predicate == "unclassified"
        after = (main_branch(db, project).canon_head_id,
                 literature.scene(db, project, scene["id"]).revision_id,
                 [(f.id, f.subject, f.predicate, f.value) for f in db.scalars(
                     select(literature.Fact).where(literature.Fact.project_id == project,
                                                   literature.Fact.status == "accepted"))])
        assert after == before
