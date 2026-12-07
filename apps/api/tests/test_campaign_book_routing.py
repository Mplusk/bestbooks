"""Campaigns freeze effective book routes and key generations, without network."""
import copy
import pytest
from bookfactory import campaigns, jobs, literature, providers
from test_campaigns import client  # noqa:F401


def create(client):
    project=client.post('/api/v1/projects',json={'title':'Тест'}).json()['id']
    root=f'/api/v1/projects/{project}'
    book=client.post(root+'/books',json={'title':'Книга'}).json()['id']
    scene=client.post(f'{root}/books/{book}/scenes',json={'title':'Сцена','text':'Текст'}).json()['id']
    chapter=client.post(f'{root}/books/{book}/chapters',json={'title':'Глава'}).json()['id']
    assert client.post(f'{root}/chapters/{chapter}/scenes',json={'scene_id':scene}).status_code==201
    with client.factory.begin() as db:
        db.add(providers.Connection(id='route-test',provider='ollama',name='Test',generation=1,enabled=True,managed=False,secret=''))
        db.add(providers.Profile(scope='workspace',preset='custom',bindings={'extractor':{'connection_id':'route-test','model':'old'}}))
        db.add(providers.Profile(scope='book:'+book,preset='custom',bindings={'writer':{'connection_id':'route-test','model':'writer'}}))
    response=client.post('/api/v1/campaigns',headers={'Idempotency-Key':'route'},json={
        'project_id':project,'chapter_id':chapter,'scene_ids':[scene], 'kind':'review','workflow_mode':'guided'})
    assert response.status_code==202,response.text
    return project,book,scene,chapter,response.json()['id']


@pytest.mark.parametrize('change',['book','inherited','credential','disabled','managed','fallback','removed','legacy'])
def test_stale_book_route_stops_real_dispatch_before_job_creation(client,monkeypatch,change):
    project,book,_,_,campaign_id=create(client)
    with client.factory.begin() as db:
        campaign=db.get(campaigns.Campaign,campaign_id)
        assert campaign.config_snapshot['book_routing']['route']['bindings']['writer']['model']=='writer'
        if change=='book':
            db.add(providers.Profile(scope='book:'+book,preset='custom',bindings={'writer':{'connection_id':'route-test','model':'new'}}))
        elif change=='inherited':
            db.add(providers.Profile(scope='workspace',preset='custom',bindings={'extractor':{'connection_id':'route-test','model':'new'}}))
        elif change=='credential': db.get(providers.Connection,'route-test').generation+=1
        elif change=='disabled': db.get(providers.Connection,'route-test').enabled=False
        elif change=='managed': db.get(providers.Connection,'route-test').managed=True
        elif change in {'fallback','removed'}:
            from sqlalchemy import select
            profile=db.scalar(select(providers.Profile).where(providers.Profile.scope=='book:'+book))
            bindings=copy.deepcopy(profile.bindings)
            if change=='removed': bindings.pop('writer')
            else: bindings['writer']['fallbacks']=[{'connection_id':'route-test','model':'other','reasons':['rate_limit']}]
            profile.bindings=bindings
        else:
            data=copy.deepcopy(campaign.config_snapshot); data.pop('book_routing'); campaign.config_snapshot=data
    calls=[]; monkeypatch.setattr(jobs,'start',lambda *_a,**_k:calls.append('must not dispatch'))
    with client.factory() as db: campaigns.tick_campaigns(db)
    with client.factory() as db:
        campaign=db.get(campaigns.Campaign,campaign_id)
        assert campaign.status=='paused_stale' and campaign.job_id is None
        assert ('снимка' in campaign.reason if change=='legacy' else
                'ключом' in campaign.reason if change=='managed' else 'изменились' in campaign.reason)
    assert calls==[]


def test_cached_profile_is_refreshed_before_resume(client):
    from sqlalchemy import select
    from fastapi import HTTPException
    project,book,_,_,campaign_id=create(client)
    with client.factory() as retained:
        cached=retained.scalar(select(providers.Profile).where(providers.Profile.scope=='book:'+book))
        assert cached.bindings['writer']['model']=='writer'
        with client.factory.begin() as writer:
            profile=writer.get(providers.Profile,cached.id)
            profile.bindings={'writer':{'connection_id':'route-test','model':'changed-without-new-revision'}}
        with pytest.raises(HTTPException,match='изменились'):
            campaigns._require_campaign_route(retained,retained.get(campaigns.Campaign,campaign_id))


def test_resume_checks_rotated_key_and_preserves_run(client,monkeypatch):
    project,_,scene,_,campaign_id=create(client)
    run_id=literature.uid()
    with client.factory.begin() as db:
        db.add(jobs.Run(id=run_id,project_id=project,scene_id=scene,kind='review',body_hash='test',
            status='paused_provider',error='rate_limit',source={},routing={},instructions='',steps=[]))
        obj=db.get(campaigns.Campaign,campaign_id); obj.job_id=run_id; obj.status='paused_provider'
        db.get(providers.Connection,'route-test').generation+=1
    response=client.post(f'/api/v1/campaigns/{campaign_id}/resume')
    assert response.status_code==409 and 'изменились' in response.text
    client.app.include_router(jobs.router,prefix='/api/v1')
    response=client.post(f'/api/v1/jobs/{run_id}/resume')
    assert response.status_code==409 and 'изменились' in response.text
    with client.factory() as db:
        assert db.get(jobs.Run,run_id).status=='paused_provider'
        assert db.get(campaigns.Campaign,campaign_id).status=='paused_provider'
    with client.factory.begin() as db:
        db.get(jobs.Run,run_id).status='queued'  # Message queued before key rotation.
    calls=[]; monkeypatch.setattr(jobs,'call',lambda *_a,**_k:calls.append('network'))
    monkeypatch.setattr(jobs,'SessionLocal',client.factory)
    jobs.execute.run(run_id)
    with client.factory() as db:
        assert db.get(jobs.Run,run_id).status=='paused_stale'
    assert calls==[]


def test_unchanged_book_route_reaches_real_job_preparation(client):
    _,_,_,_,campaign_id=create(client)
    # No catalog or reviewer roles were configured in this synthetic workspace:
    # the real jobs.start must reject them after the route check, without a model call.
    with client.factory() as db: campaigns.tick_campaigns(db)
    with client.factory() as db:
        campaign=db.get(campaigns.Campaign,campaign_id)
        assert campaign.status=='paused_provider' and campaign.job_id is None
        assert 'настро' in campaign.reason.lower() or 'подключ' in campaign.reason.lower()


@pytest.mark.parametrize('mutation', ['model', 'fallback', 'alias', 'generation'])
def test_tampered_run_route_is_blocked_by_http_and_worker(client, monkeypatch, mutation):
    project,_,scene,_,campaign_id=create(client)
    run_id=literature.uid()
    with client.factory.begin() as db:
        obj=db.get(campaigns.Campaign,campaign_id)
        route=copy.deepcopy(obj.config_snapshot['book_routing']['route'])
        route['bindings']['extractor'].update(provider='ollama', credential_generation=1, family='chatCompletions')
        # Legitimate generated aliases refer to a configured role.
        route['bindings']['quality']=copy.deepcopy(route['bindings']['extractor'])
        if mutation=='model': route['bindings']['extractor']['model']='different'
        if mutation=='fallback': route['bindings']['extractor']['fallbacks']=[{'connection_id':'route-test','model':'other'}]
        if mutation=='alias': route['bindings']['quality']['model']='different'
        if mutation=='generation': route['bindings']['extractor']['credential_generation']=2
        db.add(jobs.Run(id=run_id,project_id=project,scene_id=scene,kind='review',body_hash='test',
            status='paused_provider',error='rate_limit',source={},routing=route,instructions='',steps=[]))
        obj.job_id=run_id; obj.status='paused_provider'
    client.app.include_router(jobs.router,prefix='/api/v1')
    for path in (f'/api/v1/campaigns/{campaign_id}/resume',f'/api/v1/jobs/{run_id}/resume'):
        response=client.post(path)
        assert response.status_code==409 and 'Маршрут запуска' in response.text
    with client.factory.begin() as db: db.get(jobs.Run,run_id).status='queued'
    calls=[]; monkeypatch.setattr(jobs,'call',lambda *_a,**_k:calls.append('network'))
    monkeypatch.setattr(jobs,'SessionLocal',client.factory)
    jobs.execute.run(run_id)
    with client.factory() as db: assert db.get(jobs.Run,run_id).status=='paused_stale'
    assert calls==[]


def test_frozen_run_accepts_runtime_metadata_and_derived_alias(client):
    _,_,_,_,campaign_id=create(client)
    with client.factory() as db:
        obj=db.get(campaigns.Campaign,campaign_id)
        route=copy.deepcopy(obj.config_snapshot['book_routing']['route'])
        route['bindings']['extractor'].update(provider='ollama',credential_generation=1,family='chatCompletions')
        route['bindings']['quality']=copy.deepcopy(route['bindings']['extractor'])
        campaigns._require_campaign_run_route(obj, jobs.Run(routing=route))


@pytest.mark.parametrize('before, after, local_pipeline', [
    (True, True, 'local-preflight-v1'),
    (False, True, None),
    (True, False, 'blocked'),
])
def test_guided_campaign_pins_pipeline_across_configuration_changes(client, monkeypatch, before, after, local_pipeline):
    from fastapi import HTTPException
    from bookfactory import scene_resume, scene_stage_evidence, specialist_source_guard

    monkeypatch.setattr(scene_resume, 'ENABLED', True)
    monkeypatch.setattr(specialist_source_guard, 'ENABLED', True)
    monkeypatch.setattr(scene_stage_evidence, 'ENABLED', before)
    _, _, _, _, campaign_id = create(client)
    monkeypatch.setattr(scene_stage_evidence, 'ENABLED', after)
    requests = []

    def observe_prepare(_db, body, **_kwargs):
        requests.append(body.scene_pipeline)
        raise HTTPException(409, 'Synthetic fixture has no provider')

    monkeypatch.setattr(jobs, 'start', observe_prepare)
    with client.factory() as db:
        campaigns.tick_campaigns(db)
    with client.factory() as db:
        campaign = db.get(campaigns.Campaign, campaign_id)
        assert campaign.config_snapshot['scene_pipeline_policy'] == ('guarded_main' if before else 'legacy')
        if local_pipeline == 'blocked':
            assert 'Настройка конвейера кампании изменилась' in campaign.reason
    assert requests == ([] if local_pipeline == 'blocked' else [local_pipeline])


def test_succeeded_run_with_tampered_route_does_not_advance_campaign(client):
    project,_,scene,_,campaign_id=create(client)
    run_id=literature.uid()
    with client.factory.begin() as db:
        obj=db.get(campaigns.Campaign,campaign_id)
        route=copy.deepcopy(obj.config_snapshot['book_routing']['route'])
        route['bindings']['extractor']['model']='different'
        db.add(jobs.Run(id=run_id,project_id=project,scene_id=scene,kind='review',body_hash='test',
            status='succeeded',source={},routing=route,instructions='',steps=[]))
        obj.job_id=run_id; obj.status='running'
    with client.factory() as db: campaigns.tick_campaigns(db)
    with client.factory() as db:
        obj=db.get(campaigns.Campaign,campaign_id)
        assert obj.status=='paused_stale' and obj.cursor==0 and obj.job_id==run_id
