"""HTTP and worker safety for old uncertain deliveries; no provider calls."""
import pytest
from bookfactory import campaigns, jobs, literature
from test_campaigns import client  # noqa:F401


@pytest.mark.parametrize('mode', [None, 'guided', 'semi_auto', 'batch_draft'])
@pytest.mark.parametrize('history_error, nested', [('unknown_remote_outcome', False),
    ('attempt_budget_exhausted', False), ('retry_after_unrepresentable', False), ('unknown_remote_outcome', True)])
def test_campaign_and_direct_resume_reject_uncertain_history(client, monkeypatch, mode, history_error, nested):
    project=client.post('/api/v1/projects',json={'title':'Тест'}).json()['id']
    root=f'/api/v1/projects/{project}'
    book=client.post(root+'/books',json={'title':'Книга'}).json()['id']
    scene=client.post(f'{root}/books/{book}/scenes',json={'title':'Сцена','text':'Текст'}).json()['id']
    chapter=client.post(f'{root}/books/{book}/chapters',json={'title':'Глава'}).json()['id']
    campaign_id,run_id=literature.uid(),literature.uid()
    step = {'role': 'extractor', 'status': 'failed', 'error': history_error, 'transport': 'test'}
    if nested:
        step.update(error='rate_limit', attempts=[{'operation': 'generate', 'outcome': history_error}])
    with client.factory.begin() as db:
        routing=campaigns._campaign_route_snapshot(db,project,book)
        db.add(jobs.Run(id=run_id,project_id=project,scene_id=scene,kind='review',body_hash='test',
            status='paused_provider',stage=0,error='rate_limit',source={},routing={**routing['route'],'sequence':['extractor']},
            instructions='',steps=[step]))
        db.add(campaigns.Campaign(id=campaign_id,project_id=project,chapter_id=chapter,request_key='test',
            body_hash='test',scene_ids=[scene],kind='review',job_id=run_id,status='paused_provider',cursor=0,
            config_snapshot={'campaign_workflow_mode':mode,'book_routing':routing}))
    client.app.include_router(jobs.router,prefix='/api/v1')
    calls=[]; monkeypatch.setattr(jobs,'call',lambda *_a,**_k:calls.append('network'))
    assert client.post(f'/api/v1/campaigns/{campaign_id}/resume').status_code==409
    assert client.post(f'/api/v1/jobs/{run_id}/resume').status_code==409
    with client.factory.begin() as db:
        run=db.get(jobs.Run,run_id); campaign=db.get(campaigns.Campaign,campaign_id)
        assert run.status=='paused_provider' and run.error=='rate_limit' and campaign.status=='paused_provider'
        run.status='queued'  # Simulate a message queued by an older process.
    monkeypatch.setattr(jobs,'SessionLocal',client.factory)
    jobs.execute.run(run_id)
    with client.factory() as db:
        run=db.get(jobs.Run,run_id)
        assert run.stage==0 and run.status==('unknown_remote_outcome' if history_error=='unknown_remote_outcome' else 'paused_provider')
    assert calls==[]


def test_known_provider_failure_can_still_resume(client):
    project=client.post('/api/v1/projects',json={'title':'Тест'}).json()['id']
    root=f'/api/v1/projects/{project}'
    book=client.post(root+'/books',json={'title':'Книга'}).json()['id']
    scene=client.post(f'{root}/books/{book}/scenes',json={'title':'Сцена','text':'Текст'}).json()['id']
    chapter=client.post(f'{root}/books/{book}/chapters',json={'title':'Глава'}).json()['id']
    campaign_id,run_id=literature.uid(),literature.uid()
    with client.factory.begin() as db:
        routing=campaigns._campaign_route_snapshot(db,project,book)
        db.add(jobs.Run(id=run_id,project_id=project,scene_id=scene,kind='review',body_hash='test',
            status='paused_provider',stage=0,error='rate_limit',source={},routing={**routing['route'],'sequence':['extractor']},
            instructions='',steps=[{'role':'extractor','status':'failed','error':'rate_limit','transport':'test'}]))
        db.add(campaigns.Campaign(id=campaign_id,project_id=project,chapter_id=chapter,request_key='test',
            body_hash='test',scene_ids=[scene],kind='review',job_id=run_id,status='paused_provider',cursor=0,
            config_snapshot={'campaign_workflow_mode':'guided','book_routing':routing}))
    assert client.post(f'/api/v1/campaigns/{campaign_id}/resume').status_code==200
    with client.factory() as db:
        assert db.get(jobs.Run,run_id).status=='queued'
    with client.factory.begin() as db:
        run=db.get(jobs.Run,run_id); run.status='paused_provider'; run.error='rate_limit'
    client.app.include_router(jobs.router,prefix='/api/v1')
    assert client.post(f'/api/v1/jobs/{run_id}/resume').status_code==200


@pytest.mark.parametrize('mode',[None,'guided','semi_auto','batch_draft'])
def test_succeeded_run_with_ambiguous_history_never_advances(client,monkeypatch,mode):
    project=client.post('/api/v1/projects',json={'title':'Тест'}).json()['id']
    root=f'/api/v1/projects/{project}'
    book=client.post(root+'/books',json={'title':'Книга'}).json()['id']
    scene=client.post(f'{root}/books/{book}/scenes',json={'title':'Сцена','text':'Текст'}).json()['id']
    chapter=client.post(f'{root}/books/{book}/chapters',json={'title':'Глава'}).json()['id']
    campaign_id,run_id=literature.uid(),literature.uid()
    with client.factory.begin() as db:
        db.add(jobs.Run(id=run_id,project_id=project,scene_id=scene,kind='review',body_hash='test',
            status='succeeded',stage=1,error=None,source={},routing={},instructions='',
            steps=[{'role':'extractor','status':'failed','error':'unknown_remote_outcome','transport':'test'}]))
        db.add(campaigns.Campaign(id=campaign_id,project_id=project,chapter_id=chapter,request_key='test',
            body_hash='test',scene_ids=[scene],kind='review',job_id=run_id,status='running',cursor=0,
            config_snapshot={'campaign_workflow_mode':mode}))
    called=[]; monkeypatch.setattr(campaigns,'accept_local_step',lambda *_:called.append('accept'))
    with client.factory() as db: campaigns.tick_campaigns(db)
    with client.factory() as db:
        obj=db.get(campaigns.Campaign,campaign_id)
        assert obj.status=='paused_review' and obj.cursor==0 and obj.job_id==run_id
        assert 'неизвестный' in obj.reason
    assert called==[]
