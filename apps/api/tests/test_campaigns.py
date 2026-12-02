import os
os.environ.setdefault('DATABASE_URL', 'sqlite://')

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from bookfactory.db import Base, get_db
from bookfactory import campaigns, literature, jobs, semantic, branches, providers  # noqa: F401

@pytest.fixture
def client(tmp_path):
    engine=create_engine(f"sqlite:///{tmp_path / 'campaign.db'}",connect_args={'check_same_thread':False})
    Base.metadata.create_all(engine); factory=sessionmaker(engine,expire_on_commit=False)
    app=FastAPI();app.include_router(literature.router,prefix='/api/v1');app.include_router(campaigns.router,prefix='/api/v1')
    def override():
        with factory() as db: yield db
    app.dependency_overrides[get_db]=override
    with TestClient(app) as c:
        c.factory=factory
        yield c
    engine.dispose()

def test_campaign_boundaries_idempotency_and_gate(client,monkeypatch):
    project=client.post('/api/v1/projects',json={'title':'Мир'}).json()
    base='/api/v1/projects/'+project['id']
    book=client.post(base+'/books',json={'title':'Книга'}).json()
    book_url=base+'/books/'+book['id']
    scenes=[client.post(book_url+'/scenes',json={'title':f'Сцена {i}','text':'Рукопись'}).json() for i in range(2)]
    chapter=client.post(book_url+'/chapters',json={'title':'Глава'}).json()
    for i,s in enumerate(scenes):
        assert client.post(base+'/chapters/'+chapter['id']+'/scenes',json={'scene_id':s['id'],'order':i}).status_code==201
    body={'project_id':project['id'],'chapter_id':chapter['id'],'scene_ids':[s['id'] for s in scenes],'kind':'write'}
    assert client.post('/api/v1/campaigns',json=body).status_code==422
    headers={'Idempotency-Key':'one'}
    result=client.post('/api/v1/campaigns',json=body,headers=headers)
    assert result.status_code==202
    campaign=result.json(); assert client.post('/api/v1/campaigns',json=body,headers=headers).json()['id']==campaign['id']
    assert client.post('/api/v1/campaigns',json={**body,'kind':'review'},headers=headers).status_code==409
    assert client.post('/api/v1/campaigns',json={**body,'scene_ids':[scenes[0]['id']]*21},headers={'Idempotency-Key':'another'}).status_code==422
    def fake_start(db,data,key=None,commit=True):
        assert not commit
        run=jobs.Run(id=literature.uid(),project_id=data.project_id,scene_id=data.scene_id,kind=data.kind,request_key=key,body_hash='test',status='queued',source={},routing={},instructions='')
        db.add(run);db.flush();return run
    monkeypatch.setattr(jobs,'start',fake_start)
    with client.factory() as db: campaigns.tick_campaigns(db)
    current=client.get('/api/v1/campaigns/'+campaign['id']).json();assert current['status']=='running' and current['cursor']==0
    with client.factory.begin() as db: db.get(jobs.Run,current['job_id']).status='succeeded'
    with client.factory() as db: campaigns.tick_campaigns(db)
    current=client.get('/api/v1/campaigns/'+campaign['id']).json();assert current['status']=='paused_review' and current['cursor']==0
    assert client.post('/api/v1/campaigns/'+campaign['id']+'/resume').status_code==409
    with client.factory.begin() as db:
        scene=db.get(literature.Scene,scenes[0]['id']);scene.accepted_revision_id=scene.revision_id
    assert client.post('/api/v1/campaigns/'+campaign['id']+'/resume').json()['cursor']==1
    audit=client.post(base+'/chapters/'+chapter['id']+'/audit').json()
    assert audit['status']=='INCONCLUSIVE' and audit['not_run']
    # Cancelling before the dispatcher obtains the lock prevents another child run.
    assert client.post('/api/v1/campaigns/'+campaign['id']+'/cancel').json()['status']=='cancelled'
    with client.factory() as db: campaigns.tick_campaigns(db)
    with client.factory() as db:
        from sqlalchemy import select
        assert len(db.scalars(select(jobs.Run)).all()) == 1

def test_demo_fixture_scope_and_minimum_length():
    import json
    from pathlib import Path
    fixture=Path(os.environ['BOOKFACTORY_DEMO_FIXTURE']) if os.environ.get('BOOKFACTORY_DEMO_FIXTURE') else Path(__file__).resolve().parents[3] / 'fixtures' / 'demo' / 'series.json'
    data=json.loads(fixture.read_text(encoding='utf-8'))
    assert data['title']=='Архив северного порта'
    assert len(data['books'])==2
    for book in data['books']:
        assert len(book['scenes'])==6
        for scene in book['scenes']:
            assert 300 <= len(scene['text'].split()) <= 500
