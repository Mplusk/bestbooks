"""Switching off new work never turns an in-flight call into a retry."""
import pytest
import os
import subprocess
import sys
from bookfactory import batch_disclosure, dispatcher, jobs, literature
from test_campaigns import client  # noqa:F401

@pytest.mark.parametrize(('value','expected'), [(None, 'False'), ('false', 'False'), ('true', 'True')])
def test_batch_context_requires_explicit_opt_in(value, expected):
    env=os.environ.copy()
    env.pop('BOOKFACTORY_BATCH_CONTEXT_ENABLED',None)
    if value is not None: env['BOOKFACTORY_BATCH_CONTEXT_ENABLED']=value
    result=subprocess.run([sys.executable,'-c',
        'from bookfactory import batch_disclosure as b; print(b.WORKER_AVAILABLE, b.CONTEXT_TRANSFER_AVAILABLE)'],
        env=env,check=True,capture_output=True,text=True)
    assert result.stdout.strip()==f'{expected} {expected}'

@pytest.mark.parametrize('state', ['running', 'checked'])
def test_disabled_batch_recovery_does_not_dispatch_or_bypass_context(client, monkeypatch, state):
    monkeypatch.setattr(dispatcher, 'SessionLocal', client.factory)
    monkeypatch.setattr(dispatcher, 'dispatch_style_confirmation', lambda: None)
    monkeypatch.setattr(batch_disclosure, 'WORKER_AVAILABLE', False)
    monkeypatch.setattr(batch_disclosure, 'CONTEXT_TRANSFER_AVAILABLE', False)
    from bookfactory import batch_disclosure_worker
    monkeypatch.setattr(batch_disclosure_worker.run, 'apply_async', lambda **_: pytest.fail('Unexpected provider dispatch'))
    project=client.post('/api/v1/projects',json={'title':'Synthetic'}).json()['id']
    book=client.post(f'/api/v1/projects/{project}/books',json={'title':'Synthetic'}).json()['id']
    scene=client.post(f'/api/v1/projects/{project}/books/{book}/scenes',json={'title':'Synthetic','text':''}).json()['id']
    with client.factory.begin() as db:
        for rid,status in (('batch-source','succeeded'),('batch-target','waiting_disclosure')):
            db.add(jobs.Run(id=rid,project_id=project,scene_id=scene,kind='write',body_hash='test',
                status=status,fence=1,source={},routing={},steps=[]))
        db.flush()
        db.add(batch_disclosure.BatchDisclosureIntent(id='batch-intent',project_id=project,run_id='batch-target',
            source_run_id='batch-source',snapshot={},snapshot_sha256=literature.manifest_hash({})))
        db.flush()
        db.add(batch_disclosure.BatchDisclosureTask(id='batch-task',project_id=project,intent_id='batch-intent',
            status=state,ordinal=1,fence=1,lease=0))
    dispatcher.dispatch()
    with client.factory() as db:
        task=db.get(batch_disclosure.BatchDisclosureTask,'batch-task')
        run=db.get(jobs.Run,'batch-target')
        if state=='running':
            assert task.status=='unknown_remote_outcome' and run.status=='unknown_remote_outcome'
            assert task.fence==2
        else:
            assert task.status=='checked' and run.status=='waiting_disclosure'
            assert 'отключена' in run.error
    if state=='checked':
        sent=[]
        monkeypatch.setattr(batch_disclosure,'WORKER_AVAILABLE',True)
        monkeypatch.setattr(batch_disclosure,'CONTEXT_TRANSFER_AVAILABLE',True)
        monkeypatch.setattr(jobs.execute,'apply_async',lambda **kwargs:sent.append(kwargs))
        dispatcher.dispatch()
        with client.factory() as db:
            run=db.get(jobs.Run,'batch-target')
            assert run.status=='queued' and run.error is None
        assert len(sent)==1
