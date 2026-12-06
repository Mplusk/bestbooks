"""Synthetic LQE receipt checks; this does not authorize stage reuse."""
import copy
import json
from types import SimpleNamespace
import pytest
from bookfactory import literature, lqe_quality, scene_lqe_evidence
from bookfactory.lqe_metrics import KEYS


def test_primary_lqe_result_is_bound_to_source_receipt_and_model():
    text='Кот нашёл письмо.'
    source={'text':text,'scene_id':'scene','scene_revision_id':'rev','project_id':'project'}
    revision=SimpleNamespace(id='rev',scene_id='scene',text=text,sha256=literature.digest(text))
    output={'coverage':[{'criterion':key,'status':'CHECKED','quote':text,'reason':'Да'} for key in KEYS],
            'findings':[],'spelling':'CLEAR','punctuation':'CLEAR','contradictions':'CLEAR'}
    plan={'role':'quality','source':source,'routing':{'configuration':{'policies':{'values':{}}}},
          'binding':{'provider':'ollama','model':'model-a'},'request_hash':'r','prompt_hash':'p','schema_hash':'s'}
    raw={'provider':'ollama','model':'model-a','actual_model':'model-a','transport':'test',
         'response_id':'synthetic','raw_response':json.dumps(output,ensure_ascii=False)}
    record={'role':'quality','status':'succeeded','output':output,'quality':lqe_quality.assess(text,output,{}),
            **{k:raw[k] for k in ('provider','model','actual_model','transport','response_id')},
            'source_hash':'r','prompt_sha256':'p','schema_sha256':'s','target_revision_id':'rev',
            'source_manifest_hash':literature.manifest_hash(source)}
    assert scene_lqe_evidence.verify_primary(plan,raw,record,revision)
    for what in ('response','quote','score','model','source','route'):
        p,r,v=copy.deepcopy(plan),copy.deepcopy(raw),copy.deepcopy(record)
        if what=='response': r['raw_response']=r['raw_response'].replace('CLEAR','ISSUES',1)
        if what=='quote': r['raw_response']=r['raw_response'].replace(text,'Несуществующая цитата')
        if what=='score': v['quality']['score']=101
        if what=='model': r['actual_model']='model-other'
        if what=='source': p['source']['text']='Изменённый текст.'
        if what=='route': p['routing']['specialists']={'active':True}
        with pytest.raises(ValueError): scene_lqe_evidence.verify_primary(p,r,v,revision)
