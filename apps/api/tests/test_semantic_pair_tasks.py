"""Synthetic model metadata/test transport; no external model calls."""
from types import SimpleNamespace
import pytest
from bookfactory import jobs, semantic_pair_tasks as taskmod, semantic_pair_runner, lqe_regression
from test_private_workspace import site, login, P  # noqa:F401
from semantic_test_identity import permit_test_identities


def ready(site,monkeypatch):
    # Most fixtures below use a fixed B comparison; dedicated tests exercise A/B.
    monkeypatch.setattr(taskmod,'secrets',SimpleNamespace(choice=lambda _choices:'B'))
    # Synthetic SQLite tests exercise the pipeline, not the PostgreSQL guard.
    monkeypatch.setattr(taskmod,'fact_review_barrier_supported',lambda db:True)
    client,mailbox,factory=site
    login(client,mailbox)
    project=client.post(P+'/projects',json={'title':'Мир'}).json()['id']
    book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Тим хотел уйти.'}).json()
    path=P+f'/projects/{project}/scenes/{scene["id"]}'
    updated=client.put(path,json={'text':'Тим ушёл.','expected_revision_id':scene['revision_id']}).json()
    body={'before_revision_id':scene['revision_id'],'after_revision_id':updated['revision_id']}
    routes={r:{'connection_id':r,'provider':p,'family':'x','model':m,'credential_generation':1} for r,p,m in
            [('continuity_reviewer','ollama','one'),('style_reviewer','deepseek','two')]}
    monkeypatch.setattr(taskmod,'_routes',lambda *args: routes)
    monkeypatch.setattr(taskmod,'SessionLocal',factory)
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    return client,factory,path,body,routes


def test_private_idempotent_task_and_no_google_calls(site,monkeypatch):
    client,mailbox,_=site
    assert client.get(P+'/projects/p/scenes/s/semantic-pair/t').status_code==401
    assert client.post(P+'/projects/p/scenes/s/semantic-pair',headers={'Idempotency-Key':'no'},json={'before_revision_id':'a','after_revision_id':'b'}).status_code==401
    client,factory,path,body,_=ready(site,monkeypatch)
    response=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body)
    assert response.status_code==202, response.text
    data=response.json(); assert data['status']=='queued' and not data['can_reuse_checks'] and not data['portable']
    assert client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body).json()['id']==data['id']
    assert client.get(path+'/semantic-pair/'+data['id']).json()['attempts']==[]


def test_legacy_queued_without_guard_is_not_sent(site,monkeypatch):
    import copy
    from bookfactory import literature
    client,factory,path,body,routes=ready(site,monkeypatch)
    new=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'new-protected'},json=body).json()['id']
    with factory.begin() as db:
        protected=db.get(taskmod.SemanticPairTask,new)
        snapshot=copy.deepcopy(protected.snapshot); snapshot.pop('source_guard_version')
        protected.status='failed'
        old=taskmod.SemanticPairTask(id=literature.uid(),project_id=protected.project_id,scene_id=protected.scene_id,
            request_key='old-unprotected',body_hash=protected.body_hash,status='queued',snapshot=snapshot,
            routes=protected.routes,configuration=protected.configuration,attempts=[],result=None,error=None,
            created_at=1,due=0,lease=0,fence=0)
        db.add(old); old_id=old.id
    monkeypatch.setattr(jobs,'call',lambda *_a,**_k:pytest.fail('Unprotected task must not be sent'))
    taskmod.execute(old_id)
    with factory() as db:
        old=db.get(taskmod.SemanticPairTask,old_id)
        assert old.status=='stale' and old.attempts==[] and 'защиты источника' in old.error
    with factory.begin() as db: db.get(taskmod.SemanticPairTask,old_id).fence=1
    assert client.post(path+'/semantic-pair',headers={'Idempotency-Key':'unsafe-new'},json=body).status_code==409
    with factory.begin() as db: db.get(taskmod.SemanticPairTask,old_id).fence=0
    replacement=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'explicit-new'},json=body)
    assert replacement.status_code==202 and replacement.json()['id']!=old_id
    with factory() as db:
        created=db.get(taskmod.SemanticPairTask,replacement.json()['id'])
        assert created.snapshot['source_guard_version']=='semantic-source-guard-v1'


def test_guarded_blind_comparison_refuses_managed_credentials(site,monkeypatch):
    client,_factory,path,body,_=ready(site,monkeypatch)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'managed'},json=body).json()['id']
    monkeypatch.setattr(taskmod,'get_binding',lambda _db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=True),SimpleNamespace(),b['family']))
    monkeypatch.setattr(taskmod,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(jobs,'call',lambda *_a,**_k:pytest.fail('Managed credential must not be sent'))
    taskmod.execute(task)
    result=client.get(path+'/semantic-pair/'+task).json()
    assert result['status']=='failed' and result['attempts']==[]
    assert result['error']=='Для сверки требуется подключение с ключом, сохранённым в настройках приложения. Запрос модели не отправлен.'


def test_pre_send_failure_does_not_expose_exception_details(site,monkeypatch):
    client,_factory,path,body,_=ready(site,monkeypatch)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'pre-send'},json=body).json()['id']
    def unreadable_binding(*_):
        raise RuntimeError('private database details')
    monkeypatch.setattr(taskmod,'get_binding',unreadable_binding)
    monkeypatch.setattr(jobs,'call',lambda *_a,**_k:pytest.fail('Unverified route must not be sent'))
    taskmod.execute(task)
    result=client.get(path+'/semantic-pair/'+task).json()
    assert result['status']=='failed' and result['is_current'] and result['attempts']==[]
    assert result['error']=='Не удалось подтвердить подключения и модели для сверки. Запрос модели не отправлен.'


def test_synthetic_two_calls_reserve_and_store_once(site,monkeypatch):
    permit_test_identities(monkeypatch)
    client,factory,path,body,routes=ready(site,monkeypatch)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body).json()['id']
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(taskmod,'require_operation',lambda *args,**kwargs: None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *args,**kwargs: __import__('contextlib').nullcontext())
    monkeypatch.setattr(lqe_regression,'evaluate_pair',lambda *args,**kwargs:{'status':'PASS'})
    calls=[]
    def fake(binding,conn,role,source,instructions,previous,configuration):
        calls.append(binding['model'])
        # Synthetic transport; this is not evidence that a provider was contacted.
        return {'role':role,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':binding['model'],'transport':'test','output':{},**semantic_pair_runner._manifest(source,configuration)}
    monkeypatch.setattr(jobs,'call',fake)
    taskmod.execute(task)
    taskmod.execute(task)
    data=client.get(path+'/semantic-pair/'+task).json()
    assert data['status']=='succeeded' and len(data['attempts'])==2 and calls==['one','two']
    assert all(item['record']['transport']=='test' for item in data['attempts'])
    assert not data['can_reuse_checks'] and data['result']['status']=='needs_review'


def test_unknown_after_reserved_attempt_is_not_replayed(site,monkeypatch):
    client,factory,path,body,routes=ready(site,monkeypatch)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body).json()['id']
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(taskmod,'require_operation',lambda *args,**kwargs: None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *args,**kwargs: __import__('contextlib').nullcontext())
    calls=[]
    def uncertain(*args,**kwargs): calls.append(1); raise RuntimeError('remote timeout')
    monkeypatch.setattr(jobs,'call',uncertain)
    taskmod.execute(task); taskmod.execute(task)
    data=client.get(path+'/semantic-pair/'+task).json()
    assert calls==[1] and data['status']=='unknown_remote_outcome' and data['attempts'][0]['state']=='reserved'


def test_invalid_json_is_captured_before_parsing_and_survives_archive(site, monkeypatch, tmp_path):
    import io, json, zipfile
    from sqlalchemy import select
    from bookfactory import capabilities
    from bookfactory.adapters import Result
    from bookfactory.history import ArchiveHistory
    from test_restore_original_ids import client_for, post_archive

    client,factory,path,body,routes=ready(site,monkeypatch)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'raw'},json=body).json()['id']
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(taskmod,'require_operation',lambda *args,**kwargs: None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *args,**kwargs: __import__('contextlib').nullcontext())
    monkeypatch.setattr(capabilities,'generation_limits',lambda *args,**kwargs:(64000,8000))
    calls=[]
    class MalformedTransport:
        def count_tokens(self,*args): return 1
        def generate(self,model,family,system,payload,limit,schema,stream=False):
            calls.append(model)
            return Result('неполный синтетический JSON {',model,'synthetic-response',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _connection: MalformedTransport())
    taskmod.execute(task)
    taskmod.execute(task)
    assert calls == ['one']
    with factory() as db:
        row=db.get(taskmod.SemanticPairTask,task)
        assert row.status=='failed' and row.result is None and len(row.attempts)==1
        attempt=row.attempts[0]
        assert attempt['state']=='raw_received' and attempt['raw']['transport']=='test'
        assert attempt['raw']['raw_response']=='неполный синтетический JSON {'
        from bookfactory.semantic_pair_archive import capture
        package=capture(row)
    data=client.get(path.rsplit('/scenes/',1)[0]+'/archive-export?include_evidence=true')
    assert data.status_code==200,data.text
    target,engine=client_for(tmp_path/'raw-response.db')
    try:
        restored=post_archive(target,data.content)
        assert restored.status_code==201,restored.text
        from sqlalchemy.orm import Session
        with Session(engine) as db:
            assert db.get(taskmod.SemanticPairTask,task) is None
            row=db.scalar(select(ArchiveHistory).where(ArchiveHistory.kind=='semantic_pair'))
            assert row and row.data['archived_semantic_pair']==package
        repeated=target.get('/api/v1/projects/'+package['project_id']+'/archive-export?include_evidence=true')
        assert repeated.status_code==200,repeated.text
        with zipfile.ZipFile(io.BytesIO(repeated.content)) as archive:
            document=json.loads(archive.read('project.json'))
            stored=next(h['data']['archived_semantic_pair'] for h in document['history'] if h['kind']=='semantic_pair')
            assert stored==package
    finally:
        target.close(); engine.dispose()


def test_real_call_preserves_raw_alongside_verified_synthetic_records(site, monkeypatch):
    import json
    from bookfactory import capabilities
    from bookfactory.adapters import Result
    from test_lqe_regression import passing_review

    permit_test_identities(monkeypatch)
    client,factory,path,body,routes=ready(site,monkeypatch)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'raw-success'},json=body).json()['id']
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(taskmod,'require_operation',lambda *args,**kwargs: None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *args,**kwargs: __import__('contextlib').nullcontext())
    monkeypatch.setattr(capabilities,'generation_limits',lambda *args,**kwargs:(64000,8000))
    calls=[]
    class SyntheticTransport:
        def count_tokens(self,*args): return 1
        def generate(self,model,family,system,payload,limit,schema,stream=False):
            calls.append(model)
            return Result(json.dumps(passing_review(json.loads(payload),'B'),ensure_ascii=False),model,'synthetic',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _connection: SyntheticTransport())
    taskmod.execute(task)
    assert calls==['one','two']
    with factory() as db:
        row=db.get(taskmod.SemanticPairTask,task)
        assert row.status=='succeeded' and len(row.attempts)==2
        assert all(a['state']=='completed' and a['raw']['transport']=='test' and a['record']['transport']=='test' for a in row.attempts)
        from bookfactory.semantic_pair_archive import capture
        assert capture(row)['attempts']==row.attempts
    data=client.get(path.rsplit('/scenes/',1)[0]+'/archive-export?include_evidence=true')
    assert data.status_code==200,data.text


def test_late_raw_is_saved_without_acceptance_or_retry(site, monkeypatch):
    from bookfactory import capabilities
    from bookfactory.adapters import Result

    client,factory,path,body,routes=ready(site,monkeypatch)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'raw-late'},json=body).json()['id']
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(taskmod,'require_operation',lambda *args,**kwargs: None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *args,**kwargs: __import__('contextlib').nullcontext())
    monkeypatch.setattr(capabilities,'generation_limits',lambda *args,**kwargs:(64000,8000))
    calls=[]
    class LateTransport:
        def count_tokens(self,*args): return 1
        def generate(self,model,family,system,payload,limit,schema,stream=False):
            calls.append(model)
            with factory.begin() as db:
                row=db.get(taskmod.SemanticPairTask,task)
                row.status='unknown_remote_outcome'; row.fence+=1
            return Result('поздний синтетический ответ',model,'synthetic',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _connection: LateTransport())
    taskmod.execute(task); taskmod.execute(task)
    with factory() as db:
        row=db.get(taskmod.SemanticPairTask,task)
        assert calls==['one'] and row.status=='unknown_remote_outcome' and row.result is None
        assert row.attempts[0]['state']=='raw_late' and row.attempts[0]['raw']['transport']=='test'
        assert row.attempts[0]['raw']['raw_response']=='поздний синтетический ответ'
        from bookfactory.semantic_pair_archive import capture
        assert capture(row)['attempts'][0]['state']=='raw_late'


@pytest.mark.parametrize('bad', ['invalid_json', 'length', 'identity', 'invalid_envelope', 'oversized', 'late'])
def test_real_ollama_adapter_receipts_before_rejection(site, monkeypatch, bad):
    import hashlib, json, httpx
    from bookfactory import capabilities
    from bookfactory.adapters import OllamaAdapter

    client,factory,path,body,routes=ready(site,monkeypatch)
    # Actual OpenAI-compatible adapters require this family; no provider is contacted.
    for route in routes.values(): route.update(family='chatCompletions',input_limit=64000)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'adapter-raw'},json=body).json()['id']
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(taskmod,'require_operation',lambda *args,**kwargs: None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *args,**kwargs: __import__('contextlib').nullcontext())
    monkeypatch.setattr(capabilities,'generation_limits',lambda *args,**kwargs:(64000,8000))
    calls=[]
    payload='я' * (1024*1024//2 + 1) if bad=='oversized' else 'синтетический неполный ответ {'
    def handle(request):
        calls.append(request.url.path)
        sent=json.loads(request.content)
        with factory() as db:
            attempt=db.get(taskmod.SemanticPairTask,task).attempts[-1]
            assert attempt['state']=='reserved' and 'wire' in attempt
            wire=attempt['wire']
            assert wire['system_sha256']==hashlib.sha256(sent['messages'][0]['content'].encode()).hexdigest()
            assert wire['payload_sha256']==hashlib.sha256(sent['messages'][1]['content'].encode()).hexdigest()
            assert wire['internal_prompt_sha256']!=wire['system_sha256']
            assert 'secret' not in json.dumps(wire)
        if bad=='invalid_envelope': return httpx.Response(200,content=b'not-an-http-json-envelope')
        if bad=='late':
            with factory.begin() as db:
                row=db.get(taskmod.SemanticPairTask,task)
                row.status='unknown_remote_outcome'; row.fence+=1
        return httpx.Response(200,json={'id':'synthetic','model':'other-model' if bad=='identity' else 'one',
            'choices':[{'message':{'content':payload},'finish_reason':'length' if bad=='length' else 'stop'}]})
    class TestOllama(OllamaAdapter):
        def __init__(self): self.client=httpx.Client(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(jobs,'adapter',lambda _connection: TestOllama())
    taskmod.execute(task); taskmod.execute(task)
    with factory() as db:
        row=db.get(taskmod.SemanticPairTask,task)
        assert calls==['/v1/chat/completions'] and row.result is None
        if bad in {'invalid_envelope','oversized'}:
            assert row.status=='unknown_remote_outcome' and row.attempts[0]['state']=='reserved'
            if bad=='oversized':
                assert 'слишком велик' in row.error and 'raw' not in row.attempts[0]
        elif bad=='late':
            assert row.status=='unknown_remote_outcome' and row.attempts[0]['state']=='raw_late'
            assert row.attempts[0]['raw']['raw_response']==payload and row.attempts[0]['raw']['transport']=='test'
            from bookfactory.semantic_pair_archive import capture
            assert capture(row)['attempts'][0]['state']=='raw_late'
        else:
            assert row.status=='failed' and row.attempts[0]['state']=='raw_received'
            assert row.attempts[0]['raw']['raw_response']==payload and row.attempts[0]['raw']['transport']=='test'
            if bad=='identity': assert row.attempts[0]['raw']['actual_model']=='other-model'
            from bookfactory.semantic_pair_archive import capture
            assert capture(row)['attempts'][0]['state']=='raw_received'


@pytest.mark.parametrize('bad', ['raw','checksum','missing'])
def test_corrupt_raw_cannot_become_successful_semantic_result(site,monkeypatch,bad):
    import copy, json, httpx
    from bookfactory import capabilities
    from bookfactory.adapters import OllamaAdapter
    from test_lqe_regression import passing_review
    if bad=='missing':
        # Exercise the production receipt-required policy while the synthetic
        # adapter itself continues to identify its transport honestly as test.
        from bookfactory import semantic_raw_receipt
        monkeypatch.setattr(semantic_raw_receipt,'requires_receipt',lambda _record: True)

    client,factory,path,body,routes=ready(site,monkeypatch)
    for route in routes.values(): route.update(family='chatCompletions',input_limit=64000)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'raw-tamper'},json=body).json()['id']
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(taskmod,'require_operation',lambda *args,**kwargs: None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *args,**kwargs: __import__('contextlib').nullcontext())
    monkeypatch.setattr(capabilities,'generation_limits',lambda *args,**kwargs:(64000,8000))
    calls=[]
    def handle(request):
        calls.append(request.url.path)
        pair=json.loads(json.loads(request.content)['messages'][1]['content'])
        output=json.dumps(passing_review(pair,'B'),ensure_ascii=False)
        return httpx.Response(200,json={'id':'synthetic','model':'one','choices':[{'message':{'content':output},'finish_reason':'stop'}]})
    class TamperedOllama(OllamaAdapter):
        def __init__(self): self.client=httpx.Client(transport=httpx.MockTransport(handle))
        def generate(self,*args,**kwargs):
            result=super().generate(*args,**kwargs)
            with factory.begin() as db:
                row=db.get(taskmod.SemanticPairTask,task)
                attempts=copy.deepcopy(row.attempts)
                if bad=='raw': attempts[-1]['raw']['raw_response']='подмена'
                elif bad=='checksum': attempts[-1]['raw_hash']='0'*64
                else:
                    attempts[-1].pop('raw'); attempts[-1].pop('raw_hash')
                row.attempts=attempts
            return result
    monkeypatch.setattr(jobs,'adapter',lambda _connection: TamperedOllama())
    taskmod.execute(task); taskmod.execute(task)
    with factory() as db:
        row=db.get(taskmod.SemanticPairTask,task)
        assert calls==['/v1/chat/completions'] and row.status=='failed' and row.result is None
        assert row.attempts[-1]['state']=='raw_received'
        if bad!='missing': assert row.attempts[-1]['raw']['transport']=='test'
    archive=client.get(path.rsplit('/scenes/',1)[0]+'/archive-export?include_evidence=true')
    assert archive.status_code==409


@pytest.mark.parametrize('context_cap',[1000,10000])
def test_context_overflow_is_known_not_sent_and_retry_needs_new_limits(site,monkeypatch,context_cap):
    import httpx
    from bookfactory import capabilities, settings
    from bookfactory.adapters import OllamaAdapter

    client,factory,path,body,routes=ready(site,monkeypatch)
    for route in routes.values(): route.update(family='chatCompletions',input_limit=64000)
    first=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'overflow'},json=body)
    assert first.status_code==202,first.text
    task=first.json()['id']
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(taskmod,'require_operation',lambda *args,**kwargs: None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *args,**kwargs: __import__('contextlib').nullcontext())
    monkeypatch.setattr(capabilities,'generation_limits',lambda *args,**kwargs:(context_cap,1000))
    calls=[]
    def handle(request): calls.append(request.url.path); raise AssertionError('no request permitted')
    class TestOllama(OllamaAdapter):
        def __init__(self): self.client=httpx.Client(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(jobs,'adapter',lambda _connection: TestOllama())
    taskmod.execute(task); taskmod.execute(task)
    with factory() as db:
        row=db.get(taskmod.SemanticPairTask,task)
        assert not calls and row.status=='failed' and row.attempts[0]['state']=='not_sent'
        assert row.attempts[0]['wire']['within_limit'] is False
        assert 'вызов модели не выполнен' in row.error
        from bookfactory.semantic_pair_archive import capture
        assert capture(row)['attempts'][0]['state']=='not_sent'
    same=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'overflow'},json=body)
    assert same.status_code==202 and same.json()['id']==task and same.json()['status']=='failed'
    assert client.post(path+'/semantic-pair',headers={'Idempotency-Key':'new-without-change'},json=body).status_code==409
    original_snapshot=settings.snapshot
    def increased_limits(db):
        value=original_snapshot(db)
        value['limits']['values']['context_tokens']+=1
        return value
    monkeypatch.setattr(settings,'snapshot',increased_limits)
    after=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'new-with-change'},json=body)
    assert after.status_code==202 and after.json()['id']!=task
    archive=client.get(path.rsplit('/scenes/',1)[0]+'/archive-export?include_evidence=true')
    assert archive.status_code==200,archive.text


def test_same_error_after_http_is_not_misclassified_as_not_sent(site,monkeypatch):
    import httpx
    from bookfactory import capabilities
    from bookfactory.adapters import OllamaAdapter, ProviderError

    client,factory,path,body,routes=ready(site,monkeypatch)
    for route in routes.values(): route.update(family='chatCompletions',input_limit=64000)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'spoof'},json=body).json()['id']
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(taskmod,'require_operation',lambda *args,**kwargs: None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *args,**kwargs: __import__('contextlib').nullcontext())
    monkeypatch.setattr(capabilities,'generation_limits',lambda *args,**kwargs:(64000,1000))
    calls=[]
    def handle(request): calls.append(request.url.path); return httpx.Response(400,json={'error':'synthetic'})
    class TestOllama(OllamaAdapter):
        def __init__(self): self.client=httpx.Client(transport=httpx.MockTransport(handle))
        def generate(self,*args,**kwargs):
            try: return super().generate(*args,**kwargs)
            except ProviderError as exc: raise ProviderError('context_overflow_required') from exc
    monkeypatch.setattr(jobs,'adapter',lambda _connection: TestOllama())
    taskmod.execute(task); taskmod.execute(task)
    with factory() as db:
        row=db.get(taskmod.SemanticPairTask,task)
        assert calls==['/v1/chat/completions'] and row.status=='unknown_remote_outcome'
        assert row.attempts[0]['state']=='reserved' and row.attempts[0]['wire']['within_limit'] is True


def test_late_answer_after_fence_loss_is_inert_and_does_not_clear_unknown(site,monkeypatch):
    client,factory,path,body,routes=ready(site,monkeypatch)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body).json()['id']
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(taskmod,'require_operation',lambda *args,**kwargs: None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *args,**kwargs: __import__('contextlib').nullcontext())
    calls=[]
    def fake(binding,conn,role,source,instructions,previous,configuration):
        calls.append(1)
        # Simulate watchdog fencing the worker after dispatch and before return.
        with factory.begin() as db:
            row=db.get(taskmod.SemanticPairTask,task); row.status='unknown_remote_outcome'; row.fence+=1
        return {'role':role,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':binding['model'],'transport':'test','output':{'late':'synthetic'},**semantic_pair_runner._manifest(source,configuration)}
    monkeypatch.setattr(jobs,'call',fake)
    taskmod.execute(task); taskmod.execute(task)
    with factory() as db:
        row=db.get(taskmod.SemanticPairTask,task)
        assert row.status=='unknown_remote_outcome' and row.fence==2 and row.result is None
        assert row.attempts[0]['state']=='received_late' and row.attempts[0]['delivery_fence']==1
        assert row.attempts[0]['record']['output']=={'late':'synthetic'}
        from bookfactory.semantic_pair_archive import capture
        assert capture(row)['attempts'][0]['state']=='received_late'
    assert calls==[1]


def test_stale_revision_before_worker_does_not_call_model(site,monkeypatch):
    client,factory,path,body,routes=ready(site,monkeypatch)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body).json()['id']
    assert client.put(path,json={'text':'Новое изменение.','expected_revision_id':body['after_revision_id']}).status_code==200
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(taskmod,'require_operation',lambda *args,**kwargs: None)
    monkeypatch.setattr(jobs,'call',lambda *args,**kwargs: pytest.fail('must not call model'))
    taskmod.execute(task)
    data=client.get(path+'/semantic-pair/'+task).json()
    assert data['status']=='failed' and data['attempts']==[] and data['is_current'] is False


def test_idempotent_post_hides_evidence_after_revision_changes(site,monkeypatch):
    client,factory,path,body,routes=ready(site,monkeypatch)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body).json()['id']
    with factory.begin() as db:
        row=db.get(taskmod.SemanticPairTask,task)
        row.attempts=[{'state':'completed','record':{'synthetic_private':'old'}}]
        row.result={'synthetic_private':'old'}
        row.status='succeeded'
    assert client.put(path,json={'text':'Новое изменение.','expected_revision_id':body['after_revision_id']}).status_code==200
    data=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body).json()
    assert data['id']==task and data['is_current'] is False
    assert data['result'] is None and data['attempts']==[] and data['historical_evidence_exists'] is True


@pytest.mark.parametrize('status',['queued','running','unknown_remote_outcome','failed'])
def test_new_key_cannot_repeat_active_or_unknown_pair(site,monkeypatch,status):
    client,factory,path,body,routes=ready(site,monkeypatch)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body).json()['id']
    with factory.begin() as db:
        row=db.get(taskmod.SemanticPairTask,task); row.status=status
        if status=='failed': row.attempts=[{'state':'completed'}]
    response=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'another'},json=body)
    assert response.status_code==409 and task in response.json()['detail']


def test_new_key_returns_successful_same_pair_without_new_task(site,monkeypatch):
    permit_test_identities(monkeypatch)
    client,factory,path,body,routes=ready(site,monkeypatch)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body).json()['id']
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(taskmod,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *_a,**_k:__import__('contextlib').nullcontext())
    monkeypatch.setattr(lqe_regression,'evaluate_pair',lambda *_a,**_k:{'status':'PASS'})
    def fake(binding,_connection,role,source,_instructions,_previous,configuration):
        return {'role':role,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':binding['model'],'transport':'test','output':{},**semantic_pair_runner._manifest(source,configuration)}
    monkeypatch.setattr(jobs,'call',fake)
    taskmod.execute(task)
    response=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'another'},json=body)
    assert response.status_code==202 and response.json()['id']==task and response.json()['status']=='succeeded'
    with factory() as db:
        from sqlalchemy import select
        assert len(db.scalars(select(taskmod.SemanticPairTask)).all())==1


def test_current_successful_pair_rejects_tampered_result(site,monkeypatch):
    import copy
    permit_test_identities(monkeypatch)
    client,factory,path,body,routes=ready(site,monkeypatch)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body).json()['id']
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(taskmod,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *_a,**_k:__import__('contextlib').nullcontext())
    monkeypatch.setattr(lqe_regression,'evaluate_pair',lambda *_a,**_k:{'status':'PASS'})
    def fake(binding,_connection,role,source,_instructions,_previous,configuration):
        return {'role':role,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':binding['model'],'transport':'test','output':{},**semantic_pair_runner._manifest(source,configuration)}
    monkeypatch.setattr(jobs,'call',fake); taskmod.execute(task)
    assert client.get(path+'/semantic-pair/'+task).status_code==200
    with factory.begin() as db:
        row=db.get(taskmod.SemanticPairTask,task); forged=copy.deepcopy(row.result)
        forged['evidence'][0]['record']['actual_model']='forged'; row.result=forged
    response=client.get(path+'/semantic-pair/'+task)
    assert response.status_code==409 and 'повреждён' in response.json()['detail']


def test_received_answer_is_preserved_inert_if_revision_changes_during_call(site,monkeypatch):
    client,factory,path,body,routes=ready(site,monkeypatch)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body).json()['id']
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(taskmod,'require_operation',lambda *args,**kwargs: None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *args,**kwargs: __import__('contextlib').nullcontext())
    calls=[]
    def fake(binding,conn,role,source,instructions,previous,configuration):
        calls.append(binding['model'])
        assert client.put(path,json={'text':'Изменено во время вызова.','expected_revision_id':body['after_revision_id']}).status_code==200
        return {'role':role,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':binding['model'],'transport':'test','output':{'synthetic':'response'},**semantic_pair_runner._manifest(source,configuration)}
    monkeypatch.setattr(jobs,'call',fake)
    taskmod.execute(task)
    with factory() as db:
        row=db.get(taskmod.SemanticPairTask,task)
        assert row.status=='stale' and len(row.attempts)==1 and row.attempts[0]['state']=='received_stale'
        assert row.attempts[0]['record']['output']=={'synthetic':'response'} and row.attempts[0]['record']['transport']=='test'
        from bookfactory.semantic_pair_archive import capture
        assert capture(row)['attempts'][0]['record']['output']=={'synthetic':'response'}
    assert calls==['one']
    data=client.get(path+'/semantic-pair/'+task).json()
    assert not data['is_current'] and not data['can_reuse_checks'] and data['result'] is None


def test_unexpected_actual_model_without_resolved_alias_is_rejected(site,monkeypatch):
    permit_test_identities(monkeypatch)
    client,factory,path,body,routes=ready(site,monkeypatch)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body).json()['id']
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(taskmod,'require_operation',lambda *args,**kwargs: None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *args,**kwargs: __import__('contextlib').nullcontext())
    calls=[]
    def fake(binding,conn,role,source,instructions,previous,configuration):
        calls.append(1)
        return {'role':role,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':'unexpected-model','transport':'test','output':{},**semantic_pair_runner._manifest(source,configuration)}
    monkeypatch.setattr(jobs,'call',fake)
    taskmod.execute(task)
    with factory() as db:
        row=db.get(taskmod.SemanticPairTask,task)
        assert row.status=='failed' and row.attempts[0]['state']=='received' and row.result is None
        assert row.attempts[0]['record']['actual_model']=='unexpected-model'
    assert calls==[1]


@pytest.mark.parametrize('when',['before','during'])
def test_project_must_remain_active_before_each_delivery(site,monkeypatch,when):
    client,factory,path,body,routes=ready(site,monkeypatch)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body).json()['id']
    from bookfactory import literature
    with factory() as db: project_id=db.get(taskmod.SemanticPairTask,task).project_id
    def archive():
        with factory.begin() as db: db.get(literature.Project,project_id).status='archived'
    if when=='before': archive()
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(taskmod,'require_operation',lambda *args,**kwargs: None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *args,**kwargs: __import__('contextlib').nullcontext())
    calls=[]
    def fake(binding,conn,role,source,instructions,previous,configuration):
        calls.append(1); archive()
        return {'role':role,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':binding['model'],'transport':'test','output':{},**semantic_pair_runner._manifest(source,configuration)}
    monkeypatch.setattr(jobs,'call',fake)
    taskmod.execute(task)
    with factory() as db:
        row=db.get(taskmod.SemanticPairTask,task)
        assert row.status==('failed' if when=='before' else 'stale')
        if when=='during': assert row.attempts[0]['state']=='received_stale'
    assert len(calls)==(0 if when=='before' else 1)


def test_google_route_rejected_before_probe_or_provider_call(site,monkeypatch):
    _,_,factory=site
    monkeypatch.setattr(taskmod,'effective',lambda *args: {'bindings':{'continuity_reviewer':{'model':'g','connection_id':'x'}}})
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider='gemini'),SimpleNamespace(),'generateContent'))
    monkeypatch.setattr(taskmod,'require_operation',lambda *args,**kwargs: pytest.fail('must not probe'))
    with factory() as db, pytest.raises(Exception) as exc:
        taskmod._routes(db,'p','book')
    assert getattr(exc.value,'status_code',None)==409


def test_http_dispatch_and_lost_worker_never_auto_replays(site,monkeypatch):
    from bookfactory import dispatcher
    client,factory,path,body,routes=ready(site,monkeypatch)
    monkeypatch.setattr(dispatcher,'SessionLocal',factory)
    dispatched=[]
    monkeypatch.setattr(taskmod.execute,'apply_async',lambda args,retry: dispatched.append((args,retry)))
    first=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body)
    assert first.status_code==202, first.text
    task=first.json()['id']
    dispatcher.dispatch(); dispatcher.dispatch()
    assert dispatched==[([task],False)]
    with factory.begin() as db:
        row=db.get(taskmod.SemanticPairTask,task)
        row.status='running'; row.lease=0; row.fence=7
        row.attempts=[{'state':'reserved','plan':{'synthetic':True}}]
    dispatcher.dispatch(); dispatcher.dispatch()
    with factory() as db:
        row=db.get(taskmod.SemanticPairTask,task)
        assert row.status=='unknown_remote_outcome' and row.fence==8
    assert dispatched==[([task],False)]
    same=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body)
    assert same.status_code==202 and same.json()['id']==task and same.json()['status']=='unknown_remote_outcome'
    retry=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'other'},json=body)
    assert retry.status_code==409 and task in retry.json()['detail']


def migration(monkeypatch, connection):
    import importlib.util
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0059_semantic_pair_tasks.py'
    spec=importlib.util.spec_from_file_location('semantic_pair_migration_test',path)
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(connection)))
    return module


def migration_test_schema(connection):
    """Never run a destructive migration against the shared public schema."""
    if connection.dialect.name != 'postgresql':
        return None
    from sqlalchemy import text
    schema=connection.scalar(text('select current_schema()'))
    assert isinstance(schema,str) and schema.startswith('bf_domain_'), 'Expected isolated PostgreSQL test schema'
    return schema


def test_downgrade_refuses_nonempty_evidence(site,monkeypatch):
    client,factory,path,body,routes=ready(site,monkeypatch)
    assert client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body).status_code==202
    with factory.kw['bind'].begin() as connection:
        from sqlalchemy import inspect
        schema=migration_test_schema(connection)
        assert 'semantic_pair_tasks' in inspect(connection).get_table_names(schema=schema)
        with pytest.raises(RuntimeError,match='semantic comparison evidence'):
            migration(monkeypatch,connection).downgrade()
    assert client.get(path+'/semantic-pair/no-such-task').status_code==404


def test_empty_downgrade_succeeds(site,monkeypatch):
    from sqlalchemy import inspect
    _,_,factory=site
    with factory.kw['bind'].begin() as connection:
        schema=migration_test_schema(connection)
        assert 'semantic_pair_tasks' in inspect(connection).get_table_names(schema=schema)
        from migration_test_helpers import drop_empty_semantic_carry_journal
        drop_empty_semantic_carry_journal(connection, schema)
        # This test exercises the older task migration in isolation. Remove
        # its newer, empty dependent table in the same disposable schema.
        assert 'semantic_pair_releases' in inspect(connection).get_table_names(schema=schema)
        if schema is None:
            connection.exec_driver_sql('DROP TABLE semantic_pair_releases')
        else:
            quoted=connection.dialect.identifier_preparer.quote_schema(schema)
            connection.exec_driver_sql(f'DROP TABLE {quoted}.semantic_pair_releases')
        migration(monkeypatch,connection).downgrade()
        assert 'semantic_pair_tasks' not in inspect(connection).get_table_names(schema=schema)
