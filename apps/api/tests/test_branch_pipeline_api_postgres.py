"""Exercise the user's frozen role assignments through the real private API.

No provider request is made; any transport evidence in other tests is marked test.
"""
import os
import json
import io
import zipfile
import copy
import pytest
from sqlalchemy import select
from bookfactory import jobs, literature, providers, scene_branch_contract
from bookfactory import scene_stage_evidence, scene_writer_provenance, specialist_source_guard
from bookfactory import style_confirmation_journal, style_confirmation_runner, scene_pipeline_intent
from test_private_workspace import P, site  # noqa: F401
from test_job_model_trace import trace_job  # noqa: F401
from test_style_confirmation_journal_postgres import install


def db_has_queued_specialist_run(factory, project, scene):
    with factory() as db:
        return bool(db.scalars(select(jobs.Run).where(jobs.Run.project_id==project, jobs.Run.scene_id==scene,
            jobs.Run.kind=='write', jobs.Run.status=='queued')).all())


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'), reason='PostgreSQL required')
@pytest.mark.parametrize('scenario', ['terminal_final_only', 'complete', 'extra', 'specialist_synthetic', 'advisory_synthetic', 'batch_advisory_synthetic', 'guided_advisory', 'semi_auto_advisory', 'specialist_invalid', 'batch_specialist_synthetic', 'cancel', 'guided', 'semi_auto', 'batch_draft', 'portable_synthetic', 'writer_resume', 'writer_resume_stale', 'writer_resume_unknown', 'guided_pause', 'semi_auto_pause', 'guided_unknown', 'semi_auto_unknown', 'inplace_1', 'inplace_2', 'inplace_3', 'inplace_4', 'inplace_5', 'inplace_6', 'inplace_stale', 'inplace_unknown', 'inplace_rotated', 'inplace_campaign', 'inplace_final', 'inplace_final_stale', 'inplace_final_unknown', 'inplace_final_rotated', 'inplace_final_disabled', 'inplace_final_tampered', 'inplace_final_rollback', 'inplace_final_full_profile', 'complete_full_profile'])
def test_branch_api_freezes_terminal_critic_or_refuses_extra_pass(trace_job, monkeypatch, tmp_path, scenario):
    client, factory, project, _, old_id, _ = trace_job
    verify_real_routing = scenario == 'guided'
    install(factory, monkeypatch)
    if scenario.startswith('inplace_final'):
        from bookfactory import branch_final_stage
        monkeypatch.setattr(branch_final_stage, 'ENABLED', True)
    for module in (scene_branch_contract, scene_stage_evidence, scene_writer_provenance,
                   specialist_source_guard, style_confirmation_journal, style_confirmation_runner):
        monkeypatch.setattr(module, 'ENABLED', True)
    if scenario in ('specialist_synthetic', 'advisory_synthetic', 'batch_advisory_synthetic', 'guided_advisory', 'semi_auto_advisory', 'specialist_invalid', 'batch_specialist_synthetic'):
        from bookfactory import scene_branch_specialist_provenance, scene_specialist_provenance
        monkeypatch.setattr(scene_branch_specialist_provenance, 'ENABLED', True)
        monkeypatch.setattr(scene_specialist_provenance, 'ENABLED', True)
    with factory() as db:
        book = db.get(literature.Scene, db.get(jobs.Run, old_id).scene_id).book_id
    scene = client.post(P + f'/projects/{project}/books/{book}/scenes',
                        json={'title': 'Тестовая сцена', 'text': ''}).json()['id']
    chapter = client.post(P + f'/projects/{project}/books/{book}/chapters',
                          json={'title': 'Тестовая глава'}).json()['id']
    assert client.post(P + f'/projects/{project}/chapters/{chapter}/scenes',
                       json={'scene_id': scene, 'order': 0}).status_code == 201
    path = P + f'/projects/{project}/documents'
    for kind in ('style', 'plan'):
        response = client.post(path, json={'kind': kind, 'title': kind, 'content': 'Тестовые указания'})
        assert response.status_code == 201, response.text
        document = response.json()['id']
        assert client.post(path + '/' + document + '/approve').status_code == 200
    assert client.put(P + f'/projects/{project}/scenes/{scene}/scope',
                      json={'plan_id': document, 'at': 0, 'reading_order': 0}).status_code == 200
    if scenario in ('guided', 'complete'):
        entity = client.post(P + f'/projects/{project}/entities',
                             json={'name': 'Кот', 'kind': 'character'})
        assert entity.status_code == 201, entity.text
        card_path = P + f'/projects/{project}/style/cards'
        voice = client.post(card_path, json={'scope': 'voice', 'target_id': entity.json()['id'],
            'title': 'Голос Кота', 'fields': {'speech': 'Короткие фразы'}, 'locks': ['speech']})
        assert voice.status_code == 201, voice.text
        voice_id = voice.json()['id']
        assert client.post(f'{card_path}/{voice_id}/approve').status_code == 200
        location = client.post(P + f'/projects/{project}/entities',
                               json={'name': 'Окно', 'kind': 'place'})
        assert location.status_code == 201, location.text
        location_id = location.json()['id']
        assert client.put(P + f'/projects/{project}/entities/{location_id}/aliases',
                          json={'aliases': ['окна']}).status_code == 200
    with factory.begin() as db:
        from bookfactory.branches import Branch, BranchHead
        parent = db.query(Branch).filter_by(project_id=project, is_main=True).one()
        heads = db.query(BranchHead).filter_by(branch_id=parent.id).all()
        snapshot = {h.scene_id: {'draft_revision_id': h.draft_revision_id,
                                'accepted_revision_id': h.accepted_revision_id} for h in heads}
        branch = Branch(id=literature.uid(), project_id=project, title='Тест', is_main=False,
                        parent_id=parent.id, parent_snapshot=snapshot, canon_head_id=parent.canon_head_id)
        db.add(branch); db.flush()
        for head in heads:
            db.add(BranchHead(branch_id=branch.id, scene_id=head.scene_id, draft_revision_id=head.draft_revision_id,
                              accepted_revision_id=head.accepted_revision_id))
        connection_id = providers.uid()
        db.add(providers.Connection(id=connection_id, provider='ollama', name='Synthetic', generation=1))
        db.flush()
        models = ('glm-5.3', 'glm-5.3-flash', 'deepseek-v4-pro', 'kimi-k3.1-pro', 'extra-expert', 'extra-expert-2')
        for model in models:
            db.add(providers.Catalog(connection_id=connection_id, model=model, name=model, input_limit=128000,
                raw={}, methods=[], probes={'resolved/chatCompletions': model,
                                             'chatCompletions/stream': {'result': 'supported', 'generation': 1},
                                             'chatCompletions/structured': {'result': 'supported', 'generation': 1}}))
        roles = {'writer': 'glm-5.3', 'extractor': 'glm-5.3-flash',
                 'continuity_reviewer': 'deepseek-v4-pro', 'style_reviewer': 'glm-5.3',
                 'literary_critic': 'kimi-k3.1-pro'}
        if scenario == 'terminal_final_only':
            roles.pop('literary_critic')
            roles.update(style_reviewer='extra-expert', final_reviewer='kimi-k3.1-pro')
        if scenario.startswith(('writer_resume', 'inplace_')):
            roles['style_reviewer'] = 'extra-expert'
        if scenario in ('extra', 'specialist_synthetic', 'advisory_synthetic', 'batch_advisory_synthetic', 'guided_advisory', 'semi_auto_advisory', 'specialist_invalid', 'batch_specialist_synthetic'):
            roles['plot_expert'] = 'glm-5.3' if scenario == 'specialist_invalid' else ('deepseek-v4-pro' if scenario in ('advisory_synthetic', 'batch_advisory_synthetic', 'guided_advisory', 'semi_auto_advisory') else 'extra-expert')
        if scenario in ('advisory_synthetic', 'batch_advisory_synthetic', 'guided_advisory', 'semi_auto_advisory'):
            roles.update(dialogue_expert='glm-5.3', character_expert='glm-5.3', emotional_expert='glm-5.3',
                         linguist='glm-5.3', audience_expert='glm-5.3', final_reviewer='deepseek-v4-pro')
        if scenario == 'batch_specialist_synthetic':
            roles['linguist'] = 'extra-expert-2'
        if scenario in ('inplace_final_full_profile','complete_full_profile'):
            roles.update(planner='extra-expert',architect='extra-expert',editor='kimi-k3.1-pro',
                         regression_reviewer='extra-expert-2')
        if scenario=='inplace_final_full_profile':
            db.add(providers.Connection(id='fallback-connection',provider='ollama',name='Synthetic fallback',generation=1))
            db.flush()
            db.add(providers.Catalog(connection_id='fallback-connection',model='extra-expert-2',name='Synthetic',
                raw={},methods=[],probes={'resolved/chatCompletions':'extra-expert-2',
                    'chatCompletions/structured':{'result':'supported','generation':1}}))
        if verify_real_routing:
            roles.update(editor='kimi-k3.1-pro', regression_reviewer='deepseek-v4-pro')
        configured={role:{'connection_id':connection_id,'model':model} for role,model in roles.items()}
        if verify_real_routing:
            for binding in configured.values():
                binding.update(family=None, output_limit=128000, fallbacks=[])
            db.add(providers.Profile(scope='workspace', preset='custom', bindings={
                role: {'connection_id': connection_id, 'model': 'glm-5.3', 'family': None,
                       'output_limit': None, 'fallbacks': []}
                for role in ('architect', 'planner', 'summarizer', 'series_auditor', 'embeddings')}))
            db.add(providers.Profile(scope=project, preset='custom', bindings={
                role: configured.pop(role) for role in ('writer', 'extractor', 'style_reviewer')}))
        if scenario=='inplace_final_full_profile':
            configured['writer']['fallbacks']=[{'connection_id':'fallback-connection','model':'extra-expert-2'}]
        db.add(providers.Profile(scope='book:' + book,preset='custom',bindings=configured))
        branch_id = branch.id
    # Capability metadata is synthetic; the profile and all routing selection are real.
    from bookfactory import capabilities
    from types import SimpleNamespace
    def binding(_db, selected):
        model = selected['model']
        chosen_connection=selected['connection_id']
        return (SimpleNamespace(id=chosen_connection, provider='ollama', generation=_db.get(providers.Connection, chosen_connection).generation),
                SimpleNamespace(model=model, input_limit=64000, output_limit=32000,
                                probes={'resolved/chatCompletions': model}), 'chatCompletions')
    if not verify_real_routing:
        monkeypatch.setattr(providers, 'require_operation', lambda *_a, **_kw: None)
        monkeypatch.setattr(capabilities, 'manual', lambda *_a, **_kw: None)
        monkeypatch.setattr(jobs, 'get_binding', binding)
        monkeypatch.setattr(providers, 'get_binding', binding)
    if scenario in ('guided', 'semi_auto', 'batch_draft', 'portable_synthetic', 'batch_specialist_synthetic', 'batch_advisory_synthetic', 'guided_advisory', 'semi_auto_advisory', 'guided_pause', 'semi_auto_pause', 'guided_unknown', 'semi_auto_unknown'):
        from bookfactory import campaigns
        if scenario in ('batch_draft', 'portable_synthetic', 'batch_specialist_synthetic', 'batch_advisory_synthetic'):
            from bookfactory import batch_disclosure, qualification, settings
            monkeypatch.setattr(campaigns, 'BATCH_DRAFT_AVAILABLE', True)
            monkeypatch.setattr(batch_disclosure, 'WORKER_AVAILABLE', True)
            monkeypatch.setattr(batch_disclosure, 'CONTEXT_TRANSFER_AVAILABLE', True)
            monkeypatch.setattr(qualification, 'current', lambda *_: {
                'status': 'qualified', 'configuration_hash': 'synthetic-qualification'})
            original_snapshot = settings.snapshot
            def synthetic_autopilot(db):
                value = copy.deepcopy(original_snapshot(db))
                value['policies']['values']['mode'] = 'autopilot'
                return value
            monkeypatch.setattr(settings, 'snapshot', synthetic_autopilot)
        response = client.post(P + '/campaigns', headers={'Idempotency-Key': 'synthetic-campaign'},
            json={'project_id': project, 'chapter_id': chapter, 'scene_ids': [scene], 'kind': 'write',
                  'branch_id': branch_id, 'workflow_mode': 'batch_draft' if scenario in ('portable_synthetic', 'batch_specialist_synthetic', 'batch_advisory_synthetic') else scenario.removesuffix('_pause').removesuffix('_unknown').removesuffix('_advisory')})
        assert response.status_code == 202, response.text
        campaign_id = response.json()['id']
        with factory() as db:
            campaigns.tick_campaigns(db)
        response = client.get(P + f'/campaigns/{campaign_id}')
        assert response.json()['status'] == 'running', response.text
        campaign_run_id = response.json()['job_id']
        response = client.get(P + f'/jobs/{campaign_run_id}')
    else:
        response = client.post(P + '/jobs', json={'project_id': project, 'scene_id': scene,
            'kind': 'write', 'branch_id': branch_id, 'scene_pipeline': 'local-preflight-v1'})
    if scenario == 'extra':
        assert response.status_code == 409 and 'Экспертные проходы' in response.text, response.text
        return
    if scenario == 'specialist_invalid':
        assert response.status_code == 409, response.text
        assert not db_has_queued_specialist_run(factory, project, scene)
        return
    assert response.status_code == (200 if scenario.startswith(('guided', 'semi_auto')) or scenario in ('batch_draft', 'portable_synthetic', 'batch_specialist_synthetic', 'batch_advisory_synthetic') else 202), response.text
    if scenario == 'cancel':
        run_id = response.json()['id']
        assert client.post(P + f'/jobs/{run_id}/cancel').json()['status'] == 'cancelled'
        monkeypatch.setattr(jobs, 'adapter', lambda *_: pytest.fail('A cancelled task called a provider'))
        jobs.execute.run(run_id)
        with factory() as db:
            assert db.get(jobs.Run, run_id).status == 'cancelled'
        return
    with factory() as db:
        run = db.get(jobs.Run, response.json()['id'])
        assert run.routing['bindings']['quality']['model'] == ('deepseek-v4-pro' if scenario in ('advisory_synthetic', 'batch_advisory_synthetic', 'guided_advisory', 'semi_auto_advisory') else 'kimi-k3.1-pro')
        assert run.routing['bindings']['final_reviewer' if scenario=='terminal_final_only' else 'literary_critic']['model'] == 'kimi-k3.1-pro'
        assert bool(run.routing.get('specialists')) == (scenario in ('specialist_synthetic', 'advisory_synthetic', 'batch_advisory_synthetic', 'guided_advisory', 'semi_auto_advisory', 'batch_specialist_synthetic'))
        assert scene_pipeline_intent.valid(db, run)
        intent = db.query(scene_pipeline_intent.ScenePipelineIntent).filter_by(run_id=run.id).one()
        if not scenario.startswith(('writer_resume', 'inplace_')) and scenario!='terminal_final_only':
            assert intent.intent['self_style_candidate_method'] == 'style-self-candidate-v1'
            from bookfactory.batch_draft_guard import validate_routes
            if scenario not in ('specialist_synthetic','advisory_synthetic'): validate_routes(run, db=db)
        run_id = run.id
        if scenario in ('guided_advisory', 'semi_auto_advisory'):
            from bookfactory import branch_observations
            assert branch_observations.valid(run.routing)
            assert run.routing['bindings']['quality_verifier']['resolved_model'] == 'glm-5.3-flash'
            assert run.steps == []
            return

    if scenario in ('inplace_final_full_profile','complete_full_profile'):
        from bookfactory import inplace_resume
        with factory() as db:
            current=db.get(jobs.Run,run_id)
            saved=copy.deepcopy(current.routing)
            assert 'provider' not in saved['bindings']['planner']
            assert 'provider' not in saved['bindings']['architect']
            assert inplace_resume._routing_current(db,current)
            if scenario=='complete_full_profile':
                assert saved['bindings']['writer']['model']==saved['bindings']['style_reviewer']['model']
            for role in ('writer','extractor','literary_critic','editor','regression_reviewer','quality_verifier'):
                bad=copy.deepcopy(saved);bad['bindings'][role].pop('credential_generation',None)
                current.routing=bad
                assert not inplace_resume._routing_current(db,current),role
            if scenario=='inplace_final_full_profile':
                bad=copy.deepcopy(saved);bad['bindings']['writer']['fallbacks'][0].pop('credential_generation')
                current.routing=bad
                assert not inplace_resume._routing_current(db,current)
                current.routing=saved
                fallback=db.get(providers.Connection,'fallback-connection');fallback.generation+=1
                assert not inplace_resume._routing_current(db,current)
                fallback.generation-=1
            current.routing=saved
            profile=db.scalar(select(providers.Profile).where(providers.Profile.scope=='book:'+book))
            old_profile=copy.deepcopy(profile.bindings)
            changed=copy.deepcopy(old_profile);changed['planner']['model']='extra-expert-2'
            profile.bindings=changed
            assert not inplace_resume._routing_current(db,current)
            profile.bindings=old_profile
            assert inplace_resume._routing_current(db,current)

    # Follow the same frozen profile through the actual dispatcher and workers.
    # The adapter is synthetic, and its receipt must remain marked transport=test.
    from bookfactory import dispatcher, inplace_resume, style_confirmation_worker as worker
    from bookfactory.adapters import Result
    monkeypatch.setattr(dispatcher, 'SessionLocal', factory)
    monkeypatch.setattr(worker, 'SessionLocal', factory)
    if not scenario.startswith('inplace_') and scenario!='complete_full_profile' and not verify_real_routing:
        monkeypatch.setattr(inplace_resume, '_routing_current', lambda *_: True)
    if not verify_real_routing:
        monkeypatch.setattr(specialist_source_guard, 'current_binding', lambda *_: True)
    monkeypatch.setattr(scene_writer_provenance, 'provider_receipt',
                        lambda receipt: isinstance(receipt, dict) and receipt.get('transport') == 'test')
    if not verify_real_routing:
        monkeypatch.setattr(capabilities, 'observe', lambda *_a, **_kw: None)
    calls = []; delivered = []
    class Transport:
        attempt_log = []
        def generate(self, model, family, prompt, payload, limit, schema, stream=False):
            calls.append(model)
            if scenario in ('advisory_synthetic', 'batch_advisory_synthetic'): delivered.append((model,prompt,payload,schema))
            if hasattr(self, 'on_semantic_wire'):
                self.on_semantic_wire('chat_completions', prompt, payload, schema, {'test': True})
            if scenario == 'writer_resume' and model in {'glm-5.3-flash', 'deepseek-v4-pro', 'extra-expert', 'kimi-k3.1-pro'}:
                # Probe actual PostgreSQL fences while the synthetic model call is
                # in flight, with a bounded wait to avoid hiding deadlocks.
                from sqlalchemy import text
                from sqlalchemy.exc import DBAPIError
                with factory.begin() as probe:
                    probe.execute(text("SET LOCAL lock_timeout = '500ms'"))
                    for statement, values in (
                        ('UPDATE literature_projects SET title=:title WHERE id=:id', {'title':'forbidden', 'id':project}),
                        ('UPDATE provider_connections SET generation=generation+1 WHERE id=:id', {'id':connection_id}),
                    ):
                        with pytest.raises(DBAPIError):
                            with probe.begin_nested():
                                probe.execute(text(statement), values)
            if stream:
                output = 'Кот у окна.'
                if scenario == 'guided':
                    from sqlalchemy import update
                    from sqlalchemy.exc import DBAPIError
                    with factory() as probe, pytest.raises(DBAPIError, match='Semantic source guard active'):
                        probe.execute(update(jobs.Run).where(jobs.Run.id == run_id).values(preview=output))
                    self.on_delta(output)
            elif scenario.startswith(('writer_resume', 'inplace_')) and schema and 'coverage' in schema.get('properties', {}):
                from bookfactory.lqe_metrics import KEYS
                output = json.dumps({'coverage': [{'criterion': key, 'status': 'CHECKED',
                    'quote': 'Кот у окна.', 'reason': 'Тест'} for key in KEYS],
                    'findings': [], 'spelling': 'CLEAR', 'punctuation': 'CLEAR', 'contradictions': 'CLEAR'}, ensure_ascii=False)
            elif 'input_hash' in json.loads(payload):
                body = json.loads(payload)
                output = json.dumps({'method': style_confirmation_runner.contract.PROVISIONAL_METHOD,
                    'input_hash': body['input_hash'], 'coverage': 'COMPLETE', 'findings': [], 'omissions': []})
            elif scenario in ('advisory_synthetic', 'batch_advisory_synthetic') and 'литературный эксперт' in prompt.lower():
                criterion = next(k for k in ('dialogue','plot','characters','emotion','vocabulary','audience') if 'критерий '+k in prompt)
                checks = ([{'name':'contradictions','status':'CLEAR'}] if criterion=='plot' else
                          [{'name':'spelling','status':'CLEAR'},{'name':'punctuation','status':'CLEAR'}] if criterion=='vocabulary' else [])
                findings=([{'criterion':'dialogue','severity':'HIGH','quote':'Кот у окна.',
                            'explanation':'Тестовое неподтверждённое замечание','recommendation':'Тест'}] if criterion=='dialogue' else [])
                output=json.dumps({'coverage':{'criterion':criterion,'status':'CHECKED','quote':'Кот у окна.','reason':'Тест'},
                                   'checks':checks,'findings':findings},ensure_ascii=False)
            elif model == 'glm-5.3-flash' and not (schema and 'coverage' in schema.get('properties',{})):
                output = json.dumps({'facts': []})
            elif scenario in ('specialist_synthetic', 'batch_specialist_synthetic') and model in ('extra-expert', 'extra-expert-2'):
                plot = model == 'extra-expert'
                output = json.dumps({'coverage': {'criterion': 'plot' if plot else 'vocabulary', 'status': 'CHECKED',
                    'quote': 'Кот у окна.', 'reason': 'Тест'},
                    'checks': ([{'name': 'contradictions', 'status': 'CLEAR'}] if plot else [
                        {'name':'spelling','status':'CLEAR'}, {'name':'punctuation','status':'CLEAR'}]),
                    'findings': []}, ensure_ascii=False)
            elif schema and 'coverage' in schema.get('properties', {}):
                from bookfactory.lqe_metrics import KEYS
                output = json.dumps({'spelling': 'CLEAR', 'punctuation': 'CLEAR', 'contradictions': 'CLEAR',
                    'coverage': [{'criterion': k, 'status': 'CHECKED', 'quote': 'Кот у окна.', 'reason': 'Тест'}
                                 for k in KEYS], 'findings': []}, ensure_ascii=False)
            elif model == 'deepseek-v4-pro':
                output = json.dumps({'findings': [], 'summary': 'Тест',
                    'extraction_coverage': {'status': 'PASS', 'reason': 'Тест'},
                    'plan_compliance': {'status': 'PASS', 'reason': 'Тест', 'quote': 'Кот у окна.'},
                    'extraction_span_assessments': []}, ensure_ascii=False)
            else:
                output = json.dumps({'findings': [], 'summary': 'Тест', 'extraction_span_assessments': []}, ensure_ascii=False)
            return Result(output, model, 'fixture')
        def close(self): pass
    monkeypatch.setattr(jobs, 'adapter', lambda _: Transport())
    if scenario=='terminal_final_only':
        # Real PostgreSQL dispatcher/worker and frozen routes, synthetic model
        # outputs only: this is not a live provider qualification.
        for index in range(6):
            jobs.execute.run(run_id)
            with factory() as db:
                current=db.get(jobs.Run,run_id)
                assert current.status=='queued' and current.stage==index+1,(index,current.status,current.error,calls)
        with factory() as db:
            current=db.get(jobs.Run,run_id)
            quality=current.steps[-1]
            assert quality['role']=='quality' and quality['reviewer_role']=='final_reviewer'
            assert quality['model']==quality['actual_model']=='kimi-k3.1-pro' and quality['transport']=='test'
            assert current.routing['bindings']['quality']==current.routing['bindings']['final_reviewer']
            assert jobs.verified_terminal_quality_route(current.routing,quality)
            assert not jobs.normalized_terminal_quality(current.routing,current.routing['bindings'],quality)
        assert calls==['glm-5.3','glm-5.3-flash','deepseek-v4-pro','extra-expert','kimi-k3.1-pro']
        jobs.execute.run(run_id)
        with factory() as db:
            current=db.get(jobs.Run,run_id)
            assert current.status=='paused_review',(current.status,current.error,calls)
            verifier=next(step for step in current.steps if step['role']=='quality_verifier')
            assert verifier['transport']=='test' and verifier['actual_model']!=quality['actual_model']
            assert current.steps[-1]['role']=='final_validate' and current.steps[-1]['status']=='INCONCLUSIVE'
        archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert archive.status_code==200,archive.text
        from test_restore_original_ids import client_for,post_archive
        restored,engine=client_for(tmp_path/'terminal-final-only.db')
        try:
            imported=post_archive(restored,archive.content)
            assert imported.status_code==201,imported.text
            assert restored.get(P+f'/projects/{project}/archive-export?include_evidence=true').status_code==200
        finally:
            restored.close();engine.dispose()
        return
    if scenario.startswith('inplace_'):
        from bookfactory import scene_resume
        monkeypatch.setattr(scene_resume, 'ENABLED', True)
        stage = 7 if scenario.startswith('inplace_final') else int(scenario[-1]) if scenario[-1].isdigit() else 2
        for _ in range(stage):
            jobs.execute.run(run_id)
        with factory() as db:
            state = db.get(jobs.Run, run_id)
            assert state.stage == stage, (state.status, state.error, state.steps)
            prefix = copy.deepcopy(state.steps)
        assert client.post(P + f'/jobs/{run_id}/pause').status_code == 200
        if scenario in ('inplace_stale', 'inplace_final_stale'):
            with factory.begin() as db:
                db.get(literature.Project, project).title = 'Изменённый источник'
        if scenario in ('inplace_unknown', 'inplace_final_unknown'):
            with factory.begin() as db:
                state = db.get(jobs.Run, run_id)
                state.steps = [*state.steps, {'role':'extractor', 'stage_index':stage,
                                              'status':'unknown_remote_outcome'}]
        if scenario == 'inplace_final_disabled':
            monkeypatch.setattr(branch_final_stage, 'ENABLED', False)
        if scenario == 'inplace_final_tampered':
            with factory.begin() as db:
                state=db.get(jobs.Run,run_id)
                scene_stage_evidence._append(db,project,run_id,state.fence+1,'start',
                                             {'role':'quality_verifier','stage_index':6})
        if scenario == 'inplace_campaign':
            from bookfactory.campaigns import Campaign
            with factory.begin() as db:
                db.add(Campaign(project_id=project, chapter_id=chapter, branch_id=branch_id,
                    request_key='linked-campaign', body_hash='c'*64, scene_ids=[scene],
                    kind='write', job_id=run_id, status='running'))
        preview = client.get(P + f'/jobs/{run_id}/resume-here')
        assert preview.status_code == 200, preview.text
        if scenario in ('inplace_stale', 'inplace_unknown', 'inplace_campaign', 'inplace_final_stale',
                        'inplace_final_unknown', 'inplace_final_disabled', 'inplace_final_tampered'):
            assert preview.json()['available'] is False
            if scenario == 'inplace_campaign':
                assert preview.json()['reason_code'] == 'unsupported_stage'
                assert '«Продолжить» в управлении задачей' in preview.json()['reason']
            else:
                assert preview.json()['reason_code'] == 'unverified'
            assert client.post(P + f'/jobs/{run_id}/resume-here/{stage}',
                headers={'Idempotency-Key':'branch-inplace'}).status_code == 409
            return
        assert preview.json()['available'] is True, preview.text
        result = client.post(P + f'/jobs/{run_id}/resume-here/{stage}',
                             headers={'Idempotency-Key':'branch-inplace'})
        assert result.status_code == 202, result.text
        assert result.json()['id'] == run_id and result.json()['branch_id'] == branch_id
        assert client.post(P + f'/jobs/{run_id}/resume-here/{stage}',
                           headers={'Idempotency-Key':'branch-inplace'}).json()['id'] == run_id
        before = list(calls)
        if scenario in ('inplace_rotated', 'inplace_final_rotated'):
            with factory.begin() as db:
                db.get(providers.Connection, connection_id).generation += 1
            jobs.execute.run(run_id)
            with factory() as db:
                state = db.get(jobs.Run, run_id)
                assert state.status == 'paused_stale' and state.steps == prefix
            assert calls == before
            return
        if scenario == 'inplace_final_rollback':
            with factory() as db:
                previous_ids=set(db.scalars(select(literature.Validation.id).where(literature.Validation.scene_id==scene)))
            def reject_final(*_a,**_kw): raise ValueError('synthetic checkpoint failure')
            monkeypatch.setattr(scene_stage_evidence,'capture_final_result',reject_final)
            jobs.execute.run(run_id)
            with factory() as db:
                state=db.get(jobs.Run,run_id)
                assert state.status=='paused_review' and state.steps==prefix
                assert set(db.scalars(select(literature.Validation.id).where(literature.Validation.scene_id==scene)))==previous_ids
            assert calls==before
            return
        jobs.execute.run(run_id)
        with factory() as db:
            state = db.get(jobs.Run, run_id)
            assert state.stage == (stage if stage == 7 else stage + 1) and state.steps[:stage] == prefix, (state.status, state.error, state.steps)
            assert state.source['branch_id'] == branch_id
            if stage in (6, 7):
                assert state.steps[-1]['role'] == 'final_validate' and state.steps[-1]['status'] != 'PASS'
            if stage == 7:
                assert calls == before  # The final gate is local: no model may be called.
        assert calls.count('glm-5.3') == 1
        if stage == 7:
            from bookfactory import portable_inplace_resume
            with factory() as db:
                decision=db.scalar(select(inplace_resume.InplaceResumeDecision).where(
                    inplace_resume.InplaceResumeDecision.run_id==run_id))
                assert portable_inplace_resume.capture(decision,db.get(jobs.Run,run_id))['stage']==7
        archive = client.get(P + f'/projects/{project}/archive-export?include_evidence=true')
        assert archive.status_code == 200, archive.text
        from bookfactory.archive_full import Archive, validate_archive
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
            original_bytes=zipped.read('project.json')
            altered = Archive.model_validate_json(original_bytes)
        decision = next(item.data['archived_scene_inplace_resume'] for item in altered.history
                        if item.kind == 'scene_inplace_resume')
        decision['snapshot']['source']['branch_id'] = 'forged'
        decision['snapshot']['source_hash'] = literature.manifest_hash(decision['snapshot']['source'])
        decision['snapshot_hash'] = literature.manifest_hash(decision['snapshot'])
        with pytest.raises(ValueError):
            validate_archive(altered, allow_original_canon=True)
        from test_restore_original_ids import client_for, post_archive
        restored, engine = client_for(tmp_path / f'{scenario}.db')
        try:
            result = post_archive(restored, archive.content)
            assert result.status_code == 201, result.text
            replay=restored.get(P + f'/projects/{project}/archive-export?include_evidence=true')
            assert replay.status_code == 200, replay.text
            if stage==7:
                with zipfile.ZipFile(io.BytesIO(replay.content)) as zipped:
                    replay_data=json.loads(zipped.read('project.json'))
                original_data=json.loads(original_bytes)
                for kind,field in (('scene_stage_evidence','archived_scene_stage_evidence'),
                                   ('scene_inplace_resume','archived_scene_inplace_resume'),
                                   ('scene_final_checkpoint','archived_scene_final_checkpoint')):
                    def own(data):
                        values=[h['data'][field] for h in data['history'] if h['kind']==kind
                                and field in h['data'] and (h['data'][field].get('run_id')==run_id
                                or h['data'][field].get('record',{}).get('run_id')==run_id)]
                        return sorted(values,key=lambda v:json.dumps(v,ensure_ascii=False,sort_keys=True))
                    assert own(original_data) and own(original_data)==own(replay_data),kind
        finally:
            restored.close(); engine.dispose()
        return
    if scenario.startswith('writer_resume'):
        from bookfactory import scene_resume
        monkeypatch.setattr(scene_resume, 'ENABLED', True)
        jobs.execute.run(run_id)
        assert calls == ['glm-5.3']
        assert client.post(P + f'/jobs/{run_id}/pause').status_code == 200
        advisory = client.get(P + f'/jobs/{run_id}/resume-options')
        assert advisory.status_code == 200, advisory.text
        option = advisory.json()['options'][0]
        assert advisory.json()['method'] == 'writer-resume-options-v1'
        assert option['stage_index'] == 1 and option['target_kind'] == 'write'
        assert option['branch_id'] == branch_id and option['candidate'] is True
        response = client.post(P + f'/jobs/{run_id}/resume-from/1',
                               headers={'Idempotency-Key': 'branch-resume'})
        assert response.status_code == 202, response.text
        resumed = response.json()['id']
        assert client.post(P + f'/jobs/{run_id}/resume-from/1',
                           headers={'Idempotency-Key': 'branch-resume'}).json()['id'] == resumed
        with factory() as db:
            assert db.get(jobs.Run, run_id).status == 'cancelled'
            new = db.get(jobs.Run, resumed)
            assert new.source['branch_id'] == branch_id
            assert new.routing['sequence'][0] == 'scene_local_preflight'
            assert scene_pipeline_intent.valid(db, new)
        if scenario == 'writer_resume_stale':
            with factory.begin() as db:
                db.get(literature.Project, project).title = 'Изменённый источник'
            jobs.execute.run(resumed)
            with factory() as db:
                state = db.get(jobs.Run, resumed)
                assert state.status in {'paused_stale', 'paused_review'}, (state.status, state.error)
            assert calls == ['glm-5.3']
            return
        jobs.execute.run(resumed)
        assert calls == ['glm-5.3']
        if scenario == 'writer_resume_unknown':
            from fastapi import HTTPException
            monkeypatch.setattr(literature, 'save_ai_extractions',
                lambda *_a, **_kw: (_ for _ in ()).throw(HTTPException(409, 'synthetic rollback')))
            jobs.execute.run(resumed)
            with factory() as db:
                state = db.get(jobs.Run, resumed)
                assert state.status == 'unknown_remote_outcome', (state.status, state.error)
            assert calls == ['glm-5.3', 'glm-5.3-flash']
            jobs.execute.run(resumed)
            assert calls == ['glm-5.3', 'glm-5.3-flash']
            return
        import sys
        failures = []
        previous_trace = sys.gettrace()
        def trace_exception(frame, event, arg):
            if event == 'exception' and frame.f_code.co_filename.endswith(('jobs.py', 'writer_resume.py', 'scene_resume.py', 'scene_branch_contract.py')):
                kind, error, _ = arg
                if isinstance(error, Exception): failures.append((frame.f_code.co_name, frame.f_lineno, kind.__name__, str(error)))
            return trace_exception
        sys.settrace(trace_exception)
        try:
            jobs.execute.run(resumed)
        finally:
            sys.settrace(previous_trace)
        assert calls == ['glm-5.3', 'glm-5.3-flash']
        with factory() as db:
            state = db.get(jobs.Run, resumed)
            assert state.stage == 2, (state.status, state.error, failures)
        jobs.execute.run(resumed)
        with factory() as db:
            state = db.get(jobs.Run, resumed)
            assert state.stage == 3, (state.status, state.error, state.steps)
        assert calls == ['glm-5.3', 'glm-5.3-flash', 'deepseek-v4-pro']
        jobs.execute.run(resumed)
        with factory() as db:
            state = db.get(jobs.Run, resumed)
            assert state.stage == 4, (state.status, state.error, state.steps)
        assert calls == ['glm-5.3', 'glm-5.3-flash', 'deepseek-v4-pro', 'extra-expert']
        jobs.execute.run(resumed)
        with factory() as db:
            state = db.get(jobs.Run, resumed)
            assert state.stage == 5, (state.status, state.error, state.steps)
            verifier = state.routing['bindings']['quality_verifier']['model']
        assert calls[-1] == 'kimi-k3.1-pro'
        jobs.execute.run(resumed)
        with factory() as db:
            state = db.get(jobs.Run, resumed)
            assert state.stage == 6, (state.status, state.error, state.steps)
            assert state.steps[-1]['role'] == 'final_validate'
            assert state.steps[-1]['status'] != 'PASS'
        assert calls[-1] == verifier and calls.count('glm-5.3') == 1
        indexed=client.get(P+f'/jobs/{resumed}/scene-checkpoint-inputs')
        assert indexed.status_code==200,indexed.text
        index=indexed.json()
        assert index['method']=='scene-input-index-v1'
        local_roles = {'scene_local_preflight', 'final_validate'}
        assert {item['role'] for item in index['inputs']} == {
            'extractor', 'continuity_reviewer', 'style_reviewer', 'quality', 'quality_verifier', *local_roles}
        assert all(item['reusable'] is False for item in index['inputs'])
        archive = client.get(P + f'/projects/{project}/archive-export?include_evidence=true')
        assert archive.status_code == 200, archive.text
        from bookfactory.scene_checkpoint_key import scene_input_hash
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
            serialized=json.loads(zipped.read('project.json'))
        intent=next(item['data']['archived_scene_pipeline_intent']['intent'] for item in serialized['history']
            if item['kind']=='scene_pipeline_intent' and item['data']['archived_scene_pipeline_intent']['run_id']==resumed)
        plans=[entry['data'] for item in serialized['history'] if item['kind']=='scene_stage_evidence'
            and item['data']['archived_scene_stage_evidence']['run_id']==resumed
            for entry in item['data']['archived_scene_stage_evidence']['entries'] if entry['kind']=='plan']
        network_inputs = {(item['stage_index'], item['role'], item['input_hash'])
                          for item in index['inputs'] if item['role'] not in local_roles}
        assert network_inputs == {
            (plan['stage_index'],plan['role'],scene_input_hash(plan,intent)) for plan in plans}
        from bookfactory.archive_full import Archive, validate_archive
        for tamper in ('writer', 'branch'):
            with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
                altered = Archive.model_validate_json(zipped.read('project.json'))
            if tamper == 'writer':
                evidence = next(item for item in altered.history if item.kind == 'scene_stage_evidence'
                    and item.data.get('archived_scene_stage_evidence', {}).get('run_id') == run_id
                    and any(entry.get('kind') == 'transition' for entry in item.data['archived_scene_stage_evidence'].get('entries', [])))
                receipt = next(entry for entry in evidence.data['archived_scene_stage_evidence']['entries'] if entry.get('kind') == 'receipt')
                receipt['data']['response']['actual_model'] = 'forged'
            else:
                original = next(item for item in altered.history if item.kind == 'scene_pipeline_intent'
                    and item.data['archived_scene_pipeline_intent']['run_id'] == run_id)
                original.data['archived_scene_pipeline_intent']['intent']['branch_ancestry']['branch_id'] = 'forged'
            with pytest.raises(ValueError):
                validate_archive(altered, allow_original_canon=True)
        from test_restore_original_ids import client_for, post_archive
        restored, engine = client_for(tmp_path / 'branch-writer-resume.db')
        try:
            result = post_archive(restored, archive.content)
            assert result.status_code == 201, result.text
            again = restored.get(P + f'/projects/{project}/archive-export?include_evidence=true')
            assert again.status_code == 200, again.text
            with zipfile.ZipFile(io.BytesIO(again.content)) as zipped:
                restored_data=json.loads(zipped.read('project.json'))
            restored_intent=next(item['data']['archived_scene_pipeline_intent']['intent'] for item in restored_data['history']
                if item['kind']=='scene_pipeline_intent' and item['data']['archived_scene_pipeline_intent']['run_id']==resumed)
            restored_plans=[entry['data'] for item in restored_data['history'] if item['kind']=='scene_stage_evidence'
                and item['data']['archived_scene_stage_evidence']['run_id']==resumed
                for entry in item['data']['archived_scene_stage_evidence']['entries'] if entry['kind']=='plan']
            assert {(plan['stage_index'],plan['role'],scene_input_hash(plan,restored_intent))
                    for plan in restored_plans} == network_inputs
        finally:
            restored.close(); engine.dispose()
        return
    if scenario in ('batch_draft', 'portable_synthetic', 'batch_specialist_synthetic', 'batch_advisory_synthetic'):
        # Test-only identity shim: the actual synthetic records stay test.
        def batch_synthetic_identity(run, role, step):
            route = run.routing.get('bindings', {}).get(role, {})
            return step if (step.get('transport') == 'test' and step.get('provider') == route.get('provider')
                            and step.get('model') == route.get('model')
                            and step.get('actual_model') == route.get('resolved_model')) else None
        monkeypatch.setattr(literature, 'scene_step_identity', batch_synthetic_identity)
    scheduled, confirmations = [], []
    monkeypatch.setattr(jobs.execute, 'apply_async', lambda args, retry: scheduled.append(args[0]))
    monkeypatch.setattr(worker.execute, 'apply_async', lambda args, retry: confirmations.append(args[0]))
    with factory.begin() as db:
        db.get(jobs.Run, old_id).status = 'cancelled'
    for position in range(5):
        dispatcher.dispatch()
        with factory() as db:
            state = db.get(jobs.Run, run_id)
            diagnostic = (state.status, state.stage, state.error, state.due, calls, state.steps)
        assert scheduled == [run_id], diagnostic
        jobs.execute.run(scheduled.pop())
        if position == 0 and scenario == 'guided':
            with factory() as db:
                state = db.get(jobs.Run, run_id)
                assert (state.status, state.stage, state.error) == ('queued', 1, None)
                assert state.preview is None
                written, = state.steps
                assert (written['role'], written['actual_model'], written['transport']) == ('writer', 'glm-5.3', 'test')
                assert db.get(literature.Revision, written['result_revision_id']).text == 'Кот у окна.'
                receipt = db.scalar(select(scene_stage_evidence.SceneStageEvidence).where(
                    scene_stage_evidence.SceneStageEvidence.run_id == run_id,
                    scene_stage_evidence.SceneStageEvidence.kind == 'receipt'))
                assert receipt.data['response']['transport'] == 'test'
                guard = db.scalar(select(specialist_source_guard.SpecialistSourceFence).where(
                    specialist_source_guard.SpecialistSourceFence.run_id == run_id))
                assert guard.status == 'completed'
                transition = db.scalar(select(scene_stage_evidence.SceneStageEvidence).where(
                    scene_stage_evidence.SceneStageEvidence.run_id == run_id,
                    scene_stage_evidence.SceneStageEvidence.kind == 'transition'))
                assert 'extractor_entity_hints' not in transition.data['before_source']
                assert transition.data['after_source']['extractor_entity_hints'] == ['Кот', 'окна']
                assert transition.data['after_source']['style_cards']['character_voices']['Кот'] == {
                    'revision_id': voice_id, 'fields': {'speech': 'Короткие фразы'},
                    'locks': ['speech'], 'samples': []}
                assert scene_writer_provenance.valid_single_writer_transition(db, state)
        if position == 2 and verify_real_routing:
            paused = client.post(P + f'/jobs/{run_id}/pause')
            assert paused.status_code == 200, (paused.text,
                {key: value for key, value in client.get(P + f'/jobs/{run_id}').json().items()
                 if key in {'status', 'error', 'stage'}})
            detail = paused.json()
            assert detail['status'] == 'paused_user' and detail['completed_steps'] == 3
            resumed = client.post(P + f'/jobs/{run_id}/resume')
            assert resumed.status_code == 200 and resumed.json()['id'] == run_id, resumed.text
            assert resumed.json()['status'] == 'queued' and resumed.json()['steps'] == detail['steps']
        if position == 0 and scenario.endswith(('_pause', '_unknown')):
            assert calls == ['glm-5.3']
            pause = client.post(P + f'/campaigns/{campaign_id}/pause')
            assert pause.status_code == 200, pause.text
            with factory() as db:
                campaigns.tick_campaigns(db)
            with factory() as db:
                campaign = db.get(campaigns.Campaign, campaign_id)
                state = db.get(jobs.Run, run_id)
                assert campaign.status == 'paused_user' and campaign.job_id == run_id
                assert state.status == 'paused_user' and state.stage == 1
            from bookfactory import scene_resume
            monkeypatch.setattr(scene_resume, 'ENABLED', True)
            if scenario in ('guided_pause', 'semi_auto_pause'):
                preview = client.get(P + f'/jobs/{run_id}/resume-here')
                assert preview.status_code == 200 and not preview.json()['available']
                assert preview.json()['reason_code'] == 'unsupported_stage'
                assert 'Откройте кампанию на странице «Главы»' in preview.json()['reason']
            cross_run = client.post(P + f'/jobs/{run_id}/resume-from/1',
                                    headers={'Idempotency-Key': 'must-not-detach-campaign'})
            assert cross_run.status_code == 409, cross_run.text
            if scenario.endswith('_unknown'):
                with factory.begin() as db:
                    state = db.get(jobs.Run, run_id)
                    state.steps = [*state.steps, {'role':'extractor', 'stage_index':2,
                                                  'status':'unknown_remote_outcome'}]
                denied = client.post(P + f'/campaigns/{campaign_id}/resume')
                assert denied.status_code == 409, denied.text
                assert calls == ['glm-5.3']
                with factory() as db:
                    assert db.get(campaigns.Campaign, campaign_id).job_id == run_id
                    assert db.get(jobs.Run, run_id).status == 'paused_user'
                return
            resumed = client.post(P + f'/campaigns/{campaign_id}/resume')
            assert resumed.status_code == 200, resumed.text
            with factory() as db:
                campaign = db.get(campaigns.Campaign, campaign_id)
                state = db.get(jobs.Run, run_id)
                assert campaign.job_id == run_id and campaign.status == 'running'
                assert state.status == 'queued' and state.stage == 1
                assert not db.scalars(select(jobs.Run).where(jobs.Run.retry_of == run_id)).all()
    with factory() as db:
        run = db.get(jobs.Run, run_id)
        assert run.status == 'paused_review' and run.stage == 4, (run.status, run.error, run.stage, calls)
        assert not db.scalars(select(literature.Validation).where(literature.Validation.scene_id == scene,
            literature.Validation.coverage['role'].as_string() == 'style_reviewer')).all()
        if verify_real_routing:
            assert inplace_resume._routing_current(db, run)
            wrong_route = copy.deepcopy(run.routing)
            wrong_route['bindings']['style_reviewer']['family'] = 'responses'
            wrong_job = SimpleNamespace(scene_id=scene, project_id=project, kind=run.kind, routing=wrong_route)
            assert not inplace_resume._routing_current(db, wrong_job)
            with db.begin_nested() as probe:
                db.get(providers.Connection, connection_id).generation += 1
                db.flush()
                assert not inplace_resume._routing_current(db, run)
                probe.rollback()
    dispatcher.dispatch()
    assert len(confirmations) == 1
    worker.execute.run(confirmations[0])
    with factory() as db:
        task = db.get(style_confirmation_journal.StyleConfirmationTask, confirmations[0])
        assert task.status == 'succeeded' and task.input['binding']['model'] == 'kimi-k3.1-pro'
        rows = db.scalars(select(style_confirmation_journal.StyleConfirmationEvidence).where(
            style_confirmation_journal.StyleConfirmationEvidence.task_id == task.id)).all()
        assert next(row for row in rows if row.kind == 'raw').data['transport'] == 'test'
        assert db.get(jobs.Run, run_id).status == 'paused_review'
    assert calls.count('kimi-k3.1-pro') == 1
    if scenario in ('specialist_synthetic','advisory_synthetic'):
        # Synthetic transport stays test-only; an identity bypass is restricted to this fixture.
        from bookfactory import style_confirmation_apply, portable_scene_stage
        from bookfactory.portable_style_confirmation import capture as capture_confirmation
        def synthetic_bundle(db, task, revision):
            rows = db.scalars(select(style_confirmation_journal.StyleConfirmationEvidence).where(
                style_confirmation_journal.StyleConfirmationEvidence.task_id == task.id)).all()
            return capture_confirmation(task, rows, None, revision)
        monkeypatch.setattr(style_confirmation_apply, '_bundle', synthetic_bundle)
        with pytest.raises(ValueError):
            with factory.begin() as db: style_confirmation_apply.apply(db, confirmations[0])
        monkeypatch.setattr(portable_scene_stage, 'verify_style_after_writer', lambda *_a, **_kw: True)
        with factory.begin() as db: style_confirmation_apply.apply(db, confirmations[0])
        from bookfactory import scene_resume
        monkeypatch.setattr(scene_resume, 'ENABLED', True)
        expected = ((6,'dialogue_expert'),(7,'plot_expert'),(8,'character_expert'),(9,'emotional_expert'),(10,'linguist'),(11,'audience_expert'),(12,'literary_critic'),(13,'quality'),(14,'quality_verifier')) if scenario in ('advisory_synthetic', 'batch_advisory_synthetic') else ((6,'plot_expert'),(7,'quality'),(8,'quality_verifier'))
        for expected_stage, expected_role in expected:
            stage = expected_stage - 1
            assert client.post(P + f'/jobs/{run_id}/pause').status_code == 200
            preview = client.get(P + f'/jobs/{run_id}/resume-here')
            assert preview.json()['available'] and preview.json()['stage_index'] == stage, preview.text
            headers = {'Idempotency-Key': f'continue-specialist-{stage}'}
            wrong = client.post(P + f'/jobs/{run_id}/resume-here/{stage + 1}', headers=headers)
            assert wrong.status_code == 409, wrong.text
            before = len(calls)
            for attempt in range(2):
                result = client.post(P + f'/jobs/{run_id}/resume-here/{stage}', headers=headers)
                assert result.status_code == 202 and result.json()['id'] == run_id, (attempt, result.text)
            assert len(calls) == before
            jobs.execute.run(run_id)
            with factory() as db:
                current = db.get(jobs.Run, run_id)
                assert current.stage == expected_stage, (current.status, current.error, current.stage, calls)
                stage_records=[step for step in current.steps if step.get('stage_index') == expected_stage - 1]
                assert len(stage_records) == 1 and stage_records[0]['role'] == expected_role
                assert stage_records[0]['status'] == 'succeeded' and stage_records[0]['transport'] == 'test'
                if expected_role == 'quality_verifier':
                    final = current.steps[-1]
                    assert final['role'] == 'final_validate' and final['status'] in {'FAIL','INCONCLUSIVE'}
        if scenario == 'specialist_synthetic': assert calls.count('extra-expert') == 1
        if scenario in ('advisory_synthetic', 'batch_advisory_synthetic'):
            with factory() as db:
                current=db.get(jobs.Run,run_id)
                observations=[step for step in current.steps if step.get('advisory') is True]
                assert len(observations)==7 and observations[0]['output']['findings'][0]['severity']=='HIGH'
                primary=next(step for step in current.steps if step.get('role')=='quality')
                verifier=next(step for step in current.steps if step.get('role')=='quality_verifier')
                assert primary['actual_model']=='deepseek-v4-pro' and verifier['actual_model']=='glm-5.3-flash'
                assert primary['output']['findings']==[] and verifier['output']['findings']==[]
                assert primary['transport']==verifier['transport']=='test'
            final_calls=[entry for entry in delivered if entry[0] in ('deepseek-v4-pro','glm-5.3-flash')
                         and 'литературный эксперт' not in entry[1].lower()
                         and entry[3] and 'coverage' in entry[3].get('properties',{})]
            assert len(final_calls)==2 and all(
                'specialist_reports' not in entry[2]
                and 'Тестовое неподтверждённое замечание' not in entry[1] + entry[2]
                and json.dumps('Тестовое неподтверждённое замечание')[1:-1] not in entry[2]
                for entry in final_calls
            )
        assert calls.count('kimi-k3.1-pro') == 2  # independent style check and literary critic
        archive = client.get(P + f'/projects/{project}/archive-export?include_evidence=true')
        assert archive.status_code == 200, archive.text
        if scenario in ('advisory_synthetic', 'batch_advisory_synthetic'):
            from bookfactory.archive_full import Archive,validate_archive
            with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
                saved=Archive.model_validate_json(zipped.read('project.json'))
            damaged=copy.deepcopy(saved)
            finding=next(e for h in damaged.history if h.kind=='scene_stage_evidence'
                for e in h.data['archived_scene_stage_evidence']['entries']
                if e.get('kind')=='special_result' and e.get('data',{}).get('record',{}).get('advisory'))
            finding['data']['record']['advisory']=False
            with pytest.raises(ValueError): validate_archive(damaged,allow_original_canon=True)
        from test_restore_original_ids import client_for, post_archive
        restored, engine = client_for(tmp_path / 'specialist-profile.db')
        try:
            response = post_archive(restored, archive.content)
            assert response.status_code == 201, response.text
            replay = restored.get(P + f'/projects/{project}/archive-export?include_evidence=true')
            assert replay.status_code == 200, replay.text
        finally:
            restored.close(); engine.dispose()
        return
    if scenario in ('portable_synthetic', 'batch_specialist_synthetic', 'batch_advisory_synthetic'):
        # Even if the first application gate is replaced in the test, the
        # portable chain must reject a synthetic confirmation as authority.
        from bookfactory import style_confirmation_apply
        from bookfactory.portable_style_confirmation import capture as capture_confirmation
        def synthetic_bundle(db, task, revision):
            rows = db.scalars(select(style_confirmation_journal.StyleConfirmationEvidence).where(
                style_confirmation_journal.StyleConfirmationEvidence.task_id == task.id)).all()
            return capture_confirmation(task, rows, None, revision)
        monkeypatch.setattr(style_confirmation_apply, '_bundle', synthetic_bundle)
        with pytest.raises(ValueError):
            with factory.begin() as db:
                style_confirmation_apply.apply(db, confirmations[0])
        with factory() as db:
            current = db.get(jobs.Run, run_id)
            assert current.status == 'paused_review' and current.stage == 4
            assert all(step.get('transport') in (None, 'local', 'test') for step in current.steps)
        # Test-only identity bypass: continue exercising serialization while
        # all stored receipts remain transport=test. This is not qualification.
        from bookfactory import portable_scene_stage
        monkeypatch.setattr(portable_scene_stage, 'verify_style_after_writer', lambda *_a, **_kw: True)
        with factory.begin() as db:
            style_confirmation_apply.apply(db, confirmations[0])
        def synthetic_final(db, project_id, scene_id, revision_id, source, steps, run):
            coverage = {'kind': 'final_validation', 'not_run': [], 'branch_id': branch_id,
                        'source_manifest_hash': literature.manifest_hash(source)}
            obj = literature.Validation(id=literature.uid(), project_id=project_id, scene_id=scene_id,
                                        revision_id=revision_id, status='PASS', coverage=coverage, issues=[])
            db.add(obj); db.flush()
            return literature.validation_json(obj)
        monkeypatch.setattr(literature, 'final_validate', synthetic_final)
        for expected_stage in (tuple(range(6, 15)) if scenario == 'batch_advisory_synthetic' else (6, 7, 8, 9) if scenario == 'batch_specialist_synthetic' else (6, 7)):
            jobs.execute.run(run_id)
            with factory() as db:
                current = db.get(jobs.Run, run_id)
                assert current.stage == expected_stage, (current.status, current.error, current.stage, calls)
                if expected_stage == (13 if scenario == 'batch_advisory_synthetic' else 8 if scenario == 'batch_specialist_synthetic' else 6):
                    result = next(s for s in current.steps if s.get('role') == 'quality')
                    assert result['reviewer_role'] == ('final_reviewer' if scenario == 'batch_advisory_synthetic' else 'literary_critic')
                    assert result['actual_model'] == ('deepseek-v4-pro' if scenario == 'batch_advisory_synthetic' else 'kimi-k3.1-pro') and result['transport'] == 'test'
        # Snapshot this fixture as a stopped, unqualified campaign; never
        # export the test run as a completed provider-backed campaign.
        from bookfactory import campaigns
        with factory.begin() as db:
            campaign = db.get(campaigns.Campaign, campaign_id)
            campaign.status, campaign.job_id = 'cancelled', None
        archive = client.get(P + f'/projects/{project}/archive-export?include_evidence=true')
        assert archive.status_code == 200, archive.text
        from bookfactory.archive_full import Archive
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
            archived = Archive.model_validate_json(zipped.read('project.json'))
        revisions = {rev.id: rev for rev in archived.revisions}
        with factory() as db:
            current = db.get(jobs.Run, run_id)
            frozen = {key: copy.deepcopy(getattr(current, key)) for key in ('id', 'project_id', 'scene_id', 'kind',
                      'source', 'routing', 'steps')}
        assert frozen['steps'][-1]['role'] == 'final_validate' and frozen['steps'][-1]['status'] == 'PASS'
        if scenario == 'batch_advisory_synthetic':
            observations = [step for step in frozen['steps'] if step.get('advisory') is True]
            assert len(observations) == 7 and observations[0]['output']['findings'][0]['severity'] == 'HIGH'
            final_calls = [entry for entry in delivered if entry[0] in ('deepseek-v4-pro', 'glm-5.3-flash')
                           and 'литературный эксперт' not in entry[1].lower()
                           and entry[3] and 'coverage' in entry[3].get('properties', {})]
            assert len(final_calls) == 2 and all('specialist_reports' not in entry[2]
                and json.dumps('Тестовое неподтверждённое замечание')[1:-1] not in entry[2]
                for entry in final_calls)
        intents = [h.data['archived_scene_pipeline_intent'] for h in archived.history
                   if h.kind == 'scene_pipeline_intent' and h.data['archived_scene_pipeline_intent']['run_id'] == run_id]
        assert len(intents) == 1
        # A completed status is only a local fixture for replay of the saved
        # stage graph; it is never persisted or exported as provider evidence.
        intents[0]['run_status'], intents[0]['run_error'] = 'succeeded', None
        from bookfactory import portable_batch_pipeline
        with pytest.raises(ValueError, match='транспорта'):
            portable_batch_pipeline.verify(frozen, project, revisions, archived.history)
        monkeypatch.setattr(portable_batch_pipeline, '_provider_transport',
                            lambda raw: isinstance(raw, dict) and raw.get('transport') == 'test')
        def synthetic_identity(run, role, step):
            route = run.routing.get('bindings', {}).get(role, {})
            return step if (step.get('transport') == 'test' and step.get('provider') == route.get('provider')
                            and step.get('model') == route.get('model')
                            and step.get('actual_model') == route.get('resolved_model')) else None
        monkeypatch.setattr(literature, 'scene_step_identity', synthetic_identity)
        monkeypatch.setattr(literature, 'distinct_scene_reviewers',
                            lambda a, b: a.get('transport') == b.get('transport') == 'test'
                            and a.get('actual_model') != b.get('actual_model'))
        assert portable_batch_pipeline.verify(frozen, project, revisions, archived.history)
        if scenario in ('batch_specialist_synthetic', 'batch_advisory_synthetic'):
            for expert_role in ('plot_expert', 'linguist'):
                expert_step = next(step for step in frozen['steps'] if step.get('role') == expert_role)
                assert expert_step['transport'] == 'test'
                without_expert = [h for h in archived.history if not (h.kind == 'scene_stage_evidence'
                    and any(entry.get('kind') == 'special_result' and entry.get('data',{}).get('record',{}).get('role') == expert_role
                            for entry in h.data['archived_scene_stage_evidence']['entries']))]
                with pytest.raises(ValueError):
                    portable_batch_pipeline.verify(frozen, project, revisions, without_expert)
                damaged_expert = copy.deepcopy(archived.history)
                expert_entry = next(entry for h in damaged_expert if h.kind == 'scene_stage_evidence'
                    for entry in h.data['archived_scene_stage_evidence']['entries'] if entry.get('kind') == 'special_result'
                    and entry.get('data',{}).get('record',{}).get('role') == expert_role)
                expert_entry['data']['record']['actual_model'] = 'tampered'
                with pytest.raises(ValueError):
                    portable_batch_pipeline.verify(frozen, project, revisions, damaged_expert)
        altered_route = copy.deepcopy(frozen)
        altered_route['routing']['editor_regression_guard_method'] = 'forged'
        with pytest.raises(ValueError, match='Замороженный маршрут'):
            portable_batch_pipeline.verify(altered_route, project, revisions, archived.history)
        if scenario == 'batch_advisory_synthetic':
            altered_route = copy.deepcopy(frozen)
            altered_route['routing']['branch_observations_method'] = 'forged'
            with pytest.raises(ValueError, match='Замороженный маршрут'):
                portable_batch_pipeline.verify(altered_route, project, revisions, archived.history)
        # Use the test-only final report for the v3 envelope; no real model
        # response or publication approval is asserted by this fixture.
        from types import SimpleNamespace
        from bookfactory import batch_draft_guard, portable_batch_warnings
        revision = revisions[frozen['source']['scene_revision_id']]
        final = frozen['steps'][-1]['output']; coverage = final['coverage']
        report = SimpleNamespace(id=final['id'], project_id=project, scene_id=scene,
            revision_id=revision.id, status=final['status'], coverage=coverage, issues=final['issues'])
        head = SimpleNamespace(branch_id=branch_id, scene_id=scene, draft_revision_id=revision.id,
                               accepted_revision_id=None)
        frozen['status'], frozen['error'] = 'succeeded', None
        row = SimpleNamespace(**frozen)
        pin = batch_draft_guard.capture(project, branch_id, scene, head, revision, row, report,
                                        frozen['source'], method='batch-draft-pin-v2')
        value = {'method': portable_batch_warnings.PIPELINE_METHOD, 'campaign_id': campaign_id,
            'project_id': project, 'chapter_id': chapter, 'branch_id': branch_id, 'scene_ids': [scene],
            'cursor': 1, 'status': 'needs_audit', 'warnings': [], 'entries': [{'pin': pin,
                'head': vars(head), 'run': frozen, 'report': vars(report)}]}
        bundle = {'value': value, 'sha256': literature.manifest_hash(value)}
        assert portable_batch_warnings.verify(bundle, project, revisions, archived.history)
        if scenario == 'batch_advisory_synthetic':
            historical = copy.deepcopy(value)
            historical.update(method=portable_batch_warnings.HISTORICAL_PIPELINE_METHOD, unfinished_run=None)
            historical_bundle = {'value': historical, 'sha256': literature.manifest_hash(historical)}
            assert portable_batch_warnings.verify(historical_bundle, project, revisions, archived.history)
            damaged_history = copy.deepcopy(historical_bundle)
            damaged_history['value']['entries'][0]['run']['routing']['branch_observations_method'] = 'forged'
            damaged_history['sha256'] = literature.manifest_hash(damaged_history['value'])
            with pytest.raises(ValueError):
                portable_batch_warnings.verify(damaged_history, project, revisions, archived.history)
        altered_marker = copy.deepcopy(bundle)
        altered_marker['value']['entries'][0]['run']['routing']['batch_draft']['cursor'] = 1
        altered_marker['sha256'] = literature.manifest_hash(altered_marker['value'])
        with pytest.raises(ValueError, match='позицией'):
            portable_batch_warnings.verify(altered_marker, project, revisions, archived.history)
        without_confirmation = [h for h in archived.history if h.kind != 'style_confirmation']
        with pytest.raises(ValueError):
            portable_batch_pipeline.verify(frozen, project, revisions, without_confirmation)
        with pytest.raises(ValueError):
            portable_batch_warnings.verify(bundle, project, revisions, without_confirmation)
        damaged = copy.deepcopy(archived.history)
        confirmation = next(h.data['archived_style_confirmation'] for h in damaged if h.kind == 'style_confirmation')
        next(e for e in confirmation['entries'] if e['kind'] == 'raw')['data']['actual_model'] = 'tampered'
        with pytest.raises(ValueError):
            portable_batch_pipeline.verify(frozen, project, revisions, damaged)
        # Round-trip an explicitly synthetic archive entirely within isolated
        # test databases. Its receipts remain test and no task is recreated.
        import hashlib
        from bookfactory import archive_full
        campaign_history = next(h for h in archived.history if h.kind == 'campaign'
                                and h.data.get('origin_ref') == campaign_id)
        campaign_history.data.update(status='needs_audit', cursor=1, run_ref=None)
        run_history = next(h for h in archived.history if h.kind == 'run' and h.data.get('origin_ref') == run_id)
        run_history.data['status'] = 'succeeded'
        archived.history.append(archive_full.HistoryRecord(id=campaign_id, kind='batch_warning',
            data={'archived_batch_warning': historical_bundle if scenario == 'batch_advisory_synthetic' else bundle}))
        archive_full.validate_archive(archived, allow_original_canon=True)
        with zipfile.ZipFile(io.BytesIO(archive.content)) as original_zip:
            manifest = json.loads(original_zip.read('manifest.json'))
            evidence_bytes = original_zip.read('evidence.json')
        payload = archived.model_dump_json().encode()
        manifest['sha256'] = hashlib.sha256(payload).hexdigest()
        manifest['content_sha256'] = archive_full.content_hash(archived)
        payload_zip = io.BytesIO()
        with zipfile.ZipFile(payload_zip, 'w') as zipped:
            zipped.writestr('manifest.json', json.dumps(manifest))
            zipped.writestr('project.json', payload)
            zipped.writestr('evidence.json', evidence_bytes)
        from test_restore_original_ids import client_for, post_archive
        restored, engine = client_for(tmp_path / 'completed-batch-synthetic.db')
        try:
            result = post_archive(restored, payload_zip.getvalue())
            assert result.status_code == 201, result.text
            again = restored.get(P + f'/projects/{project}/archive-export?include_evidence=true')
            assert again.status_code == 200, again.text
            with zipfile.ZipFile(io.BytesIO(again.content)) as zipped:
                result_data = json.loads(zipped.read('project.json'))
            saved = next(h['data']['archived_batch_warning'] for h in result_data['history']
                         if h['kind'] == 'batch_warning' and h['id'] == campaign_id)
            assert saved['value']['method'] == (portable_batch_warnings.HISTORICAL_PIPELINE_METHOD
                if scenario == 'batch_advisory_synthetic' else portable_batch_warnings.PIPELINE_METHOD)
            assert saved['value']['entries'][0]['run']['steps'][0]['transport'] == 'test'
        finally:
            restored.close(); engine.dispose()
        return
    if scenario in ('guided', 'semi_auto', 'batch_draft', 'guided_pause', 'semi_auto_pause', 'guided_unknown', 'semi_auto_unknown'):
        return  # The intentionally paused campaign has no completed warning archive yet.
    archive = client.get(P + f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code == 200, archive.text
    if scenario == 'complete':
        from bookfactory.archive_full import Archive, validate_archive
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
            serialized = zipped.read('project.json')
        for field, failure in (
            ('extractor_entity_hints', 'Подсказки о сущностях'),
            ('style', 'Контекст черновика'),
            ('voice', 'Паспорт голоса не соответствует архивной ревизии'),
        ):
            altered = Archive.model_validate_json(serialized)
            entry, = [entry for row in altered.history if row.kind == 'scene_stage_evidence'
                      and row.data['archived_scene_stage_evidence']['run_id'] == run_id
                      for entry in row.data['archived_scene_stage_evidence']['entries']
                      if entry['kind'] == 'transition']
            transition = entry['data']
            after = transition['after_source']
            assert transition['text_context_proof']['voice_cards'][0]['id'] == voice_id
            if field == 'voice':
                transition['text_context_proof']['voice_cards'][0]['fields']['speech'] = 'Другой голос'
                after['style_cards']['character_voices']['Кот']['fields']['speech'] = 'Другой голос'
            elif field == 'style':
                after['style']['content'] = 'Другой стиль'
            else:
                after[field] = ['Сова']
            entry['data_hash'] = literature.manifest_hash(transition)
            with pytest.raises(ValueError, match=failure):
                validate_archive(altered, allow_original_canon=True)
    from test_restore_original_ids import client_for, post_archive
    restored, engine = client_for(tmp_path / 'branch-api-archive.db')
    try:
        result = post_archive(restored, archive.content)
        assert result.status_code == 201, result.text
        exported = restored.get(P + f'/projects/{project}/archive-export?include_evidence=true')
        assert exported.status_code == 200, exported.text
        with zipfile.ZipFile(io.BytesIO(exported.content)) as zipped:
            payload = json.loads(zipped.read('project.json'))
        assert any(row['kind'] == 'style_confirmation' for row in payload['history'])
        with factory() as db:
            assert db.get(literature.Scene, scene).accepted_revision_id is None
    finally:
        restored.close(); engine.dispose()
