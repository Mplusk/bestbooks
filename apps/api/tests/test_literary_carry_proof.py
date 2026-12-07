"""Synthetic proof planning only: no provider calls and no reuse authorization."""

from copy import deepcopy
from types import SimpleNamespace
import os

import pytest
os.environ.setdefault('DATABASE_URL', 'sqlite://')
from bookfactory import literary_carry_proof as proof


def test_manifest_delta_requires_exact_inputs_and_different_chapter():
    original = {'canon_head_id': 'a', 'scenes': [{'scene_id': 'one', 'source_hash': 'hash'}], 'policy': {'v': 1}}
    changed = {**original, 'canon_head_id': 'b'}
    proof.manifest_delta(original, changed, 'two')
    for replacement, scene in [({**changed, 'policy': {'v': 2}}, 'two'),
                               ({**changed, 'scenes': [{'scene_id': 'one', 'source_hash': 'other'}]}, 'two'),
                               (changed, 'one'), (original, 'two')]:
        with pytest.raises(ValueError):
            proof.manifest_delta(original, replacement, scene)


def test_live_candidate_fails_closed_on_missing_or_changed_dependency(monkeypatch):
    from bookfactory import (literature, chapter_audit_ledger, lqe_chapters, revalidation,
                             semantic_diff_guard, semantic_guard_bundle, branches, canon_fact_link)
    before_manifest = {'canon_head_id': 'old', 'scenes': [{'scene_id': 'other', 'source_hash': 'x'}]}
    after_manifest = {**before_manifest, 'canon_head_id': 'new'}
    audit = SimpleNamespace(project_id='p', id='audit', chapter_id='chapter', manifest=before_manifest)
    old = SimpleNamespace(id='old', parent_id=None, project_id='p', branch_id='main', scene_id='scene',
                          revision_id='before', validation_id='old-report', fact_ids=['fact'], literary_provenance_v=1)
    new = SimpleNamespace(id='new', parent_id='old', project_id='p', branch_id='main', scene_id='scene',
                          revision_id='after', validation_id='new-report', fact_ids=['fact'], literary_provenance_v=1)
    before = SimpleNamespace(id='before', scene_id='scene')
    after = SimpleNamespace(id='after', scene_id='scene', parent_id='before')
    scene = SimpleNamespace(id='scene', revision_id='after', accepted_revision_id='after')
    link = SimpleNamespace(id='link', evidence={'source_commit_id': 'old', 'before_review': {'phase': 'old-report'},
                                                'after_review': {'phase': 'new-report'}})
    rows = {('commit', 'old'): old, ('commit', 'new'): new, ('revision', 'before'): before,
            ('revision', 'after'): after, ('report', 'old-report'): 'old-report', ('report', 'new-report'): 'new-report'}
    class DB:
        def get(self, model, key):
            kind = ('commit' if model is branches.CanonCommit else 'revision' if model is literature.Revision else 'report')
            return rows.get((kind, key))
        def scalars(self, _query): return SimpleNamespace(all=lambda: [link])
    db = DB()
    monkeypatch.setattr(literature, 'project', lambda *_: SimpleNamespace(restored_unverified=False))
    monkeypatch.setattr(literature, 'scene', lambda *_: scene)
    monkeypatch.setattr(proof, 'guards_installed', lambda *_: True)
    monkeypatch.setattr(branches, 'main_branch', lambda *_: SimpleNamespace(id='main', canon_head_id='new'))
    monkeypatch.setattr(chapter_audit_ledger, 'verify_literary_live', lambda *_: {'method': 'synthetic', 'can_reuse_checks': False})
    monkeypatch.setattr(lqe_chapters, 'current_manifest', lambda *_: after_manifest)
    monkeypatch.setattr(canon_fact_link, 'checked_facts', lambda *_: [SimpleNamespace(id='fact')])
    monkeypatch.setattr(semantic_diff_guard, 'assess', lambda *_: {'observation': 'matching_reviewed_extractions'})
    monkeypatch.setattr(semantic_diff_guard, '_review', lambda _db, _p, _s, _r, rid: (SimpleNamespace(source={'id': rid}), None))
    monkeypatch.setattr(revalidation, '_routing_is_current', lambda *_: True)
    monkeypatch.setattr(semantic_guard_bundle, 'capture', lambda _db, _run, report: {'phase': report})
    monkeypatch.setattr(proof, '_verify_scene_journal', lambda *_: [1, 2, 3])
    monkeypatch.setattr(proof, '_verified_no_difference_pair', lambda *_: {'task_id':'synthetic', 'snapshot_hash':'test', 'result_hash':'test'})
    link.before_report_id, link.after_report_id = 'old-report', 'new-report'
    result = proof.inspect_live(db, audit)
    assert result['fact_link_id'] == 'link' and result['can_reuse_checks'] is False
    old.literary_provenance_v = None
    with pytest.raises(ValueError, match='successor'):
        proof.inspect_live(db, audit)
    old.literary_provenance_v = 1
    new.fact_ids = ['other']
    with pytest.raises(ValueError, match='facts changed'):
        proof.inspect_live(db, audit)
    new.fact_ids = ['fact']
    after_manifest['scenes'] = deepcopy(before_manifest['scenes'])
    after_manifest['scenes'][0]['source_hash'] = 'tampered'
    with pytest.raises(ValueError, match='input changed'):
        proof.inspect_live(db, audit)


def test_missing_original_scene_journal_cannot_authorize_proof():
    class DB:
        def scalar(self, _query): return None
    with pytest.raises(ValueError, match='intent is unavailable'):
        proof._verify_scene_journal(DB(), SimpleNamespace(id='synthetic', kind='review'), SimpleNamespace())


def test_direct_semantic_comparison_requires_two_provider_receipts(monkeypatch):
    from bookfactory import semantic_fact_review, semantic_pair_archive, semantic_pair_tasks, settings, literature
    no_diff='semantic-fact-no-difference-v1'
    monkeypatch.setattr(semantic_fact_review,'NO_DIFF_METHOD',no_diff,raising=False)
    monkeypatch.setattr(semantic_pair_tasks,'SEMANTIC_FACT_REVIEW_ENABLED',True)
    monkeypatch.setattr(semantic_pair_archive,'capture',lambda *_:True)
    monkeypatch.setattr(semantic_pair_tasks,'_routes',lambda *_:{'test':'route'})
    monkeypatch.setattr(settings,'snapshot',lambda *_:{'limits':{'values':{'network_attempts':2}}})
    source={'method':no_diff,'before_revision_id':'before','after_revision_id':'after',
        'before_report_id':'old-report','after_report_id':'new-report','before_text':'old','after_text':'new'}
    comparison={'method':no_diff,'can_reuse_checks':False,'canon_changed':False,'items':[
        {'kind':'no_detected_fact_difference','agreement':'no_difference_supported_by_two_models'}]}
    attempt={'state':'completed','record':{'transport':'provider'},'raw':{'transport':'provider'},
             'raw_hash':'synthetic','wire':{},'wire_hash':'synthetic'}
    task=SimpleNamespace(id='task',snapshot_hash='snapshot',snapshot={'fact_review_source':source,
        'source_guard_version':semantic_pair_tasks.SOURCE_GUARD_VERSION},attempts=[deepcopy(attempt),deepcopy(attempt)],
        routes={'test':'route'},configuration={'limits':{'values':{'network_attempts':1}}},result={'assessment':comparison})
    class DB:
        def scalars(self,_query): return SimpleNamespace(all=lambda:[task])
    before=SimpleNamespace(id='before',text='old'); after=SimpleNamespace(id='after',text='new')
    scene=SimpleNamespace(id='scene',book_id='book')
    # Fake provider records exercise only control flow; capture is deliberately
    # substituted and this is not evidence that any real model was contacted.
    result=proof._verified_no_difference_pair(DB(),'project',scene,before,after,'old-report','new-report')
    assert result=={'task_id':'task','snapshot_hash':'snapshot','result_hash':literature.manifest_hash(task.result)}
    task.attempts[1]['record']['transport']='test'
    with pytest.raises(ValueError,match='provider evidence'):
        proof._verified_no_difference_pair(DB(),'project',scene,before,after,'old-report','new-report')
    task.attempts[1]=deepcopy(attempt); del task.attempts[1]['wire']
    with pytest.raises(ValueError,match='provider evidence'):
        proof._verified_no_difference_pair(DB(),'project',scene,before,after,'old-report','new-report')
    task.attempts[1]=deepcopy(attempt); comparison['items'][0]['agreement']='disagreement_or_inconclusive'
    with pytest.raises(ValueError,match='did not confirm'):
        proof._verified_no_difference_pair(DB(),'project',scene,before,after,'old-report','new-report')
