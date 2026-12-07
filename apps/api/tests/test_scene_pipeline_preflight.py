"""Synthetic workers and transports only; no external AI or Google API."""
import copy
import json
import io
import hashlib
import zipfile
import pytest
from sqlalchemy import select
from bookfactory import jobs, literature, scene_pipeline_intent, scene_pipeline_preflight as local
from bookfactory.adapters import Result
from test_private_workspace import P, site  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401
from test_restore_original_ids import client_for, post_archive


def start_local(client, factory, old_id, project):
    with factory() as s:
        old=s.get(jobs.Run,old_id); scene=old.scene_id
    result=client.post(P+'/jobs',json={'project_id':project,'scene_id':scene,'kind':'review',
                                    'scene_pipeline':'local-preflight-v1'},headers={'Idempotency-Key':'local-run'})
    assert result.status_code==202, result.text
    return result.json()['id'],scene


def test_review_checks_connection_metadata_only_for_its_frozen_roles(trace_job):
    from bookfactory import inplace_resume, providers

    client, factory, project, connection, old_id, _ = trace_job
    with factory.begin() as s:
        profile = s.scalar(select(providers.Profile).where(providers.Profile.scope == project))
        profile.bindings = {**profile.bindings, "writer": {"connection_id": connection, "model": "new-setting"}}
    run_id, _ = start_local(client, factory, old_id, project)
    with factory() as s:
        run = s.get(jobs.Run, run_id)
        assert "credential_generation" not in run.routing["bindings"]["writer"]
        assert inplace_resume._routing_current(s, run)
    with factory.begin() as s:
        s.get(providers.Connection, connection).generation += 1
    with factory() as s:
        assert not inplace_resume._routing_current(s, s.get(jobs.Run, run_id))


def test_local_stage_runs_before_extraction_without_network(trace_job,monkeypatch):
    client,factory,project,_,old_id,_=trace_job
    run_id,_=start_local(client,factory,old_id,project)
    calls=[]
    class Transport:
        attempt_log=[]
        def count_tokens(self,*a): calls.append('count'); return 1
        def generate(self,model,family,*a,**k): calls.append('generate'); return Result(json.dumps({'facts':[]}), 'version-'+model,'fixture',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _c:Transport())
    jobs.execute.run(run_id)
    assert calls==[]
    visible = client.get(P + f'/jobs/{run_id}/stage-graph')
    assert visible.status_code == 200
    projected_graph = visible.json()['execution_graph']
    assert projected_graph['plan_version'] == 'scene-execution-dag-v3'
    assert projected_graph['future_branches_known'] is True
    assert projected_graph['nodes'][1]['transition'] == 'current_local_preflight'
    assert projected_graph['terminal_transition'] == 'current_style_result'
    assert projected_graph['nodes'][-1] == {'id': 'final:pending', 'type': 'server_validation',
                                            'index': None, 'phase': 'final', 'state': 'waiting',
                                            'result_recorded': False}
    assert projected_graph['edges'][-1] == {'from': 'stage:3', 'to': 'final:pending', 'kind': 'execution_order'}
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.stage==1 and run.status=='queued'
        assert run.routing['sequence'][:2]==[local.ROLE,'extractor']
        step=run.steps[0]
        assert step['transport']=='local' and step['output']['word_count']==1
        assert 'PASS' not in str(step['output'])
        assert local.verify(step,run.source,run.project_id,run.scene_id,0,s.get(literature.Revision,step['revision_id']))
        intent=s.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run_id))
        graph=intent.intent['execution_graph']
        assert graph['version']=='scene-execution-dag-v3'
        assert graph['nodes'][1]=={'id':'1:extractor','role':'extractor',
                                   'requires':['0:scene_local_preflight'],'transition':'current_local_preflight'}
    jobs.execute.run(run_id)
    assert calls==['count','generate']
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.stage==2 and run.steps[-1]['role']=='extractor' and run.steps[-1]['transport']=='test'


def test_graph_rejects_unknown_decision_before_model_call(trace_job,monkeypatch):
    client,factory,project,_,old_id,_=trace_job
    run_id,_=start_local(client,factory,old_id,project)
    jobs.execute.run(run_id)
    monkeypatch.setattr(local,'extraction_allowed',lambda *_:'unknown')
    calls=[]
    monkeypatch.setattr(jobs,'call',lambda *args,**kwargs:calls.append(True))
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='paused_stale' and run.stage==1
    assert calls==[]


def test_worker_stops_when_extractor_has_no_confirmed_result(trace_job,monkeypatch):
    client,factory,project,_,old_id,_=trace_job
    run_id,_=start_local(client,factory,old_id,project)
    calls=[]
    class Transport:
        attempt_log=[]
        def count_tokens(self,*a): return 1
        def generate(self,model,family,*a,**k):
            calls.append(model)
            return Result(json.dumps({'facts':[]}), 'version-'+model,'fixture',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _c:Transport())
    jobs.execute.run(run_id)
    jobs.execute.run(run_id)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id)
        assert run.stage==2 and run.steps[-1]['extraction']['rejected']==[]
        changed=copy.deepcopy(run.steps)
        del changed[-1]['extraction']
        run.steps=changed
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='paused_stale' and run.stage==2
    assert len(calls)==1


def test_frozen_graph_rejects_unknown_version_and_changed_dependency(trace_job):
    from bookfactory import scene_execution_dag
    client,factory,project,_,old_id,_=trace_job
    run_id,_=start_local(client,factory,old_id,project)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        intent=s.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run_id))
        graph=copy.deepcopy(intent.intent['execution_graph'])
        assert scene_execution_dag.valid_frozen_graph(graph,run.kind,intent.intent['initial_routing'])
        graph['version']='scene-execution-dag-v99'
        assert not scene_execution_dag.valid_frozen_graph(graph,run.kind,intent.intent['initial_routing'])
        graph=copy.deepcopy(intent.intent['execution_graph'])
        graph['nodes'][1]['requires']=[]
        assert not scene_execution_dag.valid_frozen_graph(graph,run.kind,intent.intent['initial_routing'])
        run.stage=1
        assert scene_execution_dag.extraction_transition(s,run,graph)=='stop'


def test_local_checkpoint_survives_archive_and_rejects_tampering(trace_job,monkeypatch,tmp_path):
    from bookfactory import scene_stage_evidence as proof
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(proof,'ENABLED',True)
    run_id,_=start_local(client,factory,old_id,project)
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        point=s.scalar(select(local.SceneLocalCheckpoint).where(local.SceneLocalCheckpoint.run_id==run_id))
        assert point and local.checkpoint_matches(s,run,run.steps[0])
        saved=copy.deepcopy(run.steps[0]); saved['output']['word_count']+=1
        assert not local.checkpoint_matches(s,run,saved)
    exported=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert exported.status_code==200,exported.text
    with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
        data=json.loads(archive.read('project.json'))
    bundle=next(h['data']['archived_scene_preflight'] for h in data['history'] if h['kind']=='scene_preflight')
    assert bundle['checkpoint']['record_hash']==bundle['record_hash']
    from bookfactory.archive_full import Archive, validate_archive
    stripped=copy.deepcopy(data)
    next(h['data']['archived_scene_preflight'] for h in stripped['history'] if h['kind']=='scene_preflight').pop('checkpoint')
    with pytest.raises(ValueError): validate_archive(Archive.model_validate(stripped),allow_original_canon=True)
    from bookfactory.portable_scene_preflight import verify as verify_preflight
    with factory() as s:
        run=s.get(jobs.Run,run_id); revision=s.get(literature.Revision,run.source['scene_revision_id'])
        altered=copy.deepcopy(bundle); altered['checkpoint']['record_hash']='0'*64
        with pytest.raises(ValueError): verify_preflight(altered,project,revision)
    restored,engine=client_for(tmp_path/'local-checkpoint.db')
    try:
        result=post_archive(restored,exported.content)
        assert result.status_code==201,result.text
        assert restored.get(P+f'/projects/{project}/archive-export?include_evidence=true').status_code==200
    finally:
        restored.close(); engine.dispose()


def test_checkpointed_run_cannot_send_when_worker_evidence_disabled(trace_job,monkeypatch):
    from bookfactory import scene_stage_evidence as proof
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(proof,'ENABLED',True)
    run_id,_=start_local(client,factory,old_id,project)
    jobs.execute.run(run_id)
    monkeypatch.setattr(proof,'ENABLED',False)
    calls=[]; monkeypatch.setattr(jobs,'call',lambda *args,**kwargs:calls.append(True))
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='paused_stale' and run.stage==1
    assert calls==[]


def test_local_checkpoint_failure_pauses_without_advancing(trace_job,monkeypatch):
    from bookfactory import scene_stage_evidence as proof
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(proof,'ENABLED',True)
    run_id,_=start_local(client,factory,old_id,project)
    def broken(*_args): raise ValueError('injected failure')
    monkeypatch.setattr(local,'checkpoint',broken)
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='paused_stale' and run.stage==0 and run.steps==[]
        assert not s.scalars(select(local.SceneLocalCheckpoint).where(local.SceneLocalCheckpoint.run_id==run_id)).all()


def test_forged_dynamic_graph_stops_worker_before_any_model_call(trace_job,monkeypatch):
    client,factory,project,_,old_id,_=trace_job
    run_id,_=start_local(client,factory,old_id,project)
    jobs.execute.run(run_id)  # local preflight, no network
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id)
        run.routing={**run.routing,'sequence':[*run.routing['sequence'],'extractor']}
    calls=[]
    monkeypatch.setattr(jobs,'call',lambda *args,**kwargs:calls.append(True))
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='paused_stale' and run.stage==1
        assert len(run.steps)==1 and run.steps[0]['role']==local.ROLE
    assert calls==[]


def test_changed_completed_graph_discards_received_model_output(trace_job,monkeypatch):
    client,factory,project,_,old_id,_=trace_job
    run_id,_=start_local(client,factory,old_id,project)
    jobs.execute.run(run_id)
    def fake_call(binding,connection,role,source,*args,**kwargs):
        # A concurrent modification must invalidate the result before it can
        # create fact proposals; the fake transport does not contact a model.
        with factory.begin() as s:
            run=s.get(jobs.Run,run_id)
            run.steps=[*run.steps,copy.deepcopy(run.steps[0])]
        return {'role':role,'status':'succeeded','provider':'ollama','model':'synthetic',
                'actual_model':'synthetic','transport':'test','output':{'facts':[]}}
    monkeypatch.setattr(jobs,'call',fake_call)
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='paused_stale' and run.stage==1
        assert not any(step.get('role')=='extractor' for step in run.steps)


def test_queued_cursor_past_last_node_stops_without_network(trace_job,monkeypatch):
    client,factory,project,_,old_id,_=trace_job
    run_id,_=start_local(client,factory,old_id,project)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id)
        run.stage=len(run.routing['sequence'])
    calls=[]
    monkeypatch.setattr(jobs,'call',lambda *args,**kwargs:calls.append(True))
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='paused_stale' and run.error
    assert calls==[]


@pytest.mark.parametrize('bad_basis', [False, True])
def test_experimental_ledger_preserves_rejected_extraction(trace_job,monkeypatch,tmp_path,bad_basis):
    from bookfactory import scene_stage_evidence as proof
    client,factory,project,_,old_id,_=trace_job
    run_id,_=start_local(client,factory,old_id,project)
    monkeypatch.setattr(proof,'ENABLED',True)
    class Transport:
        attempt_log=[]
        def generate(self,model,family,*args,**kwargs):
            if bad_basis:
                assert args[3]['$defs']['Assertion']['properties']['basis_event_id'] == {'type':'null'}
            output={'facts':[{'subject':'Тим','predicate':'sees','value':'свет',
                              'quote':'Рассвет.' if bad_basis else 'Не существующая цитата.',
                              'basis_event_id':'s2' if bad_basis else None, 'modality':'narrated_observation'}]}
            return Result(json.dumps(output,ensure_ascii=False),'version-'+model,'fixture',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _c:Transport())
    jobs.execute.run(run_id); jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='paused_review' and run.stage==1
        result=s.scalar(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                        proof.SceneStageEvidence.kind=='extract_result'))
        assert result and result.data['record']['extraction']['status']=='INCONCLUSIVE'
        assert result.data['record']['extraction']['rejected'][0]['reason']==(
            'UNKNOWN_KNOWLEDGE_SOURCE' if bad_basis else 'INVALID_OR_AMBIGUOUS_EVIDENCE')
        assert result.data['facts']==[]
    exported=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert exported.status_code==200,exported.text
    restored,engine=client_for(tmp_path/'rejected-extraction.db')
    try:
        response=post_archive(restored,exported.content)
        assert response.status_code==201,response.text
        assert restored.get(P+f'/projects/{project}/archive-export?include_evidence=true').status_code==200
    finally:
        restored.close(); engine.dispose()


@pytest.mark.parametrize('recover_before_delivery', [False, True])
def test_experimental_ledger_records_extraction_and_both_reviewers(trace_job,monkeypatch,tmp_path,recover_before_delivery):
    from bookfactory import scene_stage_evidence as proof, stage_checkpoints
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(proof,'ENABLED',True)
    monkeypatch.setattr(stage_checkpoints,'REVIEW_CHECKPOINTS_AVAILABLE',True)
    run_id,_=start_local(client,factory,old_id,project)
    calls=[]
    class Transport:
        attempt_log=[]
        def generate(self,model,family,*args,**kwargs):
            calls.append(model)
            if model=='selected':
                output={'facts':[]}
            else:
                output={'findings':[],'summary':'Синтетическая проверка',
                        'extraction_span_assessments':[{'span_id':'S1','status':'NO_SIGNIFICANT_FACTS',
                           'reason':'В тестовом фрагменте нет утверждений','extracted_quotes':[],'omissions':[]}]}
                if model=='reviewer':
                    output.update(extraction_coverage={'status':'PASS','reason':'Тест'},
                                  plan_compliance={'status':'PASS','reason':'Тест','quote':'Рассвет.'})
            return Result(json.dumps(output,ensure_ascii=False),'version-'+model,'fixture',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _c:Transport())
    for _ in range(2): jobs.execute.run(run_id)
    if recover_before_delivery:
        from bookfactory.adapters import ProviderError

        def pre_delivery_conflict(*_args, **_kwargs):
            raise ProviderError('checkpoint_protocol_conflict')

        with monkeypatch.context() as conflict:
            conflict.setattr(jobs, '_review_checkpoint_scope', pre_delivery_conflict)
            jobs.execute.run(run_id)
        assert calls == ['selected']
        with factory() as s:
            run = s.get(jobs.Run, run_id)
            assert (run.status, run.error, run.stage) == ('paused_provider', 'checkpoint_protocol_conflict', 2)
        resumed = client.post(P + f'/jobs/{run_id}/resume')
        assert resumed.status_code == 200 and resumed.json()['id'] == run_id, resumed.text
    for _ in range(2): jobs.execute.run(run_id)
    assert calls==['selected','reviewer','reviewer2']
    index = client.get(P + f'/jobs/{run_id}/scene-checkpoint-inputs')
    assert index.status_code == 200, index.text
    entries = index.json()['inputs']
    assert [item['role'] for item in entries] == [local.ROLE, 'extractor', 'continuity_reviewer', 'style_reviewer', 'final_validate']
    assert all(len(item['input_hash']) == 64 and item['reusable'] is False for item in entries)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        rows=s.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id)).all()
        assert {row.data['role'] for row in rows if row.kind=='start'}=={'extractor','continuity_reviewer','style_reviewer'}
        assert not s.scalar(select(stage_checkpoints.StageCheckpoint.id).where(stage_checkpoints.StageCheckpoint.run_id==run_id))
        assert all('attempt_fence' not in step for step in run.steps)
        complete_fences = {row.fence for row in rows if row.kind == 'receipt'}
        assert len(complete_fences) == 3
        for fence in complete_fences:
            group=[row for row in rows if row.fence==fence]
            role=next(row for row in group if row.kind=='start').data['role']
            expected=({'start','plan','dispatch','receipt'} | ({'extract_result'} if role=='extractor' else set())
                      | ({'review_result'} if role in {'continuity_reviewer','style_reviewer'} else set()))
            assert {row.kind for row in group}==expected
            assert next(row for row in group if row.kind=='receipt').data['response']['transport']=='test'
        assert all(step.get('transport') in (None,'local','test') for step in run.steps)
        final=[step for step in run.steps if step.get('role')=='final_validate']
        assert len(final)==1
        points=s.scalars(select(local.SceneLocalCheckpoint).where(local.SceneLocalCheckpoint.run_id==run_id,
            local.SceneLocalCheckpoint.stage_index==run.stage)).all()
        assert len(points)==1 and points[0].record['result']==final[0]['output']
    exported=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert exported.status_code==200,exported.text
    with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
        payload=json.loads(archive.read('project.json'))
    assert len([h for h in payload['history'] if h['kind']=='scene_final_checkpoint'])==1
    from bookfactory.archive_full import Archive, validate_archive
    altered=copy.deepcopy(payload)
    next(h for h in altered['history'] if h['kind']=='scene_final_checkpoint')['data']['archived_scene_final_checkpoint']['record']['revision_id']='wrong'
    with pytest.raises(ValueError): validate_archive(Archive.model_validate(altered),allow_original_canon=True)
    missing=copy.deepcopy(payload)
    missing['history']=[h for h in missing['history'] if h['kind']!='scene_final_checkpoint']
    with pytest.raises(ValueError): validate_archive(Archive.model_validate(missing),allow_original_canon=True)
    restored,engine=client_for(tmp_path/'review-evidence.db')
    try:
        result=post_archive(restored,exported.content)
        assert result.status_code==201,result.text
        repeat=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert repeat.status_code==200,repeat.text
        with zipfile.ZipFile(io.BytesIO(repeat.content)) as archive:
            data=json.loads(archive.read('project.json'))
        assert len([h for h in data['history'] if h['kind']=='scene_stage_evidence'])==3+recover_before_delivery
        assert len([h for h in data['history'] if h['kind']=='scene_final_checkpoint'])==1
        from sqlalchemy.orm import Session
        with Session(engine) as s:
            assert s.scalar(select(jobs.Run.id)) is None
            assert s.scalar(select(proof.SceneStageEvidence.id)) is None
    finally:
        restored.close(); engine.dispose()


def test_worker_rolls_back_final_report_if_checkpoint_fails(trace_job,monkeypatch):
    from bookfactory import scene_stage_evidence as proof, scene_final_checkpoint
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(proof,'ENABLED',True)
    run_id,_=start_local(client,factory,old_id,project)
    class Transport:
        attempt_log=[]
        def generate(self,model,family,*args,**kwargs):
            if model=='selected': output={'facts':[]}
            else:
                output={'findings':[],'summary':'Проверка',
                        'extraction_span_assessments':[{'span_id':'S1','status':'NO_SIGNIFICANT_FACTS',
                           'reason':'Тест','extracted_quotes':[],'omissions':[]}]}
                if model=='reviewer': output.update(extraction_coverage={'status':'PASS','reason':'Тест'},
                    plan_compliance={'status':'PASS','reason':'Тест','quote':'Рассвет.'})
            return Result(json.dumps(output,ensure_ascii=False),'version-'+model,'fixture',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _c:Transport())
    for _ in range(3): jobs.execute.run(run_id)
    with factory() as s:
        before=set(s.scalars(select(literature.Validation.id)))
    def broken(*_args): raise ValueError('injected checkpoint failure')
    monkeypatch.setattr(scene_final_checkpoint,'capture',broken)
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        after=set(s.scalars(select(literature.Validation.id)))
        assert run.status=='paused_review' and not any(step.get('role')=='final_validate' for step in run.steps)
        assert len(after-before)==1  # The second review remains; the final report was rolled back.
        assert not any(point.record.get('method')==scene_final_checkpoint.METHOD for point in
            s.scalars(select(local.SceneLocalCheckpoint).where(local.SceneLocalCheckpoint.run_id==run_id)))


def test_incompatible_review_and_pipeline_ledgers_stop_before_network(trace_job,monkeypatch):
    from bookfactory import scene_stage_evidence as proof, stage_checkpoints
    from bookfactory.adapters import ProviderError
    client,factory,project,_,old_id,_=trace_job
    run_id,_=start_local(client,factory,old_id,project)
    monkeypatch.setattr(proof,'ENABLED',True)
    monkeypatch.setattr(stage_checkpoints,'REVIEW_CHECKPOINTS_AVAILABLE',True)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        run.routing = {**run.routing, 'review_reuse': {'plan_id': 'another-protocol'}}
        binding=run.routing['bindings']['continuity_reviewer']
        with pytest.raises(ProviderError,match='checkpoint_protocol_conflict'):
            with jobs._review_checkpoint_scope(run,1,'continuity_reviewer',binding):
                pytest.fail('conflicting ledgers must not send a request')


@pytest.mark.parametrize('damage',['source','record','marker','unknown'])
def test_stale_or_unknown_never_delivers_an_extractor_request(trace_job,monkeypatch,damage):
    client,factory,project,_,old_id,_=trace_job
    run_id,scene=start_local(client,factory,old_id,project)
    calls=[]; monkeypatch.setattr(jobs,'adapter',lambda _c: calls.append('network'))
    jobs.execute.run(run_id)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id)
        if damage=='record':
            steps=copy.deepcopy(run.steps); steps[0]['output']['word_count']=999; run.steps=steps
        elif damage=='marker':
            run.routing={k:v for k,v in run.routing.items() if k != 'scene_pipeline'}
        elif damage=='unknown':
            run.status='unknown_remote_outcome'; run.error='unknown_remote_outcome'
        revision=run.source['scene_revision_id']
    if damage=='source':
        changed=client.put(P+f'/projects/{project}/scenes/{scene}',json={'expected_revision_id':revision,'text':'Новый текст.'})
        assert changed.status_code==200
    if damage=='unknown':
        assert client.post(P+f'/jobs/{run_id}/resume').status_code==409
        assert client.post(P+f'/jobs/{run_id}/retry').status_code==409
    if damage=='marker':
        with factory.begin() as s:
            s.get(jobs.Run,run_id).status='failed'
        assert client.post(P+f'/jobs/{run_id}/retry').status_code==409
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status in {'paused_stale','unknown_remote_outcome','failed'} and run.stage==1
    assert not calls


@pytest.mark.parametrize('status',['queued','unknown_remote_outcome'])
def test_unfinished_intent_archived_without_reactivation(trace_job,tmp_path,status):
    client,factory,project,_,old_id,_=trace_job
    run_id,_=start_local(client,factory,old_id,project)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id); run.status=status
        if status=='unknown_remote_outcome': run.error=status
    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code==200,archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
        history=json.loads(z.read('project.json'))['history']
    assert len([h for h in history if h['kind']=='scene_pipeline_intent'])==1
    restored,engine=client_for(tmp_path/(status+'.db'))
    try:
        result=post_archive(restored,archive.content)
        assert result.status_code==201,result.text
        from sqlalchemy.orm import Session
        with Session(engine) as s:
            assert s.scalar(select(jobs.Run.id)) is None
            assert s.scalar(select(scene_pipeline_intent.ScenePipelineIntent.id)) is None
    finally:
        restored.close(); engine.dispose()


def test_protected_fragment_failure_is_not_a_quality_pass():
    source={'project_id':'p','scene_id':'s','scene_revision_id':'r','text':'Сцена.',
            'protected':[{'quote':'Отсутствует'}]}
    record=local.build(source,'p','s',0)
    assert record['status']=='failed' and not record['output']['protected_ok']
    assert record['transport']=='local' and 'PASS' not in str(record['output'])


@pytest.mark.parametrize('damage',['none','marker_removed','marker_null'])
def test_unknown_cancel_retry_is_blocked_by_immutable_intent(trace_job,monkeypatch,damage):
    client,factory,project,_,old_id,_=trace_job
    run_id,_=start_local(client,factory,old_id,project)
    calls=[]; monkeypatch.setattr(jobs,'adapter',lambda *_: calls.append('network'))
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id)
        run.status='unknown_remote_outcome'; run.error='Исход вызова провайдера неизвестен'
        if damage=='marker_removed': run.routing={k:v for k,v in run.routing.items() if k!='scene_pipeline'}
        if damage=='marker_null': run.routing={**run.routing,'scene_pipeline':None}
        before=set(s.scalars(select(jobs.Run.id)))
    assert client.post(P+f'/jobs/{run_id}/cancel').status_code==409
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='unknown_remote_outcome'
        # Older installations may contain cancelled runs. Their immutable
        # intent still forbids a retry even after the status policy changed.
        run.status='cancelled'
    response=client.post(P+f'/jobs/{run_id}/retry')
    assert response.status_code==409
    with factory() as s:
        assert s.get(jobs.Run,run_id).status=='cancelled'
        assert set(s.scalars(select(jobs.Run.id)))==before
    assert calls==[]


def test_ordinary_run_retry_remains_available(trace_job):
    client,factory,_,_,run_id,_=trace_job
    with factory.begin() as s:
        s.get(jobs.Run,run_id).status='failed'
    response=client.post(P+f'/jobs/{run_id}/retry')
    assert response.status_code==200,response.text
    assert response.json()['id']!=run_id


def test_marker_even_without_intent_blocks_retry(trace_job):
    client,factory,_,_,run_id,_=trace_job
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id)
        run.status='failed'; run.routing={**run.routing,'scene_pipeline':None}
    assert client.post(P+f'/jobs/{run_id}/retry').status_code==409


@pytest.mark.parametrize('damage',['source','archived'])
def test_new_source_or_archived_project_blocks_before_stage(trace_job,monkeypatch,damage):
    client,factory,project,_,old_id,_=trace_job
    run_id,_=start_local(client,factory,old_id,project)
    calls=[]; monkeypatch.setattr(jobs,'adapter',lambda *_:calls.append('network'))
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id)
        if damage=='source': run.source={**run.source,'text':'Подменённый текст.'}
        else: s.get(literature.Project,project).status='archived'
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='paused_stale' and run.stage==0 and run.steps==[]
    assert calls==[]


def test_extractor_answer_is_not_applied_when_scene_changes_during_call(trace_job,monkeypatch):
    client,factory,project,_,old_id,_=trace_job
    run_id,scene_id=start_local(client,factory,old_id,project)
    jobs.execute.run(run_id)
    with factory() as s:
        old_revision=s.get(jobs.Run,run_id).source['scene_revision_id']
    calls=[]
    class Transport:
        attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,family,*args,**kwargs):
            calls.append('generate')
            changed=client.put(P+f'/projects/{project}/scenes/{scene_id}',json={
                'expected_revision_id':old_revision,'text':'Новая версия.'})
            assert changed.status_code==200,changed.text
            return Result(json.dumps({'facts':[]}), 'version-'+model,'fixture',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _c:Transport())
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='paused_stale' and run.stage==1
        assert not any(step.get('extraction') for step in run.steps)
    assert client.get(P+f'/projects/{project}/scenes/{scene_id}').json()['revision_id'] != old_revision
    assert calls==['generate']


def test_extractor_answer_is_not_applied_if_project_archived_during_call(trace_job,monkeypatch):
    client,factory,project,_,old_id,_=trace_job
    run_id,_=start_local(client,factory,old_id,project)
    jobs.execute.run(run_id)
    calls=[]
    class Transport:
        attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,family,*args,**kwargs):
            calls.append('generate')
            with factory.begin() as s:
                s.get(literature.Project,project).status='archived'
            return Result(json.dumps({'facts':[]}), 'version-'+model,'fixture',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _c:Transport())
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='paused_stale' and run.stage==1
        assert 'архивирован' in run.error
        assert not any(step.get('role')=='extractor' for step in run.steps)
    assert calls==['generate']


def test_local_evidence_is_inert_through_two_archive_restores(trace_job,tmp_path):
    client,factory,project,_,old_id,_=trace_job
    run_id,_=start_local(client,factory,old_id,project)
    jobs.execute.run(run_id)
    path=P+f'/projects/{project}/archive-export'
    assert client.get(path).status_code==409
    archive=client.get(path+'?include_evidence=true')
    assert archive.status_code==200,archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
        entries={name:z.read(name) for name in z.namelist()}
    data=json.loads(entries['project.json'])
    evidence=[h for h in data['history'] if h['kind'] in {'scene_pipeline_intent','scene_preflight'}]
    assert len(evidence)==2
    # Recomputing the outer checksum does not hide a changed observation.
    bad=copy.deepcopy(data)
    node=next(h for h in bad['history'] if h['kind']=='scene_preflight')
    node['data']['archived_scene_preflight']['record']['output']['word_count']=999
    from bookfactory.archive_full import Archive
    payload=Archive.model_validate(bad).model_dump_json().encode()
    manifest=json.loads(entries['manifest.json']); manifest['sha256']=hashlib.sha256(payload).hexdigest()
    damaged=io.BytesIO()
    with zipfile.ZipFile(damaged,'w',zipfile.ZIP_DEFLATED) as z:
        for name,value in entries.items(): z.writestr(name,payload if name=='project.json' else json.dumps(manifest).encode() if name=='manifest.json' else value)
    first,engine1=client_for(tmp_path/'pipeline-first.db')
    second,engine2=client_for(tmp_path/'pipeline-second.db')
    try:
        assert post_archive(first,damaged.getvalue()).status_code in {400,409,422}
        restored=post_archive(first,archive.content)
        assert restored.status_code==201,restored.text
        from sqlalchemy.orm import Session
        with Session(engine1) as s:
            assert s.scalar(select(jobs.Run.id)) is None
            assert s.scalar(select(scene_pipeline_intent.ScenePipelineIntent.id)) is None
        repeated=first.get(path+'?include_evidence=true')
        assert repeated.status_code==200,repeated.text
        restored2=post_archive(second,repeated.content)
        assert restored2.status_code==201,restored2.text
        repeated2=second.get(path+'?include_evidence=true')
        assert repeated2.status_code==200,repeated2.text
        with zipfile.ZipFile(io.BytesIO(repeated2.content)) as z: final=json.loads(z.read('project.json'))
        assert [h for h in final['history'] if h['kind'] in {'scene_pipeline_intent','scene_preflight'}] == evidence
    finally:
        first.close(); second.close(); engine1.dispose(); engine2.dispose()


def test_sqlite_migration_blocks_mutation_and_nonempty_downgrade(trace_job,monkeypatch):
    import importlib.util
    from pathlib import Path
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    client,factory,project,_,old_id,_=trace_job
    engine=factory.kw['bind']
    if engine.dialect.name != 'sqlite': pytest.skip('SQLite-specific migration check')
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0061_scene_pipeline_intent.py'
    spec=importlib.util.spec_from_file_location('pipeline_migration_sqlite_test',path)
    migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    with engine.begin() as connection:
        scene_pipeline_intent.ScenePipelineIntent.__table__.drop(connection)
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(connection)))
        migration.upgrade()
    start_local(client,factory,old_id,project)
    for sql in ("UPDATE scene_pipeline_intents SET intent_hash='broken'",'DELETE FROM scene_pipeline_intents'):
        with pytest.raises(DBAPIError):
            with engine.begin() as connection: connection.execute(text(sql))
    with engine.begin() as connection:
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(connection)))
        with pytest.raises(RuntimeError,match='Cannot discard'):
            migration.downgrade()
