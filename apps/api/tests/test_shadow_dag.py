"""Synthetic run snapshots; no provider/model call or scheduling takes place."""
import copy
from types import SimpleNamespace
import pytest
from bookfactory import jobs, literature, shadow_dag
from bookfactory.stage_graph import describe
from test_private_workspace import site, login, P  # noqa:F401


def sample():
    roles=['writer','extractor','continuity_reviewer','style_reviewer','quality','quality_verifier',
           'editor','regression_previous','regression_original','extractor']
    steps=[]
    for index,role in enumerate(roles):
        rev='initial' if index==0 else 'first' if index<9 else 'second'
        step={'stage_index':index,'role':role,'status':'succeeded','revision_id':rev,
              'output':{'private':'manuscript'},'transport':'test'}
        if index==0: step['result_revision_id']='first'
        if index==8: step['result_revision_id']='second'
        steps.append(step)
    steps.append({'role':'final_validate','status':'PASS','output':{'revision_id':'second'}})
    return SimpleNamespace(id='run',project_id='p',scene_id='s',kind='write',status='succeeded',error=None,
                           stage=len(roles),routing={'sequence':roles},steps=steps)


def test_seven_phase_contract_projects_only_recorded_data_and_is_stable():
    run=sample(); original=copy.deepcopy(run)
    report=shadow_dag.build(run,describe(run))
    assert [p['id'] for p in report['phases']]==['draft','deterministic','facts','canon','style','edit','final']
    assert all(n['phase']!='deterministic' for n in report['nodes'])  # No fabricated local stage.
    assert report['nodes'][0]['iteration']==0 and report['nodes'][1]['iteration']==0
    assert report['nodes'][8]['iteration']==0 and report['nodes'][9]['iteration']==1
    assert report['nodes'][-1]['phase']=='final' and report['nodes'][-1]['iteration']==1
    assert report['nodes'][0]['iteration_origin']=='recorded_revision_ids'
    assert report['nodes'][0]['input_manifest']['transport']=='test'
    assert all(n['manifest_complete'] is False and n['reusable'] is False for n in report['nodes'])
    assert not report['scheduler'] and not report['reuse_allowed'] and not report['future_branches_known']
    assert 'manuscript' not in str(report) and run==original
    assert report==shadow_dag.build(run,describe(run))
    assert shadow_dag.canonical_hash({'a':1,'b':2})==shadow_dag.canonical_hash({'b':2,'a':1})


def test_unrecorded_input_hashes_and_iterations_are_not_invented():
    run=sample(); run.steps=run.steps[:1]; run.stage=1
    report=shadow_dag.build(run,describe(run))
    next_stage=report['nodes'][1]
    assert next_stage['revision_id'] is None and next_stage['iteration'] is None and next_stage['iteration_origin']=='unknown'
    assert next_stage['input_manifest']['request_hash'] is None and next_stage['output_hash'] is None
    assert next_stage['manifest_complete'] is False


def test_nonmonotonic_history_never_claims_an_iteration():
    run=sample(); run.steps[0],run.steps[1]=run.steps[1],run.steps[0]
    report=shadow_dag.build(run,describe(run))
    assert all(n['iteration'] is None for n in report['nodes'])


def test_legacy_template_is_not_misrepresented_as_recorded_graph():
    run=sample(); run.kind='review'; run.routing={}; run.stage=0; run.steps=[]
    report=shadow_dag.build(run,describe(run))
    assert report['sequence_source']=='current_code_default' and report['nodes']==[] and report['edges']==[]


def test_typed_graph_rejects_cycles_duplicates_and_missing_references():
    report=shadow_dag.build(sample(),describe(sample()))
    nodes=[shadow_dag.Node.model_validate(x) for x in report['nodes']]
    first,second=nodes[0].id,nodes[1].id
    with pytest.raises(ValueError):
        shadow_dag.validate_dag(nodes,[shadow_dag.Edge(source=first,target=second,kind='recorded_sequence'),
                                       shadow_dag.Edge(source=second,target=first,kind='recorded_sequence')])
    with pytest.raises(ValueError): shadow_dag.validate_dag([nodes[0],nodes[0]],[])
    with pytest.raises(ValueError): shadow_dag.validate_dag(nodes,[shadow_dag.Edge(source=first,target='missing',kind='recorded_after')])
    corrupted=describe(sample())
    corrupted['execution_graph']['edges'].append({'from':'missing','to':first,'kind':'recorded_after'})
    with pytest.raises(ValueError): shadow_dag.build(sample(),corrupted)


def test_owner_http_is_read_only_and_hides_manuscript(site,monkeypatch):
    monkeypatch.setattr(jobs,'call',lambda *args,**kwargs: pytest.fail('must not call a model'))
    client,mailbox,factory=site
    assert client.get(P+'/jobs/missing/shadow-dag').status_code==401
    login(client,mailbox)
    project=client.post(P+'/projects',json={'title':'Тест'}).json()['id']
    with factory.begin() as db:
        value=sample()
        row=jobs.Run(id=literature.uid(),project_id=project,scene_id=None,kind='write',body_hash='a'*64,
            status=value.status,stage=value.stage,source={},routing=value.routing,steps=value.steps)
        db.add(row); task=row.id
    response=client.get(P+'/jobs/'+task+'/shadow-dag')
    assert response.status_code==200 and response.json()['contract_version']==shadow_dag.VERSION
    assert 'manuscript' not in response.text and not response.json()['reuse_allowed']
    with factory() as db:
        persisted=db.get(jobs.Run,task)
        assert persisted.stage==value.stage and persisted.steps==value.steps and persisted.routing==value.routing
    assert client.get(P+'/jobs/missing/shadow-dag').status_code==404
