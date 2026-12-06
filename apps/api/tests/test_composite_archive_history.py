"""One archive combines four independent histories; all model data is synthetic."""
import copy
import io
import json
import time
import zipfile

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from bookfactory import literature
from bookfactory import (branches, campaigns, chapter_audits, chapter_audit_ledger as ledger,
                         extraction_quotes, fact_span_coverage, jobs, semantic_diff_guard,
                         semantic_guard_bundle, scene_stage_evidence as proof)
from bookfactory.adapters import Result
from bookfactory.history import ArchiveHistory
from test_job_model_trace import trace_job  # noqa: F401
from test_private_workspace import P, site  # noqa: F401
from test_restore_original_ids import client_for, post_archive
from test_scene_stage_evidence import seed


def test_four_histories_share_one_inert_archive(trace_job, monkeypatch, tmp_path):
    client, factory, project, _, old_id, _ = trace_job
    monkeypatch.setattr(jobs, 'SessionLocal', factory)
    monkeypatch.setattr(ledger, 'SessionLocal', factory)
    monkeypatch.setattr(chapter_audits, 'require_automatic_state', lambda *_: None)
    with factory() as db:
        old = db.get(jobs.Run, old_id)
        scene = db.get(literature.Scene, old.scene_id)
        book_id, scene_id = scene.book_id, scene.id

    # Explicitly synthetic semantic evidence. Identity/coverage gates are
    # substituted only for this fixture; stored transports remain "test".
    quote = 'Рассвет.'
    fact = {'subject':'Утро','predicate':'time','value':'рассвет','quote':quote,
            'modality':'narrated_observation','holder':None,'basis_event_id':None}
    actual_identity = literature.scene_step_identity
    monkeypatch.setattr(literature, 'scene_step_identity', lambda run, role, step: step)
    monkeypatch.setattr(literature, 'distinct_scene_reviewers', lambda a, b: a['actual_model'] != b['actual_model'])
    monkeypatch.setattr(extraction_quotes, 'verify', lambda *args: True)
    monkeypatch.setattr(extraction_quotes, 'verify_input', lambda *args: True)
    summary = {'synthetic':'checked'}
    monkeypatch.setattr(fact_span_coverage, 'assess', lambda *args: ([], [], summary))
    with factory.begin() as db:
        scene = db.get(literature.Scene, scene_id)
        extraction = literature.save_ai_extractions(db, project, scene_id, scene.revision_id, [fact])
        source = {'project_id':project,'scene_id':scene_id,'scene_revision_id':scene.revision_id,
                  'text':quote,'branch_id':None}
        source_hash = literature.manifest_hash(source)
        bindings = {role:{'provider':provider,'model':model} for role,provider,model in
                    [('extractor','ollama','extractor'),('continuity_reviewer','deepseek','review-one'),
                     ('style_reviewer','openai','review-two')]}
        steps = [{'role':role,'status':'succeeded','target_revision_id':scene.revision_id,
                  'source_manifest_hash':source_hash,'transport':'test','provider':route['provider'],
                  'model':route['model'],'actual_model':route['model']} for role,route in bindings.items()]
        steps[0].update(output={'facts':[fact]},extraction=extraction)
        steps[1]['output'] = steps[2]['output'] = {'findings':[]}
        coverage = {'branch_id':None,'source_manifest_hash':source_hash,'canon_fact_ids':extraction['ids'],
                    'extraction_span_coverage':summary,'not_run':[],'independent_review':'PASS',
                    'scene_review_method':'two-actual-reviewers-v1'}
        report = literature.Validation(id=literature.uid(),project_id=project,scene_id=scene_id,
                    revision_id=scene.revision_id,status='PASS',coverage=coverage,issues=[])
        db.add(report); db.flush()
        steps.append({'role':'final_validate','status':'PASS','output':{'id':report.id,'scene_id':scene_id,
                      'revision_id':scene.revision_id,'status':'PASS','coverage':coverage,'issues':[]}})
        run = jobs.Run(id=literature.uid(),project_id=project,scene_id=scene_id,kind='review',body_hash='x'*64,
                status='succeeded',source=source,routing={'bindings':bindings,
                'extraction_span_method':fact_span_coverage.METHOD},steps=steps,instructions='')
        db.add(run); db.flush()
        with monkeypatch.context() as local:
            local.setattr(semantic_diff_guard, '_review', lambda *args:(run,steps[0]))
            local.setattr(jobs, 'current_run_source', lambda *args:copy.deepcopy(source))
            assert semantic_guard_bundle.record_current(db,run,report.id)

    # One scene-stage attempt and response, explicitly on a test transport.
    stage_id, binding = seed(trace_job)
    proof.prepare(stage_id,1,'editor',binding,'payload','prompt',None)
    proof.dispatch(stage_id,1,'payload','prompt',None)
    hashes = proof._hashes('payload','prompt',None)
    proof.receipt(stage_id,1,{'role':'editor','provider':'ollama','model':'synthetic','transport':'test',
        'actual_model':'synthetic','response_id':'fixture','raw_response':'{}',
        'source_hash':hashes['request_hash'],'prompt_sha256':hashes['prompt_hash'],'schema_sha256':None})

    # A stopped batch retains a possibly delivered request without treating it
    # as a successful provider result or writing canon.
    empty = client.post(P+f'/projects/{project}/books/{book_id}/scenes',json={'title':'Пустая','text':''}).json()
    chapter = client.post(P+f'/projects/{project}/books/{book_id}/chapters',json={'title':'Глава'}).json()
    assert client.post(P+f'/projects/{project}/chapters/{chapter["id"]}/scenes',json={'scene_id':empty['id']}).status_code == 201
    branch = client.post(P+f'/projects/{project}/branches',json={'title':'Черновики'}).json()
    campaign_id, batch_run_id = literature.uid(), literature.uid()
    with factory.begin() as db:
        source = jobs.scene_context(db,project,empty['id'],branch['id'])
        marker = {'campaign_id':campaign_id,'cursor':0,'pins':[],'initial_revision_id':empty['revision_id']}
        db.add(jobs.Run(id=batch_run_id,project_id=project,scene_id=empty['id'],kind='write',
            request_key=f'campaign:{campaign_id}:0',body_hash='synthetic',status='unknown_remote_outcome',
            source=source,routing={'batch_draft':marker},instructions='',
            steps=[{'role':'writer','status':'failed','transport':'test','error':'unknown_remote_outcome'}],
            error='unknown_remote_outcome'))
        db.add(campaigns.Campaign(id=campaign_id,project_id=project,chapter_id=chapter['id'],branch_id=branch['id'],
            request_key='synthetic-batch',body_hash='synthetic',scene_ids=[empty['id']],kind='write',cursor=0,
            job_id=batch_run_id,status='cancelled',config_snapshot={'campaign_workflow_mode':'batch_draft','batch_pins':[]}))

    # A separate chapter-audit attempt has a test-labelled plan and receipt.
    manifest = {'project_id':project,'chapter_id':chapter['id'],'branch_id':branch['id'],'scenes':[]}
    audit_binding = {'model':'synthetic'}
    with factory.begin() as db:
        audit = chapter_audits.ChapterAudit(id=literature.uid(),project_id=project,chapter_id=chapter['id'],
            branch_id=branch['id'],status='running',fence=1,lease=int(time.time())+600,audit_phase='primary',
            binding=audit_binding,manifest=manifest,manifest_sha256=literature.manifest_hash(manifest))
        db.add(audit); db.flush(); audit_id=audit.id
    work = {'id':audit_id,'fence':1,'manifest':manifest,'binding':audit_binding,'automatic_campaign_id':'synthetic'}
    plan_id = ledger.reserve(work,'instruction','payload',{},100,'test')
    ledger.receipt(work,plan_id,Result('{}','synthetic','test-response'),'test')

    response = client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert response.status_code == 200, response.text
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        original = json.loads(archive.read('project.json'))
    kinds = {'batch_warning','semantic_guard','scene_stage_evidence','chapter_audit_evidence'}
    histories = [h for h in original['history'] if h['kind'] in kinds]
    assert {h['kind'] for h in histories} == kinds
    batch = next(h['data']['archived_batch_warning']['value'] for h in histories if h['kind']=='batch_warning')
    assert batch['unfinished_run']['evidence_status'] == 'not_verified'
    assert batch['unfinished_run']['steps'][0]['transport'] == 'test'
    semantic = next(h['data']['archived_semantic_guard'] for h in histories if h['kind']=='semantic_guard')
    assert all(step['transport']=='test' for step in semantic['steps'][:3])
    with monkeypatch.context() as real:
        real.setattr(literature, 'scene_step_identity', actual_identity)
        with factory() as db, pytest.raises(ValueError):
            semantic_guard_bundle.verify(semantic,project,db.get(literature.Revision,semantic['revision_id']))
    stage = next(h['data']['archived_scene_stage_evidence'] for h in histories if h['kind']=='scene_stage_evidence')
    assert next(e for e in stage['entries'] if e['kind']=='receipt')['data']['response']['transport']=='test'
    audit = next(h['data']['archived_chapter_audit_evidence'] for h in histories if h['kind']=='chapter_audit_evidence')
    assert audit['plan']['transport'] == audit['receipt']['data']['transport'] == 'test'
    from bookfactory.archive_full import Archive, validate_archive
    damaged = copy.deepcopy(original)
    bundle = next(h['data']['archived_chapter_audit_evidence'] for h in damaged['history'] if h['kind']=='chapter_audit_evidence')
    bundle['receipt']['data']['response_text'] = 'подмена'
    with pytest.raises(ValueError):
        validate_archive(Archive.model_validate(damaged),allow_original_canon=True)

    restored, engine = client_for(tmp_path/'all-histories.db')
    try:
        result = post_archive(restored,response.content)
        assert result.status_code == 201, result.text
        with Session(engine) as db:
            assert not db.scalars(select(jobs.Run)).all()
            assert not db.scalars(select(campaigns.Campaign)).all()
            assert not db.scalars(select(chapter_audits.ChapterAudit)).all()
            assert not db.scalars(select(proof.SceneStageEvidence)).all()
            assert not db.scalars(select(ledger.ChapterAuditEvidence)).all()
            assert not db.scalars(select(literature.Fact).where(literature.Fact.status=='accepted')).all()
            assert {h.kind for h in db.scalars(select(ArchiveHistory))} >= kinds
        repeated = restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert repeated.status_code == 200, repeated.text
        with zipfile.ZipFile(io.BytesIO(repeated.content)) as archive:
            copy_data = json.loads(archive.read('project.json'))
        assert [h for h in copy_data['history'] if h['kind'] in kinds] == histories
    finally:
        restored.close(); engine.dispose()
