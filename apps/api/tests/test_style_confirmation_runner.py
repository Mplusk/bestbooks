"""Synthetic transport only. Durable callback implementations are not exercised here."""
import copy
import json
from types import SimpleNamespace
import pytest
from bookfactory import jobs, literature, style_confirmation_runner as runner
from bookfactory.adapters import Result, ProviderError
from test_style_confirmation_contract import example


def test_style_verifier_uses_explicit_critic_without_changing_assignments():
    from bookfactory.style_provisional import StyleRouteError, verifier_route
    def binding(model):
        return {'provider':'ollama','model':model,'resolved_model':model,'family':'test','fallbacks':[]}
    bindings={'writer':binding('glm-5.3'),'style_reviewer':binding('glm-5.3'),
              'extractor':binding('glm-5.3-flash'),'literary_critic':binding('kimi-k3.1-pro'),
              'quality_verifier':binding('deepseek-v4-pro')}
    routing={'bindings':bindings,'quality_verifier_role':'continuity_reviewer'}
    before=copy.deepcopy(routing)
    role,chosen=verifier_route(routing)
    assert role=='literary_critic' and chosen==bindings['literary_critic'] and routing==before
    bindings['literary_critic']=binding('glm-5.3')
    with pytest.raises(ValueError,match='совпадает'):
        verifier_route(routing)
    bindings['literary_critic']=binding('kimi-k3.1-pro')
    bindings['literary_critic']['fallbacks']=[binding('deepseek-v4-pro')]
    with pytest.raises(ValueError,match='резервные'):
        verifier_route(routing)
    bindings['literary_critic']=binding('kimi-k3.1-pro')
    bindings['literary_critic']['provider']='gemini'
    with pytest.raises(StyleRouteError,match='не подтверждено'):
        verifier_route(routing)
    bindings['literary_critic']=binding('kimi-k3.1-pro')
    bindings['literary_critic']['resolved_model']=None
    with pytest.raises(StyleRouteError,match='не подтверждено'):
        verifier_route(routing)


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


def test_failed_raw_persistence_is_unknown_and_never_finishes(monkeypatch):
    snapshot,binding,producers,events,args=scenario(monkeypatch)
    def reject_raw(*_args): events.append('raw_failed'); return False
    args['capture_raw']=reject_raw
    with pytest.raises(ProviderError,match='unknown_remote_outcome'):
        runner.run(snapshot,binding,SimpleNamespace(provider='ollama'),producers,{},**args)
    assert events==['reserve','prepare','dispatch','wire','raw_failed']


def test_route_cannot_use_google_or_same_underlying_model(monkeypatch):
    snapshot,binding,producers,_,_=scenario(monkeypatch)
    for changed in ({**binding,'provider':'gemini'}, {**binding,'model':'glm-5.3','resolved_model':'glm-5.3'}):
        with pytest.raises(ValueError): runner.plan_for(snapshot,changed,producers)
    changed=copy.deepcopy(binding); changed.pop('resolved_model')
    with pytest.raises(ValueError): runner.plan_for(snapshot,changed,producers)


def test_replay_checks_each_receipt_and_never_grants_live_authority(monkeypatch):
    from bookfactory import style_confirmation_evidence as evidence
    snapshot,binding,producers,_,args=scenario(monkeypatch)
    rows={}
    def row(kind,value):
        value=copy.deepcopy(value)
        rows[kind]={'kind':kind,'data':value,'data_hash':literature.manifest_hash(value)}
    def reserve(plan): row('plan',plan); return True
    def dispatch(plan,*_args):
        row('dispatch',{'method':'style-confirmation-dispatch-v1','plan_hash':rows['plan']['data_hash'],
            **{key:plan[key] for key in ('source_hash','prompt_sha256','schema_sha256')}})
        return True
    def wire(_plan,value): row('wire',value); return True
    def raw(_plan,value): row('raw',value); return True
    def finish(_plan,record,_assessment): rows['record']=record; return True
    args.update(reserve=reserve,dispatch=dispatch,capture_wire=wire,capture_raw=raw,finish=finish)
    runner.run(snapshot,binding,SimpleNamespace(provider='ollama'),producers,{},**args)
    def verify(data,source=snapshot,steps=producers):
        return evidence.verify(source,steps,data['plan'],data['dispatch'],data['wire'],data['raw'],data['record'])
    assert verify(rows)=={'assessment':'CONSISTENT','transport':'test','can_accept':False,'provenance':'unverified-journal'}
    for kind in ('plan','dispatch','wire','raw'):
        tampered=copy.deepcopy(rows); tampered[kind]['data_hash']='0'*64
        with pytest.raises(ValueError): verify(tampered)
    tampered=copy.deepcopy(rows); tampered['raw']['data']['actual_model']='glm-5.3'
    tampered['raw']['data_hash']=literature.manifest_hash(tampered['raw']['data'])
    with pytest.raises(ValueError): verify(tampered)
    changed=copy.deepcopy(snapshot); changed['text']+=' Изменение.'
    with pytest.raises(ValueError): verify(rows,source=changed)
    changed_steps=copy.deepcopy(producers); changed_steps[0]['actual_model']='deepseek-v4-pro'
    with pytest.raises(ValueError): verify(rows,steps=changed_steps)


def test_portable_confirmation_is_inert_and_rejects_tampering(monkeypatch):
    from bookfactory import portable_style_confirmation as portable
    snapshot,binding,producers,_,args=scenario(monkeypatch)
    source,revision,_=example(); rows={}
    def row(kind,value):
        value=copy.deepcopy(value)
        rows[kind]=SimpleNamespace(id='id-'+kind,kind=kind,data=value,data_hash=literature.manifest_hash(value))
    def reserve(plan): row('plan',plan); return True
    def dispatch(plan,*_args):
        row('dispatch',{'method':'style-confirmation-dispatch-v1','plan_hash':rows['plan'].data_hash,
            **{key:plan[key] for key in ('source_hash','prompt_sha256','schema_sha256')}}); return True
    def wire(_plan,value): row('wire',value); return True
    def raw(_plan,value): row('raw',value); return True
    def finish(_plan,record,assessment):
        row('result',{'method':'style-confirmation-result-v1','record':record,'assessment':assessment,'can_accept':False}); return True
    args.update(reserve=reserve,dispatch=dispatch,capture_wire=wire,capture_raw=raw,finish=finish)
    runner.run(snapshot,binding,SimpleNamespace(provider='ollama'),producers,{},**args)
    frozen={'method':'style-confirmation-task-v1','project_id':'project','scene_id':'scene','run_id':'run',
            'run_fence':3,'source':source,'accepted_revision_id':None,'challenge':snapshot,
            'producer_steps':producers,'route_role':'continuity_reviewer','binding':binding,'configuration':{},'plan':rows['plan'].data}
    task=SimpleNamespace(id='task',project_id='project',scene_id='scene',run_id='run',
        style_step_hash=snapshot['style_step_hash'],input=frozen,input_hash=literature.manifest_hash(frozen),
        status='succeeded',fence=1,error=None)
    bundle=portable.capture(task,list(rows.values()),None,revision)
    assert portable.verify(bundle,'project',revision)
    for kind in ('plan','dispatch','wire','raw','result'):
        damaged=copy.deepcopy(bundle)
        next(x for x in damaged['entries'] if x['kind']==kind)['data_hash']='f'*64
        with pytest.raises(ValueError): portable.verify(damaged,'project',revision)
    damaged=copy.deepcopy(bundle); damaged['entries'].pop(2)
    with pytest.raises(ValueError): portable.verify(damaged,'project',revision)
    changed=copy.deepcopy(bundle); changed['input']['challenge']['text']+=' Изменение.'
    changed['input_hash']=literature.manifest_hash(changed['input'])
    with pytest.raises(ValueError): portable.verify(changed,'project',revision)
