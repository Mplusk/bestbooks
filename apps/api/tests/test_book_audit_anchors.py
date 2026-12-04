"""Frozen time anchors must be covered by book auditors; no live provider calls."""

import json
import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import assertion_anchors, audit_worker, book_audits, literature


def test_frozen_anchor_uses_current_accepted_fact_not_original_id(isolated_engine):
    with Session(isolated_engine, expire_on_commit=False) as db:
        project = literature.create_project(literature.ProjectCreate(title="Мир"), db)["id"]
        book = literature.create_book(project, literature.BookCreate(title="Книга"), db)["id"]
        scene = literature.create_scene(project, book, literature.SceneCreate(
            title="Сцена", text="Ключ лежал на столе. Стол был чистым."
        ), db)
        data = {'subject': 'ключ', 'predicate': 'location', 'value': 'стол',
                'quote': 'Ключ лежал на столе.', 'modality': 'narrated_observation',
                'holder': None, 'basis_event_id': None}
        old = literature.save_ai_extractions(db, project, scene['id'], scene['revision_id'], [data])['ids'][0]
        new = literature.save_ai_extractions(db, project, scene['id'], scene['revision_id'], [data])['ids'][0]
        accepted = db.get(literature.Fact, new)
        accepted.status = 'accepted'
        row = db.get(literature.Scene, scene['id'])
        row.accepted_revision_id = scene['revision_id']
        revision = db.get(literature.Revision, scene['revision_id'])
        old_fact = db.get(literature.Fact, old)
        anchor = assertion_anchors.AssertionTimeAnchor(
            project_id=project, scene_id=row.id, revision_id=revision.id, fact_id=old,
            fingerprint=assertion_anchors.assertion_fingerprint(old_fact, revision),
            at=9007199254740993, calendar_id='story', layer='reality',
            justification='По тексту', version=1)
        db.add(anchor)
        db.flush()
        frozen = book_audits.accepted_anchor_manifest(db, project, [row])
        assert frozen[0]['fact_id'] == new and frozen[0]['fact_id'] != old
        assert frozen[0]['at'] == '9007199254740993'
        unanchored = literature.save_ai_extractions(db, project, scene['id'], scene['revision_id'], [{
            'subject': 'стол', 'predicate': 'status', 'value': 'чистым',
            'quote': 'Стол был чистым.', 'modality': 'narrated_observation',
            'holder': None, 'basis_event_id': None,
        }])['ids'][0]
        db.get(literature.Fact, unanchored).status = 'accepted'
        db.flush()
        with pytest.raises(HTTPException, match='Принятый временной факт не имеет привязки'):
            book_audits.accepted_anchor_manifest(db, project, [row])
        db.get(literature.Fact, unanchored).status = 'superseded'
        accepted.quote_sha256 = '0' * 64
        db.flush()
        with pytest.raises(HTTPException):
            book_audits.accepted_anchor_manifest(db, project, [row])


def anchor(id='a', revision='r', quote='Ключ лежал.'):
    return {'id': id, 'scene_id': 's', 'revision_id': revision, 'at': '10', 'calendar_id': 'story',
            'layer': 'reality', 'assertion': {'quote': quote}}


def coverage(a, status='PASS'):
    return {'anchor_id': a['id'], 'revision_id': a['revision_id'],
            'quote': a['assertion']['quote'], 'status': status, 'reason': 'Проверено'}


@pytest.mark.parametrize('bad', [[], [{'anchor_id': 'other'}],
    [coverage(anchor(), 'INCONCLUSIVE')], [coverage(anchor()), coverage(anchor())],
    [{**coverage(anchor()), 'quote': 'выдумка'}]])
def test_anchor_coverage_fails_closed(bad):
    problems, _ = book_audits.validate_anchor_coverage([anchor()], bad)
    assert problems


def test_anchor_coverage_failure_is_not_a_pass():
    problems, failed = book_audits.validate_anchor_coverage([anchor()], [coverage(anchor(), 'FAIL')])
    assert not problems and failed


def test_complete_audit_requires_current_evidence_for_every_anchor(isolated_engine, monkeypatch):
    from bookfactory import independent_audits
    monkeypatch.setattr(independent_audits, 'current', lambda *_: True)
    a = anchor()
    manifest = {'book_id': 'b', 'scenes': [{'scene_id': 's', 'revision_id': 'r', 'text': 'Ключ лежал.'}],
                'previous_releases': [], 'assertion_time_anchors': [a]}
    with Session(isolated_engine, expire_on_commit=False) as db:
        project = literature.create_project(literature.ProjectCreate(title='Мир'), db)['id']
        book = literature.create_book(project, literature.BookCreate(title='Книга'), db)['id']
        monkeypatch.setattr(book_audits, 'build_book_manifest', lambda *_: manifest)
        def finish(covers, current_manifest=manifest):
            run = book_audits.BookAudit(id=literature.uid(), project_id=project, book_id=book,
                status='running', fence=1, manifest=current_manifest,
                manifest_sha256=literature.manifest_hash(current_manifest), binding={},
                verification_binding={"independent_review_method": "blind-source-only-v1", 'provider':'test', 'model':'second'})
            db.add(run)
            db.flush()
            report = {'summary': 'ok', 'findings': [], 'anchor_coverage': covers,
                      'chapter_coverage': {'status': 'PASS', 'reason': 'ok'},
                      'series_coverage': {'status': 'PASS', 'reason': 'ok'},
                      'method': 'complete_text', 'calls': [{'model': 'first'}]}
            result = book_audits.complete_book_audit(db, run.id, 1, report=report)
            if result['status'] == 'queued':
                run.status, run.fence = 'running', 2
                report['calls'] = [{'model': 'second'}]
                result = book_audits.complete_book_audit(db, run.id, 2, report=report)
            return result
        assert finish([])['status'] == 'INCONCLUSIVE'
        assert finish([coverage(a)])['status'] == 'PASS'
        assert finish([coverage(a, 'FAIL')])['status'] == 'FAIL'
        changed = {**manifest, 'assertion_time_anchors': [{**a, 'at': '11'}]}
        assert finish([coverage(a)], changed)['status'] == 'paused_stale'


def test_multiple_passes_must_cover_anchor_in_scene_and_synthesis():
    a = anchor()
    scene = {'scene_id': 's', 'revision_id': 'r', 'text': 'Ключ лежал.', 'source': {}}
    manifest = {'book_id': 'b', 'scenes': [scene], 'previous_releases': [],
                'assertion_time_anchors': [a]}

    class Transport:
        def __init__(self, omit_scene, scene_series='PASS', scene_anchor='PASS', scene_reason='ok'):
            self.omit_scene = omit_scene
            self.scene_series = scene_series
            self.scene_anchor = scene_anchor
            self.scene_reason = scene_reason
            self.payloads = []
            self.instructions = []

        def count_tokens(self, model, material):
            return 5000 if '"книги"' in material else 10

        def generate(self, model, family, instruction, payload, limit, schema):
            data = json.loads(payload)
            self.payloads.append(data)
            self.instructions.append(instruction)
            scene_pass = 'сцена' in data
            out = {'summary': 'ok', 'findings': [],
                   'chapter_coverage': {'status': 'PASS', 'reason': 'ok'},
                   'series_coverage': {'status': self.scene_series if scene_pass else 'PASS', 'reason': self.scene_reason if scene_pass else 'ok'},
                   'anchor_coverage': [] if scene_pass and self.omit_scene else [coverage(a, self.scene_anchor if scene_pass else 'PASS')]}
            return SimpleNamespace(text=json.dumps(out, ensure_ascii=False), model=model,
                                   response_id='fixture', usage={}, hops=[])

    binding = {'model': 'fixture', 'family': 'test'}
    api = Transport(omit_scene=True)
    report = audit_worker.review_book(api, binding, manifest, 1000, 1000, primary_report={'sentinel': 'FIRST_REPORT_SECRET'})
    assert report['method'] == 'scene_reviews_and_series_synthesis'
    assert 'FIRST_REPORT_SECRET' not in json.dumps(api.payloads)
    assert all('предыдущий отчёт' not in instruction for instruction in api.instructions)
    assert report['chapter_coverage']['status'] == 'INCONCLUSIVE'
    assert api.payloads[-1]['привязки'] == [a]
    assert api.payloads[-1]['сводки'][0]['anchor_coverage'] == []
    assert api.payloads[-1]['сводки'][0]['summary'] == 'ok'
    api = Transport(omit_scene=False)
    api.count_tokens = lambda *_: 10
    report = audit_worker.review_book(api, binding, manifest, 1000, 1000, primary_report={'sentinel': 'FIRST_REPORT_SECRET'})
    assert report['method'] == 'complete_text'
    assert 'FIRST_REPORT_SECRET' not in json.dumps(api.payloads)
    api = Transport(omit_scene=False)
    report = audit_worker.review_book(api, binding, manifest, 1000, 1000)
    assert report['chapter_coverage']['status'] == 'PASS'
    assert api.payloads[-1]['сводки'][0]['anchor_coverage'] == [coverage(a)]
    for status in ('FAIL', 'INCONCLUSIVE'):
        api = Transport(omit_scene=False, scene_series=status)
        report = audit_worker.review_book(api, binding, manifest, 1000, 1000)
        assert report['series_coverage']['status'] == status
        assert api.payloads[-1]['сводки'][0]['series_coverage']['status'] == status
    api = Transport(omit_scene=False, scene_anchor='FAIL')
    report = audit_worker.review_book(api, binding, manifest, 1000, 1000)
    assert report['chapter_coverage']['status'] == 'FAIL'
    api = Transport(omit_scene=False, scene_reason='   ')
    report = audit_worker.review_book(api, binding, manifest, 1000, 1000)
    assert report['series_coverage']['status'] == 'INCONCLUSIVE'
