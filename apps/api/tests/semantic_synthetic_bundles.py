"""Synthetic guard bundles for worker tests; they are not model evidence.

Only the portable guard verifier is substituted. The outer semantic-pair
archive verifier remains active, including source, result and attempt checks.
The real guard verifier has independent tamper/round-trip tests in
test_semantic_guard_bundle_archive.py.
"""
from bookfactory import semantic_diff_guard, semantic_guard_bundle


def install_synthetic_guard(monkeypatch):
    original = semantic_diff_guard._selected

    def selected(run, revision_id):
        if (isinstance(run.source, dict) and run.source.get('synthetic_guard_fixture') is True
            and run.source.get('scene_revision_id') == revision_id and len(run.steps) == 1):
            return {'extractor': run.steps[0]}
        return original(run, revision_id)

    def verify(bundle, project_id, revision, report=None):
        assert bundle['source']['synthetic_guard_fixture'] is True
        assert bundle['source']['scene_revision_id'] == revision.id
        return {'status': 'stale', 'can_reuse_checks': False}

    monkeypatch.setattr(semantic_diff_guard, '_selected', selected)
    monkeypatch.setattr(semantic_guard_bundle, 'verify', verify)


def bundles(before, after, fact_reports, extracts, run_ids):
    return [{'source': {'scene_revision_id': revision.id, 'synthetic_guard_fixture': True},
             'routing': {}, 'steps': [extractor], 'report': {'id': report}, 'run_id': run}
            for revision, report, extractor, run in zip((before, after), fact_reports, extracts, run_ids)]
