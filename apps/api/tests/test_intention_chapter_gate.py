"""No provider calls; synthetic unsupported intention evidence."""

import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import chapter_audits, lqe_chapters


@pytest.mark.parametrize("markers", [[{"fact_id": "f"}], {}, "unsupported"])
def test_unsupported_chapter_intentions_cannot_pass(markers):
    manifest = {"kind": lqe_chapters.KIND, "accepted_intentions": markers}
    row = SimpleNamespace(manifest=manifest)
    assert not chapter_audits.verified_branch_audit(None, row, "b")
    assert not chapter_audits.verified_literary_audit(None, row)
    with pytest.raises(HTTPException):
        lqe_chapters.current_manifest(None, row)
    with pytest.raises(ValueError):
        lqe_chapters.assess(manifest, {})


def test_lqe_cannot_report_success_with_unsupported_intentions():
    row = SimpleNamespace(manifest={"accepted_intentions": [{"fact_id": "f"}]},
                          report=None, status="running", error=None, lease=1)
    lqe_chapters.finish(row, {})
    assert row.status == "INCONCLUSIVE"
def test_branch_intention_coverage_is_bound_to_source_and_complete():
    from bookfactory.chapter_audits import checked_intentions
    row = {"fact_id": "f", "scene_id": "s", "revision_id": "r", "evidence_hash": "a" * 64,
           "quote": "Тим решил уйти.", "value": "уйти", "actor_entity_id": "tim",
           "calendar_id": "story", "at": "10", "layer": "reality", "visibility": "actor_only"}
    manifest = {"accepted_intentions": [row], "intention_sources": [
        {"scene_id": "s", "revision_id": "r", "text": "Тим решил уйти."}]}
    answer = {key: row[key] for key in ("fact_id", "revision_id", "evidence_hash", "quote")}
    answer.update(status="PASS", reason="Цитата подтверждает намерение")
    assert checked_intentions(manifest, {"intention_coverage": [answer]})
    assert not checked_intentions(manifest, {"intention_coverage": []})
    assert not checked_intentions(manifest, {"intention_coverage": [{**answer, "status": "FAIL"}]})
    assert not checked_intentions(manifest, {"intention_coverage": [{**answer, "evidence_hash": "b" * 64}]})
    import pytest
    with pytest.raises(ValueError):
        checked_intentions({**manifest, "intention_sources": []}, {"intention_coverage": [answer]})


def test_both_branch_review_reports_must_cover_each_intention(monkeypatch):
    from bookfactory import independent_audits, literature
    text = "Тим решил уйти."
    intention = {"fact_id": "f", "scene_id": "s", "revision_id": "r", "evidence_hash": "a" * 64,
                 "quote": text, "value": "уйти", "actor_entity_id": "tim", "calendar_id": "story",
                 "at": "10", "layer": "reality", "visibility": "actor_only"}
    manifest = {"scenes": [{"revision_id": "r", "text": text}], "accepted_intentions": [intention],
                "intention_sources": [{"scene_id": "s", "revision_id": "r", "text": text}]}
    answer = {key: intention[key] for key in ("fact_id", "revision_id", "evidence_hash", "quote")}
    answer.update(status="PASS", reason="Подтверждено")
    report = {"summary": "Синтетический ответ", "findings": [], "problems": [],
              "manifest_sha256": literature.manifest_hash(manifest), "intention_coverage": [answer]}
    for dimension in chapter_audits.DIMENSIONS:
        report[dimension] = {"status": "PASS", "reason": "Подтверждено"}
    row = SimpleNamespace(manifest=manifest, manifest_sha256=report["manifest_sha256"],
                          primary_report=report, verification_report=dict(report))
    monkeypatch.setattr(independent_audits, "verified", lambda *args: True)
    assert chapter_audits.verified_branch_audit(None, row, "b")
    row.verification_report = {**report, "intention_coverage": []}
    assert not chapter_audits.verified_branch_audit(None, row, "b")
