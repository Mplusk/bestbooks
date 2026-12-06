"""Synthetic archive mechanics; identity, review and span gates are substituted."""
import copy
import hashlib
import io
import json
import zipfile
import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from bookfactory import jobs, literature, semantic_diff_guard, semantic_guard_bundle
from bookfactory import archive_full
from bookfactory import extraction_quotes, fact_span_coverage
from bookfactory.history import ArchiveHistory
from bookfactory.semantic_pair_tasks import SemanticPairTask
from test_restore_original_ids import client_for, post_archive


def test_synthetic_live_review_bundle_roundtrip_is_inert(tmp_path, monkeypatch):
    source, source_engine=client_for(tmp_path/'evidence-source.db')
    target, target_engine=client_for(tmp_path/'evidence-target.db')
    source.app.include_router(semantic_diff_guard.router,prefix='/api/v1')
    target.app.include_router(semantic_diff_guard.router,prefix='/api/v1')
    sf=sessionmaker(source_engine,expire_on_commit=False); tf=sessionmaker(target_engine,expire_on_commit=False)
    try:
        project=source.post('/api/v1/projects',json={'title':'Мир'}).json()['id']
        book=source.post(f'/api/v1/projects/{project}/books',json={'title':'Книга'}).json()['id']
        quote='Тим решил показать письмо.'
        text=quote+' '+'x'*100
        scene=source.post(f'/api/v1/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':text}).json()
        fact={'subject':'Тим','predicate':'intention','value':'показать письмо','quote':quote,
              'modality':'plan','holder':None,'basis_event_id':None}
        with sf.begin() as db:
            extraction=literature.save_ai_extractions(db,project,scene['id'],scene['revision_id'],[fact])
            source_data={'project_id':project,'scene_id':scene['id'],'scene_revision_id':scene['revision_id'],
                         'text':text,'branch_id':None}
            source_hash=literature.manifest_hash(source_data)
            bindings={role:{'provider':provider,'model':model} for role,provider,model in
                      [('extractor','ollama','extractor'),('continuity_reviewer','deepseek','review-one'),
                       ('style_reviewer','openai','review-two')]}
            steps=[{'role':role,'status':'succeeded','target_revision_id':scene['revision_id'],
                    'source_manifest_hash':source_hash,'transport':'test','provider':route['provider'],
                    'model':route['model'],'actual_model':route['model']} for role,route in bindings.items()]
            steps[0].update(output={'facts':[fact]},extraction=extraction)
            steps[1]['output']={'findings':[]}
            steps[2]['output']={'findings':[]}
            summary={'synthetic':'checked'}
            coverage={'branch_id':None,'source_manifest_hash':source_hash,'canon_fact_ids':extraction['ids'],
                      'extraction_span_coverage':summary,'not_run':[],'independent_review':'PASS',
                      'scene_review_method':'two-actual-reviewers-v1'}
            report=literature.Validation(id=literature.uid(),project_id=project,scene_id=scene['id'],
                revision_id=scene['revision_id'],status='PASS',coverage=coverage,issues=[])
            db.add(report); db.flush()
            steps.append({'role':'final_validate','status':'PASS','output':{'id':report.id,'scene_id':scene['id'],
                'revision_id':scene['revision_id'],'status':'PASS','coverage':coverage,'issues':[]}})
            run=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='review',body_hash='x'*64,
                status='succeeded',source=source_data,routing={'bindings':bindings,
                'extraction_span_method':fact_span_coverage.METHOD},steps=steps,instructions='')
            db.add(run); db.flush()
            # Explicitly test-only substitutions: no model or provider is called.
            actual_identity=literature.scene_step_identity
            monkeypatch.setattr(semantic_diff_guard,'_review',lambda *args:(run,steps[0]))
            monkeypatch.setattr(literature,'scene_step_identity',lambda run,role,step:step)
            monkeypatch.setattr(literature,'distinct_scene_reviewers',lambda a,b:a['actual_model']!=b['actual_model'])
            monkeypatch.setattr(extraction_quotes,'verify',lambda *args:True)
            monkeypatch.setattr(extraction_quotes,'verify_input',lambda *args:True)
            monkeypatch.setattr(fact_span_coverage,'assess',lambda *args:([],[],summary))
            monkeypatch.setattr(jobs,'current_run_source',lambda *args:copy.deepcopy(source_data))
            assert semantic_guard_bundle.record_current(db,run,report.id)
            bundle=copy.deepcopy(db.scalar(select(ArchiveHistory).where(ArchiveHistory.kind=='semantic_guard')).data['archived_semantic_guard'])
            assert [s['transport'] for s in bundle['steps'][:3]] == ['test','test','test']
            with monkeypatch.context() as real_gate:
                real_gate.setattr(literature,'scene_step_identity',actual_identity)
                with pytest.raises(ValueError,match='unverified_model'):
                    semantic_guard_bundle.verify(bundle,project,db.get(literature.Revision,scene['revision_id']))
            broken=copy.deepcopy(bundle)
            broken['routing']['triage_method']='triage-v1'
            broken['evidence_hash']=literature.manifest_hash({k:v for k,v in broken.items() if k!='evidence_hash'})
            with pytest.raises(ValueError):
                semantic_guard_bundle.verify(broken,project,db.get(literature.Revision,scene['revision_id']))
            broken=copy.deepcopy(bundle)
            broken['report']['coverage']['fact_states']=[]
            broken['steps'][-1]['output']['coverage']=copy.deepcopy(broken['report']['coverage'])
            broken['evidence_hash']=literature.manifest_hash({k:v for k,v in broken.items() if k!='evidence_hash'})
            with pytest.raises(ValueError,match='архив доказательств'):
                semantic_guard_bundle.verify(broken,project,db.get(literature.Revision,scene['revision_id']))
            broken=copy.deepcopy(bundle)
            broken['report']['coverage']['triage']={'version':'triage-v1','hard_blockers':[],'soft_warnings':[{'quote':'fake'}]}
            broken['steps'][-1]['output']['coverage']=copy.deepcopy(broken['report']['coverage'])
            broken['evidence_hash']=literature.manifest_hash({k:v for k,v in broken.items() if k!='evidence_hash'})
            with pytest.raises(ValueError):
                semantic_guard_bundle.verify(broken,project,db.get(literature.Revision,scene['revision_id']))
        updated=source.put(f'/api/v1/projects/{project}/scenes/{scene["id"]}',
            json={'text':text[:-1]+'y','expected_revision_id':scene['revision_id']}).json()
        with sf.begin() as db:
            extraction2=literature.save_ai_extractions(db,project,scene['id'],updated['revision_id'],[fact])
            source2={**source_data,'scene_revision_id':updated['revision_id'],'text':updated['text']}
            steps2=copy.deepcopy(steps[:-1])
            for step in steps2:
                step['target_revision_id']=updated['revision_id']
                step['source_manifest_hash']=literature.manifest_hash(source2)
            steps2[0]['extraction']=extraction2
            coverage2={**coverage,'source_manifest_hash':literature.manifest_hash(source2),'canon_fact_ids':extraction2['ids']}
            report2=literature.Validation(id=literature.uid(),project_id=project,scene_id=scene['id'],
                revision_id=updated['revision_id'],status='PASS',coverage=coverage2,issues=[])
            db.add(report2); db.flush()
            steps2.append({'role':'final_validate','status':'PASS','output':{'id':report2.id,'scene_id':scene['id'],
                'revision_id':updated['revision_id'],'status':'PASS','coverage':coverage2,'issues':[]}})
            run2=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='review',body_hash='y'*64,
                status='succeeded',source=source2,routing={'bindings':bindings,
                'extraction_span_method':fact_span_coverage.METHOD},steps=steps2,instructions='')
            db.add(run2); db.flush()
            monkeypatch.setattr(semantic_diff_guard,'_review',lambda *args:(run2,steps2[0]))
            monkeypatch.setattr(jobs,'current_run_source',lambda *args:copy.deepcopy(source2))
            assert semantic_guard_bundle.record_current(db,run2,report2.id)
            records=db.scalars(select(ArchiveHistory).where(ArchiveHistory.kind=='semantic_guard')).all()
            bundle2=copy.deepcopy(next(r.data['archived_semantic_guard'] for r in records
                                       if r.data['archived_semantic_guard']['revision_id']==updated['revision_id']))
            old=db.get(literature.Revision,scene['revision_id']); new=db.get(literature.Revision,updated['revision_id'])
            comparison=semantic_guard_bundle.compare(bundle,bundle2,project,old,new)
            assert comparison['status']=='stale' and comparison['extracted_fact_values_match'] and comparison['context_bytes_match']
            assert comparison['context_matches'] is None and comparison['reviewed_facts_match'] is None
            assert comparison['context_verified'] is False and comparison['provider_response_verified'] is False
            # A fully self-consistent substitution is still not provenance:
            # no immutable independent context anchor was exported.
            forged_before,forged_after=copy.deepcopy(bundle),copy.deepcopy(bundle2)
            for forged in (forged_before,forged_after):
                forged['source']['world']={'facts':['подменённый исторический контекст']}
                source_hash=literature.manifest_hash(forged['source'])
                forged['report']['coverage']['source_manifest_hash']=source_hash
                for step in forged['steps']:
                    if step.get('role') == 'final_validate':
                        step['output']['coverage']=copy.deepcopy(forged['report']['coverage'])
                    else:
                        step['source_manifest_hash']=source_hash
                forged['evidence_hash']=literature.manifest_hash({k:v for k,v in forged.items() if k!='evidence_hash'})
            forged_comparison=semantic_guard_bundle.compare(forged_before,forged_after,project,old,new)
            assert forged_comparison['context_bytes_match'] is True
            assert forged_comparison['context_matches'] is None and forged_comparison['context_verified'] is False
            assert forged_comparison['status']=='stale' and forged_comparison['can_reuse_checks'] is False
            evidence_ids=[next(r.id for r in records if r.data['archived_semantic_guard']['revision_id']==identifier)
                          for identifier in (scene['revision_id'],updated['revision_id'])]
        comparison_url=f'/api/v1/projects/{project}/scenes/{scene["id"]}/semantic-guard-evidence-compare'
        params={'before_evidence_id':evidence_ids[0],'after_evidence_id':evidence_ids[1]}
        checked=source.get(comparison_url,params=params)
        assert checked.status_code==200 and checked.json()==comparison
        export=f'/api/v1/projects/{project}/archive-export'
        assert source.get(export).status_code == 409
        data=source.get(export+'?include_evidence=true')
        assert data.status_code == 200,data.text
        # Recompute every outer hash: the forged quote must still be rejected
        # by structural verification, not only by the ZIP checksum.
        with zipfile.ZipFile(io.BytesIO(data.content)) as z:
            entries={name:z.read(name) for name in z.namelist()}
        payload=json.loads(entries['project.json'])
        forged_reviews=copy.deepcopy(payload)
        attacked=next(h['data']['archived_semantic_guard'] for h in forged_reviews['history'] if h['kind']=='semantic_guard')
        reviewer=next(s for s in attacked['steps'] if s.get('role')=='style_reviewer')
        reviewer['output']['findings']=[{'severity':'major','category':'CONTINUITY','quote':quote,
                                         'message':'Противоречие','suggestion':'Проверить сцену'}]
        attacked['evidence_hash']=literature.manifest_hash({k:v for k,v in attacked.items() if k!='evidence_hash'})
        forged_model=archive_full.Archive.model_validate(forged_reviews)
        forged_raw=forged_model.model_dump_json().encode()
        forged_manifest=json.loads(entries['manifest.json']); forged_manifest['sha256']=hashlib.sha256(forged_raw).hexdigest()
        forged_manifest['content_sha256']=archive_full.content_hash(forged_model)
        forged_zip=io.BytesIO()
        with zipfile.ZipFile(forged_zip,'w',zipfile.ZIP_DEFLATED) as z:
            for name,value in entries.items():
                z.writestr(name,forged_raw if name=='project.json' else json.dumps(forged_manifest).encode() if name=='manifest.json' else value)
        assert post_archive(target,forged_zip.getvalue()).status_code in {400,409,422}
        forged=next(h['data']['archived_semantic_guard'] for h in payload['history'] if h['kind']=='semantic_guard')
        forged['proposals'][0]['quote']='Подменённая цитата'
        forged['evidence_hash']=literature.manifest_hash({k:v for k,v in forged.items() if k!='evidence_hash'})
        model=archive_full.Archive.model_validate(payload); raw=model.model_dump_json().encode()
        manifest=json.loads(entries['manifest.json']); manifest['sha256']=hashlib.sha256(raw).hexdigest()
        manifest['content_sha256']=archive_full.content_hash(model)
        entries['project.json']=raw; entries['manifest.json']=json.dumps(manifest).encode()
        out=io.BytesIO()
        with zipfile.ZipFile(out,'w',zipfile.ZIP_DEFLATED) as z:
            for name,value in entries.items(): z.writestr(name,value)
        assert post_archive(target,out.getvalue()).status_code in {400,409,422}
        restored=post_archive(target,data.content)
        assert restored.status_code == 201,restored.text
        checked=target.get(comparison_url,params=params)
        assert checked.status_code==200 and checked.json()==comparison
        with tf() as db:
            saved=db.scalars(select(ArchiveHistory).where(ArchiveHistory.kind=='semantic_guard')).all()
            saved_bundles=[item.data['archived_semantic_guard'] for item in saved]
            assert bundle in saved_bundles and bundle2 in saved_bundles
            revision=db.get(literature.Revision,scene['revision_id'])
            assert semantic_guard_bundle.verify(bundle,project,revision)['status']=='stale'
            assert semantic_guard_bundle.verify(bundle,project,revision)['can_reuse_checks'] is False
            new_revision=db.get(literature.Revision,updated['revision_id'])
            assert semantic_guard_bundle.compare(bundle,bundle2,project,revision,new_revision)==comparison
            assert db.scalars(select(jobs.Run.id)).all() == []
            assert db.scalars(select(SemanticPairTask.id)).all() == []
        with pytest.raises(ValueError,match='immutable'):
            with tf.begin() as db:
                row=db.scalar(select(ArchiveHistory).where(ArchiveHistory.kind=='semantic_guard'))
                row.kind='run'
        repeated=target.get(export+'?include_evidence=true')
        assert repeated.status_code == 200,repeated.text
    finally:
        source.close(); target.close(); source_engine.dispose(); target_engine.dispose()
