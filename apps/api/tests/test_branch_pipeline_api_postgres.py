"""Exercise the user's frozen role assignments through the real private API.

No provider request is made; any transport evidence in other tests is marked test.
"""
import os
import pytest
from bookfactory import jobs, literature, providers, scene_branch_contract
from bookfactory import scene_stage_evidence, scene_writer_provenance, specialist_source_guard
from bookfactory import style_confirmation_journal, style_confirmation_runner, scene_pipeline_intent
from test_private_workspace import P, site  # noqa: F401
from test_job_model_trace import trace_job  # noqa: F401
from test_style_confirmation_journal_postgres import install


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'), reason='PostgreSQL required')
@pytest.mark.parametrize('extra', [False, True])
def test_branch_api_freezes_terminal_critic_or_refuses_extra_pass(trace_job, monkeypatch, extra):
    client, factory, project, _, old_id, _ = trace_job
    install(factory, monkeypatch)
    for module in (scene_branch_contract, scene_stage_evidence, scene_writer_provenance,
                   specialist_source_guard, style_confirmation_journal, style_confirmation_runner):
        monkeypatch.setattr(module, 'ENABLED', True)
    with factory() as db:
        book = db.get(literature.Scene, db.get(jobs.Run, old_id).scene_id).book_id
    scene = client.post(P + f'/projects/{project}/books/{book}/scenes',
                        json={'title': 'Тестовая сцена', 'text': ''}).json()['id']
    path = P + f'/projects/{project}/documents'
    for kind in ('style', 'plan'):
        response = client.post(path, json={'kind': kind, 'title': kind, 'content': 'Тестовые указания'})
        assert response.status_code == 201, response.text
        document = response.json()['id']
        assert client.post(path + '/' + document + '/approve').status_code == 200
    assert client.put(P + f'/projects/{project}/scenes/{scene}/scope',
                      json={'plan_id': document}).status_code == 200
    with factory.begin() as db:
        from bookfactory.branches import Branch, BranchHead
        parent = db.query(Branch).filter_by(project_id=project, is_main=True).one()
        heads = db.query(BranchHead).filter_by(branch_id=parent.id).all()
        snapshot = {h.scene_id: {'draft_revision_id': h.draft_revision_id,
                                'accepted_revision_id': h.accepted_revision_id} for h in heads}
        branch = Branch(id=literature.uid(), project_id=project, title='Тест', is_main=False,
                        parent_id=parent.id, parent_snapshot=snapshot, canon_head_id=parent.canon_head_id)
        db.add(branch); db.flush()
        original = db.get(literature.Scene, scene)
        db.add(BranchHead(branch_id=branch.id, scene_id=scene, draft_revision_id=original.revision_id,
                          accepted_revision_id=original.accepted_revision_id))
        connection_id = providers.uid()
        db.add(providers.Connection(id=connection_id, provider='ollama', name='Synthetic', generation=1))
        db.flush()
        models = ('glm-5.3', 'glm-5.3-flash', 'deepseek-v4-pro', 'kimi-k3.1-pro', 'extra-expert')
        for model in models:
            db.add(providers.Catalog(connection_id=connection_id, model=model, name=model,
                raw={}, methods=[], probes={'resolved/chatCompletions': model,
                                             'chatCompletions/structured': {'result': 'supported', 'generation': 1}}))
        roles = {'writer': 'glm-5.3', 'extractor': 'glm-5.3-flash',
                 'continuity_reviewer': 'deepseek-v4-pro', 'style_reviewer': 'glm-5.3',
                 'literary_critic': 'kimi-k3.1-pro'}
        if extra:
            roles['plot_expert'] = 'extra-expert'
        db.add(providers.Profile(scope='book:' + book, preset='custom',
            bindings={role: {'connection_id': connection_id, 'model': model} for role, model in roles.items()}))
        branch_id = branch.id
    # Capability metadata is synthetic; the profile and all routing selection are real.
    from bookfactory import capabilities
    monkeypatch.setattr(providers, 'require_operation', lambda *_a, **_kw: None)
    monkeypatch.setattr(capabilities, 'manual', lambda *_a, **_kw: None)
    from types import SimpleNamespace
    def binding(_db, selected):
        model = selected['model']
        return (SimpleNamespace(id=connection_id, provider='ollama', generation=1),
                SimpleNamespace(model=model, input_limit=64000, output_limit=32000,
                                probes={'resolved/chatCompletions': model}), 'chatCompletions')
    monkeypatch.setattr(jobs, 'get_binding', binding)
    response = client.post(P + '/jobs', json={'project_id': project, 'scene_id': scene,
        'kind': 'write', 'branch_id': branch_id, 'scene_pipeline': 'local-preflight-v1'})
    if extra:
        assert response.status_code == 409 and 'Экспертные проходы' in response.text, response.text
        return
    assert response.status_code == 202, response.text
    with factory() as db:
        run = db.get(jobs.Run, response.json()['id'])
        assert run.routing['bindings']['quality']['model'] == 'kimi-k3.1-pro'
        assert run.routing['bindings']['literary_critic']['model'] == 'kimi-k3.1-pro'
        assert 'specialists' not in run.routing
        assert scene_pipeline_intent.valid(db, run)
        intent = db.query(scene_pipeline_intent.ScenePipelineIntent).filter_by(run_id=run.id).one()
        assert intent.intent['self_style_candidate_method'] == 'style-self-candidate-v1'
