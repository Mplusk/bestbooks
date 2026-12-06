"""Synthetic extraction provenance only; no provider or Google API calls."""
import copy
import hashlib
import io
import json
import zipfile
import pytest
from sqlalchemy import select
from bookfactory import jobs, literature, portable_extractor_reuse, portable_story_event, semantic, story_event_review
from bookfactory.adapters import Result
from semantic_test_identity import permit_test_identities
from test_job_model_trace import trace_job  # noqa:F401
from test_private_workspace import P, site  # noqa:F401
from test_restore_original_ids import client_for, post_archive


def test_story_event_extractor_proof_is_exact_and_remains_non_authorizing(trace_job,monkeypatch):
    _,factory,project,_,old_id,_=trace_job
    class TestAdapter:
        attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,family,*args,**kwargs):
            data={'facts':[{'subject':'Тим','predicate':'story_event','value':'увидел рассвет',
                            'quote':'Рассвет.','modality':'narrated_observation','holder':None,'basis_event_id':None}]}
            return Result(json.dumps(data,ensure_ascii=False),'version-'+model,'synthetic',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:TestAdapter())
    jobs.execute.run(old_id)
    real_identity=jobs.reusable_extractor_identity
    # Test-only identity simulation; stored response retains transport=test.
    monkeypatch.setattr(jobs,'reusable_extractor_identity',lambda _run,step: step.get('transport')=='test')
    with factory.begin() as s:
        old=s.get(jobs.Run,old_id)
        assert old.steps[0]['transport']=='test' and old.steps[0]['output']['facts'][0]['predicate']=='story_event'
        old.status='succeeded'
        current=jobs.Run(id=literature.uid(),project_id=project,scene_id=old.scene_id,kind='review',
                         body_hash='x'*64,status='queued',source=copy.deepcopy(old.source),
                         routing=copy.deepcopy(old.routing),instructions=old.instructions,steps=[])
        s.add(current); s.flush()
        original=jobs._reusable_extraction(s,old,current,allow_story_event=True)
        assert original and jobs.reusable_extraction(s,old,current) is None
        copied=dict(original,status='reused',origin_run_id=old.id,
                    reused_for_manifest_hash=literature.manifest_hash(current.source))
        proof=portable_extractor_reuse.capture(s,current,copied)
        revision=s.get(literature.Revision,current.source['scene_revision_id'])
        assert portable_extractor_reuse.verify(proof,project,revision)
        assert proof['record']['transport']=='test' and proof['facts'][0]['predicate']=='story_event'
        for field in ('source','fact','quote','route','model','origin','status'):
            altered=copy.deepcopy(proof)
            if field=='source': altered['origin_source']['text']='Подмена.'
            if field=='fact': altered['facts'][0]['value']='подмена'
            if field=='quote': altered['facts'][0]['start_offset']=1
            if field=='route': altered['origin_routing']['bindings']['extractor']['model']='other'
            if field=='model': altered['record']['source_hash']='0'*64
            if field=='origin': altered['reused_record']['origin_run_id']='other'
            if field=='status': altered['origin_steps_status'][0]['status']='unknown_remote_outcome'
            with pytest.raises(ValueError): portable_extractor_reuse.verify(altered,project,revision)
        with monkeypatch.context() as guards:
            guards.setattr(jobs,'reusable_extractor_identity',real_identity)
            with pytest.raises(ValueError): portable_extractor_reuse.verify(proof,project,revision)


def test_story_event_with_reused_extractor_archives_inertly(trace_job,monkeypatch,tmp_path):
    client,factory,project,_,old_id,_=trace_job
    quote='Тим увидел рассвет.'
    with factory() as s:
        old=s.get(jobs.Run,old_id); scene_id=old.scene_id; revision_id=old.source['scene_revision_id']
    changed=client.put(P+f'/projects/{project}/scenes/{scene_id}',json={'expected_revision_id':revision_id,'text':quote})
    assert changed.status_code==200,changed.text
    with factory.begin() as s:
        actor=semantic.Entity(id=literature.uid(),project_id=project,kind='character',name='Тим',aliases=[])
        s.add(actor)
        s.add(semantic.SceneScope(project_id=project,scene_id=scene_id,at=1,reading_order=1,layer='reality'))
        s.flush()
        old=s.get(jobs.Run,old_id); old.source=jobs.scene_context(s,project,scene_id)
        old.routing={**old.routing,'story_event_world_snapshot':semantic.world_snapshot(s,project)}
    class TestAdapter:
        attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,family,*args,**kwargs):
            data={'facts':[{'subject':'Тим','predicate':'story_event','value':'увидел рассвет',
                            'quote':quote,'modality':'narrated_observation','holder':None,'basis_event_id':None}]}
            return Result(json.dumps(data,ensure_ascii=False),'version-'+model,'synthetic',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:TestAdapter())
    jobs.execute.run(old_id)
    monkeypatch.setattr(jobs,'reusable_extractor_identity',lambda _run,step: step.get('transport')=='test')
    permit_test_identities(monkeypatch)
    monkeypatch.setattr(story_event_review,'scene_step_identity',literature.scene_step_identity)
    monkeypatch.setattr(story_event_review,'distinct_scene_reviewers',literature.distinct_scene_reviewers)
    with factory.begin() as s:
        old=s.get(jobs.Run,old_id); old.status='succeeded'
        current=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene_id,kind='review',
            body_hash='x'*64,status='succeeded',source=copy.deepcopy(old.source),routing=copy.deepcopy(old.routing),
            instructions=old.instructions,steps=[])
        s.add(current); s.flush()
        original=jobs._reusable_extraction(s,old,current,allow_story_event=True)
        assert original and original['transport']=='test'
        copied=dict(original,status='reused',origin_run_id=old.id,
                    reused_for_manifest_hash=literature.manifest_hash(current.source))
        fact=s.get(literature.Fact,original['extraction']['ids'][0])
        actor=s.scalar(select(semantic.Entity).where(semantic.Entity.project_id==project,semantic.Entity.name=='Тим'))
        assessment={'subject':'Тим','quote':quote,'value':fact.value,'status':'PASS',
                    'actor_reason':'Указан Тим','event_reason':'Увидел рассвет','consequence_reason':'Только наблюдение'}
        selected={}
        for role in ('continuity_reviewer','style_reviewer'):
            route=current.routing['bindings'][role]
            selected[role]={'role':role,'status':'succeeded','provider':route['provider'],'model':route['model'],
                'actual_model':route.get('resolved_model') or 'version-'+route['model'],'transport':'test',
                'target_revision_id':current.source['scene_revision_id'],'source_manifest_hash':literature.manifest_hash(current.source),
                'output':{'story_event_assessments':[assessment],'findings':[]}}
        missing,issues,marker=story_event_review.assess_story_event(fact,actor,current.source['world']['frame'],current.source,selected,current)
        assert not missing and not issues and marker
        report_id=literature.uid()
        coverage={'story_event_run_id':current.id,'story_events':[marker],
                  'source_manifest_hash':literature.manifest_hash(current.source)}
        if current.routing.get('triage_method'):
            from bookfactory.review_triage import build
            coverage.update(not_run=['synthetic_incomplete'],blocked_facts=[],
                            triage=build([],['synthetic_incomplete'],[],quote))
        report=literature.Validation(id=report_id,project_id=project,scene_id=scene_id,
            revision_id=current.source['scene_revision_id'],status='INCONCLUSIVE',coverage=coverage,issues=[])
        current.steps=[copied,*selected.values(),{'role':'final_validate','status':'INCONCLUSIVE',
            'output':{'id':report_id,'status':'INCONCLUSIVE','scene_id':scene_id,
                      'revision_id':current.source['scene_revision_id'],'issues':[],'coverage':coverage}}]
        s.add(report)
    path=P+f'/projects/{project}/archive-export'
    exported=client.get(path+'?include_evidence=true')
    assert exported.status_code==200,exported.text
    with zipfile.ZipFile(io.BytesIO(exported.content)) as z:
        data=json.loads(z.read('project.json'))
    entry=next(r for r in data['validations'] if r['id']==report_id)
    proof=entry['coverage']['archived_story_event_bundle']
    assert proof['format']=='story-event-reused-extractor-v2'
    assert proof['extractor_reuse']['record']['transport']=='test'
    target,engine=client_for(tmp_path/'extractor-story-target.db')
    try:
        restored=post_archive(target,exported.content)
        assert restored.status_code==201,restored.text
        from sqlalchemy.orm import Session
        with Session(engine) as s: assert s.scalar(select(jobs.Run.id)) is None
        again=target.get(path+'?include_evidence=true')
        assert again.status_code==200,again.text
        with zipfile.ZipFile(io.BytesIO(again.content)) as z: final=json.loads(z.read('project.json'))
        restored_entry=next(r for r in final['validations'] if r['id']==report_id)
        assert restored_entry['coverage']['archived_story_event_bundle']==proof
        # Recomputing the ZIP checksum cannot sever the fact or the source-run
        # status link. Every restored history remains inert.
        from bookfactory.archive_full import Archive, content_hash
        with zipfile.ZipFile(io.BytesIO(exported.content)) as source_zip:
            entries={name:source_zip.read(name) for name in source_zip.namelist()}
        for index,kind in enumerate(('fact','history')):
            damaged=copy.deepcopy(data)
            package=next(r for r in damaged['validations'] if r['id']==report_id)['coverage']['archived_story_event_bundle']
            if kind=='fact':
                next(f for f in damaged['facts'] if f['id']==package['extractor_reuse']['facts'][0]['id'])['value']='подмена'
            else:
                origin=package['extractor_reuse']['origin_run_id']
                history=next(h for h in damaged['history'] if h['kind']=='run' and h['data']['origin_ref']==origin)
                history['data']['steps'][0]['status']='unknown_remote_outcome'
            payload=Archive.model_validate(damaged).model_dump_json().encode()
            changed=dict(entries); changed['project.json']=payload
            manifest=json.loads(changed['manifest.json']); manifest['sha256']=hashlib.sha256(payload).hexdigest()
            manifest['content_sha256']=content_hash(Archive.model_validate(damaged))
            changed['manifest.json']=json.dumps(manifest).encode()
            stream=io.BytesIO()
            with zipfile.ZipFile(stream,'w',zipfile.ZIP_DEFLATED) as z:
                for name,value in changed.items(): z.writestr(name,value)
            rejected_client,rejected_engine=client_for(tmp_path/f'extractor-story-tampered-{index}.db')
            try:
                response=post_archive(rejected_client,stream.getvalue())
                assert response.status_code in {400,409,422},response.text
            finally:
                rejected_client.close(); rejected_engine.dispose()
    finally:
        target.close(); engine.dispose()
