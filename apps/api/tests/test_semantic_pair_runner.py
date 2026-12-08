"""Synthetic transport and records only; no external model is contacted."""
import copy
import json
from types import SimpleNamespace

import pytest
from bookfactory import jobs, semantic_pair_runner as runner, lqe_regression, capabilities
from bookfactory.literature import digest
from semantic_test_identity import permit_test_identities


def inputs():
    old = SimpleNamespace(id='a', scene_id='s', text='Тим хотел уйти.', parent_id=None, sha256=digest('Тим хотел уйти.'))
    new = SimpleNamespace(id='b', scene_id='s', text='Тим ушёл.', parent_id='a', sha256=digest('Тим ушёл.'))
    scope = {'project_id':'p', 'scene_id':'s', 'branch_id':None, 'head_revision_id':'b'}
    context = {'project_id':'p', 'scene_id':'s', 'scene_revision_id':'b', 'branch_id':None, 'text':new.text}
    routes = [({'provider':'ollama', 'model':'model-a', 'family':'x'}, SimpleNamespace(provider='ollama')),
              ({'provider':'deepseek', 'model':'model-b', 'family':'x'}, SimpleNamespace(provider='deepseek'))]
    return old, new, scope, context, routes


def test_manifest_matches_actual_job_call_with_test_transport(monkeypatch):
    a = {'checked':[], 'findings':[], 'not_applicable':[]}
    output = {'preferred':'uncertain', 'rationale':'нет данных', 'dimensions':[], 'targets':[], 'A':a, 'B':a}
    class FakeAdapter:
        def count_tokens(self, model, material): return 1
        def generate(self, model, family, sys_prompt, payload, limit, schema, stream=False):
            self.received = (sys_prompt, payload, schema)
            return SimpleNamespace(text=json.dumps(output), model=model, response_id='synthetic', usage={}, hops=[])
        def close(self): pass
    fake = FakeAdapter()
    monkeypatch.setattr(jobs, 'adapter', lambda connection: fake)
    monkeypatch.setattr(capabilities, 'generation_limits', lambda *args, **kwargs: (10000, 500))
    binding = {'provider':'ollama', 'model':'fake', 'family':'x'}
    source = lqe_regression.blind_pair('До', 'После', [], {}, 'B')
    record = jobs.call(binding, SimpleNamespace(provider='ollama'), runner.ROLE, source, '', [], {})
    assert record['transport'] == 'test'
    assert all(record[k] == v for k, v in runner._manifest(source, {}).items())
    assert fake.received[1] == json.dumps(source, ensure_ascii=False)


def test_independent_execution_reserves_and_persists_both(monkeypatch):
    old,new,scope,context,routes = inputs(); calls=[]; plans=[]; stored=[]
    permit_test_identities(monkeypatch)
    def call(binding, connection, role, source, instructions, previous, config):
        calls.append(binding['model'])
        return {'role':role, 'status':'succeeded', 'provider':binding['provider'], 'model':binding['model'],
              'actual_model':binding['model'], 'transport':'test', 'output':{}, **runner._manifest(source, config)}
    monkeypatch.setattr(jobs, 'call', call)
    monkeypatch.setattr(lqe_regression, 'evaluate_pair', lambda *a, **k: {'status':'PASS'})
    result = runner.run(old,new,scope,context,routes,current=lambda s: True,
                        prepare=lambda p: plans.append(p) or True, capture=lambda p,r: True, finish=lambda p: stored.append(p) or True)
    assert calls == ['model-a','model-b'] and len(plans) == len(stored) == 2
    assert result['status'] == 'needs_review' and not result['can_reuse_checks'] and not result['canonical']
    assert all(item['record']['transport']=='test' for item in result['evidence'])


@pytest.mark.parametrize('bad', [None, 'quote', 'duplicate_dimension', 'missing_criterion'])
def test_only_validated_uncertainty_allows_second_reviewer(monkeypatch, bad):
    from test_lqe_regression import passing_review

    old, new, scope, context, routes = inputs()
    permit_test_identities(monkeypatch)
    calls = []
    completed = []

    def synthetic_call(binding, _connection, role, source, _instructions, _previous, config):
        calls.append(binding['model'])
        review = passing_review(source, 'A')
        if len(calls) == 1:
            intent = next(row for row in review['dimensions'] if row['dimension'] == 'author_intent')
            intent.update(stronger='uncertain', explanation='Цитаты оставляют замысел открытым.')
            if bad == 'quote':
                intent['quote_a'] = 'Недословная цитата'
            elif bad == 'duplicate_dimension':
                review['dimensions'][0]['dimension'] = 'author_intent'
            elif bad == 'missing_criterion':
                review['A']['checked'].pop()
        return {'role': role, 'status': 'succeeded', 'provider': binding['provider'],
                'model': binding['model'], 'actual_model': binding['model'], 'transport': 'test',
                'output': review, **runner._manifest(source, config)}

    monkeypatch.setattr(jobs, 'call', synthetic_call)
    callbacks = dict(current=lambda _source: True, prepare=lambda _plan: True,
                     capture=lambda _plan, _record: True, finish=lambda item: completed.append(item) or True)
    if bad:
        with pytest.raises(ValueError, match='Unverified quotations'):
            runner.run(old, new, scope, context, routes, blind_label='A', **callbacks)
        assert calls == ['model-a'] and not completed
        return

    result = runner.run(old, new, scope, context, routes, blind_label='A', **callbacks)
    assert calls == ['model-a', 'model-b'] and len(completed) == 2
    assert result['status'] == 'needs_review' and not result['can_reuse_checks'] and not result['canonical']
    first, second = [item['comparison'] for item in result['evidence']]
    assert first['status'] == 'INCONCLUSIVE' and second['status'] == 'PASS'
    assert 'Есть сомнения (авторский замысел).' in first['reasons']
    assert all(first[key]['total'] > 0 for key in ('reference_score', 'candidate_score'))


def test_frozen_resolved_model_version_is_allowed(monkeypatch):
    old,new,scope,context,routes=inputs()
    routes[0][0]['resolved_model']='model-a-2026'
    permit_test_identities(monkeypatch)
    def call(binding, connection, role, source, instructions, previous, config):
        return {'role':role,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':binding.get('resolved_model') or binding['model'],'transport':'test',
                'output':{},**runner._manifest(source,config)}
    monkeypatch.setattr(jobs,'call',call)
    monkeypatch.setattr(lqe_regression,'evaluate_pair',lambda *a,**k:{'status':'PASS'})
    result=runner.run(old,new,scope,context,routes,current=lambda s:True,prepare=lambda p:True,
                      capture=lambda p,r:True,finish=lambda p:True)
    assert result['evidence'][0]['record']['actual_model']=='model-a-2026'


@pytest.mark.parametrize('bad', ['google','same','stale','unreserved'])
def test_refuses_unsafe_input_before_call(monkeypatch, bad):
    old,new,scope,context,routes = inputs()
    if bad == 'google': routes[0][0]['provider'] = routes[0][1].provider = 'gemini'
    if bad == 'same': routes[1][0]['model'] = routes[0][0]['model']
    monkeypatch.setattr(jobs, 'call', lambda *a, **kw: pytest.fail('must not call model'))
    with pytest.raises(ValueError):
        runner.run(old,new,scope,context,routes,current=lambda s: bad != 'stale',
                   prepare=lambda p: bad != 'unreserved',capture=lambda p,r: True,finish=lambda p: True)


def test_unknown_outcome_keeps_reservation_open(monkeypatch):
    old,new,scope,context,routes = inputs(); plans=[]; completed=[]
    def unknown(*a, **kw): raise RuntimeError('unknown remote outcome')
    monkeypatch.setattr(jobs, 'call', unknown)
    with pytest.raises(RuntimeError):
        runner.run(old,new,scope,context,routes,current=lambda s: True,
                   prepare=lambda p: plans.append(p) or True,capture=lambda p,r: True,finish=lambda p: completed.append(p) or True)
    assert len(plans) == 1 and not completed


@pytest.mark.parametrize('bad', ['stale_after', 'wrong_request', 'test_transport', 'unverified_quotes'])
def test_post_call_failures_do_not_complete_or_reuse(monkeypatch, bad):
    old,new,scope,context,routes = inputs(); calls=[]; completed=[]; current_calls=[]
    if bad != 'test_transport': permit_test_identities(monkeypatch)
    def call(binding, connection, role, source, instructions, previous, config):
        calls.append(True)
        record = {'role':role, 'status':'succeeded', 'provider':binding['provider'], 'model':binding['model'],
                  'actual_model':binding['model'], 'transport':'test', 'output':{}, **runner._manifest(source, config)}
        if bad == 'wrong_request': record['source_hash'] = 'wrong'
        if bad == 'test_transport': record['transport'] = 'test'
        return record
    def current(source):
        current_calls.append(True)
        return not (bad == 'stale_after' and len(current_calls) > 1)
    monkeypatch.setattr(jobs, 'call', call)
    monkeypatch.setattr(lqe_regression, 'evaluate_pair', lambda *a, **k: {'status': 'INCONCLUSIVE' if bad == 'unverified_quotes' else 'PASS'})
    with pytest.raises(ValueError):
        runner.run(old,new,scope,context,routes,current=current,prepare=lambda p: True,capture=lambda p,r: True,
                   finish=lambda p: completed.append(p) or True)
    assert len(calls) == 1 and not completed
