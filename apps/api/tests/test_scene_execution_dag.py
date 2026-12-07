"""Synthetic graph edge checks; no remote transport or publication authority."""
from types import SimpleNamespace
from copy import deepcopy

from bookfactory import literature, scene_execution_dag as dag, scene_pipeline_preflight


def setup_graph():
    roles=[dag.LOCAL,'extractor','continuity_reviewer','style_reviewer','quality','quality_verifier']
    routing={'sequence':roles,'bindings':{}}
    return routing,dag.compile_graph('write',routing)


def record(role,index,source,**extra):
    return {'role':role,'stage_index':index,'status':'succeeded','revision_id':source['scene_revision_id'],
            'source_manifest_hash':literature.manifest_hash(source),**extra}


def test_v2_regular_edges_require_current_predecessor_and_explicit_outcome(monkeypatch):
    routing,graph=setup_graph()
    source={'scene_revision_id':'rev','text':'Синтетический текст'}
    run=SimpleNamespace(stage=0,steps=[],routing=routing,source=source)
    assert dag.transition(None,run,graph)=='allow'
    monkeypatch.setattr(scene_pipeline_preflight,'extraction_allowed',lambda *_:True)
    run.stage=1
    run.steps=[record(dag.LOCAL,0,source)]
    assert dag.transition(None,run,graph)=='allow'
    monkeypatch.setattr(scene_pipeline_preflight,'extraction_allowed',lambda *_:'unknown')
    assert dag.transition(None,run,graph)=='stop'
    monkeypatch.setattr(scene_pipeline_preflight,'extraction_allowed',lambda *_:None)
    assert dag.transition(None,run,graph)=='wait'
    run.stage=2
    run.steps.append(record('extractor',1,source,extraction={'rejected':[]}))
    assert dag.transition(None,run,graph)=='allow'
    run.steps[-1]['extraction']={'rejected':['bad quote']}
    assert dag.transition(None,run,graph)=='stop'
    run.steps[-1]['extraction']={'rejected':[]}
    run.stage=3
    run.steps.append(record('continuity_reviewer',2,source,validation_id='v'))
    assert dag.transition(None,run,graph)=='allow'
    run.stage=4
    run.steps.append(record('style_reviewer',3,source,validation_id='style'))
    assert dag.transition(None,run,graph)=='allow'
    run.stage=5
    run.steps.append(record('quality',4,source,quality={'status':'ISSUES'}))
    assert dag.transition(None,run,graph)=='allow'
    run.steps[1]['attempts'] = [{'outcome': 'unknown_remote_outcome'}]
    assert dag.transition(None,run,graph)=='stop'
    del run.steps[1]['attempts']
    run.steps[1]['error']='unknown_remote_outcome'
    assert dag.transition(None,run,graph)=='stop'
    del run.steps[1]['error']
    run.source={'scene_revision_id':'different','text':'изменено'}
    assert dag.transition(None,run,graph)=='stop'
    run.source=source
    run.steps[-1]['status']='unknown_remote_outcome'
    assert dag.transition(None,run,graph)=='stop'
    run.steps.append(record('quality',4,source,quality={'status':'ISSUES'}))
    assert dag.transition(None,run,graph)=='stop'  # A later success cannot erase an unknown delivery.


def test_v2_edit_branch_requires_pending_and_pass_then_reextracts(monkeypatch):
    routing,base=setup_graph()
    source={'scene_revision_id':'old','text':'Начало'}
    current=deepcopy(routing)
    current['sequence'] += ['editor','regression_previous',dag.LOCAL,'extractor',
                            'continuity_reviewer','style_reviewer','quality','quality_verifier']
    graph=dag.active_graph(base,'write',routing,current)
    assert len({n['id'] for n in graph['nodes']})==len(graph['nodes'])
    run=SimpleNamespace(stage=6,routing=current,source=source,steps=[
        record('quality_verifier',5,source,verification_quality={'status':'ISSUES'})])
    assert dag.transition(None,run,graph)=='allow'
    run.stage=7
    run.steps.append(record('editor',6,source,regression={'status':'PENDING'}))
    assert dag.transition(None,run,graph)=='allow'
    run.steps[-1]['regression']['status']='UNKNOWN'
    assert dag.transition(None,run,graph)=='stop'
    run.stage=8
    run.source={'scene_revision_id':'new','text':'Исправление'}
    run.steps.append(record('regression_previous',7,source,regression={'status':'PASS'},result_revision_id='new'))
    assert dag.transition(None,run,graph)=='allow'
    run.steps[-1]['regression']['status']='INCONCLUSIVE'
    assert dag.transition(None,run,graph)=='stop'
    run.stage=9
    run.steps.append(record(dag.LOCAL,8,run.source))
    monkeypatch.setattr(scene_pipeline_preflight,'extraction_allowed',lambda *_:True)
    assert dag.transition(None,run,graph)=='allow'
    tampered=deepcopy(current)
    tampered['sequence'][8]='extractor'
    try:
        dag.active_graph(base,'write',routing,tampered)
        assert False, 'forged branch was accepted'
    except ValueError:
        pass


def test_v1_frozen_graph_remains_valid_without_interpretation_as_v2():
    routing,_=setup_graph()
    graph=dag.compile_graph('write',routing,dag.V1)
    assert dag.valid_frozen_graph(graph,'write',routing)
    try:
        dag.active_graph(graph,'write',routing,routing)
        assert False, 'v1 unexpectedly upgraded'
    except ValueError:
        pass


def test_v2_remains_executable_without_a_v3_terminal_contract():
    routing, _ = setup_graph()
    old_graph = dag.compile_graph('write', routing, dag.V2)
    active = dag.active_graph(old_graph, 'write', routing, routing)
    assert old_graph == active and 'terminal' not in active
    assert dag.terminal_allowed(None, {'execution_graph': old_graph})


def test_terminal_requires_complete_current_prefix_and_rejects_unknown_outcomes():
    routing, graph = setup_graph()
    source = {'scene_revision_id': 'rev', 'text': 'Синтетический текст'}
    sequence = routing['sequence']
    steps = [record(role, index, source) for index, role in enumerate(sequence)]
    steps[-1]['verification_quality'] = {'status': 'PASS'}
    run = SimpleNamespace(kind='write', stage=len(sequence), steps=steps, routing=routing, source=source)
    intent = {'execution_graph': graph, 'initial_routing': routing}
    assert graph['terminal']['requires'] == ['5:quality_verifier']
    assert graph['edit_branch']['retry_stages'][1] == 'extractor'
    assert dag.terminal_allowed(run, intent)
    run.steps = steps[1:]
    assert not dag.terminal_allowed(run, intent)
    run.steps = [*steps[:2], {**steps[2], 'status': 'unknown_remote_outcome'}, *steps[2:]]
    assert not dag.terminal_allowed(run, intent)
    run.steps = steps
    run.source = {**source, 'scene_revision_id': 'changed'}
    assert not dag.terminal_allowed(run, intent)


def test_terminal_can_record_negative_or_inconclusive_quality_without_granting_a_pass():
    routing, graph = setup_graph()
    source = {'scene_revision_id': 'rev', 'text': 'Синтетический текст'}
    steps = [record(role, index, source) for index, role in enumerate(routing['sequence'])]
    run = SimpleNamespace(kind='write', stage=len(routing['sequence']), steps=steps, routing=routing, source=source)
    intent = {'execution_graph': graph, 'initial_routing': routing}
    for status in ('FAIL', 'INCONCLUSIVE'):
        steps[-1]['verification_quality'] = {'status': status}
        assert dag.terminal_allowed(run, intent)
        assert steps[-1]['verification_quality']['status'] == status
    steps[-1].pop('verification_quality')
    assert not dag.terminal_allowed(run, intent)
