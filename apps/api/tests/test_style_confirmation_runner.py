"""Synthetic transport only. Durable callback implementations are not exercised here."""
import copy
import json
from types import SimpleNamespace
import pytest
from bookfactory import jobs, literature, style_confirmation_runner as runner
from bookfactory.adapters import Result, ProviderError
from test_style_confirmation_contract import example


def scenario(monkeypatch,*,transport_error=False,stale=False):
    source,revision,review=example()
    snapshot=runner.contract.build_input(source,revision,review)
    binding={'provider':'ollama','model':'deepseek-v4-pro','resolved_model':'deepseek-v4-pro',
             'family':'responses','fallbacks':[]}
    producers=[{'role':'writer','status':'succeeded','provider':'ollama','model':'glm-5.3','actual_model':'glm-5.3'},
               {'role':'extractor','status':'succeeded','provider':'ollama','model':'glm-5.3-flash','actual_model':'glm-5.3-flash'},review]
    events=[]
    response={'method':runner.contract.METHOD,'input_hash':literature.manifest_hash(snapshot),'coverage':'COMPLETE',
              'findings':[{'finding_id':snapshot['findings'][0]['finding_id'],
                  'quote':snapshot['findings'][0]['finding']['quote'],'verdict':'CONFIRMED','reason':'Тест'}],
              'omissions':[]}
    class Transport:
        attempt_log=[]
        def generate(self,model,family,prompt,payload,limit,schema,stream=False):
            assert json.loads(payload)['input_hash']==literature.manifest_hash(snapshot)
            self.on_semantic_wire('chat_completions',prompt,payload,schema,{'test':True})
            if transport_error: raise ProviderError('unknown_remote_outcome')
            return Result(json.dumps(response,ensure_ascii=False),model,'fixture')
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:Transport())
    monkeypatch.setattr(runner,'ENABLED',True)
    def callback(name):
        def callback_inner(*_args): events.append(name); return True
        return callback_inner
    count={'value':0}
    def current(_plan):
        count['value']+=1
        return not (stale and count['value']>1)
    args=dict(current=current,reserve=callback('reserve'),prepare=callback('prepare'),dispatch=callback('dispatch'),
              capture_wire=callback('wire'),capture_raw=callback('raw'),finish=callback('finish'))
    return snapshot,binding,producers,events,args


def test_real_call_path_requires_all_receipt_callbacks_and_stays_inert(monkeypatch):
    snapshot,binding,producers,events,args=scenario(monkeypatch)
    result=runner.run(snapshot,binding,SimpleNamespace(provider='ollama'),producers,{},**args)
    assert result=={'assessment':'CONSISTENT','transport':'test','can_accept':False}
    assert events==['reserve','prepare','dispatch','wire','raw','finish']


def test_stale_after_delivery_keeps_receipt_but_never_finishes(monkeypatch):
    snapshot,binding,producers,events,args=scenario(monkeypatch,stale=True)
    with pytest.raises(ValueError,match='changed after delivery'):
        runner.run(snapshot,binding,SimpleNamespace(provider='ollama'),producers,{},**args)
    assert events==['reserve','prepare','dispatch','wire','raw']


def test_unknown_delivery_is_not_retried_or_finished(monkeypatch):
    snapshot,binding,producers,events,args=scenario(monkeypatch,transport_error=True)
    with pytest.raises(ProviderError,match='unknown_remote_outcome'):
        runner.run(snapshot,binding,SimpleNamespace(provider='ollama'),producers,{},**args)
    assert events==['reserve','prepare','dispatch','wire']


def test_route_cannot_use_google_or_same_underlying_model(monkeypatch):
    snapshot,binding,producers,_,_=scenario(monkeypatch)
    for changed in ({**binding,'provider':'gemini'}, {**binding,'model':'glm-5.3','resolved_model':'glm-5.3'}):
        with pytest.raises(ValueError): runner.plan_for(snapshot,changed,producers)
    changed=copy.deepcopy(binding); changed.pop('resolved_model')
    with pytest.raises(ValueError): runner.plan_for(snapshot,changed,producers)
