"""Synthetic provider-shaped evidence; no remote model calls occur."""

import copy
import json
import os
import json
import pytest
from fastapi import HTTPException
from sqlalchemy.orm import sessionmaker
from types import SimpleNamespace
from types import SimpleNamespace

os.environ.setdefault("DATABASE_URL", "sqlite://")

from bookfactory import intention_audit_evidence as audit, literature, audit_worker
from bookfactory.omission_canon import OmissionCanonProvenance
from bookfactory.release_anchors import require_coverage
from test_omission_canon_e2e import _prepare, _admit


def test_manifest_is_private_scoped_and_rechecks_full_provenance(isolated_engine):
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    with factory.begin() as db:
        _admit(db, _prepare(db))
        scene = db.get(literature.Scene, "s")
        rows = audit.accepted_intention_manifest(db, "p", [scene])
        assert len(rows) == 1
        assert rows[0]["at"] == "101" and rows[0]["calendar_id"] == "story"
        assert rows[0]["visibility"] == "actor_only" and rows[0]["actor_entity_id"] == "tim"
        assert rows[0]["quote"] == "Тим решил показать письмо Соне."
        audit.require_current_intentions(db, "p", [scene], rows)
        stale = copy.deepcopy(rows)
        stale[0]["at"] = "102"
        with pytest.raises(HTTPException):
            audit.require_current_intentions(db, "p", [scene], stale)
        with pytest.raises(HTTPException):
            audit.accepted_intention_manifest(db, "other-project", [scene])
        link = db.query(OmissionCanonProvenance).one()
        link.evidence_hash = "0" * 64
        db.flush()
        with pytest.raises(HTTPException):
            audit.require_current_intentions(db, "p", [scene], rows)


def test_empty_scope_does_not_claim_foreign_fact(isolated_engine):
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    with factory.begin() as db:
        _admit(db, _prepare(db))
        assert audit.accepted_intention_manifest(db, "p", []) == []
        with pytest.raises(HTTPException):
            audit.require_current_intentions(db, "p", [], [{"fact_id": "new-fact"}])


@pytest.mark.parametrize("manifest", [
    {"accepted_intentions": [{"fact_id": "f"}]},
    {"accepted_intentions": {}},
    {"previous_releases": [{"manifest": {"accepted_intentions": [{"fact_id": "f"}]}}]},
])
def test_release_guard_refuses_uncovered_current_or_previous_intentions(manifest):
    with pytest.raises(ValueError):
        require_coverage(manifest, {"anchor_coverage": []})


def test_release_guard_remains_compatible_without_intentions():
    require_coverage({}, {"anchor_coverage": []})


@pytest.mark.parametrize("scenes", [
    [{"scene_id": "s", "revision_id": "r", "text": "Тим решил уйти."},
     {"scene_id": "s", "revision_id": "r", "text": "Тим решил уйти."}],
    [{"scene_id": "s", "revision_id": "r", "text": "Тим ушёл."},
     {"scene_id": "s", "revision_id": "r", "text": "Тим решил уйти."}],
    [{"scene_id": "s", "revision_id": "r", "text": None}],
])
def test_intention_manifest_rejects_ambiguous_scene_sources(scenes):
    """A forged duplicate must never select a convenient quotation by dict overwrite."""
    manifest = {"scenes": scenes, "previous_releases": [], "accepted_intentions": [
        {"scene_id": "s", "revision_id": "r", "quote": "Тим решил уйти."}]}
    with pytest.raises(ValueError):
        audit.manifest_intentions(manifest)


def test_coverage_requires_every_original_revision_and_evidence():
    row = {"fact_id": "f", "revision_id": "r", "evidence_hash": "a" * 64,
           "quote": "Тим задумался.", "value": "показать письмо", "actor_entity_id": "tim",
           "calendar_id": "story", "at": "10", "layer": "reality", "visibility": "actor_only"}
    answer = {k: row[k] for k in ("fact_id", "revision_id", "evidence_hash", "quote")}
    answer.update(status="PASS", reason="Подтверждено цитатой")
    assert audit.validate_intention_coverage([row], [answer]) == ([], False)
    for bad in ([], [answer, answer], [{**answer, "revision_id": "other"}],
                [{**answer, "evidence_hash": "b" * 64}], [{**answer, "reason": ""}],
                [{**answer, "quote": "Подмена"}]):
        assert audit.validate_intention_coverage([row], bad)[0]
    assert audit.validate_intention_coverage([row], [{**answer, "status": "FAIL"}])[1]
    assert audit.validate_intention_coverage([row], [{**answer, "status": "INCONCLUSIVE"}])[0]


def test_chunked_audit_requires_scene_coverage_not_synthesis_only():
    text = "Тим задумался."
    row = {"fact_id": "f", "scene_id": "s", "revision_id": "r", "evidence_hash": "a" * 64,
           "quote": text, "value": "показать письмо", "actor_entity_id": "tim",
           "calendar_id": "story", "at": "10", "layer": "reality", "visibility": "actor_only"}
    answer = {k: row[k] for k in ("fact_id", "revision_id", "evidence_hash", "quote")}
    answer.update(status="PASS", reason="Подтверждено")
    manifest = {"book_id": "b", "scenes": [{"scene_id": "s", "revision_id": "r", "text": text, "source": {}}],
                "previous_releases": [], "accepted_intentions": [row]}

    class Transport:
        def __init__(self, omit): self.omit, self.inputs = omit, []
        def count_tokens(self, model, material): return 5000 if '"книги"' in material else 10
        def generate(self, model, family, instruction, payload, limit, schema):
            data = json.loads(payload); self.inputs.append(data)
            scene = "сцена" in data
            out = {"summary": "ok", "findings": [], "chapter_coverage": {"status": "PASS", "reason": "ok"},
                   "series_coverage": {"status": "PASS", "reason": "ok"}, "anchor_coverage": [],
                   "intention_coverage": [] if scene and self.omit else [answer]}
            return SimpleNamespace(text=json.dumps(out, ensure_ascii=False), model=model, response_id="fake", usage={}, hops=[])
    for omit, expected in ((True, "INCONCLUSIVE"), (False, "PASS")):
        transport = Transport(omit)
        report = audit_worker.review_book(transport, {"model": "fake", "family": "test"}, manifest, 1000, 1000)
        assert report["chapter_coverage"]["status"] == expected
        assert report["intention_coverage"] == [answer]
        assert transport.inputs[-1]["сводки"][0]["intention_coverage"] == ([] if omit else [answer])
        assert transport.inputs[0]["намерения"] == [row]


def test_intention_coverage_requires_exact_complete_evidence():
    row = {"fact_id": "f", "revision_id": "r", "evidence_hash": "a" * 64,
           "quote": "Тим задумался.", "value": "вернуться", "actor_entity_id": "tim",
           "calendar_id": "story", "at": "10", "layer": "reality", "visibility": "actor_only"}
    covered = {key: row[key] for key in ("fact_id", "revision_id", "evidence_hash", "quote")}
    covered.update(status="PASS", reason="Цитата подтверждает намерение")
    assert audit.validate_intention_coverage([row], [covered]) == ([], False)
    assert audit.validate_intention_coverage([row], [{**covered, "status": "FAIL"}]) == ([], True)
    for bad in ([], [covered, covered], [{**covered, "quote": "другая"}],
                [{**covered, "evidence_hash": "b" * 64}], [{**covered, "reason": " "}]):
        problems, _ = audit.validate_intention_coverage([row], bad)
        assert problems


@pytest.mark.parametrize("missing_scene,missing_synthesis,expected", [
    (False, False, "PASS"), (True, False, "INCONCLUSIVE"), (False, True, "INCONCLUSIVE"),
])
def test_chunked_audit_requires_scene_and_synthesis_coverage(missing_scene, missing_synthesis, expected):
    from bookfactory.audit_worker import review_book

    row = {"fact_id": "f", "scene_id": "s", "revision_id": "r", "evidence_hash": "a" * 64,
           "quote": "Тим задумался.", "value": "вернуться", "actor_entity_id": "tim",
           "calendar_id": "story", "at": "10", "layer": "reality", "visibility": "actor_only"}
    scene = {"scene_id": "s", "revision_id": "r", "text": row["quote"], "source": {}}
    manifest = {"book_id": "b", "scenes": [scene], "previous_releases": [], "accepted_intentions": [row]}
    covered = {key: row[key] for key in ("fact_id", "revision_id", "evidence_hash", "quote")}
    covered.update(status="PASS", reason="Проверено")

    class Transport:
        def count_tokens(self, model, material):
            return 5000 if '"книги"' in material else 10

        def generate(self, model, family, instruction, payload, limit, schema):
            data = json.loads(payload)
            is_scene = "сцена" in data
            omitted = missing_scene if is_scene else missing_synthesis
            report = {"summary": "ok", "findings": [], "anchor_coverage": [],
                      "chapter_coverage": {"status": "PASS", "reason": "ok"},
                      "series_coverage": {"status": "PASS", "reason": "ok"},
                      "intention_coverage": [] if omitted else [covered]}
            return SimpleNamespace(text=json.dumps(report, ensure_ascii=False), model=model,
                                   response_id="synthetic", usage={}, hops=[])

    report = review_book(Transport(), {"model": "synthetic", "family": "test"}, manifest, 1000, 1000)
    assert report["method"] == "scene_reviews_and_series_synthesis"
    assert report["chapter_coverage"]["status"] == expected
