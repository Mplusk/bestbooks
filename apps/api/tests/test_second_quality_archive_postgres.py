"""Archive second literary quality using the synthetic fenced worker fixture."""
import copy
import io
import json
import os
import zipfile
import pytest
from sqlalchemy import select
from bookfactory import jobs, literature
from test_private_workspace import P, site  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401
from test_scene_resume import v2_real_migrations  # noqa:F401
from test_real_initial_edit_cycle import test_real_existing_scene_reaches_postedit_review as build_second_quality
from test_real_initial_edit_cycle import archived_stage_manifest


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='PostgreSQL required')
def test_second_quality_archive_roundtrip(trace_job,monkeypatch,tmp_path,request):
    # Case 123's fixture uses synthetic transport; no provider is contacted.
    build_second_quality(trace_job,monkeypatch,tmp_path,123,request)
    client,factory,project,_,_,_=trace_job
    with factory() as db:
        runs=db.scalars(select(jobs.Run).where(jobs.Run.project_id==project,jobs.Run.kind=='write')).all()
        assert len(runs)==1
        run=runs[0]; run_id=run.id; revision=run.source['scene_revision_id']
        assert run.stage==23 and run.steps[-1]['role']=='quality' and run.steps[-1]['transport']=='test'
        assert db.get(literature.Scene,run.scene_id).revision_id==run.routing['provisional_base']
    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code==200,archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        document=json.loads(zipped.read('project.json'))
    def quality_group(data):
        groups=[h['data']['archived_scene_stage_evidence'] for h in data['history']
                if h['kind']=='scene_stage_evidence' and 'archived_scene_stage_evidence' in h['data']
                and h['data']['archived_scene_stage_evidence'].get('run_id')==run_id
                and any(e['kind']=='start' and e['data'].get('stage_index')==22
                        and e['data'].get('role')=='quality'
                        for e in h['data']['archived_scene_stage_evidence']['entries'])]
        assert len(groups)==1
        return groups[0]
    group=quality_group(document)
    result=next(e['data'] for e in group['entries'] if e['kind']=='quality_result')
    receipt=next(e['data'] for e in group['entries'] if e['kind']=='receipt')
    assert receipt['response']['transport']=='test'
    assert result['record']['transport']=='test' and result['record']['target_revision_id']==revision
    from bookfactory.archive_full import Archive,validate_archive
    validate_archive(Archive.model_validate(document),allow_original_canon=True)
    from test_restore_original_ids import client_for,post_archive
    restored,engine=client_for(tmp_path/'second-quality-archive.db')
    try:
        imported=post_archive(restored,archive.content)
        assert imported.status_code==201,imported.text
        repeated=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert repeated.status_code==200,repeated.text
        assert archived_stage_manifest(repeated.content)==archived_stage_manifest(archive.content)
    finally:
        restored.close();engine.dispose()
    for mode in ('missing_result','actual_model','prefix','source_fence'):
        damaged=copy.deepcopy(document); altered=quality_group(damaged)
        if mode=='missing_result':
            altered['entries']=[entry for entry in altered['entries'] if entry['kind']!='quality_result']
        elif mode=='actual_model':
            entry=next(e for e in altered['entries'] if e['kind']=='quality_result')
            entry['data']['record']['actual_model']='forged-model'
            entry['data_hash']=literature.manifest_hash(entry['data'])
        elif mode=='prefix':
            entry=next(e for e in altered['entries'] if e['kind']=='start')
            entry['data']['predecessor_snapshot'][-1]['role']='forged'
            entry['data_hash']=literature.manifest_hash(entry['data'])
        else:
            altered['source_fence_history']['status']='unknown_remote_outcome'
        with pytest.raises(ValueError):
            validate_archive(Archive.model_validate(damaged),allow_original_canon=True)
