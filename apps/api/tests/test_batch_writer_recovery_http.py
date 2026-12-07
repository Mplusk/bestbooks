"""Owner HTTP recovery; synthetic fence only, never contacts a provider."""
from sqlalchemy import select
from bookfactory import batch_disclosure, batch_source_guard, jobs
from test_private_workspace import P, login, site  # noqa:F401


def test_unknown_writer_recovery_requires_owner_csrf_and_explicit_attestation(site,monkeypatch):
    client,mailbox,factory=site
    assert client.get(P+'/jobs/r/batch-writer-recovery').status_code==401
    login(client,mailbox)
    project=client.post(P+'/projects',json={'title':'Мир'}).json()['id']
    book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':''}).json()['id']
    with factory.begin() as db:
        db.add(jobs.Run(id='test-run',project_id=project,scene_id=scene,kind='write',body_hash='test',
                        status='unknown_remote_outcome',fence=3,source={},routing={},steps=[]))
        db.flush()
        db.add(batch_disclosure.BatchWriterFence(id='test-fence',project_id=project,run_id='test-run',
                                                fence=2,status='unknown_remote_outcome'))
    # SQLite cannot establish PostgreSQL trigger/lock safety. This patch is
    # test-only; the PostgreSQL test verifies the real guard separately.
    monkeypatch.setattr(batch_source_guard,'lock',lambda *_,**__:True)
    url=P+'/jobs/test-run/batch-writer-recovery'
    assert client.get(url).json()=={'available':True,'fence_id':'test-fence','attested':False}
    body={'fence_id':'test-fence','confirmed_stopped':False,
          'attestation':'Operator verified that all old workers are permanently stopped.'}
    assert client.post(url,json=body).status_code==409
    assert client.post(url,json={**body,'confirmed_stopped':'true'}).status_code==422
    assert client.post(url,json={**body,'fence_id':'other','confirmed_stopped':True}).status_code==404
    token=client.headers.pop('X-CSRF-Token')
    assert client.post(url,json={**body,'confirmed_stopped':True}).status_code==403
    client.headers['X-CSRF-Token']=token
    result=client.post(url,json={**body,'confirmed_stopped':True})
    assert result.status_code==200,result.text
    assert result.json()['status']=='unknown_remote_outcome' and result.json()['retried'] is False
    repeated=client.post(url,json={**body,'confirmed_stopped':True})
    assert repeated.json()['release_id']==result.json()['release_id']
    assert client.post(url,json={**body,'confirmed_stopped':True,
        'attestation':'A different description of the stopped external processes.'}).status_code==409
    assert client.get(url).json()['attested'] is True
    with factory() as db:
        assert db.get(jobs.Run,'test-run').status=='unknown_remote_outcome'
        assert len(db.scalars(select(batch_disclosure.BatchWriterFenceRelease)).all())==1
