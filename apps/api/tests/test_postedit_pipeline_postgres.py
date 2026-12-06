"""PostgreSQL barriers for a provisional edit; synthetic test transport only."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace
import pytest
from sqlalchemy import select
from bookfactory import jobs, literature, scene_edit_provenance, scene_writer_provenance
from bookfactory import scene_stage_evidence as proof
from bookfactory.adapters import Result
from bookfactory.branches import BranchHead, main_branch
from test_private_workspace import site, P  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401
from test_scene_stage_evidence import seed
from test_lqe_regression import passing_review


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='PostgreSQL required')
@pytest.mark.parametrize('target',['extractor','continuity_reviewer','style_reviewer','quality'])
@pytest.mark.parametrize('change',['revision','accepted_head','archive','fact'])
@pytest.mark.parametrize('unknown',[False,True])
def test_late_postedit_response_is_only_history(trace_job,monkeypatch,change,target,unknown):
    if change=='fact' and target=='extractor': pytest.skip('proposal not yet extracted')
    if unknown and (target,change) not in {('continuity_reviewer','fact'),('extractor','accepted_head')}:
        pytest.skip('unknown evidence is tested with changed head and dependencies')
    from bookfactory import capabilities, permits, providers
    client,factory,project,_,old_id,_=trace_job
    with factory() as s:
        book=s.get(literature.Scene,s.get(jobs.Run,old_id).scene_id).book_id
    original='Рассвет. На полке лежало письмо и рядом стоял маленький фонарь.'
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Правка','text':original}).json()
    run_id,_=seed(trace_job,with_issue=True,create_start=False,scene_id=scene['id'],real_config=True)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id); run.status='queued'; run.fence=0
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    monkeypatch.setattr(proof,'ENABLED',True)
    monkeypatch.setattr(scene_edit_provenance,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:receipt.get('transport')=='test')
    monkeypatch.setattr(jobs,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda *_:nullcontext())
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(capabilities,'observe',lambda *_a,**_k:None)
    monkeypatch.setattr(jobs,'get_binding',lambda _db,b:(SimpleNamespace(id='synthetic',provider=b['provider'],generation=1),None,'test'))
    sent,release=Event(),Event(); calls=[]; edited=original.replace('свет','цвет')
    class Transport:
        def __init__(self): self.attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,family,instruction,payload,*args,**kwargs):
            calls.append(model); n=len(calls)
            if n=={'extractor':3,'continuity_reviewer':4,'style_reviewer':5,'quality':6}[target]:
                sent.set(); assert release.wait(10)
                if unknown:
                    from bookfactory.adapters import ProviderError
                    exc=ProviderError('unknown_remote_outcome')
                    self.attempt_log.append({'operation':'generate','attempt':1})
                    exc.bookfactory_result={'response_id':'88beaa90-17fd-45fc-939c-2ef75e2d913c'}
                    raise exc
            if n==1: output={'edits':[{'original':'свет','replacement':'цвет'}]}
            elif n==2:
                pair=json.loads(payload); label='A' if pair['versions']['A']==edited else 'B'
                output=passing_review(pair,label)
            elif n==3:
                output={'facts':[{'subject':'письмо','predicate':'location','value':'полка',
                                  'quote':'На полке лежало письмо','modality':'narrated_observation'}]}
            elif n==6:
                from bookfactory.lqe_metrics import KEYS
                output={'coverage':[{'criterion':key,'status':'CHECKED','quote':'На полке лежало письмо','reason':'Тест'} for key in KEYS],
                        'findings':[],'spelling':'CLEAR','punctuation':'CLEAR','contradictions':'CLEAR'}
            else:
                output={'findings':[],'summary':'Проверка','extraction_coverage':{'status':'PASS','reason':'Тест'},
                        'plan_compliance':{'status':'PASS','reason':'Тест','quote':'На полке лежало письмо'}}
            return Result(json.dumps(output,ensure_ascii=False),model,'test-result')
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _c:Transport())
    jobs.execute.run(run_id); jobs.execute.run(run_id); jobs.execute.run(run_id)
    if target in {'continuity_reviewer','style_reviewer','quality'}: jobs.execute.run(run_id)
    if target in {'style_reviewer','quality'}: jobs.execute.run(run_id)
    if target=='quality': jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id); expected_stage=run.stage
        assert expected_stage=={'extractor':3,'continuity_reviewer':4,'style_reviewer':5,'quality':6}[target]
        base=run.routing['provisional_base']; revised=run.source['scene_revision_id']
        accepted=s.get(literature.Scene,scene['id']).accepted_revision_id
    with ThreadPoolExecutor(1) as pool:
        future=pool.submit(jobs.execute.run,run_id)
        try:
            assert sent.wait(10)
            with factory() as s:
                if change=='revision':
                    literature.update_scene(project,scene['id'],literature.SceneUpdate(text='Другая ревизия',expected_revision_id=base),s)
                elif change=='archive': literature.archive_project(project,s)
                elif change=='accepted_head':
                    branch=main_branch(s,project); head=s.get(BranchHead,(branch.id,scene['id']))
                    head.accepted_revision_id=base; s.get(literature.Scene,scene['id']).accepted_revision_id=base; s.commit()
                else:
                    fact=s.scalar(select(literature.Fact).where(literature.Fact.source_revision_id==revised))
                    assert fact; fact.value='Подмена'; s.commit()
        finally:
            release.set()
        future.result(timeout=10)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.stage==expected_stage and run.status in ({'unknown_remote_outcome'} if unknown else {'paused_stale','paused_review','cancelled'})
        if change!='accepted_head': assert s.get(literature.Scene,scene['id']).accepted_revision_id==accepted
        rows=s.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                       proof.SceneStageEvidence.fence==expected_stage)).all()
        assert {r.kind for r in rows}==({'start','plan','dispatch'} if unknown else {'start','plan','dispatch','receipt'})
        if not unknown:
            assert next(r for r in rows if r.kind=='receipt').data['response']['transport']=='test'
        else:
            assert run.error=='unknown_remote_outcome'
            assert run.steps[-1]['error']=='unknown_remote_outcome'
            assert run.steps[-1]['transport']=='test' and run.steps[-1]['response_id']=='88beaa90-17fd-45fc-939c-2ef75e2d913c'
            assert run.steps[-1]['attempts']==[{'operation':'generate','attempt':1}]


@pytest.mark.parametrize('experimental',[False,True])
@pytest.mark.parametrize('unknown',[False,True])
@pytest.mark.parametrize('identifier',[None,'88beaa90-17fd-45fc-939c-2ef75e2d913c','not-a-uuid','x'*2048],
                         ids=['missing','uuid','non_uuid','too_long'])
def test_legacy_provisional_response_stops_when_accepted_head_changes(trace_job,monkeypatch,experimental,unknown,identifier):
    """Test both paths; uncertain delivery must retain its unknown status."""
    if identifier is not None and not unknown: pytest.skip('identifier variation applies to unknown only')
    import copy
    from bookfactory import capabilities, permits, providers
    client,factory,project,_,old_id,_=trace_job
    with factory() as s:
        book=s.get(literature.Scene,s.get(jobs.Run,old_id).scene_id).book_id
    original='Рассвет. На полке лежало письмо и рядом стоял маленький фонарь.'
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Правка','text':original}).json()
    run_id,_=seed(trace_job,with_issue=True,create_start=False,scene_id=scene['id'],real_config=True)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id); run.status='queued'; run.fence=0
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    monkeypatch.setattr(proof,'ENABLED',True)
    monkeypatch.setattr(scene_edit_provenance,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:receipt.get('transport')=='test')
    monkeypatch.setattr(jobs,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda *_:nullcontext())
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(capabilities,'observe',lambda *_a,**_k:None)
    monkeypatch.setattr(jobs,'get_binding',lambda _db,b:(SimpleNamespace(id='synthetic',provider=b['provider'],generation=1),None,'test'))
    calls=[]; edited=original.replace('свет','цвет')
    class Transport:
        def __init__(self): self.attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,family,instruction,payload,*args,**kwargs):
            calls.append(model); n=len(calls)
            if n==1: output={'edits':[{'original':'свет','replacement':'цвет'}]}
            elif n==2:
                pair=json.loads(payload); label='A' if pair['versions']['A']==edited else 'B'
                output=passing_review(pair,label)
            else:
                with factory.begin() as s:
                    branch=main_branch(s,project); head=s.get(BranchHead,(branch.id,scene['id']))
                    head.accepted_revision_id=base; s.get(literature.Scene,scene['id']).accepted_revision_id=base
                if unknown:
                    from bookfactory.adapters import ProviderError
                    exc=ProviderError('unknown_remote_outcome')
                    self.attempt_log.append({'operation':'generate','attempt':1})
                    exc.bookfactory_result={'response_id':identifier,'raw_response':'must never be persisted'}
                    raise exc
                output={'facts':[{'subject':'письмо','predicate':'location','value':'полка',
                                  'quote':'На полке лежало письмо','modality':'narrated_observation'}]}
            return Result(json.dumps(output,ensure_ascii=False),model,'test-result')
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _c:Transport())
    jobs.execute.run(run_id); jobs.execute.run(run_id); jobs.execute.run(run_id)
    with factory.begin() as s:
        original_run=s.get(jobs.Run,run_id); assert original_run.stage==3
        base=original_run.routing['provisional_base']
        if experimental:
            legacy_id=run_id
        else:
            routing=copy.deepcopy(original_run.routing); routing.pop('scene_pipeline')
            legacy=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='review',
                body_hash='9'*64,status='queued',stage=3,source=copy.deepcopy(original_run.source),
                routing=routing,steps=copy.deepcopy(original_run.steps),fence=0)
            s.add(legacy); legacy_id=legacy.id
    if not experimental:
        monkeypatch.setattr(proof,'ENABLED',False)
        monkeypatch.setattr(scene_edit_provenance,'ENABLED',False)
        monkeypatch.setattr(scene_writer_provenance,'ENABLED',False)
    jobs.execute.run(legacy_id)
    with factory() as s:
        run=s.get(jobs.Run,legacy_id)
        assert len(calls)==3
        assert run.stage==3 and run.status==('unknown_remote_outcome' if unknown else 'paused_stale')
        assert not any(step.get('extraction') for step in run.steps)
        if unknown:
            assert run.error=='unknown_remote_outcome' and run.steps[-1]['error']=='unknown_remote_outcome'
            assert run.steps[-1]['transport']=='test'
            assert run.steps[-1].get('response_id')==(identifier if identifier=='88beaa90-17fd-45fc-939c-2ef75e2d913c' else None)
            assert run.steps[-1]['attempts']==[{'operation':'generate','attempt':1}]
            assert 'raw_response' not in run.steps[-1]


@pytest.mark.parametrize('target',['writer','editor','regression_previous'])
def test_first_model_response_stops_when_accepted_head_changes(trace_job,monkeypatch,target):
    """The accepted pointers guard applies before a provisional revision exists."""
    import copy
    from bookfactory import capabilities, permits, providers
    client,factory,project,_,old_id,_=trace_job
    with factory() as s:
        book=s.get(literature.Scene,s.get(jobs.Run,old_id).scene_id).book_id
    original='' if target=='writer' else 'Рассвет. На полке лежало письмо и рядом стоял маленький фонарь.'
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Правка','text':original}).json()
    run_id,_=seed(trace_job,with_issue=True,create_start=False,scene_id=scene['id'],real_config=True)
    with factory.begin() as s:
        source_run=s.get(jobs.Run,run_id)
        source_run.status='paused_user'
        routing=copy.deepcopy(source_run.routing); routing.pop('scene_pipeline')
        if target=='writer':
            routing['sequence']=['writer']; routing['bindings']['writer']=routing['bindings']['editor']
        elif target=='regression_previous': routing['sequence']=['editor','regression_previous']
        legacy=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='write' if target=='writer' else 'review',
            body_hash='8'*64,status='queued',stage=0,source=copy.deepcopy(source_run.source),
            routing=routing,steps=copy.deepcopy(source_run.steps),fence=0)
        s.add(legacy); legacy_id=legacy.id; base=legacy.source['scene_revision_id']
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    monkeypatch.setattr(proof,'ENABLED',False)
    monkeypatch.setattr(scene_edit_provenance,'ENABLED',False)
    monkeypatch.setattr(jobs,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda *_:nullcontext())
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(capabilities,'observe',lambda *_a,**_k:None)
    monkeypatch.setattr(jobs,'get_binding',lambda _db,b:(SimpleNamespace(id='synthetic',provider=b['provider'],generation=1),None,'test'))
    calls=[]; edited=original.replace('свет','цвет')
    class Transport:
        attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,family,instruction,payload,*args,**kwargs):
            calls.append(model)
            if target!='regression_previous' or len(calls)==2:
                with factory.begin() as s:
                    branch=main_branch(s,project); head=s.get(BranchHead,(branch.id,scene['id']))
                    head.accepted_revision_id=base; s.get(literature.Scene,scene['id']).accepted_revision_id=base
            if model=='synthetic': output={'edits':[{'original':'свет','replacement':'цвет'}]}
            else:
                pair=json.loads(payload); label='A' if pair['versions']['A']==edited else 'B'
                output=passing_review(pair,label)
            return Result('Тим увидел письмо.' if target=='writer' else json.dumps(output,ensure_ascii=False),model,'test-result')
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _c:Transport())
    jobs.execute.run(legacy_id)
    if target=='regression_previous': jobs.execute.run(legacy_id)
    with factory() as s:
        run=s.get(jobs.Run,legacy_id)
        assert len(calls)==(2 if target=='regression_previous' else 1),(run.status,run.error,run.steps)
        assert run.status=='paused_stale' and run.stage==(1 if target=='regression_previous' else 0)
        assert s.get(literature.Scene,scene['id']).revision_id==base
        assert not any(step.get('result_revision_id') for step in run.steps)
