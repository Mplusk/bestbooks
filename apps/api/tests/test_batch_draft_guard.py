"""Synthetic fingerprints, without provider calls or model authority."""

import copy
from types import SimpleNamespace as Row

import pytest

from bookfactory.batch_draft_guard import capture, unchanged, validate_independent_source, validate_campaign_pins, validate_routes
from bookfactory import branches, campaigns, jobs, literature, semantic
from bookfactory.literature import digest, manifest_hash
from test_campaigns import client  # noqa: F401


def rows():
    source = {"branch_id": "branch", "scene_revision_id": "rev", "canon": ["fact"]}
    head = Row(branch_id="branch", scene_id="scene", draft_revision_id="rev", accepted_revision_id="old")
    revision = Row(id="rev", scene_id="scene", text="Текст\r\nСцена", sha256=digest("Текст\r\nСцена"))
    report = Row(id="report", project_id="project", scene_id="scene", revision_id="rev", status="PASS",
                 coverage={"kind": "final_validation", "branch_id": "branch", "not_run": [],
                           "source_manifest_hash": manifest_hash(source)}, issues=[])
    output = {"id": report.id, "status": "PASS", "scene_id": "scene", "revision_id": "rev",
              "coverage": copy.deepcopy(report.coverage), "issues": []}
    run = Row(id="run", project_id="project", scene_id="scene", status="succeeded", error=None,
              source=copy.deepcopy(source), routing={"sequence": ["writer"]},
              steps=[{"role": "final_validate", "status": "PASS", "output": output}])
    return ["project", "branch", "scene", head, revision, run, report, source]


def test_pin_records_no_prose_and_does_not_accept():
    args = rows()
    pin = capture(*args)
    assert unchanged(pin, *args)
    assert "Текст" not in repr(pin)
    assert args[3].accepted_revision_id == "old"


@pytest.mark.parametrize("change", ["draft", "accepted", "text", "scope", "source", "route", "step", "coverage", "issue", "outcome"])
def test_pin_detects_changes(change):
    args = rows()
    pin = capture(*args)
    head, revision, run, report, source = args[3:]
    if change == "draft": head.draft_revision_id = "other"
    if change == "accepted": head.accepted_revision_id = "rev"
    if change == "text": revision.text = revision.text.replace("\r\n", "\n")
    if change == "scope": run.project_id = "other"
    if change == "source": source["canon"].append("other")
    if change == "route": run.routing["sequence"].append("other")
    if change == "step": run.steps[0]["output"]["id"] = "other"
    if change == "coverage": report.coverage["not_run"] = ["style"]
    if change == "issue": report.issues.append({"severity": "major"})
    if change == "outcome": run.error = "unknown_remote_outcome"
    assert not unchanged(pin, *args)


def test_duplicate_final_checks_and_corrupt_pins_fail_closed():
    args = rows()
    pin = capture(*args)
    assert not unchanged({**pin, "extra": True}, *args)
    args[5].steps.append(copy.deepcopy(args[5].steps[0]))
    assert not unchanged(pin, *args)


@pytest.mark.parametrize('bad', ['google', 'fallback', 'same_model', 'unresolved'])
def test_batch_rejects_bad_routes_before_network(bad):
    bindings = {'writer': {'provider': 'openai', 'model': 'author'},
                'continuity_reviewer': {'provider': 'deepseek', 'model': 'critic-one'},
                'style_reviewer': {'provider': 'ollama', 'model': 'critic-two'}}
    run = Row(routing={'sequence': list(bindings), 'bindings': bindings})
    validate_routes(run)
    if bad == 'google': bindings['style_reviewer']['provider'] = 'gemini'
    if bad == 'fallback': bindings['style_reviewer']['fallbacks'] = [{'provider': 'gemini', 'model': 'x'}]
    if bad == 'same_model': bindings['style_reviewer']['model'] = 'critic-one'
    if bad == 'unresolved': bindings['writer']['model'] = ''
    with pytest.raises(ValueError): validate_routes(run)


def test_pipeline_batch_requires_locked_intent_and_independent_critic(monkeypatch):
    from bookfactory import scene_pipeline_intent, style_provisional
    def binding(model):
        return {'provider': 'ollama', 'model': model, 'resolved_model': model,
                'family': 'test', 'fallbacks': []}
    bindings = {'writer': binding('glm-5.3'), 'extractor': binding('glm-5.3-flash'),
                'continuity_reviewer': binding('deepseek-v4-pro'), 'style_reviewer': binding('glm-5.3'),
                'literary_critic': binding('kimi-k3.1-pro'), 'quality': binding('kimi-k3.1-pro'),
                'quality_verifier': binding('deepseek-v4-pro')}
    run = Row(routing={'scene_pipeline': scene_pipeline_intent.METHOD,
                       'scene_branch_pipeline': 'scene-branch-ancestry-v1',
                       'sequence': ['writer', 'scene_local_preflight', 'extractor', 'continuity_reviewer',
                                    'style_reviewer', 'quality', 'quality_verifier'], 'bindings': bindings})
    monkeypatch.setattr(scene_pipeline_intent, 'valid', lambda *_: True)
    monkeypatch.setattr(style_provisional, 'eligible', lambda *_: True)
    with pytest.raises(ValueError):
        validate_routes(run)  # No transaction, so portable assertions cannot authorize a live call.
    validate_routes(run, db=object())
    bindings['quality'] = binding('other')
    with pytest.raises(ValueError):
        validate_routes(run, db=object())
    bindings['quality'] = bindings['literary_critic']
    bindings['literary_critic']['model'] = 'glm-5.3'
    bindings['literary_critic']['resolved_model'] = 'glm-5.3'
    with pytest.raises(ValueError):
        validate_routes(run, db=object())


def test_portable_pipeline_history_requires_the_linked_journal():
    from bookfactory.portable_batch_pipeline import verify
    with pytest.raises(ValueError):
        verify({'id': 'run', 'source': {}, 'routing': {}, 'steps': []}, 'project', {}, None)


@pytest.mark.parametrize('bad', ['none', 'route', 'actual', 'provider', 'writer', 'extra'])
def test_terminal_quality_identity_is_frozen_and_test_transport_stays_unqualified(bad):
    def binding(model):
        return {'provider': 'ollama', 'model': model, 'resolved_model': model, 'fallbacks': []}
    bindings = {'writer': binding('glm-5.3'), 'style_reviewer': binding('glm-5.3'),
                'literary_critic': binding('kimi-k3.1-pro'), 'quality': binding('kimi-k3.1-pro')}
    routing = {'scene_branch_pipeline': 'scene-branch-ancestry-v1', 'bindings': bindings}
    record = {'status': 'succeeded', 'role': 'quality', 'provider': 'ollama', 'model': 'kimi-k3.1-pro',
              'actual_model': 'kimi-k3.1-pro', 'transport': 'test'}
    if bad == 'route': bindings['quality'] = binding('other')
    if bad == 'actual': record['actual_model'] = 'another-version'
    if bad == 'provider': record['provider'] = 'openai'
    if bad == 'writer': bindings['writer'] = binding('kimi-k3.1-pro')
    if bad == 'extra': bindings['plot_expert'] = binding('expert')
    assert jobs.verified_terminal_quality_route(routing, record) is (bad == 'none')
    assert literature.scene_step_identity(Row(routing=routing), 'quality', record) is None


def test_normalized_terminal_never_skips_specialists_or_trusts_test_transport():
    def binding(model):
        return {'provider': 'ollama', 'model': model, 'resolved_model': model, 'fallbacks': []}
    bindings = {'writer': binding('glm-5.3'), 'style_reviewer': binding('glm-5.3'),
                'literary_critic': binding('kimi-k3.1-pro'), 'quality': binding('kimi-k3.1-pro')}
    routing = {'scene_branch_pipeline': 'scene-branch-ancestry-v1', 'bindings': bindings}
    profile = {'literary_critic': {'model': 'kimi-k3.1-pro'}}
    record = {'reviewer_role': 'literary_critic', 'provider': 'ollama', 'model': 'kimi-k3.1-pro',
              'actual_model': 'kimi-k3.1-pro', 'transport': 'test'}
    assert not jobs.normalized_terminal_quality(routing, profile, record)
    # Pure synthetic record: no response is persisted or attributed to a provider.
    record['transport'] = 'provider'
    assert jobs.normalized_terminal_quality(routing, profile, record)
    profile['plot_expert'] = {'model': 'other'}
    assert not jobs.normalized_terminal_quality(routing, profile, record)
    profile.pop('plot_expert')
    record['actual_model'] = 'different-version'
    assert not jobs.normalized_terminal_quality(routing, profile, record)


def test_working_branch_only_uses_confirmed_main_facts(client):
    project = client.post('/api/v1/projects', json={'title': 'Мир'}).json()
    base = '/api/v1/projects/' + project['id']
    book = client.post(base + '/books', json={'title': 'Книга'}).json()
    scene = client.post(base + '/books/' + book['id'] + '/scenes', json={'title': 'Сцена', 'text': ''}).json()
    branch = client.post(base + '/branches', json={'title': 'Черновики'}).json()
    run = Row(project_id=project['id'], source={'branch_id': branch['id'], 'canon': []},
              routing={'writer_context': {'method': 'writer-context-v1', 'previous_scene': None,
                                           'prior_scene_summaries': []}})
    with client.factory.begin() as db:
        validate_independent_source(db, run)
        run.routing['writer_context']['previous_scene'] = {'text': 'Чужой черновик'}
        with pytest.raises(ValueError): validate_independent_source(db, run)


def test_batch_can_be_disabled_without_restarting_saved_campaigns(client, monkeypatch):
    monkeypatch.setattr(campaigns, 'BATCH_DRAFT_AVAILABLE', False)
    project = client.post('/api/v1/projects', json={'title': 'Мир'}).json()
    base = '/api/v1/projects/' + project['id']
    book = client.post(base + '/books', json={'title': 'Книга'}).json()
    scene = client.post(base + '/books/' + book['id'] + '/scenes', json={'title': 'Сцена', 'text': ''}).json()
    chapter = client.post(base + '/books/' + book['id'] + '/chapters', json={'title': 'Глава'}).json()
    branch = client.post(base + '/branches', json={'title': 'Черновики'}).json()
    response = client.post('/api/v1/campaigns', headers={'Idempotency-Key': 'disabled'}, json={
        'project_id': project['id'], 'chapter_id': chapter['id'], 'branch_id': branch['id'],
        'scene_ids': [scene['id']], 'kind': 'write', 'workflow_mode': 'batch_draft'})
    assert response.status_code == 409 and 'недоступен' in response.text
    campaign_id = literature.uid()
    with client.factory.begin() as db:
        db.add(campaigns.Campaign(id=campaign_id, project_id=project['id'], chapter_id=chapter['id'],
            branch_id=branch['id'], request_key='already-paused', body_hash='synthetic',
            scene_ids=[scene['id']], kind='write', status='paused_user', cursor=0,
            config_snapshot={'campaign_workflow_mode': 'batch_draft', 'batch_pins': []}))
    assert client.post('/api/v1/campaigns/' + campaign_id + '/resume').status_code == 409
    with client.factory() as db:
        assert db.get(campaigns.Campaign, campaign_id).status == 'paused_user'


def test_batch_can_be_started_for_empty_working_branch_without_accepting(client):
    assert campaigns.BATCH_DRAFT_AVAILABLE
    project = client.post('/api/v1/projects', json={'title': 'Мир'}).json()
    base = '/api/v1/projects/' + project['id']
    book = client.post(base + '/books', json={'title': 'Книга'}).json()
    scene = client.post(base + '/books/' + book['id'] + '/scenes', json={'title': 'Сцена', 'text': ''}).json()
    chapter = client.post(base + '/books/' + book['id'] + '/chapters', json={'title': 'Глава'}).json()
    assert client.post(base + '/chapters/' + chapter['id'] + '/scenes', json={'scene_id': scene['id']}).status_code == 201
    branch = client.post(base + '/branches', json={'title': 'Черновики'}).json()
    with client.factory.begin() as db:
        db.add(semantic.SceneScope(scene_id=scene['id'], project_id=project['id'], at=0, reading_order=0, layer='reality'))
    response = client.post('/api/v1/campaigns', headers={'Idempotency-Key': 'available'}, json={
        'project_id': project['id'], 'chapter_id': chapter['id'], 'branch_id': branch['id'],
        'scene_ids': [scene['id']], 'kind': 'write', 'workflow_mode': 'batch_draft'})
    assert response.status_code == 202, response.text
    assert response.json()['status'] == 'queued' and response.json()['cursor'] == 0
    with client.factory() as db:
        head = db.get(branches.BranchHead, (branch['id'], scene['id']))
        assert head.accepted_revision_id is None and head.draft_revision_id == scene['revision_id']


def test_batch_campaign_pins_context_before_any_model_call(client, monkeypatch):
    monkeypatch.setattr(campaigns, 'BATCH_DRAFT_AVAILABLE', True)
    project = client.post('/api/v1/projects', json={'title': 'Мир'}).json()
    base = '/api/v1/projects/' + project['id']
    book = client.post(base + '/books', json={'title': 'Книга'}).json()
    scene = client.post(base + '/books/' + book['id'] + '/scenes', json={'title': 'Сцена', 'text': ''}).json()
    chapter = client.post(base + '/books/' + book['id'] + '/chapters', json={'title': 'Глава'}).json()
    assert client.post(base + '/chapters/' + chapter['id'] + '/scenes', json={'scene_id': scene['id'], 'order': 0}).status_code == 201
    branch = client.post(base + '/branches', json={'title': 'Черновики'}).json()
    with client.factory.begin() as db:
        db.add(semantic.SceneScope(scene_id=scene['id'], project_id=project['id'], at=0, reading_order=0, layer='reality'))
    response = client.post('/api/v1/campaigns', headers={'Idempotency-Key': 'batch'}, json={
        'project_id': project['id'], 'chapter_id': chapter['id'], 'branch_id': branch['id'],
        'scene_ids': [scene['id']], 'kind': 'write', 'workflow_mode': 'batch_draft'})
    assert response.status_code == 202, response.text
    from bookfactory import qualification
    monkeypatch.setattr(qualification, 'current', lambda *args: {'status': 'qualified', 'configuration_hash': 'synthetic'})
    with client.factory.begin() as db:
        obj = db.get(campaigns.Campaign, response.json()['id'])
        config = copy.deepcopy(obj.config_snapshot)
        config['policies']['values']['mode'] = 'autopilot'
        obj.config_snapshot = config

    def fake_start(db, data, key, commit):
        run = jobs.Run(id=literature.uid(), project_id=data.project_id, scene_id=data.scene_id, kind=data.kind,
            request_key=key, body_hash='synthetic', status='queued', source={'branch_id': data.branch_id, 'canon': [],
                    'scene_revision_id': scene['revision_id']},
            routing={'writer_context': {'method': 'writer-context-v1', 'previous_scene': None,
                                        'prior_scene_summaries': []}, 'qualification_hash': 'synthetic',
                     'sequence': ['writer', 'continuity_reviewer', 'style_reviewer'], 'bindings': {
                        'writer': {'provider': 'openai', 'model': 'author'},
                        'continuity_reviewer': {'provider': 'deepseek', 'model': 'critic-one'},
                        'style_reviewer': {'provider': 'ollama', 'model': 'critic-two'}}}, steps=[], instructions='')
        db.add(run)
        db.flush()
        return run

    monkeypatch.setattr(jobs, 'start', fake_start)
    with client.factory() as db:
        campaigns.tick_campaigns(db)
    campaign = client.get('/api/v1/campaigns/' + response.json()['id']).json()
    assert campaign['status'] == 'running'
    with client.factory.begin() as db:
        run = db.get(jobs.Run, campaign['job_id'])
        validate_campaign_pins(db, run)
        head = db.get(branches.BranchHead, (branch['id'], scene['id']))
        head.accepted_revision_id = scene['revision_id']
        db.flush()
        with pytest.raises(ValueError): validate_campaign_pins(db, run)
        head.accepted_revision_id = None
        db.flush()
        run.routing['writer_context']['previous_scene'] = None
        fact = literature.Fact(id=literature.uid(), project_id=project['id'], subject='Кот',
                               predicate='нашёл', value='ключ', status='proposal', source_revision_id=scene['revision_id'])
        db.add(fact)
        db.flush()
        run.source['canon'] = [{'id': fact.id, 'source_revision_id': fact.source_revision_id,
                                'subject': fact.subject, 'predicate': fact.predicate, 'value': fact.value}]
        with pytest.raises(ValueError): validate_independent_source(db, run)


@pytest.mark.parametrize('blocker', ['unqualified', 'edited_second_scene'])
def test_batch_preflight_never_calls_model_for_unqualified_or_edited_scene(client, monkeypatch, blocker):
    monkeypatch.setattr(campaigns, 'BATCH_DRAFT_AVAILABLE', True)
    from bookfactory import qualification, settings
    original_snapshot = settings.snapshot
    def autopilot_snapshot(db):
        value = original_snapshot(db)
        value['policies']['values']['mode'] = 'autopilot'
        return value
    monkeypatch.setattr(settings, 'snapshot', autopilot_snapshot)
    monkeypatch.setattr(qualification, 'current', lambda *args: {
        'status': 'unverified' if blocker == 'unqualified' else 'qualified', 'configuration_hash': 'synthetic'})
    project = client.post('/api/v1/projects', json={'title': 'Мир'}).json()
    base = '/api/v1/projects/' + project['id']
    book = client.post(base + '/books', json={'title': 'Книга'}).json()
    scenes = [client.post(base + '/books/' + book['id'] + '/scenes', json={'title': str(i), 'text': ''}).json() for i in range(2)]
    chapter = client.post(base + '/books/' + book['id'] + '/chapters', json={'title': 'Глава'}).json()
    for i, scene in enumerate(scenes):
        client.post(base + '/chapters/' + chapter['id'] + '/scenes', json={'scene_id': scene['id'], 'order': i})
    branch = client.post(base + '/branches', json={'title': 'Черновики'}).json()
    with client.factory.begin() as db:
        for i, scene in enumerate(scenes):
            db.add(semantic.SceneScope(scene_id=scene['id'], project_id=project['id'], at=i, reading_order=i, layer='reality'))
    response = client.post('/api/v1/campaigns', headers={'Idempotency-Key': 'batch'}, json={
        'project_id': project['id'], 'chapter_id': chapter['id'], 'branch_id': branch['id'],
        'scene_ids': [s['id'] for s in scenes], 'kind': 'write', 'workflow_mode': 'batch_draft'})
    assert response.status_code == 202, response.text
    if blocker == 'edited_second_scene':
        edit = client.put(base + '/branches/' + branch['id'] + '/scenes/' + scenes[1]['id'],
                          json={'text': 'Уже написано', 'expected_revision_id': scenes[1]['revision_id']})
        assert edit.status_code == 200
        with client.factory.begin() as db:
            obj = db.get(campaigns.Campaign, response.json()['id'])
            obj.cursor = 1
            obj.config_snapshot = {**obj.config_snapshot, 'batch_pins': [{}]}
    calls = []
    monkeypatch.setattr(jobs, 'start', lambda *args, **kwargs: calls.append(True))
    with client.factory() as db:
        campaigns.tick_campaigns(db)
    campaign = client.get('/api/v1/campaigns/' + response.json()['id']).json()
    assert campaign['status'] == 'paused_provider' and not calls


@pytest.mark.parametrize('damage',['missing','duplicate','wrong_role','current_already_done','test_transport'])
def test_batch_completed_prefix_rejects_missing_or_unproven_evidence(monkeypatch,damage):
    from bookfactory.batch_draft_guard import validate_completed_stages
    steps=[{'role':'writer','stage_index':0,'status':'succeeded','transport':'test'},
           {'role':'extractor','stage_index':1,'status':'succeeded','transport':'test'}]
    run=Row(stage=2,steps=steps,routing={'sequence':['writer','extractor','continuity_reviewer']})
    if damage != 'test_transport':
        monkeypatch.setattr(literature,'scene_step_identity',lambda _run,_role,step: step if step.get('transport') == 'test' else None)
    if damage=='missing': run.steps.pop()
    if damage=='duplicate': run.steps.append(copy.deepcopy(run.steps[0]))
    if damage=='wrong_role': run.steps[1]['role']='style_reviewer'
    if damage=='current_already_done': run.steps.append({'role':'continuity_reviewer','stage_index':2,'status':'succeeded','transport':'test'})
    with pytest.raises(ValueError): validate_completed_stages(run)


@pytest.mark.parametrize('case',['indexed','legacy','fallback','retry','deferred','local_report','mixed','bad_index'])
def test_batch_completed_prefix_supports_unambiguous_existing_formats(monkeypatch,case):
    from bookfactory.batch_draft_guard import validate_completed_stages
    bindings={'writer':{'provider':'ollama','model':'writer','fallbacks':[]},
              'extractor':{'provider':'ollama','model':'extractor','fallbacks':[
                  {'provider':'deepseek','model':'extractor-fallback'}]}}
    steps=[{'role':'writer','stage_index':0,'status':'succeeded','transport':'test',
            'provider':'ollama','model':'writer','actual_model':'writer'},
           {'role':'extractor','stage_index':1,'status':'succeeded','transport':'test',
            'provider':'ollama','model':'extractor','actual_model':'extractor'}]
    if case=='legacy':
        for step in steps: step.pop('stage_index')
    if case=='mixed': steps[0].pop('stage_index')
    if case=='bad_index': steps[1]['stage_index']=0
    if case=='fallback': steps[1].update(fallback_index=0,provider='deepseek',model='extractor-fallback')
    if case=='retry': steps.insert(1,{'role':'extractor','stage_index':1,'status':'failed','transport':'test'})
    if case=='deferred': steps.insert(1,{'role':'extractor','stage_index':1,'status':'deferred','transport':'test'})
    if case=='local_report': steps.append({'role':'final_validate','status':'PASS','output':{}})
    run=Row(stage=2,steps=steps,routing={'sequence':['writer','extractor','continuity_reviewer'],'bindings':bindings})
    # Explicitly test-only transport: reproduce route/fallback identity checks
    # without presenting these records as real provider responses.
    def test_identity(current,role,step):
        route=current.routing['bindings'][role]
        if step.get('fallback_index') is not None: route=route['fallbacks'][step['fallback_index']]
        return step if step.get('transport')=='test' and all(step.get(k)==route.get(k) for k in ('provider','model')) else None
    monkeypatch.setattr(literature,'scene_step_identity',test_identity)
    if case=='bad_index':
        with pytest.raises(ValueError): validate_completed_stages(run)
    else: validate_completed_stages(run)


def test_batch_completed_prefix_verifies_local_preflight(monkeypatch):
    from bookfactory import scene_pipeline_preflight as preflight
    from bookfactory.batch_draft_guard import validate_completed_stages
    source={'project_id':'project','scene_id':'scene','scene_revision_id':'rev','text':'Письмо на столе.'}
    local=preflight.build(source,'project','scene',1)
    writer={'role':'writer','stage_index':0,'status':'succeeded','transport':'test'}
    run=Row(project_id='project',scene_id='scene',source=source,stage=2,steps=[writer,local],
            routing={'sequence':['writer','scene_local_preflight','extractor']})
    monkeypatch.setattr(literature,'scene_step_identity',lambda *_: {'transport':'test'})
    validate_completed_stages(run)
    run.steps[1]=copy.deepcopy(local); run.steps[1]['output']['word_count']+=1
    with pytest.raises(ValueError): validate_completed_stages(run)
    run.steps[1]=local; run.source={**source,'text':'Изменённый текст.'}
    with pytest.raises(ValueError): validate_completed_stages(run)


@pytest.mark.parametrize('history_error',[None,'unknown_remote_outcome','attempt_budget_exhausted','retry_after_unrepresentable'])
def test_batch_resume_preserves_checkpoint_and_rejects_uncertain_history(client,monkeypatch,history_error):
    monkeypatch.setattr(campaigns,'BATCH_DRAFT_AVAILABLE',True)
    # This fixture uses test-labelled historical calls; it cannot establish
    # real provider provenance.
    monkeypatch.setattr(literature,'scene_step_identity',lambda _run,_role,step: step if step.get('transport') == 'test' else None)
    project=client.post('/api/v1/projects',json={'title':'Тест'}).json()
    base='/api/v1/projects/'+project['id']
    book=client.post(base+'/books',json={'title':'Книга'}).json()
    scene=client.post(base+'/books/'+book['id']+'/scenes',json={'title':'Сцена','text':''}).json()
    chapter=client.post(base+'/books/'+book['id']+'/chapters',json={'title':'Глава'}).json()
    branch=client.post(base+'/branches',json={'title':'Черновик'}).json()
    campaign_id,run_id=literature.uid(),literature.uid()
    with client.factory.begin() as db:
        routing=campaigns._campaign_route_snapshot(db,project['id'],book['id'])
        db.add(campaigns.Campaign(id=campaign_id,project_id=project['id'],chapter_id=chapter['id'],
            branch_id=branch['id'],request_key='uncertain',body_hash='test',scene_ids=[scene['id']],kind='write',
            config_snapshot={'campaign_workflow_mode':'batch_draft','batch_pins':[],'book_routing':routing},cursor=0,
            job_id=run_id,status='paused_user'))
        steps=[{'role':'writer','stage_index':0,'status':'succeeded','transport':'test'},
               {'role':'extractor','stage_index':1,'status':'succeeded','transport':'test'}]
        if history_error: steps.append({'role':'continuity_reviewer','stage_index':2,'status':history_error,'transport':'test'})
        db.add(jobs.Run(id=run_id,project_id=project['id'],scene_id=scene['id'],kind='write',body_hash='test',
            status='paused_user',stage=2,error=None,source={},routing={**routing['route'],'batch_draft':{},
                'sequence':['writer','extractor','continuity_reviewer']},steps=steps))
    called=[]; monkeypatch.setattr(jobs,'call',lambda *_args,**_kwargs: called.append('network'))
    client.app.include_router(jobs.router,prefix='/api/v1')
    assert client.post('/api/v1/jobs/'+run_id+'/retry').status_code == 409
    if history_error:
        assert client.post('/api/v1/jobs/'+run_id+'/resume').status_code == 409
    assert client.post('/api/v1/campaigns/'+campaign_id+'/resume').status_code == (409 if history_error else 200)
    with client.factory() as db:
        run=db.get(jobs.Run,run_id); campaign=db.get(campaigns.Campaign,campaign_id)
        assert run.status == ('paused_user' if history_error else 'queued') and run.stage == 2
        assert campaign.status == ('paused_user' if history_error else 'running') and campaign.cursor == 0 and campaign.job_id == run_id
        assert run.steps[0]['status'] == 'succeeded' and run.steps[1]['status'] == 'succeeded'
    assert not called
    if history_error:
        with client.factory.begin() as db: db.get(jobs.Run,run_id).status='queued'
        monkeypatch.setattr(jobs,'SessionLocal',client.factory)
        jobs.execute.run(run_id)
        with client.factory() as db:
            run=db.get(jobs.Run,run_id)
            assert run.stage == 2
            assert run.status == ('unknown_remote_outcome' if history_error == 'unknown_remote_outcome' else 'paused_review')
        assert not called


def test_real_executor_discards_stale_writer_result_on_test_transport(client, monkeypatch):
    monkeypatch.setattr(campaigns, 'BATCH_DRAFT_AVAILABLE', True)
    from contextlib import nullcontext
    from bookfactory import capabilities, permits, providers, voice_signals, writer_context

    project = client.post('/api/v1/projects', json={'title': 'Мир'}).json()
    base = '/api/v1/projects/' + project['id']
    book = client.post(base + '/books', json={'title': 'Книга'}).json()
    scene = client.post(base + '/books/' + book['id'] + '/scenes', json={'title': 'Сцена', 'text': ''}).json()
    chapter = client.post(base + '/books/' + book['id'] + '/chapters', json={'title': 'Глава'}).json()
    branch = client.post(base + '/branches', json={'title': 'Черновики'}).json()
    context = {'method': 'writer-context-v1', 'previous_scene': None, 'prior_scene_summaries': []}
    source = {'project_id': project['id'], 'scene_id': scene['id'], 'scene_revision_id': scene['revision_id'],
              'branch_id': branch['id'], 'canon': [], 'text': ''}
    campaign_id, run_id = literature.uid(), literature.uid()
    marker = {'campaign_id': campaign_id, 'cursor': 0, 'pins': [], 'initial_revision_id': scene['revision_id']}
    with client.factory.begin() as db:
        db.add(providers.Connection(id='test', provider='openai', name='Test', generation=1, enabled=True, managed=False, secret=''))
        db.add(providers.Profile(scope='workspace', preset='custom', bindings={'writer': {'connection_id':'test', 'model':'author', 'family':'responses'}}))
        db.flush()
        routing=campaigns._campaign_route_snapshot(db,project['id'],book['id'])
        db.add(campaigns.Campaign(id=campaign_id, project_id=project['id'], chapter_id=chapter['id'],
            branch_id=branch['id'], request_key='test', body_hash='test', scene_ids=[scene['id']], kind='write',
            config_snapshot={'campaign_workflow_mode': 'batch_draft', 'batch_pins': [], 'book_routing':routing}, cursor=0,
            job_id=run_id, status='running'))
        db.add(jobs.Run(id=run_id, project_id=project['id'], scene_id=scene['id'], kind='write',
            body_hash='test', status='queued', stage=0, source=source, instructions='', steps=[],
            routing={**routing['route'], 'batch_draft': marker, 'sequence': ['writer', 'extractor'],
                     'bindings': {'writer': {'connection_id':'test', 'provider': 'openai', 'model': 'author', 'family': 'responses'}},
                     'writer_context': context, 'writer_context_sha256': literature.manifest_hash(context)}))
    monkeypatch.setattr(jobs, 'SessionLocal', client.factory)
    monkeypatch.setattr(jobs, 'get_binding', lambda *_: (Row(id='test', provider='openai', generation=1), Row(), 'responses'))
    monkeypatch.setattr(providers, 'require_operation', lambda *args, **kwargs: None)
    monkeypatch.setattr(voice_signals, 'frozen_reference_current', lambda *_: True)
    monkeypatch.setattr(voice_signals, 'previous_examples_current', lambda *_: True)
    monkeypatch.setattr(writer_context, 'build', lambda *_args, **_kwargs: context)
    monkeypatch.setattr(jobs, 'current_run_source', lambda _db, run: run.source)
    monkeypatch.setattr(jobs, 'heartbeat', lambda *_args: nullcontext())
    monkeypatch.setattr(permits, 'permit', lambda *_args: nullcontext())
    monkeypatch.setattr(capabilities, 'observe', lambda *_args: None)
    changed = {}
    def fake_call(*_args, **_kwargs):
        with client.factory.begin() as db:
            revision = literature.Revision(id=literature.uid(), scene_id=scene['id'], parent_id=scene['revision_id'],
                text='Авторская правка', sha256=literature.digest('Авторская правка'), source='manual')
            db.add(revision)
            db.flush()
            db.get(branches.BranchHead, (branch['id'], scene['id'])).draft_revision_id = revision.id
            changed['revision'] = revision.id
        return {'role': 'writer', 'status': 'succeeded', 'output': 'Синтетический текст',
                'provider': 'openai', 'model': 'author', 'actual_model': 'author', 'transport': 'test'}
    monkeypatch.setattr(jobs, 'call', fake_call)
    jobs.execute.run(run_id)
    with client.factory() as db:
        run = db.get(jobs.Run, run_id)
        assert run.status == 'paused_stale'
        assert 'revision' in changed, run.error
        assert db.get(branches.BranchHead, (branch['id'], scene['id'])).draft_revision_id == changed['revision']
        assert all(step.get('transport') != 'provider' for step in run.steps)
