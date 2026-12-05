"""Synthetic accepted evidence; no calls to external model providers."""

import json
import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import jobs, literature
from bookfactory.adapters import Result
from bookfactory.anchor_review import assess
from bookfactory.assertion_anchors import AssertionTimeAnchor, assertion_fingerprint
from bookfactory.branches import BranchHead, CanonCommit, main_branch


def accepted_fixture(db, project, scene, text, branch, at, value=None):
    result = literature.save_ai_extractions(db, project, scene["id"], scene["revision_id"], [{
        "subject": "Тим", "predicate": "scene_occurrence", "value": value or text,
        "quote": text, "modality": "narrated_observation", "holder": None, "basis_event_id": None,
    }])
    fact = db.get(literature.Fact, result["ids"][0])
    fact.status = "accepted"
    revision = db.get(literature.Revision, scene["revision_id"])
    anchor = AssertionTimeAnchor(
        id=literature.uid(), project_id=project, scene_id=scene["id"], revision_id=revision.id,
        fact_id=fact.id, fingerprint=assertion_fingerprint(fact, revision),
        at=at, calendar_id="story", layer="reality", justification="Синтетическое доказательство", version=1,
    )
    check = literature.Validation(
        id=literature.uid(), project_id=project, scene_id=scene["id"], revision_id=revision.id,
        status="PASS", coverage={}, issues=[],
    )
    db.add_all([anchor, check])
    db.flush()
    commit = CanonCommit(
        id=literature.uid(), project_id=project, branch_id=branch.id, parent_id=branch.canon_head_id,
        scene_id=scene["id"], revision_id=revision.id, validation_id=check.id,
        snapshot={scene["id"]: {"accepted_revision_id": revision.id}}, fact_ids=[fact.id],
    )
    db.add(commit)
    db.flush()
    branch.canon_head_id = commit.id
    db.get(literature.Scene, scene["id"]).accepted_revision_id = revision.id
    db.get(BranchHead, (branch.id, scene["id"])).accepted_revision_id = revision.id
    db.flush()
    return anchor, fact


def test_reviewers_receive_only_current_scene_accepted_evidence(isolated_engine, monkeypatch):
    with Session(isolated_engine) as db:
        project = literature.create_project(literature.ProjectCreate(title="Мир"), db)["id"]
        book = literature.create_book(project, literature.BookCreate(title="Книга"), db)["id"]
        first = literature.create_scene(project, book, literature.SceneCreate(title="Раньше", text="Тим открыл окно."), db)
        later = literature.create_scene(project, book, literature.SceneCreate(title="Позже", text="Тим нашёл тайну."), db)
        branch = main_branch(db, project)
        anchor, fact = accepted_fixture(db, project, first, "Тим открыл окно.", branch, 1000,
                                        value="Тайна будущей сцены")
        accepted_fixture(db, project, later, "Тим нашёл тайну.", branch, 2000)
        db.commit()
        before = jobs.scene_context(db, project, first["id"])
        evidence = before["accepted_scene_anchor_evidence"]
        assert len(evidence) == 1 and evidence[0]["quote"] == "Тим открыл окно."
        assert evidence[0]["revision_id"] == first["revision_id"] and evidence[0]["at"] == "1000"
        # Значение «Тайна будущей сцены» отсутствует в тексте сцены и является
        # выводом из будущих событий: оно не должно попадать в контекст модели.
        assert "value" not in evidence[0] and "value" in evidence[0]["redacted_fields"]
        assert evidence[0]["subject"] == "Тим" and evidence[0]["predicate"] == "scene_occurrence"
        assert "Тайна будущей сцены" not in json.dumps(evidence, ensure_ascii=False)
        assert "тайну" not in json.dumps(evidence, ensure_ascii=False)
        assert "accepted_scene_anchor_evidence" not in jobs.extractor_payload(before, "")
        head = db.get(BranchHead, (branch.id, first["id"]))
        head.accepted_revision_id = None
        db.flush()
        with pytest.raises(HTTPException):
            jobs.scene_context(db, project, first["id"])
        head.accepted_revision_id = first["revision_id"]
        db.flush()
        db.delete(head)
        db.flush()
        with pytest.raises(HTTPException):
            jobs.scene_context(db, project, first["id"])
        db.add(BranchHead(branch_id=branch.id, scene_id=first["id"],
                          draft_revision_id=first["revision_id"], accepted_revision_id=first["revision_id"]))
        db.flush()
        scene_row = db.get(literature.Scene, first["id"])
        scene_row.accepted_revision_id = None
        db.flush()
        with pytest.raises(HTTPException):
            jobs.scene_context(db, project, first["id"])
        scene_row.accepted_revision_id = first["revision_id"]
        db.flush()
        canonical_head = branch.canon_head_id
        branch.canon_head_id = None
        db.flush()
        with pytest.raises(HTTPException):
            jobs.scene_context(db, project, first["id"])
        branch.canon_head_id = canonical_head
        db.flush()
        old_hash = literature.manifest_hash(before)
        anchor.version += 1
        db.flush()
        assert literature.manifest_hash(jobs.scene_context(db, project, first["id"])) != old_hash
        assert fact.status == "accepted"
        anchor.fingerprint = "0" * 64
        db.flush()
        with pytest.raises(HTTPException):
            jobs.scene_context(db, project, first["id"])

    class Transport:
        def count_tokens(self, *_): return 5
        def generate(self, model, family, instruction, payload, limit, schema, stream=False):
            self.payload = json.loads(payload)
            return Result('{"findings":[],"summary":"ok","extraction_coverage":{"status":"PASS","reason":"ok"},"plan_compliance":{"status":"PASS","reason":"ok","quote":"Тим"}}' if model == "continuity_reviewer" else
                          '{"facts":[]}' if model == "extractor" else
                          '{"findings":[],"summary":"ok"}' if model == "style_reviewer" else "Текст", model, "fixture")
        def close(self): pass

    for role in ("writer", "extractor", "continuity_reviewer", "style_reviewer"):
        transport = Transport()
        monkeypatch.setattr(jobs, "adapter", lambda _: transport)
        jobs.call({"family": "responses", "model": role, "input_limit": 100000},
                  SimpleNamespace(provider="openai"), role, before, "", [], {})
        sources = transport.payload["источники"]
        assert ("accepted_scene_anchor_evidence" in sources) == (role in {"continuity_reviewer", "style_reviewer"})
        # Ни один провайдер не получает скрытое значение даже в составе доказательств.
        assert "Тайна будущей сцены" not in payload_text(transport.payload)


def payload_text(payload):
    return json.dumps(payload, ensure_ascii=False)


def test_prior_anchor_needs_two_complete_exact_independent_assessments():
    anchor = {"anchor_id": "a", "anchor_version": 1, "fingerprint": "f", "quote": "Тим открыл окно.", "redacted_fields": []}
    review = {k: anchor[k] for k in ("anchor_id", "anchor_version", "fingerprint", "quote")}
    review.update(status="PASS", reason="Цитата и время подтверждены")
    selected = {role: {"output": {"anchor_assessments": [dict(review)]}}
                for role in ("continuity_reviewer", "style_reviewer")}
    assert assess([anchor], selected, anchor["quote"], "PASS") == ([], [])
    assert "anchor_review_independence" in assess([anchor], selected, anchor["quote"], "INCONCLUSIVE")[0]
    for changed in ({"fingerprint": "other"}, {"anchor_version": 2}, {"anchor_version": True}, {"quote": "другая"}, {"reason": ""}, {"status": "INCONCLUSIVE"}):
        altered = {**selected, "style_reviewer": {"output": {"anchor_assessments": [review | changed]}}}
        assert assess([anchor], altered, anchor["quote"], "PASS")[0]
    for rows in ([], [review, review]):
        altered = {**selected, "style_reviewer": {"output": {"anchor_assessments": rows}}}
        assert "style_reviewer_anchor_coverage" in assess([anchor], altered, anchor["quote"], "PASS")[0]
    # Контрпример: модель ставит PASS, не видя скрытый смысл факта и не
    # подтверждая ограничение проверки. Такой PASS отклоняется.
    redacted_anchor = anchor | {"redacted_fields": ["value"]}
    assert "style_reviewer_anchor_evidence" in assess(
        [redacted_anchor], selected, anchor["quote"], "PASS")[0]
    # Явное признание ограничения не подтверждает скрытый смысл.
    scoped = {role: {"output": {"anchor_assessments": [dict(review, disclosure_scope="redacted")]}}
              for role in ("continuity_reviewer", "style_reviewer")}
    assert set(assess([redacted_anchor], scoped, anchor["quote"], "PASS")[0]) == {
        "continuity_reviewer_anchor_redacted", "style_reviewer_anchor_redacted"
    }
    # И наоборот: scope="redacted" для полностью раскрытой привязки недопустим.
    assert assess([anchor], scoped, anchor["quote"], "PASS")[0]
    failed = {**selected, "style_reviewer": {"output": {"anchor_assessments": [review | {"status": "FAIL"}]}}}
    assert assess([anchor], failed, anchor["quote"], "PASS")[1][0]["severity"] == "major"
    # Existing historical reports without this new evidence are unaffected.
    assert assess([], {}, "", None) == ([], [])
    assert "anchor_review_evidence" in assess([anchor | {"anchor_id": None}], selected, anchor["quote"], "PASS")[0]


@pytest.mark.parametrize("kind", ["review", "write"])
def test_accepted_scene_with_paraphrased_anchor_is_not_blocked(monkeypatch, kind):
    monkeypatch.setattr(jobs, "scene_context", lambda *_: {
        "scene_revision_id": "rev", "text": "Тим открыл окно.", "plan": {"id": "p"}, "style": {"id": "s"},
        "accepted_scene_anchor_evidence": [{"anchor_id": "a", "value": "Перефраз", "redacted_fields": []}],
    })
    class ReachedSceneLookup(Exception): pass
    def reached(*_): raise ReachedSceneLookup()
    monkeypatch.setattr(literature, "scene", reached)
    with pytest.raises(ReachedSceneLookup):
        jobs.start(None, jobs.TaskInput(project_id="p", scene_id="s", kind=kind))


def test_empty_new_draft_is_not_blocked_by_anchor_preflight(monkeypatch):
    monkeypatch.setattr(jobs, "scene_context", lambda *_: {
        "scene_revision_id": "new", "text": "", "accepted_scene_anchor_evidence": [],
    })
    class ReachedSceneLookup(Exception): pass
    def reached(*_): raise ReachedSceneLookup()
    monkeypatch.setattr(literature, "scene", reached)
    with pytest.raises(ReachedSceneLookup):
        jobs.start(None, jobs.TaskInput(project_id="p", scene_id="s", kind="write"))


def test_final_validation_cannot_accept_unreviewed_anchor_snapshot(isolated_engine, monkeypatch):
    with Session(isolated_engine) as db:
        project = literature.create_project(literature.ProjectCreate(title="Мир"), db)["id"]
        book = literature.create_book(project, literature.BookCreate(title="Книга"), db)["id"]
        scene = literature.create_scene(project, book, literature.SceneCreate(title="Сцена", text="Тим открыл окно."), db)
        source = {"scene_revision_id": scene["revision_id"], "world": {"frame": None},
                  "accepted_scene_anchor_evidence": [{"anchor_id": "a", "anchor_version": 1,
                    "fingerprint": "f", "quote": "Тим открыл окно.", "redacted_fields": []}]}
        monkeypatch.setattr(jobs, "scene_context", lambda *_: source)
        report = literature.final_validate(db, project, scene["id"], scene["revision_id"], source, [])
        assert report["status"] == "INCONCLUSIVE"
        assert "anchor_review_independence" in report["coverage"]["not_run"]
        assert "continuity_reviewer_anchor_coverage" in report["coverage"]["not_run"]
        assert "style_reviewer_anchor_coverage" in report["coverage"]["not_run"]
