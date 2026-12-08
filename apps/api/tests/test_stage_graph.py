"""Synthetic, read-only view tests; no model transport is used."""
from types import SimpleNamespace
import pytest
from sqlalchemy.orm import Session
from bookfactory import jobs, literature
from bookfactory.stage_graph import describe
from test_private_workspace import site, login, P  # noqa: F401


def run():
    return SimpleNamespace(id='run', project_id='p', scene_id='s', kind='review', status='paused_review', error=None,
                           stage=1, routing={'sequence':['extractor','continuity_reviewer','style_reviewer']},
                           steps=[{'stage_index':0,'role':'extractor','status':'reused','transport':'test',
                                   'origin_run_id':'origin','provider':'ollama','actual_model':'fixture',
                                   'output': {'secret': 'private manuscript'}}])


def test_recorded_sequence_and_reused_origin_are_not_resume_authority():
    data = describe(run())
    assert data['sequence_source'] == 'recorded' and data['current_index'] == 1
    assert [s['state'] for s in data['stages']] == ['recorded','paused','waiting']
    assert data['stages'][0]['result']['source'] == 'reused'
    assert data['stages'][0]['result']['transport'] == 'test'
    assert data['stages'][0]['result']['origin_run_id'] == 'origin'
    assert data['stages'][1]['sequence_predecessor'] == 0
    assert 'private manuscript' not in str(data)
    assert any('не подтверждают' in x for x in data['limitations'])


def test_dynamic_sequence_and_unindexed_final_validation_are_shown_honestly():
    value = run(); value.routing['sequence'].append('editor')
    value.stage, value.status = 3, 'queued'
    value.steps += [{'stage_index':1,'role':'continuity_reviewer','status':'succeeded'},
                    {'stage_index':2,'role':'style_reviewer','status':'succeeded'},
                    {'role':'final_validate','status':'PASS'}]
    data = describe(value)
    assert data['stage_count'] == 4 and data['current_index'] == 3
    assert data['stages'][3]['role'] == 'editor' and data['stages'][3]['state'] == 'queued'
    assert data['unindexed_record_count'] == 1
    assert data['stages'][1]['result']['transport'] == 'unknown'
    graph = data['execution_graph']
    assert [n['phase'] for n in graph['nodes']] == ['facts', 'canon', 'style', 'edit', 'final']
    assert graph['nodes'][-1]['recorded_status'] == 'PASS'
    assert graph['nodes'][-1]['result_recorded'] is False
    assert graph['nodes'][1]['state'] == 'recorded' and graph['nodes'][1]['result_recorded'] is False
    assert graph['edges'][-1] == {'from':'stage:2', 'to':'final:3', 'kind':'recorded_after'}
    assert graph['future_branches_known'] is False


def test_current_stage_retains_provider_metadata_when_its_result_requires_review():
    value = run()
    value.stage = 0
    value.steps[0] = {'stage_index': 0, 'role': 'extractor', 'status': 'succeeded',
                      'transport': 'provider', 'provider': 'ollama', 'actual_model': 'fixture'}
    stage = describe(value)['stages'][0]
    assert stage['state'] == 'paused'
    assert stage['result'] == {'source':'recorded','origin_run_id':None,'transport':'provider',
                               'provider':'ollama','actual_model':'fixture'}
    value.error = 'unknown_remote_outcome'
    assert describe(value)['stages'][0]['result'] is None


def test_final_validation_never_gains_a_guessed_predecessor():
    value = run(); value.steps = [{'role':'final_validate', 'status':'PASS', 'output':{}}]
    graph = describe(value)['execution_graph']
    assert graph['nodes'][-1]['type'] == 'server_validation'
    assert graph['nodes'][-1]['result_recorded'] is True
    assert not any(e['to'].startswith('final:') for e in graph['edges'])


def test_frozen_edit_cycle_shows_new_gate_even_with_prior_report(monkeypatch):
    from bookfactory import scene_execution_dag, scene_pipeline_intent
    from bookfactory.stage_graph import include_frozen_plan

    roles = scene_execution_dag.edit_review_roles({})
    initial = {'sequence': roles, 'bindings': {}}
    frozen = scene_execution_dag.compile_graph('write', initial)
    intent = SimpleNamespace(intent={'execution_graph': frozen, 'initial_routing': initial})
    db = SimpleNamespace(scalar=lambda _: intent)
    monkeypatch.setattr(scene_pipeline_intent, 'valid', lambda *_: True)
    value = run()
    value.kind = 'write'
    value.routing = {**initial, 'sequence': [*roles, 'editor', 'regression_previous', *roles]}
    value.stage = len(roles) + 2
    value.steps = [{'stage_index': i, 'role': role, 'status': 'succeeded'} for i, role in enumerate(roles)]
    value.steps += [{'role': 'final_validate', 'status': 'FAIL', 'output': {}},
                    {'stage_index': len(roles), 'role': 'editor', 'status': 'succeeded'},
                    {'stage_index': len(roles) + 1, 'role': 'regression_previous', 'status': 'succeeded'}]

    graph = include_frozen_plan(db, value, describe(value))['execution_graph']
    assert graph['nodes'][value.stage]['transition'] == 'regression_pass_revision_current'
    assert graph['nodes'][-2]['from_previous_cycle'] is True
    assert graph['nodes'][-1]['id'] == 'final:pending'
    assert graph['edges'][-1]['from'] == f"stage:{len(value.routing['sequence']) - 1}"
    assert graph['edit_cycles'] == [
        {'number': 1, 'state': 'scheduled', 'editor_index': len(roles), 'decision_index': len(roles) - 1},
        {'number': 2, 'state': 'outside_plan', 'editor_index': None, 'decision_index': None},
    ]


def test_frozen_graph_distinguishes_a_conditional_second_cycle_from_the_recorded_route(monkeypatch):
    from bookfactory import scene_editor_resume, scene_execution_dag, scene_pipeline_intent
    from bookfactory.stage_graph import include_frozen_plan

    roles = scene_execution_dag.edit_review_roles({})
    initial = {'sequence': roles, 'bindings': {}, 'editor_next_cycle_method': scene_editor_resume.NEXT_METHOD}
    frozen = scene_execution_dag.compile_graph('write', initial)
    db = SimpleNamespace(scalar=lambda _: SimpleNamespace(intent={'execution_graph': frozen, 'initial_routing': initial}))
    monkeypatch.setattr(scene_pipeline_intent, 'valid', lambda *_: True)
    value = run()
    value.kind = 'write'
    sequence = [*roles, 'editor', 'regression_previous', 'regression_original', *roles]
    value.routing = {**initial, 'sequence': sequence}
    value.stage = len(sequence) - 1
    graph = include_frozen_plan(db, value, describe(value))['execution_graph']
    assert graph['edit_cycles'][1] == {
        'number': 2, 'state': 'conditional', 'editor_index': None, 'decision_index': None,
    }

    sequence.append('editor')
    value.stage += 1
    graph = include_frozen_plan(db, value, describe(value))['execution_graph']
    assert graph['edit_cycles'][1] == {
        'number': 2, 'state': 'scheduled', 'editor_index': value.stage, 'decision_index': value.stage - 1,
    }
    assert not any(node['id'] == 'final:pending' for node in graph['nodes'])


def test_style_confirmation_is_a_separate_graph_dependency(monkeypatch):
    from bookfactory import scene_execution_dag, scene_pipeline_intent
    from bookfactory.stage_graph import include_frozen_plan

    roles = scene_execution_dag.edit_review_roles({})
    initial = {'sequence': roles, 'bindings': {}}
    intent = SimpleNamespace(intent={'execution_graph': scene_execution_dag.compile_graph('write', initial),
                                    'initial_routing': initial, 'self_style_candidate_method': 'style-self-candidate-v1'})
    raw = {'record': {'role': 'style_confirmation', 'status': 'succeeded', 'transport': 'test',
                      'actual_model': 'fixture-critic', 'provider': 'ollama', 'output': 'private quote'},
           'assessment': 'CONSISTENT'}
    inputs = {'run_id': 'run', 'project_id': 'p', 'scene_id': 's', 'challenge': {'style_step_hash': 'hash'}}
    task = SimpleNamespace(status='succeeded', input=inputs, input_hash=literature.manifest_hash(inputs), style_step_hash='hash')
    evidence = SimpleNamespace(data=raw, data_hash=literature.manifest_hash(raw))
    db = SimpleNamespace(scalar=lambda _: intent, execute=lambda _: SimpleNamespace(all=lambda: [(task, evidence)]))
    monkeypatch.setattr(scene_pipeline_intent, 'valid', lambda *_: True)
    value = run()
    value.kind = 'write'
    value.routing = initial
    style = roles.index('style_reviewer')
    value.stage = style + 1
    graph = include_frozen_plan(db, value, describe(value))['execution_graph']
    node, = [node for node in graph['nodes'] if node['type'] == 'style_confirmation']
    assert node['index'] == style and node['state'] == 'recorded'
    assert node['model_result']['actual_model'] == 'fixture-critic'
    assert node['model_result']['transport'] == 'test'
    assert 'private quote' not in str(graph)
    assert {'from': f'stage:{style}', 'to': node['id'], 'kind': 'execution_order'} in graph['edges']
    assert {'from': node['id'], 'to': f'stage:{style + 1}', 'kind': 'execution_order'} in graph['edges']
    task.status = 'unknown_remote_outcome'
    graph = include_frozen_plan(db, value, describe(value))['execution_graph']
    node, = [node for node in graph['nodes'] if node['type'] == 'style_confirmation']
    assert node['state'] == 'unknown_outcome' and node['model_result'] is None


def test_all_configured_specialist_roles_are_recognized():
    from bookfactory.lqe_specialists import ROLES
    value = run(); value.routing['sequence'] = list(ROLES)
    value.stage, value.status, value.steps = 0, 'queued', []
    data = describe(value)
    assert [stage['role'] for stage in data['stages']] == list(ROLES)
    assert data['stages'][0]['state'] == 'queued'
    assert all(stage['state'] == 'waiting' for stage in data['stages'][1:])


def test_unknown_outcome_and_record_mismatches_fail_closed():
    value = run(); value.status = 'unknown_remote_outcome'; value.steps[0]['role'] = 'writer'
    data = describe(value)
    assert data['stages'][0]['state'] == 'unknown'
    assert data['stages'][1]['state'] == 'unknown_outcome'
    value.routing['sequence'][2] = 'invented-role'
    assert describe(value)['stages'][2]['state'] == 'unknown'
    assert describe(value)['stages'][2]['role'] is None


@pytest.mark.parametrize('bad_stage', [-1, 4, True])
def test_invalid_stage_returns_no_graph(bad_stage):
    value = run(); value.stage = bad_stage
    with pytest.raises(ValueError): describe(value)


def test_legacy_sequence_is_explicitly_a_current_code_default():
    value = run(); value.routing = {}
    result = describe(value)
    assert result['sequence_source'] == 'current_code_default'
    assert result['stage_count'] == len(jobs.PIPELINES['review'])


def test_corrupt_routing_and_history_are_not_treated_as_legacy():
    value = run(); value.routing = None
    with pytest.raises(ValueError): describe(value)
    value = run(); value.steps = None
    with pytest.raises(ValueError): describe(value)


def test_attempt_history_does_not_hide_later_failure():
    value = run()
    value.steps.append({'stage_index':0,'role':'extractor','status':'failed'})
    assert describe(value)['stages'][0]['state'] == 'unknown'


def test_http_owner_only_and_no_new_calls(site):
    client, mailbox, factory = site
    assert client.get(P + '/jobs/missing/stage-graph').status_code == 401
    login(client, mailbox)
    project = client.post(P + '/projects', json={'title':'Тест'}).json()['id']
    with factory.begin() as s:
        item = jobs.Run(id=literature.uid(),project_id=project,scene_id=None,kind='review', body_hash='a'*64,
                        status='paused_review',stage=1,source={'secret':'never reveal'},
                        routing={'sequence':['extractor','continuity_reviewer']},
                        steps=[{'stage_index':0,'role':'extractor','status':'succeeded','output':{'secret':'never reveal'}}])
        s.add(item); run_id=item.id
    response = client.get(P + '/jobs/' + run_id + '/stage-graph')
    assert response.status_code == 200 and response.json()['stages'][0]['state'] == 'recorded'
    assert 'never reveal' not in response.text
    with factory() as s:
        assert s.get(jobs.Run,run_id).stage == 1
    assert client.get(P + '/jobs/not-found/stage-graph').status_code == 404


def test_http_graph_preserves_rejected_and_successful_attempt_as_one_stage(site):
    from bookfactory import scene_quote_retry, scene_stage_evidence

    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + '/projects', json={'title': 'Тест'}).json()['id']
    rejected = {'stage_index': 0, 'role': 'quality', 'status': 'invalid_quote',
                'transport': 'test', 'provider': 'ollama', 'actual_model': 'fixture',
                'revision_id': 'revision', 'output': {'summary': 'private rejected quote'}}
    accepted = {**rejected, 'status': 'succeeded', 'output': {'summary': 'private report'}}
    with factory.begin() as db:
        item = jobs.Run(id=literature.uid(), project_id=project, kind='quality', body_hash='a' * 64,
                        status='succeeded', stage=1, source={}, routing={'sequence': ['quality']},
                        steps=[accepted])
        db.add(item)
        db.flush()
        run_id = item.id
        evidence = {'method': scene_quote_retry.REJECT_METHOD, 'record': rejected}
        scene_stage_evidence._append(db, project, run_id, 1, 'quote_reject', evidence)
    response = client.get(P + '/jobs/' + run_id + '/stage-graph')
    assert response.status_code == 200
    stage, = response.json()['stages']
    assert stage['state'] == 'recorded' and stage['record_count'] == 2
    assert stage['checkpoint']['quote_rejections'] == 1 and stage['checkpoint']['last_status'] == 'succeeded'
    assert stage['checkpoint']['revision_id'] == 'revision' and stage['checkpoint']['actual_model'] == 'fixture'
    assert 'private' not in response.text
    with factory.begin() as db:
        saved = db.get(jobs.Run, run_id)
        assert saved.steps == [accepted]
        saved.steps, saved.status, saved.stage = [], 'paused_review', 0
    stopped = client.get(P + '/jobs/' + run_id + '/stage-graph').json()
    assert stopped['stages'][0]['checkpoint']['last_status'] == 'invalid_quote'
    assert stopped['stages'][0]['result'] is None
    assert not stopped['execution_graph']['nodes'][0]['result_recorded']
