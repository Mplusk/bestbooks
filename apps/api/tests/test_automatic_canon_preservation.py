"""Synthetic automatic acceptance: pre-existing unrelated canon stays unchanged.

No provider calls. This isolates promotion, so unrelated LQE/review qualification
and portable event capture are explicitly substituted; transport stays `test`.
"""
import copy
import json
import pytest

from bookfactory import (literature, branches, campaigns, chapter_audits, jobs, portable_fact_state,
                         chapter_audit_ledger as ledger, automatic_consensus as gate,
                         portable_story_event, lqe_independent, lqe_chapters, revalidation, qualification)
from bookfactory.fact_span_coverage import METHOD
from bookfactory.review_triage import build as build_triage
from test_campaigns import client  # noqa:F401


@pytest.mark.parametrize(('predicate', 'fail_origin'), [('story_event', False), ('location', False), ('location', True)])
def test_automatic_promotion_preserves_previously_accepted_unrelated_fact(client,monkeypatch,predicate,fail_origin):
    project=client.post('/api/v1/projects',json={'title':'Synthetic'}).json()['id']
    base='/api/v1/projects/'+project
    book=client.post(base+'/books',json={'title':'B'}).json()['id']
    scene=client.post(f'{base}/books/{book}/scenes',json={'title':'C','text':'Начало'}).json()
    other=client.post(f'{base}/books/{book}/scenes',json={'title':'Other','text':'Старый факт'}).json()
    chapter=client.post(f'{base}/books/{book}/chapters',json={'title':'Chapter'}).json()['id']
    assert client.post(f'{base}/chapters/{chapter}/scenes',json={'scene_id':scene['id'],'order':0}).status_code==201
    with client.factory.begin() as db:
        main=branches.main_branch(db,project)
        db.get(literature.Scene,other['id']).accepted_revision_id=other['revision_id']
        db.get(branches.BranchHead,(main.id,other['id'])).accepted_revision_id=other['revision_id']
        old=literature.Fact(id=literature.uid(),project_id=project,subject='Старый',predicate='color',
            value='синий',status='accepted',source_revision_id=other['revision_id'])
        db.add(old); db.flush(); old_id=old.id
    branch=client.post(base+'/branches',json={'title':'Working'}).json()['id']
    edited=client.put(f'{base}/branches/{branch}/scenes/{scene["id"]}',
        json={'text':'Тим нашёл письмо.','expected_revision_id':scene['revision_id']}).json()['revision_id']
    def context(db, project_id, scene_id, branch_id=None):
        head=db.get(branches.BranchHead,(branch_id,scene_id)); revision=db.get(literature.Revision,head.draft_revision_id)
        return {'project_id':project_id,'scene_id':scene_id,'scene_revision_id':revision.id,'text':revision.text,'branch_id':branch_id,
                'base_canon_head_id':None,'plan':{'id':'p'},'style':{'id':'s'}}
    monkeypatch.setattr(chapter_audits,'scene_context',context)
    monkeypatch.setattr(jobs,'scene_context',context)
    monkeypatch.setattr(chapter_audits,'verified_branch_audit',lambda *_:True)
    monkeypatch.setattr(literature,'require_current_scene_review_method',lambda *_:None)
    monkeypatch.setattr(lqe_independent,'require_latest_for_acceptance',lambda *a,**k:None)
    monkeypatch.setattr(lqe_chapters,'after_chapter',lambda *_:None)
    monkeypatch.setattr(revalidation,'enqueue_snapshot_change',lambda *_:None)
    monkeypatch.setattr(gate,'AUTO_CONSENSUS_PROMOTION_AVAILABLE',True)
    monkeypatch.setattr(gate,'AUTO_FACT_STATE_AVAILABLE',True)
    monkeypatch.setattr(gate,'enabled',lambda _:gate.AUTO_CONSENSUS_PROMOTION_AVAILABLE)
    monkeypatch.setattr(ledger,'provider_transport',lambda value:value=='test')
    monkeypatch.setattr(qualification,'qualifies_for_automatic_acceptance',lambda *_:True)
    with client.factory() as db:
        manifest=chapter_audits.build_manifest(db,project,chapter,branch); mh=literature.manifest_hash(manifest)
        fact_id=literature.uid(); validation_id=literature.uid(); run_id=literature.uid(); audit_id=literature.uid()
        source=manifest['scenes'][0]['source']; text=source['text']
        coverage={'kind':'final_validation','not_run':[],'blocked_facts':[],'branch_id':branch,
            'base_canon_head_id':None,'source_manifest_hash':manifest['scenes'][0]['source_hash'],
            'canon_fact_ids':[fact_id],'story_events':[{'fact_id':fact_id}],'story_event_run_id':run_id,
            'extraction_span_coverage':{},'triage':build_triage([],[],[],text)}
        if predicate == 'location':
            coverage.pop('story_events'); coverage.pop('story_event_run_id')
            coverage['fact_states']=[{'fact_id':fact_id,'subject_entity_id':'synthetic-cat'}]
            coverage['fact_state_run_id']=run_id
        fact=literature.Fact(id=fact_id,project_id=project,subject='Тим',predicate=predicate,
            value='лес' if predicate == 'location' else 'нашёл письмо',status='proposal',source_revision_id=edited,modality='narrated_observation',
            quote=text,quote_sha256=literature.digest(text),start_offset=0,end_offset=len(text))
        report=literature.Validation(id=validation_id,project_id=project,scene_id=scene['id'],revision_id=edited,
            status='PASS',coverage=coverage,issues=[])
        routes={}; steps=[]
        for role,provider,model in [('extractor','ollama','extractor'),('continuity_reviewer','deepseek','critic'),
                                    ('style_reviewer','openai','style')]:
            routes[role]={'provider':provider,'model':model}
            steps.append({'role':role,'status':'succeeded','provider':provider,'model':model,
                          'actual_model':model,'transport':'test'})
        steps.append({'role':'final_validate','status':'PASS','output':{'id':validation_id,'status':'PASS',
            'scene_id':scene['id'],'revision_id':edited,'issues':[],'coverage':coverage}})
        routing={'bindings':routes,'extraction_span_method':METHOD,'triage_method':'triage-v1'}
        run=jobs.Run(id=run_id,project_id=project,scene_id=scene['id'],kind='review',body_hash='synthetic',
            status='succeeded',source=source,routing=routing,instructions='',steps=steps)
        bindings=[{'provider':'ollama','model':'audit-a'},{'provider':'deepseek','model':'audit-b'}]
        body={'summary':'synthetic','findings':[],'intention_coverage':[],**{
            k:{'status':'PASS','reason':'synthetic'} for k in chapter_audits.DIMENSIONS}}
        reports=[]; evidence=[]
        for fence,phase in ((1,'primary'),(2,'verification')):
            route=bindings[fence-1]
            plan={'version':1,'audit_id':audit_id,'project_id':project,'fence':fence,'phase':phase,
                  'manifest':manifest,'binding':route,'transport':'test'}
            plan_id=literature.uid(); ph=literature.manifest_hash(plan)
            receipt={'version':1,'plan_id':plan_id,'plan_sha256':ph,'transport':'test',
                'actual_model':route['model'],'response_id':'synthetic','response_text':json.dumps(body)}
            evidence.extend([ledger.ChapterAuditEvidence(id=plan_id,project_id=project,audit_id=audit_id,
                fence=fence,kind='plan',evidence=plan,evidence_sha256=ph),
                ledger.ChapterAuditEvidence(id=literature.uid(),project_id=project,audit_id=audit_id,
                fence=fence,kind='receipt',evidence=receipt,evidence_sha256=literature.manifest_hash(receipt))])
            reports.append({**copy.deepcopy(body),'ledger_fence':fence,'provider':route['provider'],
                'actual_provider':route['provider'],'model':route['model'],'requested_model':route['model'],
                'actual_model':route['model'],'response_id':'synthetic','transport':'test',
                'binding_sha256':literature.manifest_hash(route),'source_manifest_sha256':mh,
                'problems':[],'manifest_sha256':mh})
        audit=chapter_audits.ChapterAudit(id=audit_id,project_id=project,chapter_id=chapter,branch_id=branch,
            status='PASS',audit_phase='complete',binding=bindings[0],verification_binding=bindings[1],
            manifest=manifest,manifest_sha256=mh,report=reports[0],primary_report=reports[0],
            verification_report=reports[1],primary_status='PASS',verification_status='PASS')
        db.add_all([fact,report,run,audit]); db.flush(); db.add_all(evidence); db.flush()
        bundle={'run_id':run_id,'report_id':validation_id,'source':source,'routing':routing,
                'steps':steps,'authors':[]}
        monkeypatch.setattr(portable_story_event,'capture',lambda *_:bundle)
        state_bundle={**bundle,'world_snapshot':{'entities':[{'id':'synthetic-cat','name':'Тим','aliases':[]}]}}
        monkeypatch.setattr(portable_fact_state,'capture',lambda *_:state_bundle)
        request=campaigns.ChapterAcceptInput(
            branch_id=branch,expected_canon_head_id=None,expected_revisions={scene['id']:edited},
            audit_id=audit_id,validation_ids={scene['id']:validation_id})
        db.commit()  # Synthetic baseline; the acceptance is a separate transaction.
        if fail_origin:
            from bookfactory import auto_fact_state_origin
            monkeypatch.setattr(auto_fact_state_origin,'create',lambda *_: (_ for _ in ()).throw(ValueError('synthetic origin failure')))
            with pytest.raises(ValueError,match='synthetic origin failure'):
                campaigns.accept_chapter_atomic(project,chapter,request,db,automatic_consensus=True)
            db.rollback()
        else:
            result=campaigns.accept_chapter_atomic(project,chapter,request,db,automatic_consensus=True)
            assert result['commit_ids']
            db.commit()
    with client.factory() as db:
        previous=db.get(literature.Fact,old_id); new=db.get(literature.Fact,fact_id)
        assert (previous.subject,previous.predicate,previous.value,previous.status,previous.source_revision_id)==(
            'Старый','color','синий','accepted',other['revision_id'])
        assert new.status==('proposal' if fail_origin else 'accepted')
        if fail_origin:
            main=branches.main_branch(db,project)
            assert db.get(literature.Scene,scene['id']).accepted_revision_id is None
            assert db.get(branches.BranchHead,(main.id,scene['id'])).accepted_revision_id is None
            assert main.canon_head_id is None
        if predicate == 'location' and not fail_origin:
            from bookfactory.auto_fact_state_origin import AutoFactStateOrigin
            from sqlalchemy import select
            origin=db.scalar(select(AutoFactStateOrigin).where(AutoFactStateOrigin.fact_id==fact_id))
            assert origin and origin.project_id==project and origin.validation_id==validation_id and origin.audit_id==audit_id
            commit=db.get(branches.CanonCommit,origin.commit_id)
            assert commit and commit.auto_state_fact_ids==[fact_id] and fact_id in commit.fact_ids
