"""Explicit project scope for the optional second edit cycle; no model calls."""
import copy
import os
import pytest
from sqlalchemy import select
from bookfactory import jobs, literature, providers, scene_editor_resume, scene_edit_provenance, scene_stage_evidence, scene_writer_provenance
from test_job_model_trace import trace_job  # noqa:F401
from test_private_workspace import P, site  # noqa:F401
from test_scene_resume import v2_real_migrations  # noqa:F401


@pytest.mark.parametrize('case',['matching','other_project','invalid_scope','global','no_baseline','specialists','original_disabled'])
def test_next_cycle_marker_and_worker_scope(trace_job,monkeypatch,v2_real_migrations,case):
    if not os.getenv('BOOKFACTORY_TEST_POSTGRES'): pytest.skip('Требуется PostgreSQL')
    client,factory,project,connection,old_id,bindings=trace_job
    for module in (scene_edit_provenance,scene_stage_evidence,scene_writer_provenance,scene_editor_resume):
        monkeypatch.setattr(module,'ENABLED',True)
    monkeypatch.setattr(scene_editor_resume,'ORIGINAL_AVAILABLE',case!='original_disabled')
    monkeypatch.setattr(scene_editor_resume,'NEXT_AVAILABLE',True)
    scope=('22222222-2222-4222-8222-222222222222' if case=='other_project' else
           'invalid' if case=='invalid_scope' else '' if case=='global' else project)
    monkeypatch.setattr(scene_editor_resume,'NEXT_PROJECT_ID',scope)
    with factory.begin() as s:
        book=s.get(literature.Scene,s.get(jobs.Run,old_id).scene_id).book_id
        for model in ('writer','editor','regression'):
            s.add(providers.Catalog(connection_id=connection,model=model,name=model,input_limit=64000,raw={},methods=[],probes={
                'responses/stream':{'result':'supported','generation':1},
                'responses/structured':{'result':'supported','generation':1},'resolved/responses':'version-'+model}))
        for model in s.scalars(select(providers.Catalog)).all(): model.input_limit=64000
        chosen=copy.deepcopy(bindings)
        chosen.update({role:{'connection_id':connection,'model':role} for role in ('writer','editor')})
        chosen['regression_reviewer']={'connection_id':connection,'model':'regression'}
        if case=='specialists': chosen['literary_critic']={'connection_id':connection,'model':'new-setting'}
        s.add(providers.Profile(scope=project,preset='custom',bindings=chosen))
    created=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Начальный текст.'})
    assert created.status_code==201,created.text
    scene=created.json()
    if case!='no_baseline':
        with factory.begin() as s:
            literature.save_ai_draft(s,project,scene['id'],scene['revision_id'],'Уточнённый текст.',None,revision_source='reviewed_edit')
    for kind in ('style','plan'):
        document=client.post(P+f'/projects/{project}/documents',json={'kind':kind,'title':kind,'content':'Тест'}).json()
        assert client.post(P+f'/projects/{project}/documents/{document["id"]}/approve').status_code==200
    assert client.put(P+f'/projects/{project}/scenes/{scene["id"]}/scope',json={'plan_id':document['id']}).status_code==200
    response=client.post(P+'/jobs',json={'project_id':project,'scene_id':scene['id'],'kind':'write',
        'scene_pipeline':'local-preflight-v1'},headers={'Idempotency-Key':'scoped-editor'})
    assert response.status_code==202,response.text
    run_id=response.json()['id']
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert bool(run.routing.get('editor_next_cycle_method'))==(case in {'matching','global'})
        assert run.routing.get('editor_regression_guard_method')==scene_editor_resume.GUARD_METHOD
    if case=='matching':
        monkeypatch.setattr(scene_editor_resume,'NEXT_PROJECT_ID','22222222-2222-4222-8222-222222222222')
        monkeypatch.setattr(jobs,'adapter',lambda *_:pytest.fail('Scope change must not call a model'))
        jobs.execute.run(run_id)
        with factory() as s:
            run=s.get(jobs.Run,run_id)
            assert run.status=='paused_stale' and run.stage==0 and not run.steps
            assert 'отключён для этого проекта' in run.error
