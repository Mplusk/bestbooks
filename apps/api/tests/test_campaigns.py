import os
os.environ.setdefault('DATABASE_URL', 'sqlite://')

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from bookfactory.db import Base, get_db
from bookfactory import campaigns, literature, jobs, semantic, branches, providers, settings, files, chapter_audits  # noqa: F401

@pytest.fixture
def client(tmp_path):
    engine=create_engine(f"sqlite:///{tmp_path / 'campaign.db'}",connect_args={'check_same_thread':False})
    Base.metadata.create_all(engine); factory=sessionmaker(engine,expire_on_commit=False)
    app=FastAPI();app.include_router(literature.router,prefix='/api/v1');app.include_router(campaigns.router,prefix='/api/v1');app.include_router(branches.router,prefix='/api/v1');app.include_router(chapter_audits.router,prefix='/api/v1')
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

def test_chapter_acceptance_promotes_all_only_after_audits(client,monkeypatch):
    p=client.post('/api/v1/projects',json={'title':'Мир'}).json()
    base='/api/v1/projects/'+p['id']
    b=client.post(base+'/books',json={'title':'Книга'}).json()
    scenes=[client.post(base+'/books/'+b['id']+'/scenes',json={'title':f'Сцена {i}','text':f'Начало {i}'}).json() for i in range(2)]
    ch=client.post(base+'/books/'+b['id']+'/chapters',json={'title':'Глава'}).json()
    for i,s in enumerate(scenes):client.post(base+'/chapters/'+ch['id']+'/scenes',json={'scene_id':s['id'],'order':i})
    br=client.post(base+'/branches',json={'title':'Вариант'}).json()
    edited=[client.put(base+'/branches/'+br['id']+'/scenes/'+s['id'],json={'text':f'Вариант {i}','expected_revision_id':s['revision_id']}).json() for i,s in enumerate(scenes)]
    def context(db,project_id,scene_id,branch_id=None):
        head=db.get(branches.BranchHead,(branch_id,scene_id));rev=db.get(literature.Revision,head.draft_revision_id)
        return {'scene_revision_id':rev.id,'text':rev.text,'branch_id':branch_id,'base_canon_head_id':None,
                'plan':{'id':'p'},'style':{'id':'s'},'world':{'frame':{'at':1,'layer':'reality'}}}
    monkeypatch.setattr(jobs,'scene_context',context);monkeypatch.setattr(chapter_audits,'scene_context',context)
    reports={}
    with client.factory.begin() as db:
        for i,s in enumerate(scenes):
            source=context(db,p['id'],s['id'],br['id']);h=literature.manifest_hash(source);rev=edited[i]['revision_id']
            steps=[{'role':'extractor','status':'succeeded','target_revision_id':rev,'source_manifest_hash':h,'output':{'facts':[]},'extraction':{'ids':[],'rejected':[]}},
                   {'role':'continuity_reviewer','status':'succeeded','target_revision_id':rev,'source_manifest_hash':h,'output':{'findings':[],'plan_compliance':{'status':'PASS','reason':'Да','quote':f'Вариант {i}'},'extraction_coverage':{'status':'PASS','reason':'Проверено'}}},
                   {'role':'style_reviewer','status':'succeeded','target_revision_id':rev,'source_manifest_hash':h,'output':{'findings':[]}}]
            checked=literature.final_validate(db,p['id'],s['id'],rev,source,steps)
            assert checked['status']=='PASS';reports[s['id']]=checked['id']
        manifest=chapter_audits.build_manifest(db,p['id'],ch['id'],br['id'])
        audit=chapter_audits.ChapterAudit(id=literature.uid(),project_id=p['id'],chapter_id=ch['id'],branch_id=br['id'],status='running',binding={'provider':'openai','model':'fixture'},manifest=manifest,manifest_sha256=literature.manifest_hash(manifest),fence=1)
        db.add(audit);db.flush()
        coverage={k:{'status':'PASS','reason':'Проверено'} for k in chapter_audits.DIMENSIONS}
        assert chapter_audits.complete(db,audit.id,1,{'summary':'Глава проверена','findings':[],**coverage})['status']=='PASS'
        audit_id=audit.id
    body={'branch_id':br['id'],'expected_canon_head_id':None,'expected_revisions':{s['id']:edited[i]['revision_id'] for i,s in enumerate(scenes)},'audit_id':audit_id,'validation_ids':reports}
    url=base+'/chapters/'+ch['id']+'/accept'
    mismatch={**body,'expected_revisions':{**body['expected_revisions'],scenes[1]['id']:'stale'}}
    assert client.post(url,json=mismatch).status_code==409
    for s in scenes:assert client.get(base+'/scenes/'+s['id']).json()['revision_id']==s['revision_id']
    result=client.post(url,json=body)
    assert result.status_code==200,result.text
    assert len(result.json()['commit_ids'])==2
    for i,s in enumerate(scenes):
        main=client.get(base+'/scenes/'+s['id']).json()
        assert main['revision_id']==edited[i]['revision_id']==main['accepted_revision_id']
    assert client.post(url,json=body).status_code==409
