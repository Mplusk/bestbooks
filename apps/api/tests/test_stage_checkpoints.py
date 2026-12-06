import hashlib
import json
from sqlalchemy import select
import pytest
from bookfactory import db, jobs, literature
from bookfactory.stage_checkpoints import StageAttemptPlan, StageAttemptDispatch, StageCheckpoint, StageReuseDecision, StageReuseIntent, StageReuseChainIntent, prepare_review_attempt, confirm_review_dispatch, finish_review_attempt, list_checkpoints
from test_private_workspace import site, login, P  # noqa: F401


def setup_run(site, monkeypatch):
    from bookfactory import stage_checkpoints
    monkeypatch.setattr(stage_checkpoints, 'REVIEW_CHECKPOINTS_AVAILABLE', True)
    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + '/projects', json={'title': 'Тест'}).json()['id']
    book = client.post(P + f'/projects/{project}/books', json={'title': 'Книга'}).json()['id']
    scene_data = client.post(P + f'/projects/{project}/books/{book}/scenes', json={'title': 'Сцена', 'text': 'Текст сцены.'}).json()
    scene, revision = scene_data['id'], scene_data['revision_id']
    source = {'project_id': project, 'scene_id': scene, 'scene_revision_id': revision, 'text': 'Текст сцены.', 'branch_id': None}
    routing = {'sequence': ['extractor', 'continuity_reviewer', 'style_reviewer'],
               'bindings': {'continuity_reviewer': {'provider': 'fixture', 'model': 'fixture', 'family': 'test', 'credential_generation': 1}}}
    with factory.begin() as s:
        run = jobs.Run(id=literature.uid(), project_id=project, scene_id=scene, kind='review', body_hash='x'*64,
                       status='running', stage=1, fence=4, source=source, routing=routing, steps=[])
        s.add(run)
        run_id = run.id
    monkeypatch.setattr(jobs, 'current_run_source', lambda _db, r: r.source)
    return factory, run_id, source


def prepared(site, monkeypatch):
    factory, run_id, source = setup_run(site, monkeypatch)
    binding = {'provider': 'fixture', 'model': 'fixture', 'family': 'test', 'credential_generation': 1}
    schema, prompt, payload = {'type': 'object'}, 'system', '{"query":"fixture"}'
    prepare_review_attempt(run_id, 4, 'continuity_reviewer', binding, payload, prompt, schema)
    confirm_review_dispatch(run_id, 4, payload, prompt, schema)
    record = {'role': 'continuity_reviewer', 'status': 'succeeded', 'output': {'findings': [], 'summary': 'ok'},
              'source_hash': hashlib.sha256(payload.encode()).hexdigest(),
              'prompt_sha256': hashlib.sha256(prompt.encode()).hexdigest(),
              'schema_sha256': hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest(),
              'transport': 'test', 'provider': 'fixture', 'model': 'fixture', 'actual_model': 'fixture'}
    return factory, run_id, source, record


def test_prepared_review_commits_with_validation_and_provenance(site, monkeypatch):
    factory, run_id, source, record = prepared(site, monkeypatch)
    with factory.begin() as s:
        run = s.get(jobs.Run, run_id)
        record['validation_id'] = literature.save_ai_review(s, run.project_id, run.scene_id, source['scene_revision_id'], record['role'], record['output'])
        run.steps = [dict(record)]
        assert finish_review_attempt(s, run, 4, record)
    with factory() as s:
        plan = s.scalar(select(StageAttemptPlan).where(StageAttemptPlan.run_id == run_id))
        cp = s.scalar(select(StageCheckpoint).where(StageCheckpoint.run_id == run_id))
        assert cp.commitment['plan_hash'] == plan.plan_hash
        assert cp.commitment['validation_id'] == record['validation_id']
        assert cp.commitment['transport'] == 'test' and not cp.commitment['reusable']
        assert s.get(literature.Validation, record['validation_id'])


def test_changed_request_rolls_back_validation_and_checkpoint(site, monkeypatch):
    factory, run_id, source, record = prepared(site, monkeypatch)
    validation_id = None
    with pytest.raises(ValueError):
        with factory.begin() as s:
            run = s.get(jobs.Run, run_id)
            validation_id = literature.save_ai_review(s, run.project_id, run.scene_id, source['scene_revision_id'], record['role'], record['output'])
            record['validation_id'] = validation_id
            record['source_hash'] = '0'*64
            run.steps = [dict(record)]
            finish_review_attempt(s, run, 4, record)
    with factory() as s:
        assert s.get(literature.Validation, validation_id) is None
        assert s.scalar(select(StageCheckpoint).where(StageCheckpoint.run_id == run_id)) is None
        assert s.scalar(select(StageAttemptPlan).where(StageAttemptPlan.run_id == run_id))


def test_prepare_rejects_lost_fence_without_plan(site, monkeypatch):
    factory, run_id, _ = setup_run(site, monkeypatch)
    with pytest.raises(ValueError):
        prepare_review_attempt(run_id, 3, 'continuity_reviewer', {'model': 'fixture'}, '{}', 'system', {})
    with factory() as s:
        assert s.scalar(select(StageAttemptPlan).where(StageAttemptPlan.run_id == run_id)) is None


def test_exact_payload_plan_is_saved_before_generate(site, monkeypatch):
    from types import SimpleNamespace
    from bookfactory.adapters import Result
    factory, run_id, source = setup_run(site, monkeypatch)
    observed = []
    class Transport:
        attempt_log = []
        def count_tokens(self, model, text):
            with factory() as s:
                assert s.scalar(select(StageAttemptPlan).where(StageAttemptPlan.run_id == run_id))
                assert not s.scalar(select(StageAttemptDispatch).where(StageAttemptDispatch.run_id == run_id))
            observed.append('count')
            return 1
        def generate(self, model, family, system, payload, limit, schema, stream=False):
            with factory() as s:
                plan = s.scalar(select(StageAttemptPlan).where(StageAttemptPlan.run_id == run_id))
                assert plan and plan.plan['request_hash'] == hashlib.sha256(payload.encode()).hexdigest()
                dispatched = s.scalar(select(StageAttemptDispatch).where(StageAttemptDispatch.run_id == run_id))
                assert dispatched and dispatched.plan_id == plan.id
                assert dispatched.dispatch['request_hash'] == hashlib.sha256(payload.encode()).hexdigest()
            observed.append('generate')
            return Result(json.dumps({'findings': [], 'summary': 'ok',
                                      'extraction_coverage': {'status':'PASS', 'reason':'ok'},
                                      'plan_compliance': {'status':'PASS', 'reason':'ok', 'quote':'Текст сцены.'}}),
                          model, 'fixture', {})
        def close(self): pass
    monkeypatch.setattr(jobs, 'adapter', lambda _connection: Transport())
    with factory() as s:
        run = s.get(jobs.Run, run_id)
        binding = run.routing['bindings']['continuity_reviewer']
        with jobs._review_checkpoint_scope(run, 4, 'continuity_reviewer', binding):
            record = jobs.call(binding, SimpleNamespace(provider='fixture'), 'continuity_reviewer', source, '', [])
    assert observed == ['count', 'generate']
    assert record['status'] == 'succeeded' and record['transport'] == 'test'


def test_changed_final_payload_never_reaches_generate(site, monkeypatch):
    from types import SimpleNamespace
    from bookfactory import stage_checkpoints
    factory, run_id, source = setup_run(site, monkeypatch)
    calls = []
    class Transport:
        attempt_log = []
        def count_tokens(self, *_): calls.append('count'); return 1
        def generate(self, *_args, **_kwargs): calls.append('generate'); raise AssertionError('must not send')
        def close(self): pass
    original = stage_checkpoints.confirm_review_dispatch
    monkeypatch.setattr(stage_checkpoints, 'confirm_review_dispatch',
                        lambda run, fence, payload, prompt, schema: original(run, fence, payload + 'changed', prompt, schema))
    monkeypatch.setattr(jobs, 'adapter', lambda _connection: Transport())
    with factory() as s:
        run = s.get(jobs.Run, run_id)
        binding = run.routing['bindings']['continuity_reviewer']
        with pytest.raises(ValueError, match='differs'):
            with jobs._review_checkpoint_scope(run, 4, 'continuity_reviewer', binding):
                jobs.call(binding, SimpleNamespace(provider='fixture'), 'continuity_reviewer', source, '', [])
    assert calls == ['count']
    with factory() as s:
        assert s.scalar(select(StageAttemptPlan).where(StageAttemptPlan.run_id == run_id))
        assert not s.scalar(select(StageAttemptDispatch).where(StageAttemptDispatch.run_id == run_id))


def test_unavailable_plan_blocks_count_and_closes_transport(site, monkeypatch):
    from types import SimpleNamespace
    from bookfactory import stage_checkpoints
    factory, run_id, source = setup_run(site, monkeypatch)
    calls = []
    class Transport:
        attempt_log = []
        def count_tokens(self, *_): calls.append('count'); return 1
        def generate(self, *_args, **_kwargs): calls.append('generate')
        def close(self): calls.append('close')
    def reject(*_args): raise ValueError('plan unavailable')
    monkeypatch.setattr(stage_checkpoints, 'prepare_review_attempt', reject)
    monkeypatch.setattr(jobs, 'adapter', lambda _connection: Transport())
    with factory() as s:
        run = s.get(jobs.Run, run_id)
        binding = run.routing['bindings']['continuity_reviewer']
        with pytest.raises(ValueError, match='plan unavailable'):
            with jobs._review_checkpoint_scope(run, 4, 'continuity_reviewer', binding):
                jobs.call(binding, SimpleNamespace(provider='fixture'), 'continuity_reviewer', source, '', [])
    assert calls == ['close']


@pytest.mark.parametrize('case', ['success', 'bad_checkpoint', 'unknown_outcome', 'lost_fence', 'changed_source', 'changed_predecessor', 'legacy_sequence'])
def test_worker_saves_review_and_checkpoint_together(site, monkeypatch, case):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from bookfactory import capabilities, permits, providers, voice_signals, stage_checkpoints
    from bookfactory.adapters import ProviderError, Result
    factory, run_id, source = setup_run(site, monkeypatch)
    observed = []
    class Transport:
        attempt_log = []
        def count_tokens(self, model, text): return 1
        def generate(self, model, family, system, payload, limit, schema, stream=False):
            with factory() as s:
                observed.append(bool(s.scalar(select(StageAttemptPlan).where(StageAttemptPlan.run_id == run_id))))
            if case == 'unknown_outcome': raise ProviderError('unknown_remote_outcome')
            if case in {'lost_fence', 'changed_source', 'changed_predecessor'}:
                with factory.begin() as s:
                    current = s.get(jobs.Run, run_id)
                    if case == 'lost_fence': current.fence += 1
                    elif case == 'changed_source': current.source = {**current.source, 'text': 'изменено'}
                    else: current.steps = [{'role': 'extractor', 'output': {'facts': ['changed']}}]
            body = {'findings': [], 'summary': 'ok', 'extraction_coverage': {'status':'PASS', 'reason':'ok'},
                    'plan_compliance': {'status':'PASS', 'reason':'ok', 'quote':'Текст сцены.'}}
            return Result(json.dumps(body), model, 'fixture', {})
        def close(self): pass
    connection = SimpleNamespace(provider='fixture', generation=1, id='fixture')
    monkeypatch.setattr(jobs, 'adapter', lambda _connection: Transport())
    monkeypatch.setattr(jobs, 'get_binding', lambda _db, _binding: (connection, None, 'test'))
    monkeypatch.setattr(providers, 'require_operation', lambda *args, **kwargs: None)
    monkeypatch.setattr(capabilities, 'observe', lambda *args, **kwargs: None)
    monkeypatch.setattr(jobs, 'heartbeat', lambda *args: nullcontext())
    monkeypatch.setattr(permits, 'permit', lambda *args: nullcontext())
    monkeypatch.setattr(voice_signals, 'frozen_reference_current', lambda *args: True)
    monkeypatch.setattr(voice_signals, 'previous_examples_current', lambda *args: True)
    if case == 'bad_checkpoint':
        def reject(*args): raise ValueError('invalid plan')
        monkeypatch.setattr(stage_checkpoints, 'finish_review_attempt', reject)
    with factory.begin() as s:
        run = s.get(jobs.Run, run_id)
        run.status = 'queued'
        run.routing = {**run.routing, 'preset': 'custom'}
        if case == 'legacy_sequence': run.routing = {k:v for k,v in run.routing.items() if k != 'sequence'}
    jobs.execute.run(run_id)
    with factory() as s:
        run = s.get(jobs.Run, run_id)
        cp = s.scalar(select(StageCheckpoint).where(StageCheckpoint.run_id == run_id))
        assert observed == [case != 'legacy_sequence'], (run.status, run.error, run.steps)
        if case == 'legacy_sequence':
            assert cp is None and run.stage == 2
            assert s.scalar(select(StageAttemptPlan).where(StageAttemptPlan.run_id == run_id)) is None
            return
        if case == 'unknown_outcome':
            assert cp is None and run.status == 'unknown_remote_outcome'
            assert s.scalar(select(StageAttemptPlan).where(StageAttemptPlan.run_id == run_id))
            assert s.scalar(select(StageAttemptDispatch).where(StageAttemptDispatch.run_id == run_id))
            return
        if case == 'lost_fence':
            assert cp is None and not run.steps
            return
        if case in {'changed_source', 'changed_predecessor'}:
            assert cp is None and run.status == 'paused_review'
            assert run.steps[-1]['status'] == 'checkpoint_invalid'
            return
        if case == 'bad_checkpoint':
            assert cp is None and run.status == 'paused_review'
            assert run.steps[-1]['status'] == 'checkpoint_invalid'
            assert 'validation_id' not in run.steps[-1]
            return
        assert cp is not None, (run.status, run.error, run.steps)
        assert cp.commitment['transport'] == 'test'
        assert s.get(literature.Validation, cp.commitment['validation_id'])
        assert run.stage == 2
        shown = list_checkpoints(run_id, s)
        assert shown['resume_enabled'] is False
        assert shown['checkpoints'][0]['transport'] == 'test'
        assert len(shown['checkpoints'][0]['content_key']) == 64
        assert shown['checkpoints'][0]['reusable'] is False
        assert shown['checkpoints'][0]['resume_candidate'] is False


@pytest.mark.parametrize('held', ['project', 'run'])
def test_prepare_fails_closed_when_project_or_run_is_locked_postgresql(site, monkeypatch, held):
    from threading import Event, Thread
    factory, run_id, source = setup_run(site, monkeypatch)
    if factory.kw['bind'].dialect.name != 'postgresql': pytest.skip('PostgreSQL locking required')
    started, finished = Event(), Event()
    errors = []
    def prepare():
        started.set()
        try: prepare_review_attempt(run_id, 4, 'continuity_reviewer', {'model':'fixture'}, '{}', 'system', {})
        except Exception as exc: errors.append(type(exc).__name__)
        finally: finished.set()
    with factory.begin() as s:
        if held == 'project':
            literature.project(s, source['project_id'], writable=True)
        else:
            jobs.locked(s, run_id)
        thread = Thread(target=prepare, daemon=True)
        thread.start()
        assert started.wait(3)
        assert finished.wait(5), 'prepare must not wait on a lock held by another transaction'
    thread.join(1)
    assert errors == ['ValueError']
    with factory() as s:
        assert s.scalar(select(StageAttemptPlan).where(StageAttemptPlan.run_id == run_id)) is None


def test_migration_upgrade_and_nonempty_downgrade(site, monkeypatch):
    import importlib.util
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    factory, run_id, source = setup_run(site, monkeypatch)
    path = Path(__file__).parents[1] / 'alembic' / 'versions' / '0058_stage_checkpoints.py'
    spec = importlib.util.spec_from_file_location('checkpoint_migration_test', path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    engine = factory.kw['bind']
    with engine.begin() as connection:
        StageReuseChainIntent.__table__.drop(connection)
        StageReuseDecision.__table__.drop(connection)
        StageReuseIntent.__table__.drop(connection)
        StageCheckpoint.__table__.drop(connection)
        StageAttemptDispatch.__table__.drop(connection)
        StageAttemptPlan.__table__.drop(connection)
        monkeypatch.setattr(module, 'op', Operations(MigrationContext.configure(connection)))
        module.upgrade()
    prepare_review_attempt(run_id, 4, 'continuity_reviewer', {'model':'fixture'}, '{}', 'system', {})
    if engine.dialect.name == 'postgresql':
        from sqlalchemy import text
        from sqlalchemy.exc import DBAPIError
        with pytest.raises(DBAPIError):
            with engine.begin() as connection:
                connection.execute(text("UPDATE stage_attempt_plans SET plan_hash = 'changed'"))
        with pytest.raises(DBAPIError):
            with engine.begin() as connection:
                connection.execute(text("DELETE FROM stage_attempt_plans"))
    with engine.begin() as connection:
        monkeypatch.setattr(module, 'op', Operations(MigrationContext.configure(connection)))
        with pytest.raises(RuntimeError, match='attempt evidence'):
            module.downgrade()


def test_empty_stage_evidence_migration_can_be_downgraded(site, monkeypatch):
    import importlib.util
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import inspect, text
    _, _, factory = site
    path = Path(__file__).parents[1] / 'alembic' / 'versions' / '0058_stage_checkpoints.py'
    spec = importlib.util.spec_from_file_location('checkpoint_empty_migration_test', path)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    engine = factory.kw['bind']
    with engine.begin() as connection:
        schema = connection.scalar(text('SELECT current_schema()')) if engine.dialect.name == 'postgresql' else None
        for model in (StageReuseChainIntent, StageReuseDecision, StageReuseIntent, StageCheckpoint, StageAttemptDispatch, StageAttemptPlan):
            model.__table__.drop(connection)
        monkeypatch.setattr(module, 'op', Operations(MigrationContext.configure(connection)))
        module.upgrade()
        module.downgrade()
        assert 'stage_attempt_plans' not in inspect(connection).get_table_names(schema=schema)
