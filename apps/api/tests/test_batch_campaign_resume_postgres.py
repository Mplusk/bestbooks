"""Concurrent campaign recovery with real PostgreSQL, no provider calls."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import pytest
from fastapi import HTTPException
from bookfactory import branches, campaigns, jobs, literature
from test_postgres_integration import postgres  # noqa:F401


@pytest.mark.parametrize('unknown',[False,True])
def test_batch_resume_is_single_transition_and_unknown_never_requeues(postgres,monkeypatch,unknown):
    monkeypatch.setattr(campaigns,'BATCH_DRAFT_AVAILABLE',True)
    monkeypatch.setattr(literature,'scene_step_identity',lambda _run,_role,step: step if step.get('transport') == 'test' else None)
    calls=[]; monkeypatch.setattr(jobs,'call',lambda *_a,**_k: calls.append('network'))
    with postgres() as db:
        project=literature.create_project(literature.ProjectCreate(title='Тест'),db)['id']
        book=literature.create_book(project,literature.BookCreate(title='Книга'),db)['id']
        scene=literature.create_scene(project,book,literature.SceneCreate(title='Сцена',text=''),db)
        branch=branches.main_branch(db,project).id
    campaign_id,run_id=literature.uid(),literature.uid()
    with postgres.begin() as db:
        routing=campaigns._campaign_route_snapshot(db,project,book)
        chapter=campaigns.Chapter(id=literature.uid(),project_id=project,book_id=book,title='Глава',order=0)
        db.add(chapter); db.flush()
        db.add(campaigns.Campaign(id=campaign_id,project_id=project,chapter_id=chapter.id,branch_id=branch,
            request_key='concurrency',body_hash='test',scene_ids=[scene['id']],kind='write',
            config_snapshot={'campaign_workflow_mode':'batch_draft','batch_pins':[],'book_routing':routing},cursor=0,
            job_id=run_id,status='paused_user'))
        steps=[{'role':'writer','stage_index':0,'status':'succeeded','transport':'test'},
               {'role':'extractor','stage_index':1,'status':'succeeded','transport':'test'}]
        if unknown: steps.append({'role':'continuity_reviewer','stage_index':2,'status':'unknown_remote_outcome','transport':'test'})
        db.add(jobs.Run(id=run_id,project_id=project,scene_id=scene['id'],kind='write',body_hash='test',
            status='paused_user',stage=2,error=None,source={},routing={**routing['route'],'batch_draft':{},
                'sequence':['writer','extractor','continuity_reviewer']},steps=steps))
    ready=Barrier(2,timeout=10)
    def resume():
        with postgres() as db:
            ready.wait()
            try: return campaigns.campaign_action(campaign_id,'resume',db)['status']
            except HTTPException as error: db.rollback(); return error.status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:resume(),range(2)))
    assert sorted(str(result) for result in results) == (['409','409'] if unknown else ['409','running'])
    with postgres() as db:
        run=db.get(jobs.Run,run_id); campaign=db.get(campaigns.Campaign,campaign_id)
        assert run.stage == 2 and campaign.cursor == 0 and campaign.job_id == run_id
        assert run.status == ('paused_user' if unknown else 'queued')
    assert not calls
    with postgres() as db:
        with pytest.raises(HTTPException): jobs.action(run_id,'retry',db)
        if unknown:
            with pytest.raises(HTTPException): jobs.action(run_id,'resume',db)
    assert not calls


@pytest.mark.parametrize('mode',['guided','semi_auto'])
def test_campaign_and_direct_resume_race_never_requeues_unknown(postgres,monkeypatch,mode):
    calls=[]; monkeypatch.setattr(jobs,'call',lambda *_a,**_k:calls.append('network'))
    with postgres() as db:
        project=literature.create_project(literature.ProjectCreate(title='Тест'),db)['id']
        book=literature.create_book(project,literature.BookCreate(title='Книга'),db)['id']
        scene=literature.create_scene(project,book,literature.SceneCreate(title='Сцена',text='Текст'),db)
    campaign_id,run_id=literature.uid(),literature.uid()
    with postgres.begin() as db:
        routing=campaigns._campaign_route_snapshot(db,project,book)
        chapter=campaigns.Chapter(id=literature.uid(),project_id=project,book_id=book,title='Глава',order=0)
        db.add(chapter); db.flush()
        db.add(jobs.Run(id=run_id,project_id=project,scene_id=scene['id'],kind='review',body_hash='test',
            status='paused_provider',stage=0,error='rate_limit',source={},routing={**routing['route'],'sequence':['extractor']},
            instructions='',steps=[{'role':'extractor','status':'failed','error':'unknown_remote_outcome','transport':'test'}]))
        db.add(campaigns.Campaign(id=campaign_id,project_id=project,chapter_id=chapter.id,request_key='race',
            body_hash='test',scene_ids=[scene['id']],kind='review',job_id=run_id,status='paused_provider',cursor=0,
            config_snapshot={'campaign_workflow_mode':mode,'book_routing':routing}))
    ready=Barrier(2,timeout=10)
    def resume(kind):
        with postgres() as db:
            ready.wait()
            try:
                if kind=='campaign': campaigns.campaign_action(campaign_id,'resume',db)
                else: jobs.action(run_id,'resume',db)
            except HTTPException as error:
                db.rollback(); return error.status_code
            return 200
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(resume,['campaign','job'])) == [409,409]
    with postgres() as db:
        assert db.get(jobs.Run,run_id).status=='paused_provider'
        assert db.get(campaigns.Campaign,campaign_id).status=='paused_provider'
    assert calls==[]
