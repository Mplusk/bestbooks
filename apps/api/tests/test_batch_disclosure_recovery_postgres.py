"""PostgreSQL source/config fences and real owner HTTP, no external calls."""
import base64
import os
import pytest
import sqlalchemy as sa
from fastapi.testclient import TestClient
from bookfactory import auth, batch_disclosure, db, jobs, literature, providers
from bookfactory.main import app
from test_batch_source_guard_postgres import install_batch_guard
from test_postgres_integration import postgres  # noqa:F401
from test_private_workspace import P, login


@pytest.mark.parametrize('state',['running','checked'])
def test_disabled_dispatch_recovers_unknown_without_requeue(postgres,monkeypatch,state):
    from bookfactory import dispatcher, batch_disclosure_worker
    install_batch_guard(postgres,monkeypatch)
    monkeypatch.setattr(dispatcher,'SessionLocal',postgres)
    monkeypatch.setattr(dispatcher,'dispatch_style_confirmation',lambda:None)
    monkeypatch.setattr(batch_disclosure,'WORKER_AVAILABLE',False)
    monkeypatch.setattr(batch_disclosure,'CONTEXT_TRANSFER_AVAILABLE',False)
    monkeypatch.setattr(batch_disclosure_worker.run,'apply_async',lambda **_:pytest.fail('Unexpected provider call'))
    with postgres.begin() as session:
        project=literature.Project(id='batch-disabled-project',title='Synthetic')
        session.add(project); session.flush()
        book=literature.Book(id='batch-disabled-book',project_id=project.id,title='Synthetic')
        session.add(book); session.flush()
        scene=literature.Scene(id='batch-disabled-scene',project_id=project.id,book_id=book.id,title='Synthetic')
        session.add(scene); session.flush()
        for rid,status in (('batch-disabled-source','succeeded'),('batch-disabled-target','waiting_disclosure')):
            session.add(jobs.Run(id=rid,project_id=project.id,scene_id=scene.id,kind='write',body_hash='test',
                                 status=status,fence=1,source={},routing={},steps=[]))
        session.flush()
        session.add(batch_disclosure.BatchDisclosureIntent(id='batch-disabled-intent',project_id=project.id,
            run_id='batch-disabled-target',source_run_id='batch-disabled-source',snapshot={},
            snapshot_sha256=literature.manifest_hash({})))
        session.flush()
        session.add(batch_disclosure.BatchDisclosureTask(id='batch-disabled-task',project_id=project.id,
            intent_id='batch-disabled-intent',status=state,ordinal=1,fence=1,lease=0))
    dispatcher.dispatch()
    with postgres() as session:
        task=session.get(batch_disclosure.BatchDisclosureTask,'batch-disabled-task')
        run=session.get(jobs.Run,'batch-disabled-target')
        if state=='running':
            assert task.status=='unknown_remote_outcome' and run.status=='unknown_remote_outcome'
        else:
            assert task.status=='checked' and run.status=='waiting_disclosure'
            assert 'отключена' in run.error


def test_unknown_disclosure_recovery_releases_only_after_attestation(postgres,monkeypatch):
    install_batch_guard(postgres,monkeypatch)
    monkeypatch.setenv('APP_SECRET',base64.urlsafe_b64encode(os.urandom(32)).decode())
    monkeypatch.setenv('PUBLIC_URL','https://testserver')
    mailbox=[]
    monkeypatch.setattr(auth,'send_link',mailbox.append)
    def sessions():
        with postgres() as session: yield session
    app.dependency_overrides[db.get_db]=sessions
    try:
        with TestClient(app,base_url='https://testserver',headers={'Origin':'https://testserver'}) as client:
            login(client,mailbox)
            project=client.post(P+'/projects',json={'title':'Мир'}).json()['id']
            book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
            scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':''}).json()['id']
            with postgres.begin() as session:
                session.add(providers.Connection(id='connection',provider='ollama',name='synthetic'))
                for rid in ('run','other'):
                    session.add(jobs.Run(id=rid,project_id=project,scene_id=scene,kind='write',body_hash='test',
                              status='unknown_remote_outcome',fence=3,source={},routing={},steps=[]))
                session.flush()
                session.add(batch_disclosure.BatchDisclosureIntent(id='intent',project_id=project,run_id='run',
                    source_run_id='other',snapshot={},snapshot_sha256=literature.manifest_hash({})))
                session.flush()
                session.add(batch_disclosure.BatchDisclosureTask(id='task',project_id=project,intent_id='intent',
                    status='unknown_remote_outcome',ordinal=1,fence=2,lease=0))
                session.flush()
                payload={'synthetic':True}
                session.add(batch_disclosure.BatchDisclosureWire(id='wire',project_id=project,task_id='task',
                    ordinal=1,fence=1,kind='dispatch',data=payload,data_sha256=literature.manifest_hash(payload)))
            with postgres.begin() as session:
                for statement,args in [
                    ('UPDATE literature_projects SET title=:x WHERE id=:id',{'x':'blocked','id':project}),
                    ('UPDATE provider_connections SET generation=generation+1 WHERE id=:id',{'id':'connection'}),
                ]:
                    with pytest.raises(sa.exc.DBAPIError):
                        with session.begin_nested(): session.execute(sa.text(statement),args)
            path=P+'/jobs/run/batch-disclosure-recovery'
            assert client.get(path).json()=={'available':True,'task_id':'task','attested':False}
            body={'task_id':'task','confirmed_stopped':True,
                  'attestation':'Operator verified that all old workers are permanently stopped.'}
            response=client.post(path,json=body)
            assert response.status_code==200,response.text
            assert response.json()['status']=='unknown_remote_outcome' and response.json()['retried'] is False
            assert client.post(path,json=body).json()['release_id']==response.json()['release_id']
            with postgres.begin() as session:
                session.execute(sa.text('UPDATE literature_projects SET title=:x WHERE id=:id'),{'x':'released','id':project})
                session.execute(sa.text('UPDATE provider_connections SET generation=generation+1 WHERE id=:id'),{'id':'connection'})
                assert session.get(batch_disclosure.BatchDisclosureTask,'task').status=='unknown_remote_outcome'
                assert session.get(jobs.Run,'run').status=='unknown_remote_outcome'
    finally:
        app.dependency_overrides.clear()
