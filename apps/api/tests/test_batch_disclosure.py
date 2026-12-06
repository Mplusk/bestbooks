"""Synthetic history only; this contract does not authorize disclosure."""

import copy
import hashlib

import pytest

from bookfactory import batch_disclosure, literature, scene_disclosure


def sample():
    text = 'Письмо лежало у окна.'
    previous = {'project_id':'p','branch_id':'b','scene_id':'s1','scene_revision_id':'r1','text':text,
                'world':{'frame':{'pov_id':'tim','at':1,'reading_order':1,'layer':'reality'}}}
    target = {'project_id':'p','branch_id':'b','scene_id':'s2','scene_revision_id':'r2','text':'',
              'world':{'frame':{'pov_id':'tim','at':2,'reading_order':2,'layer':'reality'}}}
    steps = [{'role':'writer','status':'succeeded','result_revision_id':'r1','output':text,
              'provider':'openai','model':'writer','actual_model':'writer','transport':'test'}]
    pin = {'method':'batch-draft-pin-v2','project_id':'p','branch_id':'b','scene_id':'s1','revision_id':'r1',
           'revision_sha256':literature.digest(text),'raw_text_sha256':hashlib.sha256(text.encode()).hexdigest(),
           'source_sha256':literature.manifest_hash(previous),'steps_sha256':literature.manifest_hash(steps)}
    bindings = [{'provider':'ollama','model':'a','connection_id':'c1','family':'chat','credential_generation':1},
                {'provider':'deepseek','model':'b','connection_id':'c2','family':'chat','credential_generation':1}]
    snapshot = {'method':batch_disclosure.METHOD,'project_id':'p','campaign_id':'c','branch_id':'b','cursor':1,
                'previous_pin':pin,'previous_source':previous,'previous_steps':steps,'target_source':target,'previous_text':text,
                'sections':scene_disclosure.sections(text),'bindings':bindings,'contract':scene_disclosure.contract()}
    results = [{'provider':b['provider'],'model':b['model'],'actual_model':b['model'],'transport':'test',
                'response_id':'synthetic','snapshot_hash':literature.manifest_hash(snapshot),
                'output':{'status':'PASS','sections':[{'id':'S1','status':'PASS','reason':'synthetic'}]}}
               for b in bindings]
    return snapshot, results


def test_history_replays_two_answers_but_never_grants_live_disclosure(monkeypatch):
    snapshot, results = sample()
    with pytest.raises(ValueError):
        batch_disclosure.verify_history(snapshot, *results)  # test transport is not a real provider
    validate = scene_disclosure.validate_result
    def test_identity(s, binding, result):
        assert result['transport'] == 'test'
        return validate(s, binding, {**result, 'transport':'provider'})
    monkeypatch.setattr(scene_disclosure, 'validate_result', test_identity)
    monkeypatch.setattr(literature, 'distinct_scene_reviewers', lambda a, b: a['actual_model'] != b['actual_model'])
    assert batch_disclosure.verify_history(snapshot, *results) == {'status':'historical_unverified','can_disclose':False}
    bad = copy.deepcopy(results)
    bad[1]['output']['sections'][0]['status'] = 'FAIL'
    with pytest.raises(ValueError): batch_disclosure.verify_history(snapshot, *bad)
    bad = copy.deepcopy(results)
    bad[1]['actual_model'] = bad[0]['actual_model']
    with pytest.raises(ValueError): batch_disclosure.verify_history(snapshot, *bad)


@pytest.mark.parametrize('field', ['text','pin','author','target','point_of_view','chronology','google','sections'])
def test_snapshot_rejects_changed_inputs(field):
    snapshot, _ = sample()
    if field == 'text': snapshot['previous_text'] += '!'
    if field == 'pin': snapshot['previous_pin']['raw_text_sha256'] = '0'*64
    if field == 'author': snapshot['previous_steps'][0]['actual_model'] = 'other'
    if field == 'target': snapshot['target_source']['project_id'] = 'other'
    if field == 'point_of_view': snapshot['target_source']['world']['frame']['pov_id'] = 'other'
    if field == 'chronology': snapshot['target_source']['world']['frame']['reading_order'] = 1
    if field == 'google': snapshot['bindings'][0]['provider'] = 'gemini'
    if field == 'sections': snapshot['sections'][0]['end'] -= 1
    with pytest.raises(ValueError): batch_disclosure.verify_snapshot(snapshot)
