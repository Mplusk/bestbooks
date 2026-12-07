"""PostgreSQL/HTTP archive test using synthetic revisions and no model calls."""
import io
import os
import zipfile
import copy

import pytest
from sqlalchemy import select

from bookfactory import jobs, literature, providers, scene_edit_provenance, scene_editor_resume, scene_writer_provenance
from bookfactory import scene_stage_evidence
from test_private_workspace import P, site  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401
from test_scene_resume import v2_real_migrations  # noqa:F401


def test_frozen_editor_ancestry_survives_archive_and_rejects_tampering(trace_job,monkeypatch,tmp_path,v2_real_migrations):
    if not os.getenv('BOOKFACTORY_TEST_POSTGRES'):
        pytest.skip('Требуется PostgreSQL с защитой источника')
    from bookfactory import scene_pipeline_intent
    client,factory,project,connection,old_id,bindings=trace_job
    monkeypatch.setattr(scene_stage_evidence,'ENABLED',True)
    monkeypatch.setattr(scene_edit_provenance,'ENABLED',True)
    monkeypatch.setattr(scene_editor_resume,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'ENABLED',True)
    with factory() as db:
        book=db.get(literature.Scene,db.get(jobs.Run,old_id).scene_id).book_id
    with factory.begin() as db:
        for model in ('writer','editor','regression'):
            db.add(providers.Catalog(connection_id=connection,model=model,name=model,raw={},methods=[],probes={
                'responses/stream':{'result':'supported','generation':1},
                'responses/structured':{'result':'supported','generation':1},'resolved/responses':'version-'+model}))
        chosen=copy.deepcopy(bindings)
        chosen.update({role:{'connection_id':connection,'model':role} for role in ('writer','editor')})
        chosen['regression_reviewer']={'connection_id':connection,'model':'regression'}
        db.add(providers.Profile(scope=project,preset='custom',bindings=chosen))
    created=client.post(P+f'/projects/{project}/books/{book}/scenes',json={
        'title':'Тест предков','text':'Письмо осталось у окна.'})
    assert created.status_code==201,created.text
    scene=created.json()['id']; baseline=created.json()['revision_id']
    for kind in ('style','plan'):
        doc=client.post(P+f'/projects/{project}/documents',json={'kind':kind,'title':kind,'content':'Тест'}).json()
        assert client.post(P+f'/projects/{project}/documents/{doc["id"]}/approve').status_code==200
    assert client.put(P+f'/projects/{project}/scenes/{scene}/scope',json={'plan_id':doc['id']}).status_code==200
    with factory.begin() as db:
        head=literature.save_ai_draft(db,project,scene,baseline,'Письмо осталось на широком окне.','synthetic')
    started=client.post(P+'/jobs',json={'project_id':project,'scene_id':scene,'kind':'write',
        'scene_pipeline':'local-preflight-v1'},headers={'Idempotency-Key':'frozen-editor-history'})
    assert started.status_code==202,started.text
    run_id=started.json()['id']
    with factory() as db:
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run_id))
        ancestry=intent.intent['editor_ancestry']
        assert ancestry['head_id']==head and ancestry['baseline_id']==baseline
        assert [node['id'] for node in ancestry['revisions']]==[head,baseline]
    jobs.execute.run(run_id)  # local preflight, never a provider request
    archived=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archived.status_code==200,archived.text
    from bookfactory.archive_full import Archive,validate_archive
    with zipfile.ZipFile(io.BytesIO(archived.content)) as zipped:
        data=Archive.model_validate_json(zipped.read('project.json'))
    record=next(item for item in data.history if item.kind=='scene_pipeline_intent'
                and item.data['archived_scene_pipeline_intent']['run_id']==run_id)
    record.data['archived_scene_pipeline_intent']['intent']['editor_ancestry']['baseline_id']=head
    record.data['archived_scene_pipeline_intent']['intent_hash']=literature.manifest_hash(
        record.data['archived_scene_pipeline_intent']['intent'])
    with pytest.raises(ValueError): validate_archive(data,allow_original_canon=True)
    from test_restore_original_ids import client_for,post_archive
    restored,engine=client_for(tmp_path/'editor-ancestry.db')
    try:
        result=post_archive(restored,archived.content)
        assert result.status_code==201,result.text
        result=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert result.status_code==200,result.text
    finally:
        restored.close(); engine.dispose()
