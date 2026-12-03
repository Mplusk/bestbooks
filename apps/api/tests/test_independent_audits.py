"""Synthetic transport evidence; no external model calls."""
from types import SimpleNamespace
import os
import pytest
from fastapi import HTTPException
os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import independent_audits as independent

def test_missing_or_malformed_call_cannot_prove_different_models():
    good = {"calls": [{"model": "model-b"}]}
    for bad in ({"calls": [{"model": "model-a"}, None]}, {"calls": [{"model": ""}]},
                {"calls": []}, {"calls": [{"model": "model-b"}]},
                {"calls": [{"model": "model-a"}, {"model": "changed-version"}]},
                {"segments": [{"output": {"_actual_model": "model-a"}}, None],
                 "synthesis": {"output": {"_actual_model": "model-a"}}}):
        assert not independent.different(bad, good)

def test_actual_models_must_match_known_resolved_versions():
    first = {"calls": [{"model": "models/a"}]}
    second = {"calls": [{"model": "b"}]}
    assert independent.matches_pinned(first, second, {"primary_resolved_model": "a", "resolved_model": "b"})
    assert not independent.matches_pinned(first, second, {"primary_resolved_model": "a", "resolved_model": "different"})

@pytest.mark.parametrize('which', ['primary', 'verifier'])
def test_preflight_rejects_cross_alias_even_if_one_resolved_version_is_unknown(monkeypatch, which):
    primary = {'model': 'primary', 'connection_id': 'a'}
    verifier = {'model': 'second', 'connection_id': 'b'}
    monkeypatch.setattr(independent.providers, 'effective', lambda *_: {
        'version': 1, 'bindings': {'continuity_reviewer': verifier}})
    def binding(_db, selected):
        name = selected['model']
        resolved = ('second' if name == 'primary' and which == 'primary' else
                    'primary' if name == 'second' and which == 'verifier' else None)
        return (SimpleNamespace(generation=1, provider='openai'),
                SimpleNamespace(input_limit=1000, output_limit=1000,
                                probes={'resolved/responses': resolved}), 'responses')
    monkeypatch.setattr(independent.providers, 'get_binding', binding)
    monkeypatch.setattr(independent.providers, 'require_operation', lambda *_: None)
    with pytest.raises(HTTPException):
        independent.choose(None, 'p', 'b', primary)

def test_primary_failure_cannot_be_promoted_by_second_pass(monkeypatch):
    monkeypatch.setattr(independent, "current", lambda *_: True)
    first = {"calls": [{"model": "first"}]}
    second = {"calls": [{"model": "second"}]}
    for status in ("FAIL", "INCONCLUSIVE"):
        item = SimpleNamespace(audit_phase="primary", status=status, report=first,
            verification_binding={}, project_id="p", binding={}, error="первый вывод", due=0, lease=0,
            primary_report=None, primary_status=None, primary_error=None,
            verification_report=None, verification_status=None)
        independent.finish_phase(None, item, "b")
        assert item.status == "queued" and item.primary_status == status
        item.status, item.report = "PASS", second
        independent.finish_phase(None, item, "b")
        assert item.audit_phase == "complete" and item.status == status
        assert item.report == first and item.verification_report == second

def test_release_revalidates_both_full_reports_and_every_call(monkeypatch):
    from bookfactory.book_audits import verified_book_audit
    from bookfactory.literature import manifest_hash
    monkeypatch.setattr(independent, 'current', lambda *_: True)
    manifest = {'book_id': 'b', 'scenes': [{'scene_id': 's', 'revision_id': 'r', 'text': 'Уникальная цитата'}], 'previous_releases': []}
    digest = manifest_hash(manifest)
    coverage = {'status': 'PASS', 'reason': 'Проверено'}
    report = {'summary': 'Готово', 'findings': [], 'chapter_coverage': coverage,
              'series_coverage': coverage, 'anchor_coverage': [], 'problems': [],
              'method': 'complete_text', 'manifest_sha256': digest, 'calls': [{'model': 'first'}]}
    second = {**report, 'calls': [{'model': 'second'}]}
    item = SimpleNamespace(audit_phase='complete', status='PASS', primary_status='PASS',
        verification_status='PASS', report=report, primary_report=report, verification_report=second,
        verification_binding={}, binding={}, project_id='p', book_id='b', manifest=manifest, manifest_sha256=digest)
    assert verified_book_audit(None, item)
    for changed in ({**second, 'summary': ''}, {**second, 'chapter_coverage': None},
                    {**second, 'calls': [{'model': 'second'}, None]},
                    {**second, 'findings': [{'revision_id': 'r', 'severity': 'minor', 'quote': 'нет',
                                             'category': 'plot', 'message': 'x', 'suggestion': 'y'}]}):
        item.verification_report = changed
        assert not verified_book_audit(None, item)

def test_atomic_chapter_acceptance_requires_both_complete_reports(monkeypatch):
    from bookfactory.chapter_audits import verified_branch_audit, DIMENSIONS
    from bookfactory.literature import manifest_hash
    monkeypatch.setattr(independent, 'current', lambda *_: True)
    manifest = {'scenes': [{'revision_id': 'r', 'text': 'Исходный текст'}]}
    digest = manifest_hash(manifest)
    report = {'summary': 'Подтверждено', 'findings': [], 'problems': [], 'manifest_sha256': digest,
              'actual_model': 'first', **{x: {'status': 'PASS', 'reason': 'Проверено'} for x in DIMENSIONS}}
    second = {**report, 'actual_model': 'second'}
    item = SimpleNamespace(audit_phase='complete', status='PASS', primary_status='PASS',
        verification_status='PASS', report=report, primary_report=report, verification_report=second,
        verification_binding={}, binding={}, project_id='p', manifest=manifest, manifest_sha256=digest)
    assert verified_branch_audit(None, item, 'b')
    item.verification_report = {**second, 'continuity': {'status': 'PASS', 'reason': ''}}
    assert not verified_branch_audit(None, item, 'b')
