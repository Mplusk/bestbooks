"""Portable verifier and local report evidence, using only synthetic transport."""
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
from test_real_initial_edit_cycle import test_real_existing_scene_reaches_postedit_review as build_second_verifier
from test_real_initial_edit_cycle import archived_stage_manifest


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='PostgreSQL required')
def test_second_verifier_and_local_report_archive_roundtrip(trace_job,monkeypatch,tmp_path,request):
    # Case 124 executes only an explicitly synthetic adapter (transport=test).
    build_second_verifier(trace_job,monkeypatch,tmp_path,124,request)
    client,factory,project,_,_,_=trace_job
    with factory() as db:
        runs=db.scalars(select(jobs.Run).where(jobs.Run.project_id==project,jobs.Run.kind=='write')).all()
        assert len(runs)==1
        run=runs[0]; run_id=run.id; revision=run.source['scene_revision_id']
        verifiers=[s for s in run.steps if s.get('role')=='quality_verifier' and s.get('stage_index')==23]
        finals=[s for s in run.steps if s.get('role')=='final_validate']
        assert len(verifiers)==len(finals)==1 and verifiers[0]['transport']=='test'
        report_id=finals[0]['output']['id']
        assert finals[0]['output']['revision_id']==revision
        report_status=finals[0]['status']
        assert report_status in {'PASS','FAIL','INCONCLUSIVE'}
        scene=db.get(literature.Scene,run.scene_id)
        assert scene.accepted_revision_id is None
        assert scene.revision_id==(revision if run.status=='succeeded' and report_status=='PASS'
                                   else run.routing['provisional_base'])
        print(f'Synthetic final report: {report_status}; run: {run.status}; '
              f'draft promoted: {scene.revision_id==revision}; accepted: False; transport: test')
        import re
        not_run=finals[0]['output']['coverage'].get('not_run',[])
        assert isinstance(not_run,list) and all(isinstance(code,str) and re.fullmatch(r'[a-z][a-z0-9_]{0,100}',code)
                                               for code in not_run)
        print('Synthetic final not_run codes:',','.join(not_run) or '(none)')
    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code==200,archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        document=json.loads(zipped.read('project.json'))
    def verifier_group(data):
        groups=[h['data']['archived_scene_stage_evidence'] for h in data['history']
                if h['kind']=='scene_stage_evidence' and 'archived_scene_stage_evidence' in h['data']
                and h['data']['archived_scene_stage_evidence'].get('run_id')==run_id
                and any(e['kind']=='start' and e['data'].get('stage_index')==23
                        and e['data'].get('role')=='quality_verifier'
                        for e in h['data']['archived_scene_stage_evidence']['entries'])]
        assert len(groups)==1
        return groups[0]
    group=verifier_group(document)
    result=next(e['data'] for e in group['entries'] if e['kind']=='quality_result')
    receipt=next(e['data'] for e in group['entries'] if e['kind']=='receipt')
    final=next(e['data'] for e in group['entries'] if e['kind']=='final_result')
    assert receipt['response']['transport']==result['record']['transport']=='test'
    assert result['record']['target_revision_id']==revision
    assert final['validation']['id']==report_id and final['validation']['revision_id']==revision
    assert sum(v['id']==report_id for v in document['validations'])==1
    from bookfactory.archive_full import Archive,validate_archive
    validate_archive(Archive.model_validate(document),allow_original_canon=True)
    from test_restore_original_ids import client_for,post_archive
    restored,engine=client_for(tmp_path/'second-verifier-archive.db')
    try:
        imported=post_archive(restored,archive.content)
        assert imported.status_code==201,imported.text
        repeated=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert repeated.status_code==200,repeated.text
        assert archived_stage_manifest(repeated.content)==archived_stage_manifest(archive.content)
        with zipfile.ZipFile(io.BytesIO(repeated.content)) as zipped:
            replay=json.loads(zipped.read('project.json'))
        assert sum(v['id']==report_id for v in replay['validations'])==1
        def final_checkpoints(data):
            return [h['data']['archived_scene_final_checkpoint'] for h in data['history']
                    if h['kind']=='scene_final_checkpoint' and 'archived_scene_final_checkpoint' in h['data']
                    and h['data']['archived_scene_final_checkpoint'].get('record',{}).get('run_id')==run_id]
        assert len(final_checkpoints(document))==1
        assert final_checkpoints(replay)==final_checkpoints(document)
    finally:
        restored.close();engine.dispose()
    for mode in ('missing_result','actual_model','prefix','source','configuration','source_fence','final_report'):
        damaged=copy.deepcopy(document); altered=verifier_group(damaged)
        if mode=='missing_result':
            altered['entries']=[entry for entry in altered['entries'] if entry['kind']!='quality_result']
        elif mode=='source_fence':
            altered['source_fence_history']['status']='unknown_remote_outcome'
        else:
            kind='quality_result' if mode=='actual_model' else 'final_result' if mode=='final_report' else 'start'
            entry=next(e for e in altered['entries'] if e['kind']==kind)
            if mode=='actual_model': entry['data']['record']['actual_model']='forged-model'
            elif mode=='prefix': entry['data']['predecessor_snapshot'][-1]['role']='forged'
            elif mode=='source': entry['data']['source']['text']='forged source'
            elif mode=='configuration': entry['data']['routing']['bindings']['quality_verifier']['model']='forged-model'
            else: entry['data']['validation']['id']='forged-report-id'
            entry['data_hash']=literature.manifest_hash(entry['data'])
        with pytest.raises(ValueError):
            validate_archive(Archive.model_validate(damaged),allow_original_canon=True)
