"""The worker must not accept a forged or truncated dynamic edit graph."""
import copy
from types import SimpleNamespace
import pytest
from bookfactory import literature, scene_pipeline_intent
from test_job_model_trace import trace_job  # noqa:F401
from test_private_workspace import site  # noqa:F401


@pytest.mark.parametrize('suffix', [
    [], ['editor'], ['editor','regression_previous'],
    ['editor','regression_previous','regression_original'],
    ['editor','regression_previous','scene_local_preflight','extractor','continuity_reviewer',
     'style_reviewer','quality','quality_verifier'],
    ['editor','regression_previous','scene_local_preflight','extractor','continuity_reviewer',
     'style_reviewer','quality','quality_verifier','editor'],
])
def test_real_incremental_edit_branches_are_permitted(suffix):
    initial={'sequence':['scene_local_preflight','extractor','continuity_reviewer','style_reviewer','quality','quality_verifier'],
             'bindings':{}}
    current=copy.deepcopy(initial); current['sequence']+=suffix
    assert scene_pipeline_intent.valid_stage_extensions(initial,current,'write')


@pytest.mark.parametrize('suffix', [
    ['quality_verifier'], ['editor','extractor'], ['editor','regression_original'],
    ['editor','regression_previous','extractor'],
    ['editor','regression_previous','scene_local_preflight','extractor','style_reviewer',
     'continuity_reviewer','quality','quality_verifier'],
    ['editor','regression_previous','scene_local_preflight','extractor','continuity_reviewer'],
])
def test_forged_and_incomplete_edit_branches_are_rejected(suffix):
    initial={'sequence':['scene_local_preflight','extractor','continuity_reviewer','style_reviewer','quality','quality_verifier'],
             'bindings':{}}
    current=copy.deepcopy(initial); current['sequence']+=suffix
    assert not scene_pipeline_intent.valid_stage_extensions(initial,current,'write')


def test_review_only_runs_cannot_append_editor():
    initial={'sequence':['scene_local_preflight','extractor','continuity_reviewer','style_reviewer'], 'bindings':{}}
    current=copy.deepcopy(initial); current['sequence'].append('editor')
    assert not scene_pipeline_intent.valid_stage_extensions(initial,current,'review')


def test_forged_extension_is_blocked_by_executable_intent_gate():
    roles=['scene_local_preflight','extractor','continuity_reviewer','style_reviewer','quality','quality_verifier']
    bindings={role:{'provider':'ollama','fallbacks':[]} for role in roles if role!='scene_local_preflight'}
    bindings.update(editor={'provider':'ollama','fallbacks':[]}, regression_previous={'provider':'ollama','fallbacks':[]})
    initial={'scene_pipeline':scene_pipeline_intent.METHOD,'sequence':roles,'bindings':bindings}
    source={'scene_revision_id':'rev'}
    value={'method':scene_pipeline_intent.METHOD,'project_id':'p','scene_id':'s','run_id':'r','body_hash':'body',
           'initial_source':source,'initial_routing':initial,'source_hash':literature.manifest_hash(source),
           'routing_hash':literature.manifest_hash(initial)}
    row=SimpleNamespace(project_id='p',run_id='r',intent=value,intent_hash=literature.manifest_hash(value))
    routing=copy.deepcopy(initial); routing['sequence']+=['editor','extractor']
    run=SimpleNamespace(project_id='p',scene_id='s',id='r',body_hash='body',routing=routing,kind='write',stage=0,steps=[])
    assert not scene_pipeline_intent.valid(None,run,row)
    routing['sequence']=roles+['editor','regression_previous']
    assert scene_pipeline_intent.valid(None,run,row)


def test_cursor_rejects_missing_duplicate_and_future_results_but_allows_retry():
    run=SimpleNamespace(routing={'sequence':['writer','extractor','style_reviewer']},stage=2,steps=[
        {'stage_index':0,'role':'writer','status':'succeeded'},
        {'stage_index':1,'role':'extractor','status':'failed'},
        {'stage_index':1,'role':'extractor','status':'succeeded'},
    ])
    assert scene_pipeline_intent.valid_stage_cursor(run)
    original=copy.deepcopy(run.steps)
    run.steps=original[:1]
    assert not scene_pipeline_intent.valid_stage_cursor(run)
    run.steps=original+[copy.deepcopy(original[-1])]
    assert not scene_pipeline_intent.valid_stage_cursor(run)
    run.steps=original+[{'stage_index':2,'role':'style_reviewer','status':'succeeded'}]
    assert not scene_pipeline_intent.valid_stage_cursor(run)


def test_dynamic_edge_requires_completed_editor_with_pending_result():
    initial={'sequence':['editor']}
    run=SimpleNamespace(routing={'sequence':['editor','regression_previous']},stage=1,
                        steps=[{'stage_index':0,'role':'editor','status':'succeeded','regression':{'status':'PENDING'}}])
    assert scene_pipeline_intent.valid_stage_cursor(run,initial)
    run.steps[0]['regression']={'status':'REJECT'}
    assert not scene_pipeline_intent.valid_stage_cursor(run,initial)
    run.steps[0]['regression']=None
    assert not scene_pipeline_intent.valid_stage_cursor(run,initial)


def test_worker_rejects_cursor_past_last_node():
    run=SimpleNamespace(routing={'sequence':['writer']},stage=1,
                        steps=[{'stage_index':0,'role':'writer','status':'succeeded'}])
    assert not scene_pipeline_intent.valid_stage_cursor(run)


@pytest.mark.parametrize('ledger_enabled',[False,True])
def test_unrecordable_specialist_is_stopped_before_model(trace_job,monkeypatch,ledger_enabled):
    from bookfactory import jobs, scene_stage_evidence as proof
    _,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(jobs,'SessionLocal',factory)
    monkeypatch.setattr(proof,'ENABLED',ledger_enabled)
    with factory.begin() as s:
        old=s.get(jobs.Run,old_id)
        route={'scene_pipeline':scene_pipeline_intent.METHOD,'sequence':['linguist'],
               'bindings':{'linguist':{'provider':'ollama','model':'synthetic','family':'test','fallbacks':[]}},
               'configuration':{}}
        run=jobs.Run(id=literature.uid(),project_id=project,scene_id=old.scene_id,kind='review',
                     body_hash='synthetic',status='queued',stage=0,source=copy.deepcopy(old.source),routing=route,steps=[])
        s.add(run); s.flush(); scene_pipeline_intent.attach(s,run); run_id=run.id
    calls=[]; monkeypatch.setattr(jobs,'call',lambda *args,**kwargs:calls.append(True))
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='paused_review' and run.stage==0 and run.steps==[]
    assert calls==[]
