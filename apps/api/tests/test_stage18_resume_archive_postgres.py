"""PostgreSQL: actual HTTP pause/resume and local worker, synthetic model transport."""
import copy
import io
import json
import os
import zipfile
from contextlib import contextmanager
import pytest
from sqlalchemy import select
from bookfactory import inplace_resume, jobs, literature, scene_pipeline_preflight as local
from bookfactory.archive_full import Archive, validate_archive
from test_private_workspace import P, site  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401
from test_scene_resume import v2_real_migrations  # noqa:F401
from test_real_initial_edit_cycle import test_real_existing_scene_reaches_postedit_review as build_second_cycle


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='PostgreSQL required')
@pytest.mark.parametrize("busy",[False,True])
def test_stage18_http_worker_archive_and_tamper(trace_job,monkeypatch,tmp_path,request,busy):
    client,factory,project,_,_,_=trace_job
    if busy:
        request.node.bookfactory_busy_resume=True
        original_guard=local._guarded_source
        blocked=[]
        @contextmanager
        def one_busy_source(db,run):
            if run.stage==18 and run.inplace_resume_fence is not None and not blocked:
                blocked.append(True)
                raise local.BusySource()
            with original_guard(db,run) as source:
                yield source
        monkeypatch.setattr(local,'_guarded_source',one_busy_source)
    # Case 146 performs actual HTTP pause, preview, POST/replay and executes the same worker.
    # Its models are explicit synthetic transport, not real provider responses.
    build_second_cycle(trace_job,monkeypatch,tmp_path,146,request)
    if busy: assert blocked==[True]
    with factory() as db:
        decisions=db.scalars(select(inplace_resume.InplaceResumeDecision).where(
            inplace_resume.InplaceResumeDecision.project_id==project,
            inplace_resume.InplaceResumeDecision.stage==18)).all()
        assert len(decisions)==1
        decision=decisions[0]; run=db.get(jobs.Run,decision.run_id)
        point=db.scalar(select(local.SceneLocalCheckpoint).where(local.SceneLocalCheckpoint.run_id==run.id,
                        local.SceneLocalCheckpoint.stage_index==18))
        assert point is not None and run.stage==19
        assert local.checkpoint_matches(db,run,run.steps[18])
        assert point.record['record']==run.steps[18] and 'resume_ref' not in run.steps[18]
        expected={'method':local.RESUME_LINK,'id':decision.id,'snapshot_hash':decision.snapshot_hash,'fence':decision.fence}
        assert point.record['resume_ref']==expected
    response=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert response.status_code==200,response.text
    payload=response.content
    with zipfile.ZipFile(io.BytesIO(payload)) as zipped: document=json.loads(zipped.read('project.json'))
    point=next(h['data']['archived_scene_preflight'] for h in document['history'] if h['kind']=='scene_preflight'
               and h['data']['archived_scene_preflight']['record']['stage_index']==18)
    assert point['checkpoint']['resume_ref']==expected
    assert any(e['kind']=='receipt' and e['data']['response'].get('transport')=='test'
               for h in document['history'] if h['kind']=='scene_stage_evidence'
               for e in h['data']['archived_scene_stage_evidence']['entries'])
    for field in ('id','fence','snapshot_hash'):
        damaged=copy.deepcopy(document)
        entry=next(h['data']['archived_scene_preflight'] for h in damaged['history'] if h['kind']=='scene_preflight'
                   and h['data']['archived_scene_preflight']['record']['stage_index']==18)
        ref=entry['checkpoint']['resume_ref']
        ref[field]={'id':'forged-decision','fence':ref['fence']+1,'snapshot_hash':'a'*64}[field]
        envelope={'method':local.RESUME_ENVELOPE,'record':entry['record'],'resume_ref':ref}
        entry['checkpoint']['record_hash']=literature.manifest_hash(envelope)
        with pytest.raises(ValueError): validate_archive(Archive.model_validate(damaged),allow_original_canon=True)
    from test_restore_original_ids import client_for,post_archive
    restored,engine=client_for(tmp_path/'resume-local.db')
    try:
        result=post_archive(restored,payload)
        assert result.status_code==201,result.text
        repeat=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert repeat.status_code==200,repeat.text
        with zipfile.ZipFile(io.BytesIO(repeat.content)) as zipped: repeated=json.loads(zipped.read('project.json'))
        saved=next(h['data']['archived_scene_preflight'] for h in repeated['history'] if h['kind']=='scene_preflight'
                   and h['data']['archived_scene_preflight']['record']['stage_index']==18)
        assert saved==point
    finally:
        restored.close();engine.dispose()
