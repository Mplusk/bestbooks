"""Blind A/B orientation with synthetic test transport; no real providers."""
import copy
from types import SimpleNamespace
import pytest
from bookfactory import jobs, literature, lqe_regression, semantic_pair_archive, semantic_pair_runner, semantic_pair_tasks
from bookfactory.semantic_diff_evidence import build_source
from semantic_test_identity import permit_test_identities
from test_private_workspace import site  # noqa:F401
from test_semantic_pair_tasks import ready
from test_semantic_pair_runner import inputs
from test_lqe_regression import passing_review


@pytest.mark.parametrize('label',['A','B'])
def test_frozen_orientation_sent_to_both_reviewers_without_mapping(site,monkeypatch,label):
    permit_test_identities(monkeypatch)
    client,factory,path,body,routes=ready(site,monkeypatch)
    monkeypatch.setattr(semantic_pair_tasks,'secrets',SimpleNamespace(choice=lambda _choices:label))
    started=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'blind'},json=body)
    assert started.status_code==202, started.text
    task=started.json()['id']; assert started.json()['candidate_label']==label
    assert started.json()['orientation_source']=='random'
    assert client.post(path+'/semantic-pair',headers={'Idempotency-Key':'blind'},json=body).json()['candidate_label']==label
    monkeypatch.setattr(semantic_pair_tasks,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(semantic_pair_tasks,'require_operation',lambda *args,**kwargs: None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *args,**kwargs: __import__('contextlib').nullcontext())
    monkeypatch.setattr(lqe_regression,'evaluate_pair',lambda *args,**kwargs:{'status':'PASS'})
    sent=[]
    def fake(binding,conn,role,source,instructions,previous,configuration):
        sent.append(copy.deepcopy(source))
        return {'role':role,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':binding['model'],'transport':'test','output':{},**semantic_pair_runner._manifest(source,configuration)}
    monkeypatch.setattr(jobs,'call',fake)
    semantic_pair_tasks.execute(task)
    result=client.get(path+'/semantic-pair/'+task).json()
    assert result['status']=='succeeded' and len(sent)==2 and sent[0]==sent[1]
    assert sent[0]['versions'][label]=='Тим ушёл.'
    assert sent[0]['versions']['B' if label=='A' else 'A']=='Тим хотел уйти.'
    assert set(sent[0])=={'versions','targets','context'} and 'blind_label' not in str(sent[0])
    with factory() as db:
        row=db.get(semantic_pair_tasks.SemanticPairTask,task)
        assert row.snapshot['blind_label']==label
        assert all(item['plan']['source_manifest_hash']==literature.manifest_hash(row.snapshot) for item in row.attempts)
        assert all(item['record']['transport']=='test' for item in row.attempts)


@pytest.mark.parametrize('label',['A','B'])
def test_archived_orientation_binds_request_and_rejects_tampering(monkeypatch,label):
    permit_test_identities(monkeypatch)
    old,new,scope,context,pairs=inputs()
    source=build_source('p','s',None,old,new,'b',context); source['blind_label']=label
    routes={role:binding for role,(binding,_) in zip(('continuity_reviewer','style_reviewer'),pairs)}
    pair=lqe_regression.blind_pair(old.text,new.text,[],{},label)
    hashes=semantic_pair_runner._manifest(pair,{})
    output=passing_review(pair,label)
    assessment=lqe_regression.evaluate_pair(old.text,new.text,[],label,output,require_fix=False)
    assert assessment['status']!='INCONCLUSIVE'
    attempts=[]
    for index,binding in enumerate(routes.values()):
        plan={'index':index,'source_manifest_hash':literature.manifest_hash(source),**hashes,'route':binding,'method':'semantic-pair-advisory-v1'}
        record={'role':semantic_pair_runner.ROLE,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':binding['model'],'transport':'test','output':copy.deepcopy(output),**hashes}
        attempts.append({'state':'completed','plan':plan,'record':record,'comparison':assessment})
    result={'method':'semantic-pair-advisory-v1','status':'needs_review','source':source,
            'evidence':[{k:v for k,v in item.items() if k!='state'} for item in attempts],
            'can_reuse_checks':False,'canonical':False}
    row=SimpleNamespace(id='task',project_id='p',scene_id='s',status='succeeded',snapshot=source,routes=routes,
                        configuration={},attempts=attempts,result=result,error=None,created_at=1)
    package=semantic_pair_archive.capture(row)
    assert semantic_pair_archive.verify_package(copy.deepcopy(package))
    package['snapshot']['blind_label']='B' if label=='A' else 'A'
    with pytest.raises(ValueError): semantic_pair_archive.verify_package(package)
