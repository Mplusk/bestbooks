"""Portable decisions on isolated PG, using a synthetic worker transport only.

Decision rows are explicit test fixtures; this does not exercise live resume or
grant execution rights. Production must separately pass the runtime checks.
"""
import copy
import hashlib
import io
import json
import os
import zipfile
import pytest
from sqlalchemy import select
from bookfactory import inplace_resume, jobs, literature
from test_private_workspace import P, site  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401
from test_scene_resume import v2_real_migrations  # noqa:F401
from test_real_initial_edit_cycle import test_real_existing_scene_reaches_postedit_review as build_second_cycle
from test_real_initial_edit_cycle import archived_stage_manifest


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='PostgreSQL required')
@pytest.mark.parametrize('local_boundary',[False,True])
def test_early_second_decisions_portable(trace_job,monkeypatch,tmp_path,request,local_boundary):
    client,factory,project,_,_,_=trace_job
    stages={18} if local_boundary else {15,16,17,19,20}
    captured={}; original=jobs.execute.run
    def execute_and_capture(run_id):
        result=original(run_id)
        with factory.begin() as db:
            run=db.get(jobs.Run,run_id)
            if not run or run.project_id!=project or run.status!='queued' or run.stage not in stages or run.stage in captured:
                return result
            key=hashlib.sha256(f'fixture-early-{run.stage}'.encode()).hexdigest()
            snapshot=inplace_resume.snapshot(run,key)
            db.add(inplace_resume.InplaceResumeDecision(project_id=project,run_id=run.id,key_hash=key,
                stage=run.stage,fence=run.fence,snapshot=snapshot,snapshot_hash=literature.manifest_hash(snapshot)))
            captured[run.stage]=copy.deepcopy(snapshot)
        if local_boundary and len(captured)==1:
            archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
            assert archive.status_code==200,archive.text
            captured['archive']=archive.content
        return result
    monkeypatch.setattr(jobs.execute,'run',execute_and_capture)
    build_second_cycle(trace_job,monkeypatch,tmp_path,124,request)
    assert set(k for k in captured if isinstance(k,int))==stages
    final_archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    if local_boundary:
        # There is no durable ordering link from decision18 to checkpoint18.
        # Once the checkpoint exists, do not claim portable causal ordering.
        assert final_archive.status_code==409,final_archive.text
        payload=captured['archive']
    else:
        assert final_archive.status_code==200,final_archive.text
        payload=final_archive.content
    def decisions(data):
        return {h['data']['archived_scene_inplace_resume']['stage']:h['data']['archived_scene_inplace_resume']
                for h in data['history'] if h['kind']=='scene_inplace_resume'
                and 'archived_scene_inplace_resume' in h['data']}
    with zipfile.ZipFile(io.BytesIO(payload)) as zipped:
        document=json.loads(zipped.read('project.json'))
    saved=decisions(document)
    assert set(saved)==stages
    assert all(saved[stage]['snapshot']==captured[stage] for stage in stages)
    assert any(e['kind']=='receipt' and e['data']['response'].get('transport')=='test'
               for h in document['history'] if h['kind']=='scene_stage_evidence'
               for e in h['data']['archived_scene_stage_evidence']['entries'])
    from bookfactory.archive_full import Archive,validate_archive
    faults={18:'unknown'} if local_boundary else {15:'prefix',16:'fence',17:'revision',19:'marker',20:'unknown'}
    for stage,fault in faults.items():
        damaged=copy.deepcopy(document); entry=next(h['data']['archived_scene_inplace_resume']
            for h in damaged['history'] if h['kind']=='scene_inplace_resume'
            and h['data']['archived_scene_inplace_resume']['stage']==stage)
        snap=entry['snapshot']
        if fault=='prefix': snap['steps'][stage-1]['forged_field']=True
        if fault=='fence': entry['fence']=snap['fence']=0
        if fault=='revision': snap['source']['scene_revision_id']='forged-revision'
        if fault=='marker': snap['routing']['editor_next_cycle_method']='forged'
        if fault=='unknown': snap['steps'][0]['attempts']=[{'outcome':'unknown_remote_outcome'}]
        for field in ('source','routing','steps'):
            snap[field+'_hash']=literature.manifest_hash(snap[field])
        entry['snapshot_hash']=literature.manifest_hash(snap)
        with pytest.raises(ValueError):
            validate_archive(Archive.model_validate(damaged),allow_original_canon=True)
    from test_restore_original_ids import client_for,post_archive
    restored,engine=client_for(tmp_path/('early-local.db' if local_boundary else 'early-remote.db'))
    try:
        imported=post_archive(restored,payload)
        assert imported.status_code==201,imported.text
        repeated=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert repeated.status_code==200,repeated.text
        with zipfile.ZipFile(io.BytesIO(repeated.content)) as zipped:
            replay=json.loads(zipped.read('project.json'))
        assert decisions(replay)==saved
        assert archived_stage_manifest(repeated.content)==archived_stage_manifest(payload)
    finally:
        restored.close();engine.dispose()
