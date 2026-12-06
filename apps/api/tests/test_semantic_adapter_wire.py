"""Synthetic HTTP transports; no real providers are contacted."""

import hashlib
import json
from types import SimpleNamespace

import httpx
import pytest
from openai import OpenAI

from bookfactory import capabilities, jobs, lqe_regression
from bookfactory.adapters import DeepSeekAdapter, GigaChatAdapter, OllamaAdapter, OpenAIAdapter
from test_lqe_regression import passing_review


@pytest.mark.parametrize('provider', ['ollama','deepseek','gigachat','openai'])
def test_wire_receipt_matches_adapter_input_before_http(monkeypatch, provider):
    pair=lqe_regression.blind_pair('До.','После.',[],{},'B')
    wire=[]; raw=[]; calls=[]
    def handle(request):
        sent=json.loads(request.content)
        assert len(wire)==1, 'wire must be recorded before HTTP'
        if provider=='openai':
            system,user,schema=sent['instructions'],sent['input'],sent['text']['format']['schema']
            options={k:v for k,v in sent.items() if k not in {'instructions','input'}}
        elif provider=='gigachat':
            system,user=sent['messages'][0]['content'],sent['messages'][1]['content']
            schema=sent['response_format']['schema']
            options={k:v for k,v in sent.items() if k!='messages'}
        else:
            system,user=sent['messages'][0]['content'],sent['messages'][1]['content']
            schema=None
            options={k:v for k,v in sent.items() if k!='messages'}
        assert wire[0]['system_sha256']==hashlib.sha256(system.encode()).hexdigest()
        assert wire[0]['payload_sha256']==hashlib.sha256(user.encode()).hexdigest()
        assert wire[0]['provider']==provider and wire[0]['requested_model']=='synthetic-model'
        assert wire[0]['options_sha256']==hashlib.sha256(json.dumps(options,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        if schema is not None:
            assert wire[0]['schema_sha256']==hashlib.sha256(json.dumps(schema,sort_keys=True).encode()).hexdigest()
        else:
            assert wire[0]['internal_prompt_sha256'] != wire[0]['system_sha256']
        assert not ({'authorization','headers','api_key','password'} & set(wire[0]))
        calls.append(request.url.path)
        output=json.dumps(passing_review(pair,'B'),ensure_ascii=False)
        if provider=='openai':
            return httpx.Response(200,json={'id':'resp_synthetic','object':'response','created_at':1,
                'status':'completed','model':'synthetic-model','output':[{'id':'msg_synthetic','type':'message',
                'status':'completed','role':'assistant','content':[{'type':'output_text','text':output,'annotations':[]}]}]})
        return httpx.Response(200,json={'id':'synthetic','model':'synthetic-model',
            'choices':[{'message':{'content':output},'finish_reason':'stop'}]})

    http=httpx.Client(transport=httpx.MockTransport(handle))
    if provider=='ollama':
        class Adapter(OllamaAdapter):
            def __init__(self): self.client=http
    elif provider=='deepseek':
        class Adapter(DeepSeekAdapter):
            def __init__(self): self.client=http
    elif provider=='gigachat':
        class Adapter(GigaChatAdapter):
            def __init__(self): self.client=http
            def headers(self): return {}
    else:
        class Adapter(OpenAIAdapter):
            def __init__(self): self.client=OpenAI(api_key='synthetic-key',base_url='https://api.openai.com/v1',http_client=http)
    monkeypatch.setattr(jobs,'adapter',lambda _connection: Adapter())
    monkeypatch.setattr(capabilities,'generation_limits',lambda *args,**kwargs:(1000000,8000))
    binding={'provider':provider,'model':'synthetic-model','family':'responses' if provider=='openai' else 'chatCompletions',
             'input_limit':1000000}
    with jobs.semantic_raw_response_scope(lambda data: raw.append(data) or True,
                                          lambda data: wire.append(data) or True):
        record=jobs.call(binding,SimpleNamespace(provider=provider),'regression_previous',pair,'',[],{})
    assert len(calls)==len(raw)==1 and record['transport']==raw[0]['transport']=='test'


def test_adapted_prompt_over_budget_is_recorded_and_never_sent(monkeypatch):
    import math
    from bookfactory.lqe_profiles import policy_instructions

    pair=lqe_regression.blind_pair('До.','После.',[],{},'B')
    schema=jobs.strict_schema(lqe_regression.PairReview)
    schema['description']='X'*9000
    config={'output_schemas':{'PairReview':schema}}
    prompt=jobs.EDITORIAL_INSTRUCTION+jobs.PROMPTS['regression_previous']+'\n'+policy_instructions('regression_previous',config)
    payload=json.dumps(pair,ensure_ascii=False)
    before_bytes=len((prompt+payload+json.dumps(schema)).encode())
    cap=math.ceil(before_bytes/0.9)+1
    monkeypatch.setattr(capabilities,'generation_limits',lambda *args,**kwargs:(cap,1000))
    calls=[]; receipts=[]
    def handle(request): calls.append(request.url.path); raise AssertionError('no HTTP is allowed')
    class Adapter(OllamaAdapter):
        def __init__(self): self.client=httpx.Client(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(jobs,'adapter',lambda _connection: Adapter())
    binding={'provider':'ollama','model':'synthetic-model','family':'chatCompletions',
             'input_limit':100000,'shared_window':100000}
    with jobs.semantic_raw_response_scope(lambda _data: True,lambda data: receipts.append(data) or True):
        with pytest.raises(jobs.SemanticPreflightNotSent,match='context_overflow_required'):
            jobs.call(binding,SimpleNamespace(provider='ollama'),'regression_previous',pair,'',[],config)
    assert not calls and len(receipts)==1 and receipts[0]['within_limit'] is False
