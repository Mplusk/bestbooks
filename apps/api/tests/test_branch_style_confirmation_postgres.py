"""Synthetic PostgreSQL self-review -> confirmation -> inert archive path."""
import copy
import io
import json
import zipfile
from contextlib import nullcontext
from types import SimpleNamespace
import pytest
from sqlalchemy import select
from bookfactory import jobs, literature, providers, permits, capabilities, scene_pipeline_intent
from bookfactory import scene_stage_evidence as proof, scene_writer_provenance, specialist_source_guard
from bookfactory import style_confirmation_journal as journal, style_confirmation_runner as runner
from bookfactory import style_confirmation_task as tasks, style_confirmation_worker as worker, inplace_resume
from bookfactory.adapters import Result
from test_private_workspace import P, site  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401
from test_style_confirmation_journal_postgres import install
from test_restore_original_ids import client_for, post_archive


@pytest.mark.skipif(not __import__('os').getenv('BOOKFACTORY_TEST_POSTGRES'),reason='PostgreSQL required')
@pytest.mark.parametrize('critic_outcome',['consistent','incomplete','unknown'])
def test_branch_self_review_requires_independent_confirmation_and_archives(trace_job,monkeypatch,tmp_path,critic_outcome):
    client,factory,project,_,old_id,_=trace_job
    install(factory,monkeypatch)
    monkeypatch.setattr(journal,'ENABLED',True); monkeypatch.setattr(runner,'ENABLED',True)
    from bookfactory import scene_branch_contract
    monkeypatch.setattr(scene_branch_contract,'ENABLED',True)
    monkeypatch.setattr(proof,'ENABLED',True); monkeypatch.setattr(scene_writer_provenance,'ENABLED',True)
    monkeypatch.setattr(specialist_source_guard,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:isinstance(receipt,dict) and receipt.get('transport')=='test')
    monkeypatch.setattr(inplace_resume,'_routing_current',lambda *_:True)
    monkeypatch.setattr(specialist_source_guard,'current_binding',lambda *_:True)
    monkeypatch.setattr(jobs,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda *_:nullcontext())
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(capabilities,'observe',lambda *_a,**_k:None)
    connection=SimpleNamespace(id='synthetic',provider='ollama',generation=1)
    monkeypatch.setattr(jobs,'get_binding',lambda *_:(connection,None,'test'))
    monkeypatch.setattr(providers,'get_binding',lambda *_:(connection,None,'test'))
    monkeypatch.setattr(worker,'SessionLocal',factory)
    with factory() as db:
        book=db.get(literature.Scene,db.get(jobs.Run,old_id).scene_id).book_id
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Новая','text':''}).json()['id']
    def binding(model):
        return {'connection_id':'synthetic','provider':'ollama','model':model,'resolved_model':model,'family':'test','fallbacks':[],
                'input_limit':64000}
    bindings={'writer':binding('glm-5.3'),'extractor':binding('glm-5.3-flash'),
              'continuity_reviewer':binding('deepseek-v4-pro'),'style_reviewer':binding('glm-5.3'),
              'quality':binding('kimi-k3.1-pro'),'literary_critic':binding('kimi-k3.1-pro'),
              'quality_verifier':binding('deepseek-v4-pro')}
    routing={'scene_pipeline':'local-preflight-v1','sequence':['writer','scene_local_preflight','extractor',
              'continuity_reviewer','style_reviewer','quality','quality_verifier'],
             'bindings':bindings,'configuration':{},'quality_verifier_role':'continuity_reviewer','preset':'custom'}
    with factory.begin() as db:
        from bookfactory.branches import Branch, BranchHead
        from bookfactory import scene_branch_contract
        parent=db.query(Branch).filter_by(project_id=project,is_main=True).one()
        heads=db.query(BranchHead).filter_by(branch_id=parent.id).all()
        snapshot={h.scene_id:{'draft_revision_id':h.draft_revision_id,'accepted_revision_id':h.accepted_revision_id} for h in heads}
        branch=Branch(id=literature.uid(),project_id=project,title='synthetic',is_main=False,parent_id=parent.id,
                      parent_snapshot=snapshot,canon_head_id=parent.canon_head_id)
        db.add(branch); db.flush()
        original=db.get(literature.Scene,scene)
        db.add(BranchHead(branch_id=branch.id,scene_id=scene,draft_revision_id=original.revision_id,
                          accepted_revision_id=original.accepted_revision_id)); db.flush()
        from bookfactory import campaigns
        chapter=campaigns.Chapter(id=literature.uid(),project_id=project,book_id=book,title='Глава',order=0)
        db.add(chapter); db.flush(); chapter_id=chapter.id
        routing['scene_branch_pipeline']=scene_branch_contract.METHOD
        routing['branch_writer_guard_method']=scene_branch_contract.WRITER_FENCE_METHOD
        source=jobs.scene_context(db,project,scene,branch.id)
        campaign_id=literature.uid()
        run=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene,kind='write',body_hash='a'*64,
            request_key=f'campaign:{campaign_id}:0', status='queued',fence=0,stage=0,source=source,routing=routing,steps=[])
        from bookfactory import style_provisional
        for bad in ('missing','same'):
            altered=copy.deepcopy(routing)
            if bad=='missing': altered['bindings'].pop('literary_critic')
            else: altered['bindings']['literary_critic']=copy.deepcopy(altered['bindings']['writer'])
            candidate=SimpleNamespace(kind='write',project_id=project,scene_id=scene,source=source,routing=altered)
            assert not style_provisional.eligible(db,candidate)
        db.add(run); db.flush(); scene_pipeline_intent.attach(db,run); run_id=run.id
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run_id))
        assert intent.intent.get('self_style_candidate_method')=='style-self-candidate-v1'
    calls=[]
    class Transport:
        attempt_log=[]
        def generate(self,model,family,prompt,payload,limit,schema,stream=False):
            calls.append(model)
            if hasattr(self,'on_semantic_wire'):
                self.on_semantic_wire('chat_completions',prompt,payload,schema,{'test':True})
            if stream: output='Кот у окна.'
            elif 'input_hash' in json.loads(payload):
                body=json.loads(payload); challenge=body['snapshot']
                if critic_outcome=='unknown':
                    from bookfactory.adapters import ProviderError
                    raise ProviderError('unknown_remote_outcome')
                output=json.dumps({'method':runner.contract.PROVISIONAL_METHOD,'input_hash':body['input_hash'],
                    'coverage':'INCOMPLETE' if critic_outcome=='incomplete' else 'COMPLETE','findings':[],'omissions':[]},ensure_ascii=False)
                assert challenge['style_output']['findings']==[]
            elif model=='glm-5.3-flash': output=json.dumps({'facts':[]})
            elif model=='deepseek-v4-pro': output=json.dumps({'findings':[],'summary':'Тест',
                'extraction_coverage':{'status':'PASS','reason':'Тест'},
                'plan_compliance':{'status':'PASS','reason':'Тест','quote':'Кот у окна.'}},ensure_ascii=False)
            else: output=json.dumps({'findings':[],'summary':'Тест'},ensure_ascii=False)
            return Result(output,model,'fixture')
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:Transport())
    for _ in range(5): jobs.execute.run(run_id)
    with factory() as db:
        run=db.get(jobs.Run,run_id)
        assert run.status=='paused_review' and run.stage==4,(run.status,run.error,run.stage,calls)
        assert run.steps[-1]['status']=='provisional' and 'validation_id' not in run.steps[-1]
        assert db.get(literature.Scene,scene).accepted_revision_id is None
        assert not db.scalars(select(literature.Validation).where(literature.Validation.scene_id==scene,
            literature.Validation.coverage['role'].as_string()=='style_reviewer')).all()
    from bookfactory import dispatcher
    monkeypatch.setattr(dispatcher,'SessionLocal',factory)
    queued=[]
    monkeypatch.setattr(worker.execute,'apply_async',lambda args,retry:queued.append(args[0]))
    dispatcher.dispatch_style_confirmation()
    assert len(queued)==1
    task_id=queued[0]
    dispatcher.dispatch_style_confirmation()
    assert queued==[task_id]
    worker.execute.run(task_id); worker.execute.run(task_id)
    response = client.get(P + f'/jobs/{run_id}/stage-graph')
    assert response.status_code == 200, response.text
    stage, = [node for node in response.json()['execution_graph']['nodes'] if node['type'] == 'style_confirmation']
    assert stage['index'] == 4
    if critic_outcome == 'unknown':
        assert stage['state'] == 'unknown_outcome' and stage['model_result'] is None
    else:
        assert stage['state'] == 'recorded'
        assert stage['model_result'] == {
            'provider': 'ollama', 'actual_model': 'kimi-k3.1-pro', 'transport': 'test',
            'assessment': 'INCONCLUSIVE' if critic_outcome == 'incomplete' else 'CONSISTENT',
        }
    with factory() as db:
        task=db.get(journal.StyleConfirmationTask,task_id); run=db.get(jobs.Run,run_id)
        if critic_outcome=='unknown':
            assert task.status=='unknown_remote_outcome' and run.status=='paused_review' and run.stage==4
            assert calls.count('kimi-k3.1-pro')==1
            assert not db.scalars(select(literature.Validation).where(literature.Validation.scene_id==scene,
                literature.Validation.coverage['role'].as_string()=='style_reviewer')).all()
            return
        assert task.status=='succeeded' and run.status=='paused_review' and run.stage==4
        assert task.input['route_role']=='literary_critic' and task.input['binding']['model']=='kimi-k3.1-pro'
        assert db.get(literature.Scene,scene).accepted_revision_id is None
        rows=db.scalars(select(journal.StyleConfirmationEvidence).where(journal.StyleConfirmationEvidence.task_id==task_id)).all()
        assert {row.kind for row in rows}=={'plan','dispatch','wire','raw','result'}
        assert next(row for row in rows if row.kind=='raw').data['transport']=='test'
        assert next(row for row in rows if row.kind=='result').data['assessment']==('INCONCLUSIVE' if critic_outcome=='incomplete' else 'CONSISTENT')
    assert calls.count('deepseek-v4-pro')==1 and calls.count('kimi-k3.1-pro')==1
    from bookfactory import style_confirmation_apply
    with factory.begin() as db:
        before=len(db.scalars(select(literature.Validation).where(literature.Validation.scene_id==scene)).all())
        with pytest.raises(ValueError,match='не допускает'):
            style_confirmation_apply.apply(db,task_id)
        assert len(db.scalars(select(literature.Validation).where(literature.Validation.scene_id==scene)).all())==before
        assert db.get(jobs.Run,run_id).status=='paused_review'
    # Test-only bypass of the provider gate reaches the atomic write. The
    # receipt remains explicitly transport=test and is never authorization.
    from bookfactory.portable_style_confirmation import capture as capture_confirmation
    def synthetic_bundle(db,task,revision):
        rows=db.scalars(select(journal.StyleConfirmationEvidence).where(journal.StyleConfirmationEvidence.task_id==task.id)).all()
        return capture_confirmation(task,rows,None,revision)
    def injected_failure(*_args,**_kwargs):
        raise ValueError('injected after validation')
    with monkeypatch.context() as patch:
        patch.setattr(style_confirmation_apply,'_bundle',synthetic_bundle)
        patch.setattr(proof,'_append',injected_failure)
        with pytest.raises(ValueError,match='injected after validation'):
            with factory.begin() as db: style_confirmation_apply.apply(db,task_id)
    with factory() as db:
        assert len(db.scalars(select(literature.Validation).where(literature.Validation.scene_id==scene)).all())==before
        assert db.get(jobs.Run,run_id).status=='paused_review'
    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code==200,archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        payload=json.loads(zipped.read('project.json'))
    saved=next(h['data']['archived_style_confirmation'] for h in payload['history'] if h['kind']=='style_confirmation')
    assert saved['status']=='succeeded' and saved['input']['challenge']['method']==runner.contract.PROVISIONAL_METHOD
    from bookfactory.archive_full import Archive,validate_archive
    damaged=copy.deepcopy(payload)
    entry=next(h['data']['archived_style_confirmation'] for h in damaged['history'] if h['kind']=='style_confirmation')
    entry['entries']=[x for x in entry['entries'] if x['kind']!='wire']
    with pytest.raises(ValueError): validate_archive(Archive.model_validate(damaged),allow_original_canon=True)
    restored,engine=client_for(tmp_path/'style-confirmation.db')
    try:
        response=post_archive(restored,archive.content)
        assert response.status_code==201,response.text
        assert restored.get(P+f'/projects/{project}/archive-export?include_evidence=true').status_code==200
        from sqlalchemy.orm import Session
        with Session(engine) as db:
            assert db.scalar(select(journal.StyleConfirmationTask.id)) is None
    finally:
        restored.close(); engine.dispose()

    if critic_outcome != 'consistent':
        return

    # Explicitly test-only seams: provider receipts stay transport=test. This
    # exercises the transaction and campaign handoff, not live model identity.
    from bookfactory import campaigns, portable_scene_stage, qualification
    with factory.begin() as db:
        run=db.get(jobs.Run,run_id)
        frozen={'method':'campaign-book-routing-v1','book_id':book,
            'route':{'version':run.routing.get('version'),'preset':run.routing.get('preset'),
                     'sources':run.routing.get('sources'),'bindings':copy.deepcopy(run.routing['bindings'])},
            'connections':{'synthetic':{'provider':'ollama','generation':1}}}
        campaign=campaigns.Campaign(id=campaign_id,project_id=project,chapter_id=chapter_id,
            branch_id=run.source['branch_id'],request_key='synthetic-campaign',body_hash='b'*64,
            scene_ids=[scene],kind='write',instructions='',cursor=0,job_id=run_id,
            status='paused_review',reason=campaigns._STYLE_CONFIRMATION_WAIT,
            config_snapshot={'campaign_workflow_mode':'semi_auto','scene_pipeline_policy':'guarded_branch',
                             'book_routing':frozen})
        db.add(campaign)
    with factory() as db:
        task=db.get(journal.StyleConfirmationTask,task_id)
        assert tasks.frozen_inputs(db,db.get(jobs.Run,run_id)) == task.input
    with monkeypatch.context() as patch:
        patch.setattr(style_confirmation_apply,'_bundle',synthetic_bundle)
        # Production still rebuilds and checks this portable style proof; the
        # fixture's test transport cannot stand in for a provider response.
        patch.setattr(portable_scene_stage,'capture_style_after_writer',lambda *_a,**_k:None)
        with factory.begin() as blocker:
            blocker.scalar(select(campaigns.Campaign).where(campaigns.Campaign.id==campaign_id).with_for_update())
            with pytest.raises(ValueError,match='Кампания изменяется'):
                with factory.begin() as db: style_confirmation_apply.apply(db,task_id)
        with factory() as db:
            assert db.get(jobs.Run,run_id).status=='paused_review'
            assert db.get(campaigns.Campaign,campaign_id).status=='paused_review'
        with factory.begin() as db:
            style_confirmation_apply.apply(db,task_id)
    with factory() as db:
        assert db.get(jobs.Run,run_id).status=='queued'
        campaign=db.get(campaigns.Campaign,campaign_id)
        assert campaign.status=='running' and campaign.reason is None and campaign.cursor==0
        assert db.get(literature.Scene,scene).accepted_revision_id is None
    assert calls.count('kimi-k3.1-pro')==1

    # Simulate the later task status only: the existing qualification gate
    # must still refuse automatic branch acceptance without qualification.
    with factory.begin() as db:
        db.get(jobs.Run,run_id).status='succeeded'
    monkeypatch.setattr(qualification,'qualifies_for_automatic_acceptance',lambda *_:False)
    with factory() as db:
        campaigns.tick_campaigns(db)
    with factory() as db:
        campaign=db.get(campaigns.Campaign,campaign_id)
        assert campaign.status=='paused_review' and 'квалификация' in campaign.reason.lower()
        assert campaign.cursor==0 and db.get(literature.Scene,scene).accepted_revision_id is None
