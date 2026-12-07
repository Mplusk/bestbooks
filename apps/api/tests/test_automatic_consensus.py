"""Synthetic transports are marked test; no providers are called."""
from types import SimpleNamespace as NS

import pytest
from fastapi import HTTPException

from bookfactory import automatic_consensus as gate, literature, portable_story_event
from bookfactory.fact_span_coverage import METHOD
from bookfactory.batch_disclosure import BatchDisclosureTask
from bookfactory.specialist_source_guard import SpecialistSourceFence


class Result:
    def __init__(self, rows): self.rows = rows
    def all(self): return self.rows


def test_opt_in_requires_postgresql_and_explicit_flag(monkeypatch):
    db=lambda name:NS(get_bind=lambda:NS(dialect=NS(name=name)))
    monkeypatch.setattr(gate,'AUTO_CONSENSUS_PROMOTION_AVAILABLE',False)
    assert not gate.enabled(db('postgresql'))
    monkeypatch.setattr(gate,'AUTO_CONSENSUS_PROMOTION_AVAILABLE',True)
    assert not gate.enabled(db('sqlite'))
    assert gate.enabled(db('postgresql'))


class FakeDB:
    def __init__(self, run, revision):
        self.run, self.revision, self.accepted = run, revision, []
        self.scene = NS(project_id='p', book_id='book', accepted_revision_id=None)
    def scalars(self, statement):
        from bookfactory.chapter_audit_ledger import ChapterAuditEvidence
        entity = statement.column_descriptions[0]['entity']
        return Result(self.accepted if entity is literature.Fact else
                      getattr(self, 'ledger_rows', []) if entity is ChapterAuditEvidence else [self.run])
    def get(self, cls, key):
        if cls is literature.Scene: return self.scene
        if cls is literature.Revision: return self.revision
        raise AssertionError(cls)


@pytest.fixture
def scenario(monkeypatch):
    # Exercise the isolated checks without enabling production promotion.
    monkeypatch.setattr(gate, 'AUTO_CONSENSUS_PROMOTION_AVAILABLE', True)
    monkeypatch.setattr(gate, 'enabled', lambda _: gate.AUTO_CONSENSUS_PROMOTION_AVAILABLE)
    from bookfactory import qualification
    monkeypatch.setattr(qualification, 'qualifies_for_automatic_acceptance', lambda *_: True)
    audit_provenance = gate._audit_provenance
    monkeypatch.setattr(gate, '_audit_provenance', lambda *_: None)
    fact = NS(id='f', predicate='story_event', modality='narrated_observation', holder=None,
              basis_event_id=None, source_revision_id='v', status='proposal')
    revision = NS(id='v', scene_id='s', text='Тим нашёл письмо.')
    coverage = {'story_events': [{'fact_id': 'f'}], 'story_event_run_id': 'run',
                'extraction_span_coverage': {}, 'not_run': [], 'blocked_facts': [],
                'triage': {'version': 'triage-v1', 'hard_blockers': [], 'soft_warnings': []}}
    report = NS(id='report', scene_id='s', coverage=coverage, issues=[])
    source = {'project_id': 'p', 'scene_id': 's', 'scene_revision_id': 'v',
              'branch_id': 'b', 'text': revision.text}
    bindings, steps = {}, []
    for role, provider, model in [('extractor', 'ollama', 'a'),
                                  ('continuity_reviewer', 'deepseek', 'b'),
                                  ('style_reviewer', 'openai', 'c')]:
        bindings[role] = {'provider': provider, 'model': model}
        steps.append({'role': role, 'status': 'succeeded', 'provider': provider, 'model': model,
                      'actual_model': model, 'transport': 'test'})
    final = {'role': 'final_validate', 'status': 'PASS', 'output': {'id': report.id,
        'status': 'PASS', 'scene_id': 's', 'revision_id': 'v', 'issues': [], 'coverage': coverage}}
    run = NS(id='run', status='succeeded', error=None, routing={'bindings': bindings, 'extraction_span_method': METHOD,
             'triage_method': 'triage-v1'},
             source=source, steps=steps + [final])
    bundle = {'run_id': 'run', 'report_id': 'report', 'source': source, 'routing': run.routing,
              'steps': run.steps, 'authors': []}
    monkeypatch.setattr(portable_story_event, 'capture', lambda *args: bundle)
    db = FakeDB(run, revision)
    audit = NS(binding={'provider': 'openai'}, verification_binding={'provider': 'deepseek'})
    def check():
        return gate.require_consensus(db, 'p', 'b', audit, ['s'], {'s': 'v'}, {'s': report},
                                      {'s': [fact]}, {'s': []}, lambda f: f.id)
    return NS(db=db, fact=fact, revision=revision, report=report, source=source, bundle=bundle,
              run=run, audit=audit, check=check, audit_provenance=audit_provenance)


def test_real_gate_rejects_test_transport(scenario):
    with pytest.raises(HTTPException, match='транспорт'):
        scenario.check()


def test_simulated_positive_only_bypasses_provider_identity(scenario, monkeypatch):
    # Test-only capture and identity bypass do not attest provider calls.
    monkeypatch.setattr(gate, '_provider_call', lambda *args: None)
    assert scenario.check() is None
    assert scenario.fact.status == 'proposal'


def test_positive_guard_checks_test_labelled_audit_ledger_and_fact_bundle(scenario, monkeypatch):
    """Synthetic records; override only transport policy and fixture's evidence capture."""
    import json
    from bookfactory import chapter_audits, chapter_audit_ledger
    manifest={'project_id':'p','scenes':[]}; mh=literature.manifest_hash(manifest)
    binding=[{'provider':'ollama','model':'a'},{'provider':'deepseek','model':'b'}]
    body={'summary':'synthetic','findings':[],'intention_coverage':[],**{
        name:{'status':'PASS','reason':'synthetic'} for name in chapter_audits.DIMENSIONS}}
    rows=[]; reports=[]
    for fence,phase in ((1,'primary'),(2,'verification')):
        route=binding[fence-1]
        plan={'version':1,'audit_id':'audit','project_id':'p','fence':fence,'phase':phase,
              'manifest':manifest,'binding':route,'transport':'test'}
        plan_row=NS(id='plan'+str(fence),project_id='p',fence=fence,kind='plan',
                    evidence=plan,evidence_sha256=literature.manifest_hash(plan))
        receipt={'version':1,'plan_id':plan_row.id,'plan_sha256':plan_row.evidence_sha256,
                 'transport':'test','actual_model':route['model'],'response_id':'synthetic',
                 'response_text':json.dumps(body)}
        rows.extend([plan_row,NS(id='receipt'+str(fence),project_id='p',fence=fence,kind='receipt',
                    evidence=receipt,evidence_sha256=literature.manifest_hash(receipt))])
        reports.append({**body,'ledger_fence':fence,'provider':route['provider'],
            'actual_provider':route['provider'],'model':route['model'],'requested_model':route['model'],
            'actual_model':route['model'],'response_id':'synthetic','transport':'test',
            'binding_sha256':literature.manifest_hash(route),'source_manifest_sha256':mh})
    scenario.db.ledger_rows=rows
    scenario.audit.id='audit'; scenario.audit.project_id='p'; scenario.audit.manifest=manifest
    scenario.audit.manifest_sha256=mh; scenario.audit.binding=binding[0]
    scenario.audit.verification_binding=binding[1]
    scenario.audit.primary_report=reports[0]; scenario.audit.verification_report=reports[1]
    monkeypatch.setattr(gate,'_audit_provenance',scenario.audit_provenance)
    # Real guard rejects test transport before any application.
    with pytest.raises(HTTPException): scenario.check()
    # The only identity bypass below accepts test labels; no provider call occurred.
    monkeypatch.setattr(chapter_audit_ledger,'provider_transport',lambda value:value=='test')
    assert scenario.check() is None
    assert scenario.fact.status=='proposal'
    reports[1]['summary']='tampered'
    with pytest.raises(HTTPException,match='журнал'): scenario.check()
    assert scenario.fact.status=='proposal'


@pytest.mark.parametrize('change', ['google', 'audit_google', 'intent', 'already_accepted',
                                    'wrong_version', 'missing_coverage', 'warning', 'archive'])
def test_ambiguity_stops_before_changing_canon(scenario, monkeypatch, change):
    monkeypatch.setattr(gate, '_provider_call', lambda *args: None)
    if change == 'google': scenario.run.steps[0]['provider'] = 'google'
    if change == 'audit_google': scenario.audit.verification_binding['provider'] = 'gemini'
    if change == 'intent': scenario.fact.modality = 'intention'
    if change == 'already_accepted':
        scenario.db.scene.accepted_revision_id = 'old'
        scenario.db.accepted.append(NS(id='accepted', source_revision_id='old', status='accepted'))
    if change == 'wrong_version': scenario.source['scene_revision_id'] = 'other'
    if change == 'missing_coverage': scenario.run.routing.pop('extraction_span_method')
    if change == 'warning': scenario.report.issues.append({'severity': 'minor'})
    if change == 'archive': scenario.report.coverage['archived_story_event_bundle'] = {'inert': True}
    with pytest.raises(HTTPException): scenario.check()
    assert scenario.fact.status == 'proposal'
    assert all(f.status == 'accepted' for f in scenario.db.accepted)


def test_bad_quote_or_missing_archive_proof_stops(scenario, monkeypatch):
    monkeypatch.setattr(gate, '_provider_call', lambda *args: None)
    def reject(*args): raise ValueError('invalid quote or missing portable evidence')
    monkeypatch.setattr(portable_story_event, 'capture', reject)
    with pytest.raises(HTTPException, match='доказательства'):
        scenario.check()
    assert scenario.fact.status == 'proposal'


def test_model_identity_checks_exact_real_route():
    routing = {'bindings': {'extractor': {'provider': 'ollama', 'model': 'glm'}}}
    step = {'role': 'extractor', 'status': 'succeeded', 'provider': 'ollama',
            'model': 'glm', 'actual_model': 'other', 'transport': 'test'}
    with pytest.raises(HTTPException): gate._provider_call(routing, step, 'extractor')
    step['actual_model'] = 'glm'
    with pytest.raises(HTTPException): gate._provider_call(routing, step, 'extractor')


def test_promotion_is_disabled_before_any_mutation(scenario, monkeypatch):
    monkeypatch.setattr(gate, 'AUTO_CONSENSUS_PROMOTION_AVAILABLE', False)
    with pytest.raises(HTTPException, match='выключено'):
        scenario.check()
    assert scenario.fact.status == 'proposal'


def test_audit_provenance_rejects_missing_and_test_transport():
    binding = {'provider': 'openai', 'model': 'model-a'}
    second = {'provider': 'deepseek', 'model': 'model-b'}
    report = {'provider': 'openai', 'model': 'model-a', 'actual_model': 'model-a', 'transport': 'test'}
    audit = NS(binding=binding, verification_binding=second, primary_report=report,
               verification_report={'provider': 'deepseek', 'model': 'model-b',
                                    'actual_model': 'model-b', 'transport': 'test'})
    with pytest.raises(HTTPException, match='транспорт'):
        gate._audit_provenance(audit,None)
    del report['transport']
    with pytest.raises(HTTPException, match='транспорт'):
        gate._audit_provenance(audit,None)


@pytest.mark.parametrize('which', ['primary', 'verifier', 'fallback'])
def test_automatic_audit_rejects_google_before_dispatch(which):
    primary = {'provider': 'openai', 'model': 'a'}
    verifier = {'provider': 'deepseek', 'model': 'b'}
    if which == 'primary': primary['provider'] = 'gemini'
    if which == 'verifier': verifier['provider'] = 'google'
    if which == 'fallback': primary['fallbacks'] = [{'provider': 'gemini', 'model': 'c'}]
    with pytest.raises(HTTPException, match='маршрут'):
        gate.require_audit_routes(NS(binding=primary, verification_binding=verifier))


def test_old_queued_automatic_audit_does_not_dispatch(monkeypatch):
    from bookfactory import chapter_audits
    monkeypatch.setattr(gate, 'AUTO_CONSENSUS_PROMOTION_AVAILABLE', False)
    row = NS(id='audit', project_id='p', status='queued', audit_phase='primary')
    class ClaimDB:
        def get_bind(self): return NS(dialect=NS(name='sqlite'))
        def scalar(self, query):
            col=query.column_descriptions[0]
            if col['entity'] in (BatchDisclosureTask, SpecialistSourceFence): return None
            return row.project_id if col['name']=='project_id' else NS(status='active') if col['entity'] is literature.Project else row
        def get(self, cls, key): return NS(status='active', restored_unverified=False)
        def scalars(self, query):
            return Result([NS(id='campaign', config_snapshot={'campaign_workflow_mode': 'semi_auto',
                           'policies': {'values': {'mode': 'autopilot'}}})])
    assert chapter_audits.claim(ClaimDB(), 'audit') is None
    assert row.status == 'paused_stale'
    assert 'архив' in row.error


def test_restored_unverified_project_blocks_audit_creation(monkeypatch):
    from bookfactory import campaigns, providers
    campaign = NS(project_id='p', chapter_id='ch', branch_id='b', audit_id=None,
                  config_snapshot={'campaign_workflow_mode': 'semi_auto',
                                   'policies': {'values': {'mode': 'autopilot'}}},
                  status='running', reason=None)
    monkeypatch.setattr(campaigns, 'project', lambda *_: NS(restored_unverified=True))
    monkeypatch.setattr(campaigns, 'qualified_runs', lambda *_: pytest.fail('must stop before preparing audit'))
    monkeypatch.setattr(gate, 'AUTO_CONSENSUS_PROMOTION_AVAILABLE', True)
    monkeypatch.setattr(gate, 'enabled', lambda _: True)
    monkeypatch.setattr(providers, 'lock_model_configuration', lambda _: None)
    campaigns.begin_branch_audit(None, campaign)
    assert campaign.status == 'needs_audit' and campaign.audit_id is None
    assert 'Восстановленный' in campaign.reason


def test_restored_unverified_project_blocks_claim(monkeypatch):
    from bookfactory import chapter_audits
    row = NS(id='audit', project_id='p', status='queued', audit_phase='primary')
    class ClaimDB:
        def get_bind(self): return NS(dialect=NS(name='sqlite'))
        def scalar(self, query):
            col=query.column_descriptions[0]
            if col['entity'] in (BatchDisclosureTask, SpecialistSourceFence): return None
            return row.project_id if col['name']=='project_id' else NS(status='active') if col['entity'] is literature.Project else row
        def get(self, cls, key): return NS(status='active', restored_unverified=True)
        def scalars(self, query):
            return Result([NS(id='campaign', config_snapshot={'campaign_workflow_mode': 'semi_auto',
                           'policies': {'values': {'mode': 'autopilot'}}})])
    monkeypatch.setattr(gate, 'AUTO_CONSENSUS_PROMOTION_AVAILABLE', True)
    assert chapter_audits.claim(ClaimDB(), 'audit') is None
    assert row.status == 'paused_stale' and 'проект' in row.error


def test_restored_unverified_project_blocks_running_audit_before_delivery(monkeypatch):
    import time
    from bookfactory import chapter_audits, campaigns
    from bookfactory.adapters import ProviderError
    binding = {'provider': 'openai', 'model': 'a'}
    audit = NS(id='audit', project_id='p', status='running', fence=1,
               lease=int(time.time()) + 100, manifest={}, audit_phase='primary', binding=binding,
               verification_binding={'provider': 'deepseek', 'model': 'b'})
    campaign = NS(project_id='p', audit_id='audit', status='auditing',
                  config_snapshot={'campaign_workflow_mode': 'semi_auto',
                                   'policies': {'values': {'mode': 'autopilot'}}})
    class DB:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def get_bind(self): return NS(dialect=NS(name='sqlite'))
        def scalar(self, query):
            if query.column_descriptions[0]['entity'] in (BatchDisclosureTask, SpecialistSourceFence): return None
            return NS(status='active', restored_unverified=True)
        def get(self, cls, key):
            if cls is chapter_audits.ChapterAudit: return audit
            if cls is campaigns.Campaign: return campaign
            if cls is literature.Project: return NS(status='active', restored_unverified=True)
            raise AssertionError(cls)
    monkeypatch.setattr(gate, 'AUTO_CONSENSUS_PROMOTION_AVAILABLE', True)
    monkeypatch.setattr(chapter_audits, 'SessionLocal', lambda: DB())
    work = {'id': 'audit', 'automatic_campaign_id': 'campaign', 'fence': 1,
            'manifest': {}, 'binding': binding}
    with pytest.raises(ProviderError, match='остановлен'):
        chapter_audits.require_automatic_dispatch(work)
    assert audit.status == 'running' and audit.fence == 1


def test_guided_audit_remains_manual_and_unknown_policy_fails_closed():
    from bookfactory.chapter_audits import automatic_campaign_config
    assert not automatic_campaign_config({'campaign_workflow_mode': 'guided'})
    assert not automatic_campaign_config({'policies': {'values': {'mode': 'manual'}}})
    assert automatic_campaign_config({'policies': {'values': {'mode': 'autopilot'}}})
    with pytest.raises(HTTPException, match='режим'):
        automatic_campaign_config({})
    with pytest.raises(HTTPException, match='режим'):
        automatic_campaign_config({'campaign_workflow_mode': 'semi_auto', 'policies': []})


def test_linked_guided_audit_still_claims_without_network(monkeypatch):
    from bookfactory import chapter_audits, independent_audits
    binding = {'provider': 'openai', 'model': 'a', 'family': 'responses', 'credential_generation': 1}
    row = NS(id='audit', project_id='p', chapter_id='ch', status='queued', audit_phase='primary',
             manifest={}, manifest_sha256=literature.manifest_hash({}), binding=binding,
             verification_binding={'provider': 'deepseek', 'model': 'b'}, fence=0, report=None)
    class ClaimDB:
        def get_bind(self): return NS(dialect=NS(name='sqlite'))
        def scalar(self, query):
            col=query.column_descriptions[0]
            if col['entity'] in (BatchDisclosureTask, SpecialistSourceFence): return None
            return row.project_id if col['name']=='project_id' else NS(status='active') if col['entity'] is literature.Project else row
        def scalars(self, query):
            return Result([NS(id='campaign', config_snapshot={'campaign_workflow_mode': 'guided'})])
        def flush(self): pass
    monkeypatch.setattr(chapter_audits.lqe_chapters, 'current_manifest', lambda *_: {})
    monkeypatch.setattr(chapter_audits, 'get_binding', lambda *_: (NS(provider='openai', generation=1), None, 'responses'))
    monkeypatch.setattr(chapter_audits, 'chapter', lambda *_: NS(book_id='book'))
    monkeypatch.setattr(independent_audits, 'current', lambda *_: True)
    result = chapter_audits.claim(ClaimDB(), 'audit')
    assert result['automatic_campaign_id'] is None
    assert row.status == 'running'


def test_automatic_audit_rechecks_gate_between_count_and_generate(monkeypatch):
    import time
    from contextlib import nullcontext
    from bookfactory import chapter_audits, campaigns, permits

    binding = {'provider': 'openai', 'model': 'a', 'family': 'responses'}
    work = {'id': 'audit', 'fence': 1, 'automatic_campaign_id': 'campaign',
            'binding': binding, 'manifest': {'kind': 'branch'}, 'segments': None,
            'retry_instruction': ''}
    audit = NS(id='audit', project_id='p', status='running', fence=1,
               lease=int(time.time()) + 100, manifest=work['manifest'],
               audit_phase='primary', binding=binding,
               verification_binding={'provider': 'deepseek', 'model': 'b'})
    campaign = NS(project_id='p', audit_id='audit', status='auditing',
                  config_snapshot={'campaign_workflow_mode': 'semi_auto',
                                   'policies': {'values': {'mode': 'autopilot'}}})
    class DB:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def get_bind(self): return NS(dialect=NS(name='sqlite'))
        def scalar(self, query):
            if query.column_descriptions[0]['entity'] in (BatchDisclosureTask, SpecialistSourceFence): return None
            return NS(status='active', restored_unverified=False)
        def get(self, cls, key):
            if cls is chapter_audits.ChapterAudit: return audit
            if cls is campaigns.Campaign: return campaign
            if cls is literature.Project: return NS(status='active', restored_unverified=False)
            raise AssertionError(cls)
    class Factory:
        def __call__(self): return DB()
        def begin(self): return DB()
    calls = []
    class Adapter:
        def count_tokens(self, *args):
            calls.append('count')
            monkeypatch.setattr(gate, 'AUTO_CONSENSUS_PROMOTION_AVAILABLE', False)
            return 10
        def generate(self, *args):
            calls.append('generate')
            raise AssertionError('must not dispatch')
        def close(self): pass
    completed = []
    monkeypatch.setattr(gate, 'AUTO_CONSENSUS_PROMOTION_AVAILABLE', True)
    monkeypatch.setattr(chapter_audits, 'SessionLocal', Factory())
    monkeypatch.setattr(gate, 'enabled', lambda _: gate.AUTO_CONSENSUS_PROMOTION_AVAILABLE)
    monkeypatch.setattr(chapter_audits, 'require_automatic_source', lambda *_: None)
    monkeypatch.setattr(chapter_audits.chapter_audit_ledger, 'reserve', lambda *_, **_kw: 'synthetic-plan')
    monkeypatch.setattr(chapter_audits, 'claim', lambda *_: work)
    monkeypatch.setattr(chapter_audits, 'get_binding', lambda *_: (
        NS(provider='openai'), NS(input_limit=64000, output_limit=8000), 'responses'))
    monkeypatch.setattr(chapter_audits, 'adapter', lambda *_: Adapter())
    monkeypatch.setattr(chapter_audits, 'heartbeat', lambda *_: nullcontext())
    monkeypatch.setattr(permits, 'permit', lambda: nullcontext())
    monkeypatch.setattr(chapter_audits, 'complete', lambda *args, **kwargs: completed.append(args))
    chapter_audits.audit_chapter.run('audit')
    assert calls == ['count']
    assert completed and 'остановлен' in completed[0][-1]


@pytest.mark.parametrize('automatic', [True, False])
def test_rate_limit_does_not_repeat_automatic_audit(automatic, monkeypatch):
    import time
    from contextlib import nullcontext
    from bookfactory import chapter_audits, campaigns, permits, adapters

    binding = {'provider': 'openai', 'model': 'a', 'family': 'responses'}
    work = {'id': 'audit', 'fence': 1, 'automatic_campaign_id': 'campaign' if automatic else None,
            'binding': binding, 'manifest': {'kind': 'branch'}, 'segments': None,
            'retry_instruction': ''}
    audit = NS(id='audit', project_id='p', status='running', fence=1,
               lease=int(time.time()) + 100, manifest=work['manifest'],
               audit_phase='primary', binding=binding,
               verification_binding={'provider': 'deepseek', 'model': 'b'})
    campaign = NS(project_id='p', audit_id='audit', status='auditing',
                  config_snapshot={'campaign_workflow_mode': 'semi_auto',
                                   'policies': {'values': {'mode': 'autopilot'}}})
    class DB:
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def get_bind(self): return NS(dialect=NS(name='sqlite'))
        def scalar(self, query):
            if query.column_descriptions[0]['entity'] in (BatchDisclosureTask, SpecialistSourceFence): return None
            return NS(status='active', restored_unverified=False)
        def get(self, cls, key):
            if cls is chapter_audits.ChapterAudit: return audit
            if cls is campaigns.Campaign: return campaign
            if cls is literature.Project: return NS(status='active', restored_unverified=False)
            raise AssertionError(cls)
    class Factory:
        def __call__(self): return DB()
        def begin(self): return DB()
    calls = []
    class RateLimit(Exception):
        status_code = 429
    class Adapter:
        def count_tokens(self, *args): return 10
        def generate(self, *args):
            def send():
                calls.append(gate.AUTO_CONSENSUS_PROMOTION_AVAILABLE)
                if len(calls) == 1:
                    monkeypatch.setattr(gate, 'AUTO_CONSENSUS_PROMOTION_AVAILABLE', False)
                    raise RateLimit()
                return NS(text='{}', model='a', response_id='synthetic')
            return adapters.request_hop(self, send, 'synthetic')
        def close(self): pass
    api = Adapter()
    completed = []
    monkeypatch.setattr(gate, 'AUTO_CONSENSUS_PROMOTION_AVAILABLE', True)
    monkeypatch.setattr(chapter_audits, 'SessionLocal', Factory())
    monkeypatch.setattr(gate, 'enabled', lambda _: gate.AUTO_CONSENSUS_PROMOTION_AVAILABLE)
    monkeypatch.setattr(chapter_audits, 'require_automatic_source', lambda *_: None)
    monkeypatch.setattr(chapter_audits, 'claim', lambda *_: work)
    monkeypatch.setattr(chapter_audits.chapter_audit_ledger, 'reserve', lambda *_, **_kw: 'synthetic-plan')
    monkeypatch.setattr(chapter_audits, 'get_binding', lambda *_: (
        NS(provider='openai'), NS(input_limit=64000, output_limit=8000), 'responses'))
    monkeypatch.setattr(chapter_audits, 'adapter', lambda *_: api)
    monkeypatch.setattr(chapter_audits, 'heartbeat', lambda *_: nullcontext())
    monkeypatch.setattr(permits, 'permit', lambda: nullcontext())
    monkeypatch.setattr(adapters.time, 'sleep', lambda *_: None)
    monkeypatch.setattr(chapter_audits, 'complete', lambda *args, **kwargs: completed.append(args))
    chapter_audits.audit_chapter.run('audit')
    assert calls == ([True] if automatic else [True, False])
    assert getattr(api, 'network_attempts', None) == (1 if automatic else None)
    assert completed
