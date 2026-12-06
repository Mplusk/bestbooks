"""Synthetic extra archive evidence; provider identities are explicitly substituted."""
import copy
import hashlib
import json
from sqlalchemy import select
from bookfactory import (literature, branches, semantic, jobs, campaigns, chapter_audits,
                         chapter_audit_ledger as ledger, independent_audits, fact_state_review as state,
                         auto_fact_state_origin as origins, fact_span_coverage, review_triage, extraction_quotes)
from test_private_workspace import P


def add_state_origin(client,factory,project,book,monkeypatch):
    monkeypatch.setattr(literature,'scene_step_identity',lambda _,__,step:step)
    monkeypatch.setattr(state,'scene_step_identity',lambda _,__,step:step)
    distinct=lambda a,b:a['transport']==b['transport']=='test' and a['actual_model']!=b['actual_model']
    monkeypatch.setattr(state,'distinct_scene_reviewers',distinct)
    monkeypatch.setattr(literature,'distinct_scene_reviewers',distinct)
    monkeypatch.setattr(ledger,'provider_transport',lambda value:value=='test')
    text='Кот вошёл в лес.'
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Состояние','text':text}).json()
    chapter=client.post(P+f'/projects/{project}/books/{book}/chapters',json={'title':'C'}).json()['id']
    assert client.post(P+f'/projects/{project}/chapters/{chapter}/scenes',
                       json={'scene_id':scene['id'],'order':0}).status_code==201
    with factory.begin() as db:
        branch=branches.main_branch(db,project); old_head=branch.canon_head_id
        cat=semantic.Entity(id=literature.uid(),project_id=project,kind='character',name='Кот',aliases=[])
        forest=semantic.Entity(id=literature.uid(),project_id=project,kind='place',name='Лес',aliases=[])
        fact=literature.Fact(id=literature.uid(),project_id=project,subject='Кот',predicate='location',value='Лес',
            source_type='model_extraction',status='proposal',source_revision_id=scene['revision_id'],quote=text,
            quote_sha256=literature.digest(text),start_offset=0,end_offset=len(text),modality='narrated_observation')
        db.add_all([cat,forest,fact]); db.add(semantic.SceneScope(project_id=project,scene_id=scene['id'],
            at=3,reading_order=3,layer='reality')); db.flush()
        context=jobs.scene_context(db,project,scene['id']); world=semantic.world_snapshot(db,project)
        raw={key:getattr(fact,key) for key in state.FIELDS}; candidate=state.item(raw)
        source_hash=literature.manifest_hash(context)
        extractor={'role':'extractor','status':'succeeded','provider':'ollama','model':'extractor',
            'actual_model':'extractor','transport':'test','source_manifest_hash':source_hash,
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
                'source_manifest_hash':source_hash,'fact_state_review_method':state.METHOD,
                'fact_state_items_hash':literature.manifest_hash([candidate]),
                'output':{'findings':[],'fact_state_assessments':[{'item_hash':candidate['item_hash'],'quote':text,
                    'status':'PASS','identity_reason':'identity','entailment_reason':'content','temporal_reason':'time'}]}}
        run_id,report_id=literature.uid(),literature.uid()
        run=jobs.Run(id=run_id,project_id=project,scene_id=scene['id'],kind='review',status='succeeded',
            body_hash='synthetic',source=context,routing={'bindings':routes,'story_event_world_snapshot':world,
            'fact_state_review_method':state.METHOD,'extraction_span_method':fact_span_coverage.METHOD,
            'triage_method':'triage-v1'},steps=[])
        marker=state.assess(fact,context,selected,run,world)
        coverage={'fact_states':[marker],'fact_state_run_id':run_id,'kind':'final_validation',
            'canon_fact_ids':[fact.id],'source_manifest_hash':source_hash,'base_canon_head_id':old_head,
            'branch_id':None,'extraction_span_coverage':{},'not_run':[],'blocked_facts':[],
            'independent_review':'PASS','scene_review_method':'two-actual-reviewers-v1',
            'triage':review_triage.build([],[],[],text)}
        report=literature.Validation(id=report_id,project_id=project,scene_id=scene['id'],
            revision_id=scene['revision_id'],status='PASS',coverage=coverage,issues=[])
        run.steps=[extractor,selected['continuity_reviewer'],selected['style_reviewer'],
            {'role':'final_validate','status':'PASS','output':{'id':report_id,'status':'PASS',
             'scene_id':scene['id'],'revision_id':scene['revision_id'],'coverage':coverage,'issues':[]}}]
        manifest={'project_id':project,'chapter_id':chapter,'branch_id':branch.id,
            'scenes':[{'scene_id':scene['id'],'revision_id':scene['revision_id'],'text':text,
                       'sha256':literature.digest(text),'source_hash':source_hash}]}
        mh=literature.manifest_hash(manifest); audit_id=literature.uid()
        bindings=[{'provider':'ollama','model':'audit-a'}, {'provider':'deepseek','model':'audit-b',
            'independent_review_method':independent_audits.BLIND_AUDIT_METHOD}]
        body={'summary':'synthetic','findings':[],'intention_coverage':[],**{
            key:{'status':'PASS','reason':'synthetic'} for key in chapter_audits.DIMENSIONS}}
        parsed=chapter_audits.ChapterReport.model_validate(body).model_dump(); reviews=[]; pairs=[]
        for fence,phase,binding in ((1,'primary',bindings[0]),(2,'verification',bindings[1])):
            plan_id=literature.uid(); plan={'version':1,'audit_id':audit_id,'project_id':project,'fence':fence,
                'phase':phase,'manifest':manifest,'binding':binding,'instruction':'synthetic','payload':'synthetic',
                'schema':{},'output_limit':10,'transport':'test'}
            ph=literature.manifest_hash(plan)
            receipt={'version':1,'plan_id':plan_id,'plan_sha256':ph,'transport':'test',
                'actual_model':binding['model'],'response_id':'response'+str(fence),'response_text':json.dumps(body)}
            pairs += [ledger.ChapterAuditEvidence(id=plan_id,project_id=project,audit_id=audit_id,
                fence=fence,kind='plan',evidence=plan,evidence_sha256=ph),
                ledger.ChapterAuditEvidence(id=literature.uid(),project_id=project,audit_id=audit_id,
                fence=fence,kind='receipt',evidence=receipt,evidence_sha256=literature.manifest_hash(receipt))]
            review={**parsed,'ledger_fence':fence,'provider':binding['provider'],'actual_provider':binding['provider'],
                'model':binding['model'],'requested_model':binding['model'],'actual_model':binding['model'],
                'response_id':receipt['response_id'],'transport':'test','binding_sha256':literature.manifest_hash(binding),
                'source_manifest_sha256':mh,'manifest_sha256':mh,'problems':[]}
            if phase=='verification': review['independent_review_method']=independent_audits.BLIND_AUDIT_METHOD
            reviews.append(review)
        audit=chapter_audits.ChapterAudit(id=audit_id,project_id=project,chapter_id=chapter,branch_id=branch.id,
            status='PASS',audit_phase='complete',binding=bindings[0],verification_binding=bindings[1],
            manifest=manifest,manifest_sha256=mh,report=reviews[0],primary_report=reviews[0],
            verification_report=reviews[1],primary_status='PASS',verification_status='PASS')
        fact.status='accepted'; db.get(literature.Scene,scene['id']).accepted_revision_id=scene['revision_id']
        db.get(branches.BranchHead,(branch.id,scene['id'])).accepted_revision_id=scene['revision_id']
        heads=db.scalars(select(branches.BranchHead).where(branches.BranchHead.branch_id==branch.id)).all()
        snapshot={h.scene_id:{'draft_revision_id':h.draft_revision_id,'accepted_revision_id':h.accepted_revision_id}
                  for h in heads}
        commit=branches.CanonCommit(id=literature.uid(),project_id=project,branch_id=branch.id,parent_id=old_head,
            scene_id=scene['id'],revision_id=scene['revision_id'],validation_id=report.id,snapshot=snapshot,
            fact_ids=[fact.id],auto_state_fact_ids=[fact.id]); branch.canon_head_id=commit.id
        db.add_all([run,report,audit]); db.flush()
        db.add(commit); db.flush(); db.add_all(pairs)
        origins.create(db,project,fact,commit,report,audit)
        return {'scene_id':scene['id'],'fact_id':fact.id,'report_id':report.id,'run_id':run_id,'commit_id':commit.id}


def add_checkpoint(factory,project,scene_id,monkeypatch):
    import hashlib
    from bookfactory import db as database
    from bookfactory.stage_checkpoints import prepare_review_attempt, confirm_review_dispatch, finish_review_attempt
    monkeypatch.setattr(database,'SessionLocal',factory)
    monkeypatch.setattr(jobs,'current_run_source',lambda _db,run:run.source)
    binding={'provider':'fixture','model':'fixture','family':'test','credential_generation':1}
    routing={'sequence':['continuity_reviewer'],'bindings':{'continuity_reviewer':binding}}
    schema,prompt,payload={'type':'object'},'system','{}'; run_id=literature.uid()
    with factory.begin() as db:
        source=jobs.scene_context(db,project,scene_id)
        db.add(jobs.Run(id=run_id,project_id=project,scene_id=scene_id,kind='review',body_hash='x'*64,
                        status='running',stage=0,fence=4,source=source,routing=routing,steps=[]))
    prepare_review_attempt(run_id,4,'continuity_reviewer',binding,payload,prompt,schema)
    confirm_review_dispatch(run_id,4,payload,prompt,schema)
    with factory.begin() as db:
        run=db.get(jobs.Run,run_id)
        record={'role':'continuity_reviewer','stage_index':0,'attempt_fence':4,'status':'succeeded',
            'provider':'fixture','model':'fixture','actual_model':'fixture','transport':'test',
            'source_hash':hashlib.sha256(payload.encode()).hexdigest(),
            'prompt_sha256':hashlib.sha256(prompt.encode()).hexdigest(),
            'schema_sha256':hashlib.sha256(json.dumps(schema,sort_keys=True).encode()).hexdigest(),
            'output':{'findings':[],'summary':'synthetic'}}
        record['validation_id']=literature.save_ai_review(db,project,scene_id,run.source['scene_revision_id'],
                                                          record['role'],record['output'])
        run.steps=[dict(record)]
        assert finish_review_attempt(db,run,4,record)
        run.status='succeeded'
    return run_id


def add_reused_extractor(client,factory,project,book,monkeypatch):
    from contextlib import nullcontext
    from bookfactory import providers, permits, story_event_review
    from bookfactory.adapters import Result
    quote='Тим увидел рассвет.'
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Рассвет','text':quote}).json()
    connection_id=literature.uid()
    bindings={'extractor':{'connection_id':connection_id,'model':'selected'},
              'continuity_reviewer':{'connection_id':connection_id,'model':'reviewer'},
              'style_reviewer':{'connection_id':connection_id,'model':'reviewer2'}}
    with factory.begin() as db:
        db.add(semantic.Entity(id=literature.uid(),project_id=project,kind='character',name='Тим',aliases=[]))
        db.add(semantic.SceneScope(project_id=project,scene_id=scene['id'],at=4,reading_order=4,layer='reality'))
        db.add(providers.Connection(id=connection_id,provider='openai',name='synthetic',generation=1)); db.flush()
        for model in ('selected','reviewer','reviewer2'):
            db.add(providers.Catalog(connection_id=connection_id,model=model,name=model,raw={},methods=[],probes={
                'responses/structured':{'result':'supported','generation':1},'resolved/responses':'version-'+model}))
        db.add(providers.Profile(scope=project,preset='custom',bindings=bindings))
    monkeypatch.setattr(permits,'permit',lambda *_:nullcontext())
    monkeypatch.setattr(jobs,'heartbeat',lambda *_:nullcontext())
    class TestAdapter:
        attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,family,*args,**kwargs):
            return Result(json.dumps({'facts':[{'subject':'Тим','predicate':'story_event','value':'увидел рассвет',
                'quote':quote,'modality':'narrated_observation','holder':None,'basis_event_id':None}]},
                ensure_ascii=False),'version-'+model,'synthetic',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:TestAdapter())
    created=client.post(P+'/jobs',json={'project_id':project,'scene_id':scene['id'],'kind':'review'})
    assert created.status_code==202,created.text
    old_id=created.json()['id']; jobs.execute.run(old_id)
    monkeypatch.setattr(jobs,'reusable_extractor_identity',lambda _run,step:step.get('transport')=='test')
    monkeypatch.setattr(story_event_review,'scene_step_identity',literature.scene_step_identity)
    monkeypatch.setattr(story_event_review,'distinct_scene_reviewers',literature.distinct_scene_reviewers)
    with factory.begin() as db:
        old=db.get(jobs.Run,old_id); old.status='succeeded'
        current=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='review',
            body_hash='x'*64,status='succeeded',source=copy.deepcopy(old.source),routing=copy.deepcopy(old.routing),
            instructions=old.instructions,steps=[])
        db.add(current); db.flush()
        original=jobs._reusable_extraction(db,old,current,allow_story_event=True)
        assert original and original['transport']=='test'
        copied=dict(original,status='reused',origin_run_id=old.id,
                    reused_for_manifest_hash=literature.manifest_hash(current.source))
        fact=db.get(literature.Fact,original['extraction']['ids'][0])
        actor=db.scalar(select(semantic.Entity).where(semantic.Entity.project_id==project,semantic.Entity.name=='Тим'))
        assessment={'subject':'Тим','quote':quote,'value':fact.value,'status':'PASS',
                    'actor_reason':'Указан Тим','event_reason':'Увидел рассвет','consequence_reason':'Только наблюдение'}
        selected={}
        for role in ('continuity_reviewer','style_reviewer'):
            route=current.routing['bindings'][role]
            selected[role]={'role':role,'status':'succeeded','provider':route['provider'],'model':route['model'],
                'actual_model':route.get('resolved_model') or 'version-'+route['model'],'transport':'test',
                'target_revision_id':current.source['scene_revision_id'],
                'source_manifest_hash':literature.manifest_hash(current.source),
                'output':{'story_event_assessments':[assessment],'findings':[]}}
        missing,issues,marker=story_event_review.assess_story_event(fact,actor,current.source['world']['frame'],
                                                                   current.source,selected,current)
        assert not missing and not issues and marker
        report_id=literature.uid()
        coverage={'story_event_run_id':current.id,'story_events':[marker],
                  'source_manifest_hash':literature.manifest_hash(current.source)}
        if current.routing.get('triage_method'):
            coverage.update(not_run=['synthetic_incomplete'],blocked_facts=[],
                            triage=review_triage.build([],['synthetic_incomplete'],[],quote))
        report=literature.Validation(id=report_id,project_id=project,scene_id=scene['id'],
            revision_id=current.source['scene_revision_id'],status='INCONCLUSIVE',coverage=coverage,issues=[])
        current.steps=[copied,*selected.values(),{'role':'final_validate','status':'INCONCLUSIVE',
            'output':{'id':report_id,'status':'INCONCLUSIVE','scene_id':scene['id'],
                      'revision_id':current.source['scene_revision_id'],'issues':[],'coverage':coverage}}]
        db.add(report)
        return {'old_id':old_id,'run_id':current.id,'report_id':report_id}
