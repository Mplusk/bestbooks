"""Synthetic model metadata/test transport; no external model calls."""
from types import SimpleNamespace
import pytest
from bookfactory import jobs, semantic_pair_tasks as taskmod, semantic_pair_runner, lqe_regression
from test_private_workspace import site, login, P  # noqa:F401
from semantic_test_identity import permit_test_identities


def ready(site,monkeypatch):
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


def test_synthetic_two_calls_reserve_and_store_once(site,monkeypatch):
    permit_test_identities(monkeypatch)
    client,factory,path,body,routes=ready(site,monkeypatch)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body).json()['id']
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1),SimpleNamespace(),b['family']))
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
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1),SimpleNamespace(),b['family']))
    monkeypatch.setattr(taskmod,'require_operation',lambda *args,**kwargs: None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *args,**kwargs: __import__('contextlib').nullcontext())
    calls=[]
    def uncertain(*args,**kwargs): calls.append(1); raise RuntimeError('remote timeout')
    monkeypatch.setattr(jobs,'call',uncertain)
    taskmod.execute(task); taskmod.execute(task)
    data=client.get(path+'/semantic-pair/'+task).json()
    assert calls==[1] and data['status']=='unknown_remote_outcome' and data['attempts'][0]['state']=='reserved'


def test_stale_revision_before_worker_does_not_call_model(site,monkeypatch):
    client,factory,path,body,routes=ready(site,monkeypatch)
    task=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'key'},json=body).json()['id']
    assert client.put(path,json={'text':'Новое изменение.','expected_revision_id':body['after_revision_id']}).status_code==200
    monkeypatch.setattr(taskmod,'get_binding',lambda db,b:(SimpleNamespace(provider=b['provider'],generation=1),SimpleNamespace(),b['family']))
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
        migration(monkeypatch,connection).downgrade()
        assert 'semantic_pair_tasks' not in inspect(connection).get_table_names(schema=schema)
