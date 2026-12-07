"""Synthetic transport only; never accepted as a real model receipt."""
import copy
import json
from types import SimpleNamespace
import pytest
from bookfactory import literature, scene_lqe_evidence


def make():
    text='Кот помолчал. Потом улыбнулся.'
    source={'scene_id':'s','scene_revision_id':'rev','text':text,'provider':None}
    binding={'provider':'ollama','model':'reviewer','resolved_model':'reviewer'}
    plan={'source':source,'routing':{'bindings':{'linguist':binding},'configuration':{}},
          'predecessor_snapshot':[],'role':'linguist','binding':binding,
          'request_hash':'request','prompt_hash':'prompt','schema_hash':'schema'}
    output={'coverage':{'criterion':'vocabulary','status':'CHECKED','quote':text,'reason':'Проверено'},
            'checks':[{'name':'spelling','status':'CLEAR'},{'name':'punctuation','status':'CLEAR'}], 'findings':[]}
    raw={'role':'linguist','provider':'ollama','model':'reviewer','actual_model':'reviewer',
         'transport':'test','response_id':'synthetic','raw_response':json.dumps(output,ensure_ascii=False),
         'source_hash':'request','prompt_sha256':'prompt','schema_sha256':'schema'}
    record={**{k:raw[k] for k in ('role','provider','model','actual_model','transport','response_id')},
            'status':'succeeded','output':output,'source_hash':'request','prompt_sha256':'prompt','schema_sha256':'schema',
            'target_revision_id':'rev','source_manifest_hash':literature.manifest_hash(source)}
    revision=SimpleNamespace(id='rev',scene_id='s',text=text,sha256=literature.digest(text))
    return plan,raw,record,revision


def test_synthetic_specialist_receipt_is_exactly_replayed():
    plan,raw,record,revision=make()
    assert scene_lqe_evidence.verify_specialist(plan,raw,record,revision)
    for field in ('actual_model','provider','model','transport','response_id'):
        altered=copy.deepcopy(record); altered[field]='forged'
        with pytest.raises(ValueError): scene_lqe_evidence.verify_specialist(plan,raw,altered,revision)
    altered=copy.deepcopy(raw); altered['raw_response']=altered['raw_response'].replace('Кот помолчал','Другая цитата')
    with pytest.raises(ValueError): scene_lqe_evidence.verify_specialist(plan,altered,record,revision)
    altered=copy.deepcopy(raw); altered['prompt_sha256']='forged'
    with pytest.raises(ValueError): scene_lqe_evidence.verify_specialist(plan,altered,record,revision)


def test_specialist_must_differ_from_actual_writer():
    plan,raw,record,revision=make()
    plan['predecessor_snapshot']=[{'role':'writer','status':'succeeded','provider':'ollama',
                                   'model':'reviewer','actual_model':'reviewer'}]
    with pytest.raises(ValueError): scene_lqe_evidence.verify_specialist(plan,raw,record,revision)
