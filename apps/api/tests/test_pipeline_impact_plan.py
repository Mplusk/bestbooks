"""Advisory graph tests; provider-looking records are synthetic fixtures."""
import copy
import pytest
from bookfactory import pipeline_impact_plan as impact


def synthetic_package(method, agreement):
    return {'status': 'succeeded', 'project_id': 'p', 'scene_id': 's',
            'snapshot': {'before_revision_id': 'r1', 'after_revision_id': 'r2',
                         'fact_review_source': {'method': method}},
            'result': {'assessment': {'items': [{'agreement': agreement}]}},
            'attempts': [{'record': {'transport': 'provider'}}, {'record': {'transport': 'provider'}}]}


def test_registry_is_deterministic_and_does_not_authorize_execution():
    first = impact.graph(); second = impact.graph()
    assert first == second and not first['executable']
    first['nodes'].clear()
    assert impact.graph() == second
    descendants = impact.descendants(['regression'])
    assert descendants.index('postedit_extractor') < descendants.index('final_validation')
    assert {'edited_revision', 'postedit_continuity', 'chapter_audit', 'publication_gate'} <= set(descendants)
    assert 'writer' not in descendants


def test_cycle_and_unknown_root_are_rejected(monkeypatch):
    with pytest.raises(ValueError): impact.descendants(['not-a-stage'])
    monkeypatch.setattr(impact, 'EDGES', (*impact.EDGES, ('publication_gate', 'revision')))
    with pytest.raises(ValueError): impact.graph()


def test_missing_corrupt_and_wrong_evidence_are_conservative(monkeypatch):
    unknown = impact.plan('p', 's', 'r1', 'r2')
    assert unknown['semantic_impact'] == 'unconfirmed'
    assert 'postedit_extractor' in unknown['stale_nodes'] and 'writer' not in unknown['stale_nodes']
    assert not unknown['can_reuse_checks'] and not unknown['executable']
    broken = impact.plan('p', 's', 'r1', 'r2', {})
    assert broken['semantic_impact'] == 'unconfirmed'
    monkeypatch.setattr(impact.semantic_pair_archive, 'verify_package', lambda package: True)
    synthetic = synthetic_package('semantic-fact-assessments-v1', 'supported_by_two_models')
    wrong = impact.plan('p', 's', 'different', 'r2', synthetic)
    assert wrong['semantic_impact'] == 'unconfirmed'
    assert wrong['stale_nodes'] == unknown['stale_nodes']


@pytest.mark.parametrize(('method', 'agreement', 'expected'), [
    ('semantic-fact-assessments-v1', 'supported_by_two_models', 'confirmed_fact_changes'),
    ('semantic-fact-no-difference-v1', 'no_difference_supported_by_two_models', 'no_difference_supported'),
    ('semantic-fact-assessments-v1', 'disagreement_or_inconclusive', 'unconfirmed'),
])
def test_classification_requires_agreement_and_preserves_staleness(monkeypatch, method, agreement, expected):
    # Stub only the archive verifier: this exercises planning, not provider authenticity.
    monkeypatch.setattr(impact.semantic_pair_archive, 'verify_package', lambda package: True)
    fixture = synthetic_package(method, agreement)
    result = impact.plan('p', 's', 'r1', 'r2', fixture)
    assert result['semantic_impact'] == expected
    assert result['stale_nodes'] == impact.descendants(['revision'])
    assert not result['can_reuse_checks'] and not result['executable']
    synthetic_transport = copy.deepcopy(fixture)
    synthetic_transport['attempts'][1]['record']['transport'] = 'test'
    assert impact.plan('p', 's', 'r1', 'r2', synthetic_transport)['semantic_impact'] == 'unconfirmed'
