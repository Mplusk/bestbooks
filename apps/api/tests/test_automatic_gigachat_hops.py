"""Real adapter with MockTransport only; no provider response is claimed."""
import time
from contextlib import nullcontext
from types import SimpleNamespace

import httpx
import pytest
from bookfactory import adapters, automatic_consensus, chapter_audits, permits
from bookfactory.batch_disclosure import BatchDisclosureTask
from bookfactory.specialist_source_guard import SpecialistSourceFence


@pytest.mark.parametrize('operation',['count','generate'])
def test_disabled_gate_prevents_oauth_and_all_following_requests(operation):
    calls=[]
    def handle(request):
        calls.append(request.url.host)
        raise AssertionError('no HTTP is expected')
    api=adapters.GigaChatAdapter('synthetic')
    api.client.close(); api.client=httpx.Client(transport=httpx.MockTransport(handle))
    def stopped(): raise adapters.ProviderError('guard_stopped')
    api.on_before_network=stopped
    try:
        with pytest.raises(adapters.ProviderError,match='guard_stopped'):
            api.count_tokens('GigaChat','synthetic') if operation=='count' else api.generate(
                'GigaChat','chatCompletions','system','synthetic',100)
        assert calls==[]
    finally: api.close()


def test_automatic_result_not_committed_when_live_source_becomes_stale(monkeypatch):
    row=SimpleNamespace(project_id='p',status='running',fence=1,lease=99,error=None,audit_phase='primary')
    class DB:
        def get_bind(self): return SimpleNamespace(dialect=SimpleNamespace(name='sqlite'))
        def scalar(self,query):
            col=query.column_descriptions[0]
            if col['entity'] in (BatchDisclosureTask, SpecialistSourceFence): return None
            return 'p' if col['name']=='project_id' else SimpleNamespace() if col['entity'].__name__=='Project' else row
    def stale(*_): raise adapters.ProviderError('source changed')
    monkeypatch.setattr(chapter_audits,'require_automatic_state',stale)
    monkeypatch.setattr(chapter_audits,'encoded',lambda item:{'status':item.status,'error':item.error})
    result=chapter_audits.complete(DB(),'a',1,{'synthetic':'result'},None,
        automatic_work={'automatic_campaign_id':'campaign'})
    assert result=={'status':'paused_stale','error':'source changed'}
    assert row.lease==0


def test_adapter_local_capacity_error_after_network_is_not_retried(monkeypatch):
    completed=[]
    class DB:
        def __enter__(self): return self
        def __exit__(self,*_): return False
    class Factory:
        def begin(self): return DB()
    class SyntheticAdapter:
        def count_tokens(self,*_): return 1
        def generate(self,*_): raise adapters.ProviderError('local_capacity')
        def close(self): pass
    work={'id':'synthetic','fence':1,'automatic_campaign_id':None,
          'binding':{'provider':'ollama','model':'synthetic','family':'chatCompletions'},
          'manifest':{'kind':'branch'},'segments':None,'retry_instruction':''}
    monkeypatch.setattr(chapter_audits,'SessionLocal',Factory())
    monkeypatch.setattr(chapter_audits,'claim',lambda *_:work)
    monkeypatch.setattr(chapter_audits,'get_binding',lambda *_:(SimpleNamespace(provider='ollama'),
        SimpleNamespace(input_limit=64000,output_limit=8000),'chatCompletions'))
    monkeypatch.setattr(chapter_audits,'adapter',lambda *_:SyntheticAdapter())
    monkeypatch.setattr(chapter_audits,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda:nullcontext())
    monkeypatch.setattr(chapter_audits,'complete',lambda *args,**kwargs:completed.append(args))
    chapter_audits.audit_chapter.run('synthetic')
    assert completed and completed[0][-1]=='unknown_remote_outcome'


@pytest.mark.parametrize('operation',['count','generate','stream'])
@pytest.mark.parametrize('automatic',[True,False])
def test_oauth_gate_change_before_next_http_request(monkeypatch,operation,automatic):
    calls=[]
    state={'allowed':True}
    def handle(request):
        calls.append(request.url.host)
        if request.url.host=='ngw.devices.sberbank.ru':
            state['allowed']=False
            return httpx.Response(200,json={'access_token':'synthetic','expires_at':int((time.time()+300)*1000)},request=request)
        if request.url.path.endswith('/tokens/count'):
            return httpx.Response(200,json=[{'tokens':7}],request=request)
        return httpx.Response(200,json={'id':'synthetic','model':'GigaChat','choices':[
            {'message':{'content':'synthetic'},'finish_reason':'stop'}]},request=request)
    api=adapters.GigaChatAdapter('synthetic')
    api.client.close(); api.client=httpx.Client(transport=httpx.MockTransport(handle))
    if automatic:
        def guard():
            if not state['allowed']: raise adapters.ProviderError('guard_stopped')
        api.on_before_network=guard
    try:
        if automatic:
            with pytest.raises(adapters.ProviderError,match='guard_stopped'):
                api.count_tokens('GigaChat','synthetic') if operation=='count' else api.generate(
                    'GigaChat','chatCompletions','system','synthetic',100,stream=(operation=='stream'))
            assert calls==['ngw.devices.sberbank.ru']
        else:
            # Manual flows have no callback and retain their existing behavior.
            if operation=='count':
                assert api.count_tokens('GigaChat','synthetic')==7
            elif operation=='generate':
                assert api.generate('GigaChat','chatCompletions','system','synthetic',100).text=='synthetic'
            else:
                # The synthetic JSON is not an SSE response; reaching the chat
                # endpoint is sufficient to check manual gating behavior.
                with pytest.raises(adapters.ProviderError):
                    api.generate('GigaChat','chatCompletions','system','synthetic',100,stream=True)
            assert calls==['ngw.devices.sberbank.ru','api.giga.chat']
    finally: api.close()


def test_each_rate_limit_retry_rechecks_guard(monkeypatch):
    calls=[]; state={'allowed':True}
    def handle(request):
        calls.append(request.url.host)
        if request.url.host=='ngw.devices.sberbank.ru':
            return httpx.Response(200,json={'access_token':'synthetic','expires_at':int((time.time()+300)*1000)},request=request)
        state['allowed']=False
        return httpx.Response(429,request=request)
    api=adapters.GigaChatAdapter('synthetic')
    api.client.close(); api.client=httpx.Client(transport=httpx.MockTransport(handle))
    api.network_attempts=3
    def guard():
        if not state['allowed']: raise adapters.ProviderError('guard_stopped')
    api.on_before_network=guard
    monkeypatch.setattr(adapters.time,'sleep',lambda *_:None)
    try:
        with pytest.raises(adapters.ProviderError,match='guard_stopped'):
            api.generate('GigaChat','chatCompletions','system','synthetic',100)
        assert calls==['ngw.devices.sberbank.ru','api.giga.chat']
    finally: api.close()


@pytest.mark.parametrize('stop_at',['count','generation'])
def test_automatic_worker_installs_guard_on_real_adapter(monkeypatch,stop_at):
    calls=[]; completed=[]
    state={'allowed':True,'auth':0}
    def handle(request):
        calls.append(request.url.path)
        if 'oauth' in request.url.path:
            state['auth']+=1
            if (stop_at=='count' and state['auth']==1) or (stop_at=='generation' and state['auth']==2):
                state['allowed']=False
            return httpx.Response(200,json={'access_token':'synthetic','expires_at':int((time.time()+300)*1000)},request=request)
        if request.url.path.endswith('/tokens/count'):
            api.token=None  # Force a second OAuth between counting and generation.
            return httpx.Response(200,json=[{'tokens':7}],request=request)
        raise AssertionError('chat request must not be sent')
    api=adapters.GigaChatAdapter('synthetic')
    api.client.close(); api.client=httpx.Client(transport=httpx.MockTransport(handle))
    class DB:
        def __enter__(self): return self
        def __exit__(self,*args): return False
    class Factory:
        def begin(self): return DB()
    work={'id':'synthetic','fence':1,'automatic_campaign_id':'campaign',
          'binding':{'provider':'gigachat','model':'GigaChat','family':'chatCompletions'},
          'manifest':{'kind':'branch'},'segments':None,'retry_instruction':''}
    def require(_work):
        if not state['allowed']: raise adapters.ProviderError('guard_stopped')
    monkeypatch.setattr(chapter_audits,'SessionLocal',Factory())
    monkeypatch.setattr(chapter_audits,'claim',lambda *_:work)
    monkeypatch.setattr(chapter_audits,'get_binding',lambda *_:(SimpleNamespace(provider='gigachat'),
        SimpleNamespace(input_limit=64000,output_limit=8000),'chatCompletions'))
    monkeypatch.setattr(chapter_audits,'adapter',lambda *_:api)
    monkeypatch.setattr(chapter_audits,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda:nullcontext())
    monkeypatch.setattr(chapter_audits,'require_automatic_dispatch',require)
    monkeypatch.setattr(chapter_audits.chapter_audit_ledger,'reserve',lambda *_,**_kw:'synthetic-plan')
    monkeypatch.setattr(chapter_audits,'complete',lambda *args, **kwargs:completed.append(args))
    chapter_audits.audit_chapter.run('synthetic')
    assert calls==(['/api/v2/oauth'] if stop_at=='count' else ['/api/v2/oauth','/v1/tokens/count','/api/v2/oauth'])
    assert completed and completed[0][-1] == ('guard_stopped' if stop_at=='count' else 'unknown_remote_outcome')


@pytest.mark.parametrize('change',['manifest','primary_key','secondary_key','route'])
def test_live_source_change_after_oauth_stops_next_hop(monkeypatch,change):
    from bookfactory import campaigns, independent_audits, literature, lqe_chapters, providers
    ns=SimpleNamespace
    manifest={'kind':'branch','text':'synthetic'}
    binding={'provider':'gigachat','model':'GigaChat','family':'chatCompletions',
             'connection_id':'c','credential_generation':1,'routing_version':1}
    audit=ns(id='a',project_id='p',chapter_id='chapter',status='running',fence=1,
             lease=int(time.time())+100,manifest=manifest,manifest_sha256=chapter_audits.manifest_hash(manifest),
             audit_phase='primary',binding=binding,verification_binding={'provider':'deepseek','model':'b'})
    campaign=ns(project_id='p',audit_id='a',status='auditing',config_snapshot={
        'campaign_workflow_mode':'semi_auto','policies':{'values':{'mode':'autopilot'}}})
    state={'manifest':manifest,'generation':1,'secondary':True,'model':'GigaChat'}
    class DB:
        def __enter__(self): return self
        def __exit__(self,*_): return False
        def get_bind(self): return ns(dialect=ns(name='sqlite'))
        def scalar(self,query):
            if query.column_descriptions[0]['entity'] in (BatchDisclosureTask, SpecialistSourceFence): return None
            return ns(status='active',restored_unverified=False)
        def get(self,cls,key):
            if cls is chapter_audits.ChapterAudit: return audit
            if cls is campaigns.Campaign: return campaign
            if cls is literature.Project: return ns(status='active',restored_unverified=False)
            raise AssertionError(cls)
    monkeypatch.setattr(automatic_consensus,'AUTO_CONSENSUS_PROMOTION_AVAILABLE',True)
    monkeypatch.setattr(automatic_consensus,'enabled',lambda _:automatic_consensus.AUTO_CONSENSUS_PROMOTION_AVAILABLE)
    monkeypatch.setattr(automatic_consensus,'require_audit_routes',lambda *_:None)
    monkeypatch.setattr(chapter_audits,'SessionLocal',lambda:DB())
    monkeypatch.setattr(lqe_chapters,'current_manifest',lambda *_:state['manifest'])
    monkeypatch.setattr(chapter_audits,'chapter',lambda *_:ns(book_id='book'))
    monkeypatch.setattr(chapter_audits,'effective',lambda *_:{'version':1,'bindings':{
        'series_auditor':{'connection_id':'c','model':state['model']}}})
    monkeypatch.setattr(chapter_audits,'get_binding',lambda *_:(
        ns(provider='gigachat',generation=state['generation']),ns(),'chatCompletions'))
    monkeypatch.setattr(providers,'require_operation',lambda *_:None)
    monkeypatch.setattr(independent_audits,'current',lambda *_:state['secondary'])
    work={'id':'a','automatic_campaign_id':'campaign','fence':1,'manifest':manifest,'binding':binding}
    calls=[]
    def handle(request):
        calls.append(request.url.path)
        assert 'oauth' in request.url.path
        if change=='manifest': state['manifest']={'kind':'branch','text':'changed'}
        elif change=='primary_key': state['generation']=2
        elif change=='secondary_key': state['secondary']=False
        else: state['model']='other'
        return httpx.Response(200,json={'access_token':'synthetic','expires_at':int((time.time()+300)*1000)},request=request)
    api=adapters.GigaChatAdapter('synthetic')
    api.client.close(); api.client=httpx.Client(transport=httpx.MockTransport(handle))
    api.on_before_network=lambda:chapter_audits.require_automatic_dispatch(work)
    try:
        with pytest.raises(adapters.ProviderError,match='остановлен'):
            api.count_tokens('GigaChat','synthetic')
        assert calls==['/api/v2/oauth']
    finally: api.close()
