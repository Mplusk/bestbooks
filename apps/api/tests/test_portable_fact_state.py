"""Synthetic two-reviewer evidence; no API call or fake provider provenance."""
import copy
import hashlib
import pytest
from fastapi import HTTPException
from types import SimpleNamespace
from sqlalchemy import select
from sqlalchemy.orm import Session

from bookfactory import (literature, semantic, jobs, extraction_quotes, fact_state_review as state, archive_full,
                         automatic_consensus as gate, chapter_audit_ledger as ledger, qualification,
                         fact_span_coverage, review_triage)
from bookfactory.history import ArchiveHistory
from test_restore_original_ids import client_for, post_archive
from test_disclosure_archive_portability import _edit_zip


def test_state_evidence_survives_archive_and_tampering_is_rejected(tmp_path,monkeypatch):
    # Identity policy only is substituted for synthetic transport=test traces.
    monkeypatch.setattr(literature,'scene_step_identity',lambda _,__,step:step)
    monkeypatch.setattr(state,'scene_step_identity',lambda _,__,step:step)
    monkeypatch.setattr(state,'distinct_scene_reviewers',lambda a,b:a['transport']==b['transport']=='test'
                        and a['actual_model']!=b['actual_model'])
    monkeypatch.setattr(literature,'distinct_scene_reviewers',state.distinct_scene_reviewers)
    monkeypatch.setattr(gate,'AUTO_CONSENSUS_PROMOTION_AVAILABLE',True)
    monkeypatch.setattr(gate,'AUTO_FACT_STATE_AVAILABLE',True)
    monkeypatch.setattr(gate,'enabled',lambda _:True)
    monkeypatch.setattr(gate,'_audit_provenance',lambda *_:None)
    monkeypatch.setattr(ledger,'provider_transport',lambda value:value=='test')
    monkeypatch.setattr(qualification,'qualifies_for_automatic_acceptance',lambda *_:True)
    source,source_engine=client_for(tmp_path/'state-source.db')
    target,target_engine=client_for(tmp_path/'state-target.db')
    try:
        project=source.post('/api/v1/projects',json={'title':'Synthetic'}).json()['id']
        book=source.post(f'/api/v1/projects/{project}/books',json={'title':'B'}).json()['id']
        text='Кот вошёл в лес.'
        scene=source.post(f'/api/v1/projects/{project}/books/{book}/scenes',json={'title':'S','text':text}).json()
        with Session(source_engine) as db:
            cat=semantic.Entity(id=literature.uid(),project_id=project,kind='character',name='Кот',aliases=[])
            forest=semantic.Entity(id=literature.uid(),project_id=project,kind='place',name='Лес',aliases=[])
            fact=literature.Fact(id=literature.uid(),project_id=project,subject='Кот',predicate='location',value='Лес',
                source_type='model_extraction',status='proposal',source_revision_id=scene['revision_id'],
                quote=text,quote_sha256=literature.digest(text),start_offset=0,end_offset=len(text),
                modality='narrated_observation',holder=None,basis_event_id=None)
            db.add_all([cat,forest,fact]); db.flush(); fact_id=fact.id
            db.add(semantic.SceneScope(project_id=project,scene_id=scene['id'],at=1,reading_order=1,layer='reality'))
            db.flush()
            context=jobs.scene_context(db,project,scene['id']); world=semantic.world_snapshot(db,project)
            raw={key:getattr(fact,key) for key in state.FIELDS}; candidate=state.item(raw)
            extractor={'role':'extractor','status':'succeeded','provider':'ollama','model':'extractor',
                'actual_model':'extractor','transport':'test','source_manifest_hash':literature.manifest_hash(context),
                'target_revision_id':scene['revision_id'],'output':{'facts':[raw]},
                'provider_output':{'facts':[{**raw,'source_quote_id':'s1'}]},
                'extractor_input_version':2,'quote_selection_method':extraction_quotes.METHOD,
                'source_hash':hashlib.sha256(jobs.extractor_payload(context,'',quote_selection=True).encode()).hexdigest(),
                'extraction':{'ids':[fact.id],'rejected':[]}}
            selected={'extractor':extractor}; routes={'extractor':{'provider':'ollama','model':'extractor'}}
            for role,model in (('continuity_reviewer','model-a'),('style_reviewer','model-b')):
                routes[role]={'provider':'ollama','model':model}
                selected[role]={'role':role,'status':'succeeded','provider':'ollama','model':model,
                    'actual_model':model,'transport':'test','target_revision_id':scene['revision_id'],
                    'source_manifest_hash':literature.manifest_hash(context),'fact_state_review_method':state.METHOD,
                    'fact_state_items_hash':literature.manifest_hash([candidate]),
                    'output':{'findings':[],'fact_state_assessments':[{'item_hash':candidate['item_hash'],'quote':text,
                        'status':'PASS','identity_reason':'identity','entailment_reason':'content',
                        'temporal_reason':'time'}]}}
            run_id,report_id=literature.uid(),literature.uid()
            run=jobs.Run(id=run_id,project_id=project,scene_id=scene['id'],kind='review',status='succeeded',
                body_hash='synthetic',source=context,routing={'bindings':routes,'story_event_world_snapshot':world,
                'fact_state_review_method':state.METHOD,'extraction_span_method':fact_span_coverage.METHOD,
                'triage_method':'triage-v1'},steps=[])
            marker=state.assess(fact,context,selected,run,world)
            coverage={'fact_states':[marker],'fact_state_run_id':run_id,
                      'source_manifest_hash':literature.manifest_hash(context),
                      'extraction_span_coverage':{},'not_run':[],'blocked_facts':[],
                      'triage':review_triage.build([],[],[],text)}
            report=literature.Validation(id=report_id,project_id=project,scene_id=scene['id'],
                revision_id=scene['revision_id'],status='PASS',coverage=coverage,issues=[])
            run.steps=[extractor,selected['continuity_reviewer'],selected['style_reviewer'],
                {'role':'final_validate','status':'PASS','output':{'id':report_id,
                'status':'PASS','scene_id':scene['id'],'revision_id':scene['revision_id'],
                'coverage':coverage,'issues':[]}}]
            db.add_all([run,report]); db.flush()
            audit=SimpleNamespace(binding={'provider':'ollama'},verification_binding={'provider':'deepseek'})
            monkeypatch.setattr(gate,'AUTO_FACT_STATE_AVAILABLE',False)
            with pytest.raises(HTTPException, match='автопринятие состояний отключено'):
                gate.require_consensus(db,project,None,audit,[scene['id']],{scene['id']:scene['revision_id']},
                    {scene['id']:report},{scene['id']:[fact]},{scene['id']:[]},lambda f:f.id)
            assert fact.status=='proposal'
            monkeypatch.setattr(gate,'AUTO_FACT_STATE_AVAILABLE',True)
            old=literature.Fact(id=literature.uid(),project_id=project,subject='Кот',predicate='location',
                value='Другое место',source_type='model_extraction',status='accepted',
                source_revision_id=scene['revision_id'],quote=text,quote_sha256=literature.digest(text),
                start_offset=0,end_offset=len(text),modality='narrated_observation')
            db.add(old); db.flush()
            with pytest.raises(HTTPException,match='ранее принятое состояние'):
                gate.require_consensus(db,project,None,audit,[scene['id']],{scene['id']:scene['revision_id']},
                    {scene['id']:report},{scene['id']:[fact]},{scene['id']:[]},lambda f:f.id)
            assert old.status=='accepted' and fact.status=='proposal'
            db.delete(old); db.flush()  # Synthetic setup only; no production canon is changed.
            gate.require_consensus(db,project,None,audit,[scene['id']],{scene['id']:scene['revision_id']},
                {scene['id']:report},{scene['id']:[fact]},{scene['id']:[]},lambda f:f.id)
            assert fact.status=='proposal'
            # A formerly passing marker cannot promote a fact if the stored
            # second review is changed or its actual model no longer matches
            # the frozen route. All traces here remain synthetic transport=test.
            original_steps=copy.deepcopy(run.steps)
            changed_steps=copy.deepcopy(original_steps)
            changed_steps[2]['output']['fact_state_assessments'][0]['status']='FAIL'
            run.steps=changed_steps; db.flush()
            with pytest.raises(HTTPException):
                gate.require_consensus(db,project,None,audit,[scene['id']],{scene['id']:scene['revision_id']},
                    {scene['id']:report},{scene['id']:[fact]},{scene['id']:[]},lambda f:f.id)
            assert fact.status=='proposal'
            changed_steps=copy.deepcopy(original_steps)
            changed_steps[2]['actual_model']=changed_steps[1]['actual_model']
            run.steps=changed_steps; db.flush()
            with pytest.raises(HTTPException):
                gate.require_consensus(db,project,None,audit,[scene['id']],{scene['id']:scene['revision_id']},
                    {scene['id']:report},{scene['id']:[fact]},{scene['id']:[]},lambda f:f.id)
            assert fact.status=='proposal'
            run.steps=original_steps; db.flush()
            db.commit()
        assert source.get(f'/api/v1/projects/{project}/archive-export').status_code==409
        exported=source.get(f'/api/v1/projects/{project}/archive-export?include_evidence=true')
        assert exported.status_code==200,exported.text
        def historical_v1(data):
            bundle=next(v for v in data['validations'] if v['id']==report_id)['coverage']['archived_fact_state_bundle']
            bundle.pop('instructions')
            extractor=next(s for s in bundle['steps'] if s['role']=='extractor')
            for key in ('provider_output','extractor_input_version','quote_selection_method','source_hash'):
                extractor.pop(key,None)
        legacy_target,legacy_engine=client_for(tmp_path/'legacy-state-target.db')
        try:
            legacy=post_archive(legacy_target,_edit_zip(exported.content,historical_v1))
            assert legacy.status_code==201,legacy.text
            with Session(legacy_engine) as db:
                assert db.get(literature.Project,project).restored_unverified is True
                assert db.get(literature.Fact,fact_id).status=='proposal'
                assert db.scalars(select(jobs.Run.id)).all()==[]
            assert legacy_target.get(f'/api/v1/projects/{project}/archive-export?include_evidence=true').status_code==200
        finally:
            legacy_target.close(); legacy_engine.dispose()
        altered=_edit_zip(exported.content,lambda data:data['facts'][0].update(value='Другая локация'))
        assert post_archive(target,altered).status_code==422
        restored=post_archive(target,exported.content)
        assert restored.status_code==201,restored.text
        with Session(target_engine) as db:
            report=db.get(literature.Validation,report_id)
            assert report.coverage['fact_states'][0]['fact_id']==fact_id
            assert report.coverage['archived_fact_state_bundle']['facts'][0]['value']=='Лес'
            assert db.scalars(select(jobs.Run)).all()==[]
            from bookfactory.semantic_guard_bundle import verified_report_coverage
            revision=db.get(literature.Revision,scene['revision_id'])
            original_coverage={k:v for k,v in report.coverage.items() if k!='archived_fact_state_bundle'}
            assert verified_report_coverage(original_coverage,report,revision)
            broken=copy.deepcopy(report.coverage)
            critic=next(step for step in broken['archived_fact_state_bundle']['steps']
                        if step['role']=='style_reviewer')
            critic['output']['fact_state_assessments'][0]['entailment_reason']='подмена ответа'
            forged=SimpleNamespace(id=report.id,scene_id=report.scene_id,revision_id=report.revision_id,
                                   status=report.status,issues=report.issues,coverage=broken)
            with pytest.raises(ValueError):
                verified_report_coverage(original_coverage,forged,revision)
            without_bundle=SimpleNamespace(id=report.id,scene_id=report.scene_id,revision_id=report.revision_id,
                status=report.status,issues=report.issues,coverage={**original_coverage,'archived_fact_state_bundle':{}})
            with pytest.raises(ValueError,match='Нет связанного пакета'):
                verified_report_coverage(original_coverage,without_bundle,revision)
        assert target.get(f'/api/v1/projects/{project}/archive-export?include_evidence=true').status_code==200
        # Exercise an accepted state with a synthetic chapter audit journal.
        # All traces remain transport=test; only identity/transport policy and
        # qualification are substituted above. No external API is called.
        import json
        from bookfactory import branches, campaigns, chapter_audits, independent_audits, auto_fact_state_origin
        from bookfactory import providers, lqe_independent, lqe_chapters, revalidation
        work_branch=source.post(f'/api/v1/projects/{project}/branches',json={'title':'Рабочая'}).json()['id']
        # Isolate chapter orchestration/qualification here. Fact extraction,
        # both fact reviewers, their portable replay and audit ledger are real
        # code; the model transport remains explicitly synthetic.
        monkeypatch.setattr(providers,'lock_profile_catalog',lambda *_:None)
        monkeypatch.setattr(chapter_audits,'verified_branch_audit',lambda *_:True)
        monkeypatch.setattr(literature,'require_current_scene_review_method',lambda *_:None)
        monkeypatch.setattr(lqe_independent,'require_latest_for_acceptance',lambda *a,**k:None)
        monkeypatch.setattr(lqe_chapters,'after_chapter',lambda *_:None)
        monkeypatch.setattr(revalidation,'enqueue_snapshot_change',lambda *_:None)
        chapter=literature.uid()
        with Session(source_engine,expire_on_commit=False) as db:
            db.add(campaigns.Chapter(id=chapter,project_id=project,book_id=book,title='C',order=0))
            db.add(campaigns.ChapterScene(chapter_id=chapter,scene_id=scene['id'],order=0))
            db.flush()
            branch=db.get(branches.Branch,work_branch)
            fact=db.get(literature.Fact,fact_id); report=db.get(literature.Validation,report_id); run=db.get(jobs.Run,run_id)
            context=jobs.scene_context(db,project,scene['id'],work_branch)
            run.source=context
            steps=copy.deepcopy(run.steps)
            for step in steps[:3]: step['source_manifest_hash']=literature.manifest_hash(context)
            steps[0]['source_hash']=hashlib.sha256(jobs.extractor_payload(context,'',quote_selection=True).encode()).hexdigest()
            run.steps=steps; db.flush()
            selected={step['role']:step for step in steps[:3]}
            world=semantic.world_snapshot(db,project)
            assert literature.manifest_hash(world)==context['world']['source_hash']
            run.routing={**run.routing,'story_event_world_snapshot':world}
            marker=state.assess(fact,context,selected,run,world)
            coverage={**report.coverage,'fact_states':[marker], 'kind':'final_validation','canon_fact_ids':[fact_id],
                      'independent_review':'PASS','scene_review_method':'two-actual-reviewers-v1',
                      'branch_id':work_branch, 'source_manifest_hash':literature.manifest_hash(context),
                      'base_canon_head_id':None}
            report.coverage=coverage; steps=copy.deepcopy(run.steps); steps[-1]['output']['coverage']=coverage; run.steps=steps
            db.flush()
            manifest=chapter_audits.build_manifest(db,project,chapter,work_branch)
            manifest_hash=literature.manifest_hash(manifest); audit_id=literature.uid()
            bindings=[{'provider':'ollama','model':'audit-a'}, {'provider':'deepseek','model':'audit-b',
                'independent_review_method':independent_audits.BLIND_AUDIT_METHOD}]
            body={'summary':'synthetic','findings':[],'intention_coverage':[],**{
                key:{'status':'PASS','reason':'synthetic'} for key in chapter_audits.DIMENSIONS}}
            parsed=chapter_audits.ChapterReport.model_validate(body).model_dump(); reviews=[]; pairs=[]
            for fence,phase,binding in ((1,'primary',bindings[0]),(2,'verification',bindings[1])):
                plan_id=literature.uid(); ph=phase
                plan={'version':1,'audit_id':audit_id,'project_id':project,'fence':fence,'phase':ph,
                      'manifest':manifest,'binding':binding,'instruction':'synthetic','payload':'synthetic',
                      'schema':{},'output_limit':10,'transport':'test'}
                plan_hash=literature.manifest_hash(plan)
                receipt={'version':1,'plan_id':plan_id,'plan_sha256':plan_hash,'transport':'test',
                    'actual_model':binding['model'],'response_id':'response'+str(fence),
                    'response_text':json.dumps(body)}
                pairs += [ledger.ChapterAuditEvidence(id=plan_id,project_id=project,audit_id=audit_id,
                    fence=fence,kind='plan',evidence=plan,evidence_sha256=plan_hash),
                    ledger.ChapterAuditEvidence(id=literature.uid(),project_id=project,audit_id=audit_id,
                    fence=fence,kind='receipt',evidence=receipt,evidence_sha256=literature.manifest_hash(receipt))]
                review={**parsed,'ledger_fence':fence,'provider':binding['provider'],'actual_provider':binding['provider'],
                    'model':binding['model'],'requested_model':binding['model'],'actual_model':binding['model'],
                    'response_id':receipt['response_id'],'transport':'test','binding_sha256':literature.manifest_hash(binding),
                    'source_manifest_sha256':manifest_hash,'manifest_sha256':manifest_hash,'problems':[]}
                if phase=='verification': review['independent_review_method']=independent_audits.BLIND_AUDIT_METHOD
                reviews.append(review)
            audit=chapter_audits.ChapterAudit(id=audit_id,project_id=project,chapter_id=chapter,branch_id=branch.id,
                status='PASS',audit_phase='complete',binding=bindings[0],verification_binding=bindings[1],
                manifest=manifest,manifest_sha256=manifest_hash,report=reviews[0],primary_report=reviews[0],
                verification_report=reviews[1],primary_status='PASS',verification_status='PASS')
            db.add(audit); db.flush(); db.add_all(pairs); db.commit()
            request=campaigns.ChapterAcceptInput(branch_id=work_branch,expected_canon_head_id=None,
                expected_revisions={scene['id']:scene['revision_id']},audit_id=audit_id,
                validation_ids={scene['id']:report_id})
            with monkeypatch.context() as failure:
                def fail_origin(*_): raise ValueError('synthetic origin failure')
                failure.setattr(auto_fact_state_origin,'create',fail_origin)
                with pytest.raises(ValueError,match='synthetic origin failure'):
                    campaigns.accept_chapter_atomic(project,chapter,request,db,automatic_consensus=True)
                db.rollback()
            assert db.get(literature.Fact,fact_id).status=='proposal'
            assert db.get(literature.Scene,scene['id']).accepted_revision_id is None
            assert branches.main_branch(db,project).canon_head_id is None
            result=campaigns.accept_chapter_atomic(project,chapter,request,db,automatic_consensus=True)
            assert result['commit_ids']; db.commit()
            assert db.get(literature.Fact,fact_id).status=='accepted'
            assert db.scalar(select(auto_fact_state_origin.AutoFactStateOrigin).where(
                auto_fact_state_origin.AutoFactStateOrigin.fact_id==fact_id)) is not None
        archive=source.get(f'/api/v1/projects/{project}/archive-export?include_evidence=true')
        assert archive.status_code==200,archive.text
        accepted_target,accepted_engine=client_for(tmp_path/'accepted-target.db')
        try:
            without_origin=_edit_zip(archive.content,lambda data:data.update(history=[h for h in data['history']
                if h['kind']!='auto_fact_state_origin']))
            assert post_archive(accepted_target,without_origin).status_code==422
            without_audit=_edit_zip(archive.content,lambda data:data.update(history=[h for h in data['history']
                if h['kind']!='chapter_audit_evidence']))
            assert post_archive(accepted_target,without_audit).status_code==422
            def damage_audit_receipt(data):
                attempt=next(h['data']['archived_chapter_audit_evidence'] for h in data['history']
                             if h['kind']=='chapter_audit_evidence' and
                             h['data']['archived_chapter_audit_evidence']['plan']['phase']=='verification')
                attempt['receipt']['data']['response_text']='{}'
            assert post_archive(accepted_target,_edit_zip(archive.content,damage_audit_receipt)).status_code==422
            def duplicate_fact_review_model(data):
                bundle=next(v for v in data['validations'] if v['id']==report_id)['coverage']['archived_fact_state_bundle']
                first=next(s for s in bundle['steps'] if s['role']=='continuity_reviewer')
                second=next(s for s in bundle['steps'] if s['role']=='style_reviewer')
                second['actual_model']=first['actual_model']
            assert post_archive(accepted_target,_edit_zip(archive.content,duplicate_fact_review_model)).status_code==422
            def remove_marker(data):
                for item in data['canon_commits']:
                    if item.get('auto_state_fact_ids'): item['auto_state_fact_ids']=None
            assert post_archive(accepted_target,_edit_zip(archive.content,remove_marker)).status_code==422
            restored=post_archive(accepted_target,archive.content)
            assert restored.status_code==201,restored.text
            with Session(accepted_engine) as db:
                assert db.get(literature.Fact,fact_id).status=='accepted'
                assert db.scalars(select(jobs.Run)).all()==[]
                assert db.scalars(select(auto_fact_state_origin.AutoFactStateOrigin)).all()==[]
            assert accepted_target.get(f'/api/v1/projects/{project}/archive-export?include_evidence=true').status_code==200
        finally:
            accepted_target.close(); accepted_engine.dispose()
    finally:
        source.close(); target.close(); source_engine.dispose(); target_engine.dispose()
