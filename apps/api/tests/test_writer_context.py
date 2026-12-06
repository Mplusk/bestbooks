"""Writer context is scoped, immutable and never displaces canon."""

import copy
import json
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

from bookfactory import jobs, literature, semantic, writer_context
from bookfactory.adapters import Result
from bookfactory.branches import BranchHead, CanonCommit, main_branch


@pytest.fixture
def prepared(isolated_engine):
    with Session(isolated_engine) as db:
        project = literature.create_project(literature.ProjectCreate(title="Книга"), db)["id"]
        book = literature.create_book(project, literature.BookCreate(title="Книга"), db)["id"]
        old = literature.create_scene(project, book, literature.SceneCreate(title="Раньше", text="Тим увидел мост.", order=1), db)
        new = literature.create_scene(project, book, literature.SceneCreate(title="Новая", text="", order=2), db)
        tim = semantic.Entity(id=literature.uid(), project_id=project, name="Тим", kind="character", aliases=[])
        secret = semantic.Entity(id=literature.uid(), project_id=project, name="Тайна", kind="secret", aliases=[])
        thread = semantic.Entity(id=literature.uid(), project_id=project, name="Загадка", kind="thread", aliases=[])
        plan = literature.PlanningDocument(id=literature.uid(), project_id=project, kind="plan", title="План",
            content="Тим ищет мост. Тайна.", sha256=literature.digest("Тим ищет мост. Тайна."), approved_at=literature.now())
        db.add_all([tim, secret, thread, plan])
        db.flush()
        db.add_all([
            semantic.SceneScope(project_id=project, scene_id=old['id'], at=1, reading_order=1, layer='reality', pov_id=tim.id),
            semantic.SceneScope(project_id=project, scene_id=new['id'], at=2, reading_order=2, layer='reality', pov_id=tim.id, plan_id=plan.id),
            semantic.WorldEvent(id=literature.uid(), project_id=project, entity_id=thread.id, predicate='opened',
                value='Открыта', at=1, reading_order=1, layer='reality', source='Сцена'),
        ])
        branch = main_branch(db, project)
        db.flush()
        old_scene = db.get(literature.Scene, old['id'])
        old_scene.accepted_revision_id = old['revision_id']
        head = db.get(BranchHead, (branch.id, old['id']))
        head.accepted_revision_id = old['revision_id']
        fact = literature.Fact(id=literature.uid(), project_id=project, subject='Тим', predicate='story_event',
            value='увидел мост', source_type='model_extraction', status='accepted', source_revision_id=old['revision_id'])
        report = literature.Validation(id=literature.uid(), project_id=project, scene_id=old['id'], revision_id=old['revision_id'],
                                       status='PASS', coverage={'kind': 'final_validation'}, issues=[])
        commit = CanonCommit(id=literature.uid(), project_id=project, branch_id=branch.id, scene_id=old['id'],
            revision_id=old['revision_id'], validation_id=report.id, parent_id=None, fact_ids=[fact.id],
            snapshot={old['id']: {'accepted_revision_id': old['revision_id'], 'draft_revision_id': old['revision_id']}})
        db.add_all([fact, report])
        db.flush()
        db.add(commit)
        db.flush()
        branch.canon_head_id = commit.id
        db.commit()
        source = jobs.scene_context(db, project, new['id'])
        yield db, project, old, new, tim.id, thread.id, source


def test_context_uses_confirmed_visible_facts_and_does_not_disclose_prior_prose(prepared):
    db, project, old, new, tim, thread, source = prepared
    result = writer_context.build(db, project, new['id'], None, source)
    assert result['active_entities'] == [{'id': tim, 'name': 'Тим', 'kind': 'character'}]
    assert result['previous_scene']['revision_id'] == old['revision_id']
    assert result['previous_scene']['fact_ids'] == [fact['id'] for fact in source['canon']]
    assert result['prior_scene_summaries'][0]['not_a_complete_summary']
    assert result['open_storylines'][0]['entity_id'] == thread
    assert 'Тайна' not in json.dumps(result, ensure_ascii=False)
    assert old['text'] not in json.dumps(result, ensure_ascii=False)


def test_changed_time_pov_or_unverified_acceptance_removes_context(prepared):
    db, project, old, new, _, _, source = prepared
    frame = db.get(semantic.SceneScope, old['id'])
    frame.pov_id = None
    db.flush()
    result = writer_context.build(db, project, new['id'], None, source)
    assert result['previous_scene'] is None and not result['prior_scene_summaries']
    assert result['limitations']
    frame.pov_id = source['world']['frame']['pov_id']
    db.get(literature.Scene, old['id']).accepted_revision_id = None
    db.flush()
    assert writer_context.build(db, project, new['id'], None, source)['previous_scene'] is None


def test_changed_plan_or_ambiguous_order_fail_closed(prepared):
    db, project, old, new, _, _, source = prepared
    bad = copy.deepcopy(source)
    bad['plan']['content'] += ' подмена'
    with pytest.raises(ValueError):
        writer_context.build(db, project, new['id'], None, bad)
    db.get(literature.Scene, old['id']).order = db.get(literature.Scene, new['id']).order
    db.flush()
    result = writer_context.build(db, project, new['id'], None, source)
    assert result['previous_scene'] is None and result['limitations']


def test_restored_unverified_context_is_never_promoted(prepared):
    db, project, _, new, _, _, source = prepared
    db.get(literature.Project, project).restored_unverified = True
    db.flush()
    result = writer_context.build(db, project, new['id'], None, source)
    assert not result['active_entities'] and not result['open_storylines']
    assert result['previous_scene'] is None and result['limitations']


@pytest.mark.parametrize('change_time', ['before', 'during'])
def test_job_freezes_context_and_stops_if_previous_acceptance_changes(prepared, monkeypatch, change_time):
    from contextlib import nullcontext
    from sqlalchemy.orm import sessionmaker
    from bookfactory import providers
    db, project, old, new, _, _, _ = prepared
    style = literature.PlanningDocument(id=literature.uid(), project_id=project, kind='style', title='Стиль',
        content='Живой текст', sha256=literature.digest('Живой текст'), approved_at=literature.now())
    connection = providers.Connection(id=literature.uid(), provider='openai', name='Тест', generation=1)
    db.add_all([style, connection])
    db.flush()
    names = ['writer', 'extractor', 'continuity', 'style']
    for model in names:
        db.add(providers.Catalog(connection_id=connection.id, model=model, name=model, raw={}, methods=[], probes={
            'responses/structured': {'result': 'supported', 'generation': 1},
            'responses/text': {'result': 'supported', 'generation': 1},
            'responses/stream': {'result': 'supported', 'generation': 1},
            'resolved/responses': model}))
    db.add(providers.Profile(scope=project, preset='custom', bindings={
        role: {'connection_id': connection.id, 'model': model}
        for role, model in [('writer', 'writer'), ('extractor', 'extractor'),
                            ('continuity_reviewer', 'continuity'), ('style_reviewer', 'style')]}))
    db.commit()
    run = jobs.start(db, jobs.TaskInput(project_id=project, scene_id=new['id'], kind='write'))
    assert run.routing['writer_context']['previous_scene']['revision_id'] == old['revision_id']
    assert run.routing['writer_context_sha256'] == literature.manifest_hash(run.routing['writer_context'])
    run_id = run.id
    # A prior acceptance proof change does not alter visible_facts, but must
    # invalidate the separately frozen optional writer context.
    commit = db.get(CanonCommit, main_branch(db, project).canon_head_id)
    report_id = commit.validation_id
    factory = sessionmaker(db.bind, expire_on_commit=False)
    if change_time == 'before':
        db.get(literature.Validation, report_id).status = 'FAIL'
        db.commit()
        monkeypatch.setattr(jobs, 'adapter', lambda *_: pytest.fail('A stale context must not call a model'))
    else:
        class FakeWriter:
            def count_tokens(self, *_): return 100
            def generate(self, *_args, **_kwargs):
                with factory.begin() as changed:
                    changed.get(literature.Validation, report_id).status = 'FAIL'
                return Result('Тестовый текст.', 'writer', 'fixture')
            def close(self): pass
        monkeypatch.setattr(jobs, 'adapter', lambda *_: FakeWriter())
        from bookfactory import permits
        monkeypatch.setattr(jobs, 'heartbeat', lambda *_: nullcontext())
        monkeypatch.setattr(permits, 'permit', lambda *_: nullcontext())
    monkeypatch.setattr(jobs, 'SessionLocal', factory)
    jobs.execute.run(run_id)
    db.expire_all()
    paused = db.get(jobs.Run, run_id)
    assert paused.status == 'paused_stale'
    if change_time == 'before':
        assert 'Контекст' in paused.error
    else:
        assert db.get(literature.Scene, new['id']).revision_id == new['revision_id']


@pytest.mark.parametrize('context_size,expected', [(20, True), (2000, False)])
def test_writer_overflow_drops_only_optional_context_and_records_it(monkeypatch, context_size, expected):
    sent, raw_payloads = [], []
    class Transport:
        def count_tokens(self, model, text): return len(text)
        def generate(self, model, family, system, payload, limit, schema, stream=False):
            raw_payloads.append(payload)
            sent.append(json.loads(payload))
            return Result('Текст.', 'fixture', 'id')
        def close(self): pass
    monkeypatch.setattr(jobs, 'adapter', lambda _: Transport())
    source = {'text': '', 'canon': [{'subject': 'Тим', 'value': 'важный факт'}],
              'writer_context': {'method': writer_context.METHOD, 'optional': 'x' * context_size}}
    result = jobs.call({'model': 'fixture', 'family': 'chatCompletions', 'input_limit': 1024},
        SimpleNamespace(provider='ollama'), 'writer', source, '', [])
    assert result['writer_context_included'] is expected
    assert raw_payloads[0] == json.dumps(sent[0], ensure_ascii=False, separators=(',', ':'))
    assert sent[0]['источники']['canon'] == source['canon']
    assert ('writer_context' in sent[0]['источники']) is expected
    if not expected:
        assert result['writer_context_reason'] == 'context_limit'


def test_writer_trims_oldest_optional_entries_with_exact_payload_hash(monkeypatch):
    import hashlib
    payloads, counts = [], []
    class Transport:
        def count_tokens(self, model, text):
            counts.append(text)
            return len(text.encode())
        def generate(self, model, family, system, payload, limit, schema, stream=False):
            payloads.append(payload)
            return Result('Текст.', 'fixture', 'id')
        def close(self): pass
    monkeypatch.setattr(jobs, 'adapter', lambda _: Transport())
    context = {'method': writer_context.METHOD, 'active_entities': [{'id': 'e'}],
               'previous_scene': {'scene_id': 'prior', 'text_unavailable': 'private'},
               'prior_scene_summaries': [{'id': n, 'facts': 'x' * 650} for n in (1, 2, 3)],
               'open_storylines': [{'id': 'thread'}], 'fact_reference_guidance': 'facts', 'limitations': []}
    source = {'text': '', 'canon': [{'subject': 'Тим', 'value': 'важно'}],
              'plan': {'content': 'План'}, 'world': {'frame': {'at': 3}}, 'style': {'content': 'Стиль'},
              'writer_context': context}
    original = copy.deepcopy(source)
    result = jobs.call({'model': 'fixture', 'family': 'chatCompletions', 'input_limit': 2200},
                       SimpleNamespace(provider='ollama'), 'writer', source, '', [])
    assert source == original and len(counts) == 2 and len(payloads) == 1
    payload = json.loads(payloads[0])['источники']
    assert [row['id'] for row in payload['writer_context']['prior_scene_summaries']] == [1]
    for key in ('canon', 'plan', 'world', 'style'):
        assert payload[key] == source[key]
    assert result['writer_context_removed'] == ['prior_scene_summaries:oldest'] * 2
    assert result['writer_context_sha256'] == literature.manifest_hash(context)
    assert result['writer_context_applied_sha256'] == literature.manifest_hash(payload['writer_context'])
    assert result['source_hash'] == hashlib.sha256(payloads[0].encode()).hexdigest()
    assert result['writer_context_count_method'] == 'provider_counter'
    replayed = [candidate for candidate, removed in writer_context.trimmed_variants(context)
                if removed == result['writer_context_removed']]
    assert replayed == [payload['writer_context']]


@pytest.mark.parametrize('kind', ['disclosure', 'nested_disclosure', 'previous_text', 'unknown_field'])
def test_sensitive_or_unknown_context_is_all_or_nothing(monkeypatch, kind):
    payloads = []
    class Transport:
        def count_tokens(self, model, text): return len(text.encode())
        def generate(self, model, family, system, payload, limit, schema, stream=False):
            payloads.append(json.loads(payload)); return Result('Текст.', 'fixture', 'id')
        def close(self): pass
    monkeypatch.setattr(jobs, 'adapter', lambda _: Transport())
    context = {'method': writer_context.METHOD,
               'prior_scene_summaries': [{'facts': 'x' * 2000}, {'facts': 'y' * 2000}]}
    if kind == 'disclosure': context['previous_scene'] = {'disclosure_proof': {'id': 'proof'}}
    elif kind == 'nested_disclosure': context['limitations'] = [{'inner': {'disclosure_proof': {'id': 'proof'}}}]
    elif kind == 'previous_text': context['previous_scene'] = {'text': 'A disclosed scene'}
    else: context['future_unknown_field'] = {'information': 'future'}
    source = {'text': '', 'canon': [], 'writer_context': context}
    result = jobs.call({'model': 'fixture', 'family': 'chatCompletions', 'input_limit': 2200},
                       SimpleNamespace(provider='ollama'), 'writer', source, '', [])
    assert 'writer_context' not in payloads[0]['источники']
    assert result['writer_context_included'] is False
    assert result['writer_context_removed'] == ['writer_context']


def test_writer_fails_closed_when_required_context_exceeds_cap(monkeypatch):
    from bookfactory.adapters import ProviderError
    counts, generated = [], []
    class Transport:
        def count_tokens(self, model, text): counts.append(text); return len(text.encode())
        def generate(self, *args, **kwargs): generated.append(True); return Result('Текст.', 'fixture', 'id')
        def close(self): pass
    monkeypatch.setattr(jobs, 'adapter', lambda _: Transport())
    source = {'text': '', 'canon': [{'subject': 'Тим', 'value': 'x' * 5000}],
              'writer_context': {'method': writer_context.METHOD, 'prior_scene_summaries': [{'facts': 'x' * 900}]}}
    with pytest.raises(ProviderError, match='context_overflow_required'):
        jobs.call({'model': 'fixture', 'family': 'chatCompletions', 'input_limit': 2200},
                  SimpleNamespace(provider='ollama'), 'writer', source, '', [])
    assert not generated and len(counts) <= 2


@pytest.mark.parametrize('counter_failure', [True, False])
def test_counter_unavailable_or_disagreeing_never_creates_call_storm(monkeypatch, counter_failure):
    from bookfactory.adapters import ProviderError
    counts, payloads = [], []
    class Transport:
        def count_tokens(self, model, text):
            counts.append(text)
            if counter_failure: raise RuntimeError('counter unavailable')
            return 5000  # Provider disagrees even with the locally selected smaller payload.
        def generate(self, model, family, system, payload, limit, schema, stream=False):
            payloads.append(json.loads(payload)); return Result('Текст.', 'fixture', 'id')
        def close(self): pass
    monkeypatch.setattr(jobs, 'adapter', lambda _: Transport())
    source = {'text': '', 'canon': [{'subject': 'Тим', 'value': 'важно'}],
              'writer_context': {'method': writer_context.METHOD,
                                 'prior_scene_summaries': [{'facts': 'x' * 700} for _ in range(3)]}}
    if counter_failure:
        result = jobs.call({'model': 'fixture', 'family': 'chatCompletions', 'input_limit': 2200},
                           SimpleNamespace(provider='ollama'), 'writer', source, '', [])
        assert len(payloads) == 1 and len(counts) == 1
        assert payloads[0]['источники']['canon'] == source['canon']
        assert result['writer_context_count_method'] == 'utf8_bytes_estimate'
    else:
        with pytest.raises(ProviderError, match='context_overflow_required'):
            jobs.call({'model': 'fixture', 'family': 'chatCompletions', 'input_limit': 2200},
                      SimpleNamespace(provider='ollama'), 'writer', source, '', [])
        assert not payloads and len(counts) == 2
