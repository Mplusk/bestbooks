"""Synthetic contract tests. No provider calls; results are not acceptance evidence."""
from copy import deepcopy
from types import SimpleNamespace
import pytest
from bookfactory import literature, qualification, style_confirmation_contract as contract


def example():
    text='Тим стоял у окна. Письмо дрогнуло.'
    source={'project_id':'project','scene_id':'scene','scene_revision_id':'rev','text':text}
    revision=SimpleNamespace(id='rev',scene_id='scene',text=text,sha256=literature.digest(text))
    finding={'severity':'minor','category':'STYLE','quote':'Письмо дрогнуло.',
             'message':'Неясное действие','suggestion':'Уточнить движение'}
    review={'role':'style_reviewer','status':'succeeded','revision_id':'rev','target_revision_id':'rev',
            'source_manifest_hash':literature.manifest_hash(source),'provider':'ollama',
            'actual_model':'glm-5.3','validation_id':'report','output':{'findings':[finding],'summary':'Тест'}}
    return source,revision,review


def test_confirmation_is_bound_to_full_style_output_and_unique_quote():
    source,revision,review=example()
    snapshot=contract.build_input(source,revision,review)
    finding=snapshot['findings'][0]
    response={'method':contract.METHOD,'input_hash':literature.manifest_hash(snapshot),'coverage':'COMPLETE',
              'findings':[{'finding_id':finding['finding_id'],'quote':finding['finding']['quote'],
                           'verdict':'CONFIRMED','reason':'Цитата подтверждает замечание'}],'omissions':[]}
    assert contract.assess(snapshot,response)=='CONSISTENT'
    for edit in ('hash','quote','id','duplicate','empty_reason','incomplete','omission'):
        altered=deepcopy(response)
        if edit=='hash': altered['input_hash']='0'*64
        if edit=='quote': altered['findings'][0]['quote']='Тим стоял у окна.'
        if edit=='id': altered['findings'][0]['finding_id']='f'*64
        if edit=='duplicate': altered['findings'].append(deepcopy(altered['findings'][0]))
        if edit=='empty_reason': altered['findings'][0]['reason']=' '
        if edit=='incomplete': altered['coverage']='INCOMPLETE'
        if edit=='omission': altered['omissions']=[{'quote':'Тим стоял у окна.','reason':'Лишняя повторяемость'}]
        assert contract.assess(snapshot,altered)==('CONFLICT' if edit=='omission' else 'INCONCLUSIVE')
    rejected=deepcopy(response); rejected['findings'][0]['verdict']='REJECTED'
    assert contract.assess(snapshot,rejected)=='CONFLICT'
    changed=deepcopy(review); changed['output']['findings'][0]['message']='Другое замечание'
    assert contract.assess(contract.build_input(source,revision,changed),response)=='INCONCLUSIVE'
    changed=deepcopy(review); changed['target_revision_id']='different'
    with pytest.raises(ValueError): contract.build_input(source,revision,changed)


def test_no_automatic_gate_accepts_contract_without_independent_provider_evidence():
    source,revision,review=example()
    snapshot=contract.build_input(source,revision,review)
    answer={'method':contract.METHOD,'input_hash':literature.manifest_hash(snapshot),'coverage':'COMPLETE',
            'findings':[{'finding_id':snapshot['findings'][0]['finding_id'],
                'quote':snapshot['findings'][0]['finding']['quote'],'verdict':'CONFIRMED','reason':'Тест'}],
            'omissions':[]}
    assert contract.assess(snapshot,answer)=='CONSISTENT'
    writer={'role':'writer','status':'succeeded','provider':'ollama','actual_model':'glm-5.3'}
    extractor={'role':'extractor','status':'succeeded','provider':'ollama','actual_model':'flash'}
    continuity={'role':'continuity_reviewer','status':'succeeded','provider':'ollama','actual_model':'deepseek-v4-pro'}
    assert not qualification.independent_review_evidence([writer,extractor,continuity,review,answer])
