"""Synthetic evidence, never actual provider calls."""
import copy
from types import SimpleNamespace
import pytest
from bookfactory import semantic_pair_archive as archive, semantic_pair_runner as runner, lqe_regression, literature
from bookfactory.semantic_diff_evidence import build_source
from test_semantic_pair_runner import inputs
from test_lqe_regression import passing_review
from semantic_test_identity import permit_test_identities

@pytest.fixture(autouse=True)
def simulated_identities(monkeypatch):
    permit_test_identities(monkeypatch)


def package():
    old,new,scope,context,pairs=inputs()
    source=build_source('p','s',None,old,new,'b',context)
    routes={role:binding for role,(binding,_) in zip(('continuity_reviewer','style_reviewer'),pairs)}
    pair=lqe_regression.blind_pair(old.text,new.text,[],{},'B')
    hashes=runner._manifest(pair,{})
    output=passing_review(pair,'B')
    comparison=lqe_regression.evaluate_pair(old.text,new.text,[],'B',output,require_fix=False)
    assert comparison['status']!='INCONCLUSIVE'
    attempts=[]
    for i,binding in enumerate(routes.values()):
        plan={'index':i,'source_manifest_hash':literature.manifest_hash(source),**hashes,'route':binding,'method':'semantic-pair-advisory-v1'}
        record={'role':runner.ROLE,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':binding['model'],'transport':'test','output':copy.deepcopy(output),**hashes}
        attempts.append({'state':'completed','plan':plan,'record':record,'comparison':comparison})
    result={'method':'semantic-pair-advisory-v1','status':'needs_review','source':source,
            'evidence':[{k:v for k,v in item.items() if k!='state'} for item in attempts],
            'can_reuse_checks':False,'canonical':False}
    row=SimpleNamespace(id='task',project_id='p',scene_id='s',status='succeeded',snapshot=source,routes=routes,
                        configuration={},attempts=attempts,result=result,error=None,created_at=1)
    return archive.capture(row)


def test_synthetic_completed_snapshot_validates_without_restoring_worker():
    data=package()
    assert archive.verify_package(copy.deepcopy(data)) is True


def test_stale_received_answer_is_archived_inertly_and_tamper_checked():
    data=package(); first=data['attempts'][0]
    data['attempts']=[{'state':'received_stale','plan':first['plan'],'record':first['record'],
                       'record_hash':literature.manifest_hash(first['record'])}]
    data['status']='stale'; data['result']=None
    assert archive.verify_package(copy.deepcopy(data)) is True
    data['attempts'][0]['record']['output']['rationale']='подмена'
    with pytest.raises(ValueError): archive.verify_package(data)


@pytest.mark.parametrize('bad',['quote','source','request','route','model','output','result','extra'])
def test_tampering_rejected(bad):
    data=package()
    if bad=='quote': data['attempts'][0]['record']['output']['dimensions'][0]['quote_b']='ложь'
    if bad=='source': data['snapshot']['after_text']='другой'
    if bad=='request': data['attempts'][0]['plan']['source_hash']='bad'
    if bad=='route': data['routes']['continuity_reviewer']['provider']='gemini'
    if bad=='model': data['attempts'][1]['record']['actual_model']='model-a'
    if bad=='output': data['attempts'][0]['comparison']['status']='BOGUS'
    if bad=='result': data['result']['can_reuse_checks']=True
    if bad=='extra': data['extra']='bad'
    with pytest.raises(ValueError): archive.verify_package(data)
