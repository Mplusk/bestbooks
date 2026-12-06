"""Synthetic state verdicts; no provider call or canon mutation."""
import copy
from types import SimpleNamespace as NS
import pytest
from bookfactory import fact_state_review as state, literature


@pytest.fixture
def example(monkeypatch):
    text='Кот вошёл в лес.'
    world={'entities':[{'id':'cat','project_id':'p','kind':'character','name':'Кот','aliases':[]},
                       {'id':'forest','project_id':'p','kind':'place','name':'Лес','aliases':[]}],
           'events':[]}
    source={'project_id':'p','scene_id':'s','scene_revision_id':'v','text':text,
            'world':{'source_hash':literature.manifest_hash(world),
                     'frame':{'at':1,'reading_order':1,'layer':'reality'}}}
    fact=NS(id='f',project_id='p',subject='Кот',predicate='location',value='Лес',quote=text,
            modality='narrated_observation',holder=None,basis_event_id=None,source_revision_id='v',
            source_type='model_extraction',quote_sha256=literature.digest(text),start_offset=0,end_offset=len(text))
    candidate=state.item({key:getattr(fact,key) for key in state.FIELDS})
    selected={'extractor':{'output':{'facts':[candidate['data']]}}}
    for role,provider,model in [('continuity_reviewer','ollama','one'),('style_reviewer','deepseek','two')]:
        selected[role]={'role':role,'provider':provider,'actual_model':model,'transport':'test',
            'target_revision_id':'v','source_manifest_hash':literature.manifest_hash(source),
            'fact_state_review_method':state.METHOD,'fact_state_items_hash':literature.manifest_hash([candidate]),
            'output':{'fact_state_assessments':[{'item_hash':candidate['item_hash'],'quote':text,
                'status':'PASS','identity_reason':'Точный участник','entailment_reason':'Точное состояние',
                'temporal_reason':'В момент сцены'}]}}
    run=NS(project_id='p',scene_id='s',source=source)
    # Test-only identity bypass; no test response is ever stored as provider.
    monkeypatch.setattr(state,'scene_step_identity',lambda _,__,step:step)
    monkeypatch.setattr(state,'distinct_scene_reviewers',lambda a,b:a['transport']==b['transport']=='test'
                        and a['actual_model']!=b['actual_model'])
    return NS(text=text,world=world,source=source,fact=fact,selected=selected,run=run)


def test_two_test_labelled_verdicts_yield_only_evidence(example):
    evidence=state.assess(example.fact,example.source,example.selected,example.run,example.world)
    assert evidence['subject_entity_id']=='cat' and evidence['target_entity_id']=='forest'
    assert evidence['scope']=='scene_only' and evidence['at']==1
    assert all(v['assessment']['status']=='PASS' for v in evidence['reviews'].values())


@pytest.mark.parametrize('change',['wrong_fact','invented_quote','stale_revision','ambiguous_alias',
    'wrong_target','missing_time','intent_as_fact','missing_verdict','duplicate_verdict','failed_verdict',
    'empty_reason','same_model','google'])
def test_state_evidence_rejects_ambiguity_and_substitution(example,change):
    e=example; first=e.selected['continuity_reviewer']; second=e.selected['style_reviewer']
    if change=='wrong_fact': e.fact.value='Дом'
    if change=='invented_quote': first['output']['fact_state_assessments'][0]['quote']='не было'
    if change=='stale_revision': e.fact.source_revision_id='old'
    if change=='ambiguous_alias': e.world['entities'][1]['aliases']=['Кот']; e.source['world']['source_hash']=literature.manifest_hash(e.world)
    if change=='wrong_target': e.world['entities'][1]['kind']='item'; e.source['world']['source_hash']=literature.manifest_hash(e.world)
    if change=='missing_time': e.source['world']['frame']['at']=None
    if change=='intent_as_fact': e.fact.modality='plan'
    if change=='missing_verdict': second['output']['fact_state_assessments']=[]
    if change=='duplicate_verdict': second['output']['fact_state_assessments']*=2
    if change=='failed_verdict': second['output']['fact_state_assessments'][0]['status']='FAIL'
    if change=='empty_reason': second['output']['fact_state_assessments'][0]['temporal_reason']=' '
    if change=='same_model': second['actual_model']=first['actual_model']
    if change=='google': second['provider']='gemini'
    for step in (first,second): step['source_manifest_hash']=literature.manifest_hash(e.source)
    with pytest.raises(ValueError): state.assess(e.fact,e.source,e.selected,e.run,e.world)


@pytest.mark.parametrize('role',['continuity_reviewer','style_reviewer'])
def test_auto_reviewer_receives_explicit_fact_contract_and_frozen_item(monkeypatch,role):
    import json
    from bookfactory import jobs, fact_span_coverage
    from bookfactory.adapters import Result
    text='Кот вошёл в лес.'
    raw={'subject':'Кот','predicate':'location','value':'Лес','quote':text,
         'modality':'narrated_observation','holder':None,'basis_event_id':None}
    class TestTransport:
        def count_tokens(self,*_): return 1
        def generate(self,model,family,instruction,payload,output,schema,stream=False):
            self.instruction=instruction; self.payload=json.loads(payload); self.schema=schema
            data={'summary':'synthetic','findings':[],'extraction_span_assessments':[],
                  'fact_state_assessments':[{'item_hash':state.item(raw)['item_hash'],'quote':text,
                    'status':'PASS','identity_reason':'identity','entailment_reason':'content',
                    'temporal_reason':'time'}]}
            if role=='continuity_reviewer':
                data.update(extraction_coverage={'status':'PASS','reason':'synthetic'},
                            plan_compliance={'status':'PASS','reason':'synthetic','quote':text})
            return Result(json.dumps(data),model,'synthetic')
        def close(self): pass
    transport=TestTransport(); monkeypatch.setattr(jobs,'adapter',lambda _:transport)
    config={'extraction_span_method':fact_span_coverage.METHOD,
            'fact_span_contract':{'method':fact_span_coverage.METHOD,'instruction':fact_span_coverage.INSTRUCTION},
            'fact_state_review_method':state.METHOD,
            'fact_state_contract':{'method':state.METHOD,'instruction':state.INSTRUCTION}}
    record=jobs.call({'family':'responses','model':'synthetic','input_limit':100000},
        NS(provider='openai'),role,{'text':text},'', [{'facts':[raw]}],config)
    assert record['transport']=='test' and state.INSTRUCTION in transport.instruction
    assert transport.payload['проверяемые_состояния']==[state.item(raw)]
    assert 'fact_state_assessments' in transport.schema['properties']
    assert record['output']['fact_state_assessments'][0]['item_hash']==state.item(raw)['item_hash']
    assert record['fact_state_items_hash']==literature.manifest_hash([state.item(raw)])


@pytest.mark.parametrize('alter',['none','fact','quote','missing_review','model','source','extractor','marker',
                                  'missing_author','same_extractor','input_hash','legacy'])
def test_portable_state_replays_test_labelled_evidence_and_rejects_tampering(example,monkeypatch,alter):
    import hashlib
    from bookfactory import portable_fact_state as portable, jobs, extraction_quotes
    from bookfactory.portable_story_event import FACT_FIELDS
    e=example; marker=state.assess(e.fact,e.source,e.selected,e.run,e.world)
    raw={key:getattr(e.fact,key) for key in FACT_FIELDS}
    extraction={'role':'extractor','status':'succeeded','provider':'ollama','model':'extractor',
        'actual_model':'extractor','transport':'test','source_manifest_hash':literature.manifest_hash(e.source),
        'target_revision_id':'v','output':{'facts':[state.item(raw)['data']]},
        'provider_output':{'facts':[{**state.item(raw)['data'],'source_quote_id':'s1'}]},
        'extractor_input_version':2,'quote_selection_method':extraction_quotes.METHOD,
        'source_hash':hashlib.sha256(jobs.extractor_payload(e.source,'',quote_selection=True).encode()).hexdigest(),
        'extraction':{'ids':['f'],'rejected':[]}}
    final={'role':'final_validate','status':'PASS','output':{'id':'report',
        'coverage':{'fact_states':[marker],'fact_state_run_id':'run',
                    'source_manifest_hash':literature.manifest_hash(e.source)}}}
    bundle={'run_id':'run','report_id':'report','source':copy.deepcopy(e.source),
        'routing':{'fact_state_review_method':state.METHOD,'story_event_world_snapshot':copy.deepcopy(e.world)},
        'steps':[extraction,copy.deepcopy(e.selected['continuity_reviewer']),
                 copy.deepcopy(e.selected['style_reviewer']),final],
        'facts':[raw],'world_snapshot':copy.deepcopy(e.world),'authors':[],'instructions':''}
    # This fixture substitutes only provider identity for in-memory test transports.
    monkeypatch.setattr(literature,'scene_step_identity',lambda _,__,step:step)
    monkeypatch.setattr(literature,'distinct_scene_reviewers',state.distinct_scene_reviewers)
    if alter=='fact': bundle['facts'][0]['value']='Подмена'
    if alter=='quote': bundle['facts'][0]['quote']='Подмена'
    if alter=='missing_review': bundle['steps'][2]['output']['fact_state_assessments']=[]
    if alter=='model': bundle['steps'][2]['actual_model']=bundle['steps'][1]['actual_model']
    if alter=='source': bundle['source']['text']='Другой текст'
    if alter=='extractor': bundle['steps'][0]['output']['facts'][0]['value']='Подмена'
    if alter=='marker': marker['reviews']['style_reviewer']['assessment']['status']='FAIL'
    if alter=='same_extractor': bundle['steps'][0]['actual_model']='model-a'; bundle['steps'][2]['actual_model']='model-a'
    if alter=='input_hash': bundle['steps'][0]['source_hash']='0'*64
    if alter=='legacy':
        bundle.pop('instructions')
        for key in ('provider_output','extractor_input_version','quote_selection_method','source_hash'):
            bundle['steps'][0].pop(key)
        assert portable.verify(bundle,e.text,[marker],allow_legacy=True)
    if alter=='none': assert portable.verify(bundle,e.text,[marker])
    else:
        with pytest.raises(ValueError): portable.verify(bundle,e.text,[marker],require_author=alter=='missing_author')
