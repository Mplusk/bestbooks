"""Owner/CSRF recovery for a synthetic unknown disclosure, no provider calls."""
from sqlalchemy import select
from bookfactory import batch_disclosure, jobs, literature
from test_private_workspace import P, login, site  # noqa:F401


def test_unknown_disclosure_recovery_requires_owner_csrf_and_explicit_attestation(site,monkeypatch):
    client,mailbox,factory=site
    url=P+'/jobs/run/batch-disclosure-recovery'
    assert client.get(url).status_code==401
    login(client,mailbox)
    project=client.post(P+'/projects',json={'title':'Мир'}).json()['id']
    book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':''}).json()['id']
    with factory.begin() as db:
        for rid in ('run','other'):
            db.add(jobs.Run(id=rid,project_id=project,scene_id=scene,kind='write',body_hash='test',
                            status='unknown_remote_outcome',fence=3,source={},routing={},steps=[]))
        db.flush()
        db.add(batch_disclosure.BatchDisclosureIntent(id='intent',project_id=project,run_id='run',
                source_run_id='other',snapshot={},snapshot_sha256=literature.manifest_hash({})))
        db.flush()
        db.add(batch_disclosure.BatchDisclosureTask(id='task',project_id=project,intent_id='intent',
               status='unknown_remote_outcome',ordinal=1,fence=2,lease=0))
        db.flush()
        payload={'synthetic':True}
        db.add(batch_disclosure.BatchDisclosureWire(id='wire',project_id=project,task_id='task',
               ordinal=1,fence=1,kind='dispatch',data=payload,data_sha256=literature.manifest_hash(payload)))
    from bookfactory import batch_disclosure_worker
    monkeypatch.setattr(batch_disclosure_worker,'run',lambda *_: (_ for _ in ()).throw(AssertionError('unexpected model call')))
    assert client.get(url).json()=={'available':True,'task_id':'task','attested':False}
    body={'task_id':'task','confirmed_stopped':False,
          'attestation':'Operator verified that all old workers are permanently stopped.'}
    assert client.post(url,json=body).status_code==409
    assert client.post(url,json={**body,'confirmed_stopped':'true'}).status_code==422
    assert client.post(url,json={**body,'task_id':'other','confirmed_stopped':True}).status_code==404
    assert client.post(P+'/jobs/other/batch-disclosure-recovery',json={**body,'confirmed_stopped':True}).status_code==404
    token=client.headers.pop('X-CSRF-Token')
    assert client.post(url,json={**body,'confirmed_stopped':True}).status_code==403
    client.headers['X-CSRF-Token']=token
    # SQLite fixture deliberately bypasses ORM immutability to test corruption;
    # PostgreSQL prevents this UPDATE at the database trigger itself.
    from sqlalchemy import text
    with factory.begin() as db:
        db.execute(text("UPDATE batch_disclosure_wires SET data_sha256='bad' WHERE id='wire'"))
    assert client.post(url,json={**body,'confirmed_stopped':True}).status_code==409
    with factory.begin() as db:
        assert not db.scalars(select(batch_disclosure.BatchDisclosureRelease)).all()
        db.execute(text("UPDATE batch_disclosure_wires SET data_sha256=:hash WHERE id='wire'"),
                   {'hash':literature.manifest_hash({'synthetic':True})})
    result=client.post(url,json={**body,'confirmed_stopped':True})
    assert result.status_code==200,result.text
    assert result.json()['status']=='unknown_remote_outcome' and result.json()['retried'] is False
    repeated=client.post(url,json={**body,'confirmed_stopped':True})
    assert repeated.json()['release_id']==result.json()['release_id']
    assert client.post(url,json={**body,'confirmed_stopped':True,
        'attestation':'A different description of the stopped external processes.'}).status_code==409
    assert client.get(url).json()['attested'] is True
    with factory() as db:
        assert db.get(jobs.Run,'run').status=='unknown_remote_outcome'
        assert db.get(batch_disclosure.BatchDisclosureTask,'task').status=='unknown_remote_outcome'
        assert len(db.scalars(select(batch_disclosure.BatchDisclosureRelease)).all())==1
