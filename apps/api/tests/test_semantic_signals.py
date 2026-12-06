"""Deterministic screening only; no model or external transport is used."""

from bookfactory.semantic_signals import MAX_CHARACTERS, analyze
from bookfactory.revision_impact import analyze as compare
from bookfactory.literature import digest
from types import SimpleNamespace


def revision(ident, text, parent=None):
    return SimpleNamespace(id=ident, scene_id="scene", text=text, parent_id=parent, sha256=digest(text))


def test_changed_intention_and_negation_are_observations_not_fact_proof():
    old, new = 'Тим не хотел уходить утром.', 'Тим ушёл вечером.'
    report = analyze(old, new)
    signals = {x['kind']: x for x in report['signals']}
    assert signals['negation']['observation'] == 'changed'
    assert signals['intention']['observation'] == 'changed'
    assert signals['time']['observation'] == 'changed'
    assert report['status'] == 'needs_review' and report['can_reuse_checks'] is False
    for signal in report['signals']:
        for key, text in [('before_evidence', old), ('after_evidence', new)]:
            for item in signal[key]:
                assert text[item['start']:item['end']] == item['quote']


def test_same_signals_do_not_claim_meaning_unchanged():
    report = analyze('Тим дал письмо Соне.', 'Соня дала письмо Тиму.')
    assert all(x['observation'] == 'not_observed' for x in report['signals'])
    assert report['status'] == 'needs_review' and not report['can_reuse_checks']


def test_partial_scan_is_explicit_and_never_licenses_reuse():
    report = analyze('а' * MAX_CHARACTERS, 'а' * (MAX_CHARACTERS + 1) + ' не')
    assert report['complete_scan'] is False and not report['can_reuse_checks']


def test_revision_preview_binds_advisory_to_valid_direct_child():
    old = revision('a', 'Тим хотел уйти.')
    new = revision('b', 'Тим ушёл.', 'a')
    report = compare(old, new)
    assert report['before_revision_id'] == 'a' and report['after_revision_id'] == 'b'
    assert report['semantic_impact'] == 'not_checked'
    assert report['semantic_signals']['status'] == 'needs_review'
    assert not report['can_reuse_checks']
