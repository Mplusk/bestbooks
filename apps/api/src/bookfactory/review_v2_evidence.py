"""Verify a review extractor's exact, portable predecessor before reuse.

This is deliberately read-only. It does not create a continuation or authorize
any new provider request. Synthetic receipts remain synthetic.
"""
from sqlalchemy import select

from . import literature, scene_pipeline_intent, scene_pipeline_preflight, scene_stage_evidence


def paused_after_extractor(db,run):
    from .campaigns import Campaign
    rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
        scene_stage_evidence.SceneStageEvidence.run_id==run.id,
        scene_stage_evidence.SceneStageEvidence.kind=='start')).all()
    return bool(run.stage==2 and isinstance(run.steps,list) and len(run.steps)==2
                and all(isinstance(row.data,dict) and row.data.get('stage_index',-1)<2 for row in rows)
                and not db.scalar(select(Campaign.id).where(Campaign.job_id==run.id).limit(1)))


def extractor(db, run):
    from fastapi import HTTPException
    from . import jobs, scene_resume, scene_writer_provenance, specialist_source_guard
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage
    from .portable_story_event import FACT_FIELDS
    from .branches import Branch, BranchHead
    try:
        if (run.kind != 'review' or not scene_resume._v2_review_route(run.routing)
            or run.routing.get('review_extractor_guard_method') != 'review-extractor-source-fence-v1'
            or not specialist_source_guard.installed(db)
            or not scene_resume.known_origin_history(run) or not scene_resume._v2_preflight_valid(db,run)
            or not isinstance(run.steps,list) or len(run.steps)<2): return None
        record=run.steps[1]
        if (not isinstance(record,dict) or record.get('role')!='extractor'
            or record.get('stage_index')!=1 or record.get('status')!='succeeded'
            or not scene_writer_provenance.provider_receipt(record)): return None
        project=db.scalar(select(literature.Project).where(literature.Project.id==run.project_id)
                          .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if not project or project.status!='active' or jobs.current_run_source(db,run)!=run.source: return None
        revision=db.get(literature.Revision,run.source.get('scene_revision_id'))
        scene=db.scalar(select(literature.Scene).where(literature.Scene.id==run.scene_id)
                        .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        branch=db.scalar(select(Branch).where(Branch.project_id==run.project_id,Branch.is_main.is_(True)))
        head=db.scalar(select(BranchHead).where(BranchHead.branch_id==branch.id,BranchHead.scene_id==run.scene_id)
                       .with_for_update(skip_locked=True).execution_options(populate_existing=True)) if branch else None
        if (not scene or not head or not revision or scene.project_id!=run.project_id
            or scene.revision_id!=revision.id or head.draft_revision_id!=revision.id
            or scene.accepted_revision_id!=head.accepted_revision_id): return None
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        portable=capture_intent(db,intent,run,revision)
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        starts=[row for row in rows if row.kind=='start' and isinstance(row.data,dict)
                and row.data.get('role')=='extractor' and row.data.get('stage_index')==1]
        if len(starts)!=1: return None
        start=starts[0]; group=[row for row in rows if row.fence==start.fence]
        bykind={row.kind:row for row in group}
        if len(bykind)!=len(group) or not {'start','plan','dispatch','wire','receipt','extract_result'} <= set(bykind): return None
        if (start.data.get('predecessor_snapshot')!=run.steps[:1]
            or start.data.get('accepted_revision_id')!=scene.accepted_revision_id
            or bykind['extract_result'].data.get('record')!=record
            or not scene_writer_provenance.provider_receipt(bykind['receipt'].data.get('response'))): return None
        accepted=db.get(literature.Revision,scene.accepted_revision_id) if scene.accepted_revision_id else None
        bundle=capture_stage(group,portable,revision,accepted_revision=accepted)
        fence=specialist_source_guard.archive_snapshot(db,bundle)
        if not fence or fence.get('status')!='completed' or fence.get('release') is not None: return None
        facts=bykind['extract_result'].data.get('facts')
        if not isinstance(facts,list) or any(not isinstance(x,dict) or set(x)!=set(FACT_FIELDS) for x in facts): return None
        ids=[item['id'] for item in facts]
        if len(set(ids))!=len(ids) or any(not isinstance(x,str) or not x for x in ids): return None
        if any(isinstance(item,literature.Fact) and item.id in ids
               for items in (db.new,db.dirty,db.deleted) for item in items): return None
        with db.no_autoflush:
            locked=db.scalars(select(literature.Fact).where(literature.Fact.id.in_(ids)).order_by(literature.Fact.id)
                              .with_for_update(skip_locked=True).execution_options(populate_existing=True)).all() if ids else []
        byid={fact.id:fact for fact in locked}
        if len(byid)!=len(ids) or any(any(getattr(byid[x['id']],key)!=x[key] for key in FACT_FIELDS) for x in facts): return None
        return {'run_id':run.id,'stage_index':1,'fence':start.fence,'intent_id':intent.id,
                'extract_result_id':bykind['extract_result'].id,'extract_result_hash':bykind['extract_result'].data_hash,
                'record':record,'facts':facts}
    except (ValueError,TypeError,KeyError,AttributeError,HTTPException):
        return None


def paused_after_continuity(db, run):
    """The next stage must never have reached its network preparation."""
    from .campaigns import Campaign
    rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
        scene_stage_evidence.SceneStageEvidence.run_id==run.id,
        scene_stage_evidence.SceneStageEvidence.kind=='start')).all()
    return bool(run.stage==3 and isinstance(run.steps,list) and len(run.steps)==3
                and all(isinstance(row.data,dict) and type(row.data.get('stage_index')) is int
                        and row.data['stage_index']<3 for row in rows)
                and not db.scalar(select(Campaign.id).where(Campaign.job_id==run.id).limit(1)))


def continuity_link(db, origin, current, key, *, was_paused):
    """Construct an immutable candidate; this alone grants no execution."""
    import copy, hashlib
    from . import scene_resume
    if (origin.id==current.id or current.retry_of!=origin.id or origin.project_id!=current.project_id
        or origin.scene_id!=current.scene_id or origin.kind!='review' or current.kind!='review'
        or origin.status!=('paused_user' if was_paused else 'succeeded') or origin.error is not None
        or current.stage!=3 or current.steps!=origin.steps[:3] or len(current.steps)!=3
        or current.source!=origin.source or current.routing!=origin.routing or current.instructions!=origin.instructions
        or not scene_resume._v2_preflight_valid(db,current) or not scene_pipeline_intent.valid(db,current)):
        raise ValueError('Continuity continuation source changed')
    proof=continuity(db,origin)
    if not proof: raise ValueError('Continuity evidence is not current')
    return {'version':'scene-resume-continuity-v1','project_id':current.project_id,'scene_id':current.scene_id,
            'origin_run_id':origin.id,'run_id':current.id,'target_stage':3,'origin_was_paused':was_paused,
            'source_hash':literature.manifest_hash(current.source),'routing_hash':literature.manifest_hash(current.routing),
            'origin_steps_hash':literature.manifest_hash(origin.steps),'body_hash':current.body_hash,
            'instructions_hash':hashlib.sha256(current.instructions.encode()).hexdigest(),
            'key_hash':hashlib.sha256(key.encode()).hexdigest(),'prefix':copy.deepcopy(current.steps),
            'review_result_id':proof['review_result_id'],'review_result_hash':proof['review_result_hash']}


def valid_continuity_link(db,current,row,origin,*,require_current_config=True,completing_guard_id=None):
    import hashlib
    from . import scene_resume
    try:
        value=row.intent
        fields={'version','project_id','scene_id','origin_run_id','run_id','target_stage','origin_was_paused',
                'source_hash','routing_hash','origin_steps_hash','body_hash','instructions_hash','key_hash',
                'prefix','review_result_id','review_result_hash'}
        if (not isinstance(value,dict) or set(value)!=fields or value['version']!='scene-resume-continuity-v1'
            or type(value['origin_was_paused']) is not bool or literature.manifest_hash(value)!=row.intent_hash
            or row.target_stage!=3 or value['target_stage']!=3 or row.project_id!=current.project_id
            or row.run_id!=current.id or row.origin_run_id!=origin.id or current.retry_of!=origin.id
            or (value['project_id'],value['scene_id'],value['run_id'],value['origin_run_id']) !=
               (current.project_id,current.scene_id,current.id,origin.id)
            or origin.status!=('cancelled' if value['origin_was_paused'] else 'succeeded') or origin.error is not None
            or current.source!=origin.source or current.routing!=origin.routing or current.instructions!=origin.instructions
            or value['source_hash']!=literature.manifest_hash(current.source)
            or value['routing_hash']!=literature.manifest_hash(current.routing)
            or value['origin_steps_hash']!=literature.manifest_hash(origin.steps)
            or value['body_hash']!=current.body_hash or not isinstance(current.request_key,str)
            or value['instructions_hash']!=hashlib.sha256(current.instructions.encode()).hexdigest()
            or value['key_hash']!=hashlib.sha256(current.request_key.encode()).hexdigest()
            or not isinstance(current.steps,list) or value['prefix']!=origin.steps[:3]
            or current.steps[:3]!=value['prefix'] or type(current.stage) is not int or not 3<=current.stage<=4
            or not scene_pipeline_intent.valid(db,current) or not scene_resume._v2_preflight_valid(db,current)):
            return False
        if value['origin_was_paused'] and not paused_after_continuity(db,origin): return False
        proof=continuity(db,origin,require_current_config=require_current_config,completing_guard_id=completing_guard_id)
        if not proof or proof['review_result_id']!=value['review_result_id'] or proof['review_result_hash']!=value['review_result_hash']:
            return False
        if require_current_config:
            from . import inplace_resume, providers
            if not providers.try_lock_model_configuration(db,completing_specialist_fence=completing_guard_id) or not inplace_resume._routing_current(db,current): return False
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False

def extractor_link(db, origin, current, key, *, was_paused):
    """Freeze a verified extractor result; caller owns source/route locks."""
    import hashlib
    import copy
    from . import scene_resume, scene_pipeline_intent
    if (origin.id==current.id or current.retry_of!=origin.id or origin.project_id!=current.project_id
        or origin.scene_id!=current.scene_id or origin.kind!='review' or current.kind!='review'
        or origin.status!=('paused_user' if was_paused else 'succeeded') or origin.error is not None
        or current.stage!=2 or len(current.steps)!=2 or current.steps!=origin.steps[:2]
        or current.source!=origin.source or current.routing!=origin.routing or current.instructions!=origin.instructions
        or not scene_resume._v2_preflight_valid(db,current) or not scene_pipeline_intent.valid(db,current)):
        raise ValueError('Extractor continuation source changed')
    proof=extractor(db,origin)
    if not proof: raise ValueError('Extractor evidence is not current')
    return {'version':'scene-resume-extract-v3','project_id':current.project_id,'scene_id':current.scene_id,
            'origin_run_id':origin.id,'run_id':current.id,'target_stage':2,'origin_was_paused':was_paused,
            'source_hash':literature.manifest_hash(current.source),'routing_hash':literature.manifest_hash(current.routing),
            'origin_steps_hash':literature.manifest_hash(origin.steps),'body_hash':current.body_hash,
            'instructions_hash':hashlib.sha256(current.instructions.encode()).hexdigest(),
            'key_hash':hashlib.sha256(key.encode()).hexdigest(),'prefix':copy.deepcopy(current.steps),
            'extract_result_id':proof['extract_result_id'],'extract_result_hash':proof['extract_result_hash']}


def valid_link(db,current,row,origin,*,require_current_config=True,completing_guard_id=None):
    import hashlib
    from . import scene_resume, scene_pipeline_intent
    try:
        value=row.intent
        fields={'version','project_id','scene_id','origin_run_id','run_id','target_stage','origin_was_paused',
                'source_hash','routing_hash','origin_steps_hash','body_hash','instructions_hash','key_hash',
                'prefix','extract_result_id','extract_result_hash'}
        if (not isinstance(value,dict) or set(value)!=fields or value['version']!='scene-resume-extract-v3'
            or type(value['origin_was_paused']) is not bool or literature.manifest_hash(value)!=row.intent_hash
            or row.target_stage!=2 or value['target_stage']!=2 or row.project_id!=current.project_id
            or row.run_id!=current.id or row.origin_run_id!=origin.id or current.retry_of!=origin.id
            or (value['project_id'],value['scene_id'],value['run_id'],value['origin_run_id']) !=
               (current.project_id,current.scene_id,current.id,origin.id)
            or origin.status!=('cancelled' if value['origin_was_paused'] else 'succeeded') or origin.error is not None
            or current.source!=origin.source or current.routing!=origin.routing or current.instructions!=origin.instructions
            or value['source_hash']!=literature.manifest_hash(current.source)
            or value['routing_hash']!=literature.manifest_hash(current.routing)
            or value['origin_steps_hash']!=literature.manifest_hash(origin.steps)
            or value['body_hash']!=current.body_hash or not isinstance(current.request_key,str)
            or value['instructions_hash']!=hashlib.sha256(current.instructions.encode()).hexdigest()
            or value['key_hash']!=hashlib.sha256(current.request_key.encode()).hexdigest()
            or not isinstance(current.steps,list) or value['prefix']!=origin.steps[:2]
            or current.steps[:2]!=value['prefix'] or type(current.stage) is not int or not 2<=current.stage<=4
            or not scene_pipeline_intent.valid(db,current) or not scene_resume._v2_preflight_valid(db,current)):
            return False
        if value['origin_was_paused'] and not paused_after_extractor(db,origin): return False
        proof=extractor(db,origin)
        if not proof or proof['extract_result_id']!=value['extract_result_id'] or proof['extract_result_hash']!=value['extract_result_hash']:
            return False
        if require_current_config:
            from . import inplace_resume, providers
            if not providers.try_lock_model_configuration(db,completing_specialist_fence=completing_guard_id) or not inplace_resume._routing_current(db,current): return False
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def predecessor(db,run,*,require_current_config=True,completing_guard_id=None):
    """Resolve an extractor only through the current run or its immutable link."""
    from . import scene_resume, jobs
    row=db.scalar(select(scene_resume.SceneResumeIntent).where(scene_resume.SceneResumeIntent.run_id==run.id))
    if row and isinstance(row.intent,dict) and row.intent.get('version')=='scene-resume-extract-v3':
        origin=db.scalar(select(jobs.Run).where(jobs.Run.id==row.origin_run_id)
                         .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if not origin or not valid_link(db,run,row,origin,require_current_config=require_current_config,completing_guard_id=completing_guard_id): return False
        return True
    return bool(extractor(db,run))


def continuity(db,run,*,require_current_config=True,completing_guard_id=None):
    """Verify a continuity result and its possibly cross-run extractor chain.

    This is a read-only prerequisite inspection, not authorization to reuse it.
    """
    from fastapi import HTTPException
    from . import scene_resume,scene_writer_provenance,specialist_source_guard,lqe_independent
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage
    try:
        if (run.kind!='review' or not scene_resume._v2_review_route(run.routing)
            or not scene_resume.known_origin_history(run) or not isinstance(run.steps,list)
            or len(run.steps)<3 or not predecessor(db,run,require_current_config=require_current_config,completing_guard_id=completing_guard_id)): return None
        record=run.steps[2]
        if (not isinstance(record,dict) or record.get('role')!='continuity_reviewer'
            or record.get('stage_index')!=2 or record.get('status')!='succeeded'
            or not scene_writer_provenance.provider_receipt(record)
            or not lqe_independent.independent_source_author(run.source,record)): return None
        revision=db.get(literature.Revision,run.source.get('scene_revision_id'))
        scene=db.get(literature.Scene,run.scene_id)
        if not revision or not scene: return None
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        portable=capture_intent(db,intent,run,revision)
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        starts=[row for row in rows if row.kind=='start' and isinstance(row.data,dict)
                and row.data.get('role')=='continuity_reviewer' and row.data.get('stage_index')==2]
        if len(starts)!=1: return None
        start=starts[0]; group=[row for row in rows if row.fence==start.fence];bykind={row.kind:row for row in group}
        if (len(bykind)!=len(group) or not {'start','plan','dispatch','wire','receipt','review_result'} <= set(bykind)
            or start.data.get('predecessor_snapshot')!=run.steps[:2]
            or start.data.get('accepted_revision_id')!=scene.accepted_revision_id
            or bykind['review_result'].data.get('record')!=record
            or not scene_writer_provenance.provider_receipt(bykind['receipt'].data.get('response'))): return None
        accepted=db.get(literature.Revision,scene.accepted_revision_id) if scene.accepted_revision_id else None
        bundle=capture_stage(group,portable,revision,accepted_revision=accepted)
        fence=specialist_source_guard.archive_snapshot(db,bundle)
        if not fence or fence.get('status')!='completed' or fence.get('release') is not None: return None
        snapshot=bykind['review_result'].data.get('validation')
        fields=('id','project_id','scene_id','revision_id','status','coverage','issues')
        if not isinstance(snapshot,dict) or set(snapshot)!=set(fields): return None
        if any(isinstance(item,literature.Validation) and item.id==snapshot['id']
               for items in (db.new,db.dirty,db.deleted) for item in items): return None
        with db.no_autoflush:
            validation=db.scalar(select(literature.Validation).where(literature.Validation.id==snapshot['id'])
                                 .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if not validation or any(getattr(validation,key)!=snapshot[key] for key in fields): return None
        return {'run_id':run.id,'stage_index':2,'fence':start.fence,'intent_id':intent.id,
                'review_result_id':bykind['review_result'].id,'review_result_hash':bykind['review_result'].data_hash,
                'record':record,'validation':snapshot}
    except (ValueError,TypeError,KeyError,AttributeError,HTTPException):
        return None


def style(db,run,*,require_current_config=True,completing_guard_id=None):
    """Inspect an applied style review and its complete continuity chain."""
    from fastapi import HTTPException
    from . import jobs,scene_resume,scene_writer_provenance,specialist_source_guard,lqe_independent
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage
    try:
        if (run.kind!='review' or not scene_resume._v2_review_route(run.routing)
            or not scene_resume.known_origin_history(run) or not isinstance(run.steps,list)
            or len(run.steps)<4): return None
        row=db.scalar(select(scene_resume.SceneResumeIntent).where(scene_resume.SceneResumeIntent.run_id==run.id))
        if row and isinstance(row.intent,dict) and row.intent.get('version')=='scene-resume-final-terminal-v1':
            from . import review_terminal_reuse
            origin=db.scalar(select(jobs.Run).where(jobs.Run.id==row.origin_run_id)
                             .with_for_update(skip_locked=True).execution_options(populate_existing=True))
            if not origin or not review_terminal_reuse.valid_link(db,run,row,origin,require_current_config=require_current_config):return None
            return style(db,origin,require_current_config=require_current_config,completing_guard_id=completing_guard_id)
        if row and isinstance(row.intent,dict) and row.intent.get('version')=='scene-resume-final-pending-v1':
            origin=db.scalar(select(jobs.Run).where(jobs.Run.id==row.origin_run_id)
                             .with_for_update(skip_locked=True).execution_options(populate_existing=True))
            if not origin or not valid_pending_final_link(db,run,row,origin,require_current_config=require_current_config):return None
            return style(db,origin,require_current_config=require_current_config,completing_guard_id=completing_guard_id)
        if row and isinstance(row.intent,dict) and row.intent.get('version')=='scene-resume-continuity-v1':
            origin=db.scalar(select(jobs.Run).where(jobs.Run.id==row.origin_run_id)
                             .with_for_update(skip_locked=True).execution_options(populate_existing=True))
            if not origin or not valid_continuity_link(db,run,row,origin,require_current_config=require_current_config,
                                                       completing_guard_id=completing_guard_id): return None
        elif not continuity(db,run,require_current_config=require_current_config,completing_guard_id=completing_guard_id):
            return None
        record=run.steps[3]
        if (not isinstance(record,dict) or record.get('role')!='style_reviewer'
            or record.get('stage_index')!=3 or record.get('status')!='succeeded'
            or not scene_writer_provenance.provider_receipt(record)
            or not lqe_independent.independent_source_author(run.source,record)): return None
        revision=db.get(literature.Revision,run.source.get('scene_revision_id'))
        scene=db.get(literature.Scene,run.scene_id)
        if not revision or not scene: return None
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        portable=capture_intent(db,intent,run,revision)
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        starts=[row for row in rows if row.kind=='start' and isinstance(row.data,dict)
                and row.data.get('role')=='style_reviewer' and row.data.get('stage_index')==3]
        if len(starts)!=1:return None
        start=starts[0];group=[row for row in rows if row.fence==start.fence];bykind={row.kind:row for row in group}
        if (len(bykind)!=len(group) or not {'start','plan','dispatch','wire','receipt','review_result'} <= set(bykind)
            or start.data.get('predecessor_snapshot')!=run.steps[:3]
            or start.data.get('accepted_revision_id')!=scene.accepted_revision_id
            or bykind['review_result'].data.get('record')!=record
            or not scene_writer_provenance.provider_receipt(bykind['receipt'].data.get('response'))):return None
        accepted=db.get(literature.Revision,scene.accepted_revision_id) if scene.accepted_revision_id else None
        bundle=capture_stage(group,portable,revision,accepted_revision=accepted)
        fence=specialist_source_guard.archive_snapshot(db,bundle)
        if not fence or fence.get('status')!='completed' or fence.get('release') is not None:return None
        snapshot=bykind['review_result'].data.get('validation')
        fields=('id','project_id','scene_id','revision_id','status','coverage','issues')
        if not isinstance(snapshot,dict) or set(snapshot)!=set(fields):return None
        if any(isinstance(item,literature.Validation) and item.id==snapshot['id']
               for items in (db.new,db.dirty,db.deleted) for item in items):return None
        with db.no_autoflush:
            validation=db.scalar(select(literature.Validation).where(literature.Validation.id==snapshot['id'])
                                 .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if not validation or any(getattr(validation,key)!=snapshot[key] for key in fields):return None
        return {'run_id':run.id,'stage_index':3,'fence':start.fence,'intent_id':intent.id,
                'review_result_id':bykind['review_result'].id,'review_result_hash':bykind['review_result'].data_hash,
                'record':record,'validation':snapshot}
    except (ValueError,TypeError,KeyError,AttributeError,HTTPException):
        return None


def pending_final_link(db,origin,current,key):
    """Freeze a stopped, fully evidenced style prefix; no final result is inferred."""
    import copy,hashlib
    from . import scene_resume,review_final_stage,providers,inplace_resume,jobs
    from .campaigns import Campaign
    if (origin.id==current.id or current.retry_of!=origin.id or origin.project_id!=current.project_id
        or origin.scene_id!=current.scene_id or origin.kind!='review' or current.kind!='review'
        or origin.status!='paused_user' or origin.error is not None or origin.stage!=4 or len(origin.steps)!=4
        or current.stage!=4 or current.steps!=origin.steps or current.source!=origin.source
        or current.routing!=origin.routing or current.instructions!=origin.instructions
        or current.routing.get('review_defer_final_method')!=review_final_stage.METHOD
        or not scene_resume._v2_preflight_valid(db,current) or not scene_pipeline_intent.valid(db,current)
        or not providers.try_lock_model_configuration(db) or not inplace_resume._routing_current(db,current)
        or jobs.current_run_source(db,current)!=current.source
        or db.scalar(select(Campaign.id).where(Campaign.job_id==origin.id).limit(1))):
        raise ValueError('Pending final continuation source changed')
    proof=style(db,origin)
    if not proof: raise ValueError('Style evidence is not current')
    return {'version':'scene-resume-final-pending-v1','project_id':current.project_id,'scene_id':current.scene_id,
            'origin_run_id':origin.id,'run_id':current.id,'target_stage':4,
            'source_hash':literature.manifest_hash(current.source),'routing_hash':literature.manifest_hash(current.routing),
            'origin_steps_hash':literature.manifest_hash(origin.steps),'body_hash':current.body_hash,
            'instructions_hash':hashlib.sha256(current.instructions.encode()).hexdigest(),
            'key_hash':hashlib.sha256(key.encode()).hexdigest(),'prefix':copy.deepcopy(current.steps),
            'style_result_id':proof['review_result_id'],'style_result_hash':proof['review_result_hash']}


def valid_pending_final_link(db,current,row,origin,*,require_current_config=True):
    import hashlib
    from . import scene_resume,review_final_stage
    try:
        value=row.intent
        fields={'version','project_id','scene_id','origin_run_id','run_id','target_stage','source_hash','routing_hash',
                'origin_steps_hash','body_hash','instructions_hash','key_hash','prefix','style_result_id','style_result_hash'}
        if (not isinstance(value,dict) or set(value)!=fields or value['version']!='scene-resume-final-pending-v1'
            or literature.manifest_hash(value)!=row.intent_hash or row.target_stage!=4 or value['target_stage']!=4
            or row.project_id!=current.project_id or row.run_id!=current.id or row.origin_run_id!=origin.id
            or current.retry_of!=origin.id or (value['project_id'],value['scene_id'],value['run_id'],value['origin_run_id']) !=
               (current.project_id,current.scene_id,current.id,origin.id)
            or origin.status!='cancelled' or origin.error is not None or origin.stage!=4 or len(origin.steps)!=4
            or current.source!=origin.source or current.routing!=origin.routing or current.instructions!=origin.instructions
            or current.routing.get('review_defer_final_method')!=review_final_stage.METHOD
            or value['source_hash']!=literature.manifest_hash(current.source)
            or value['routing_hash']!=literature.manifest_hash(current.routing)
            or value['origin_steps_hash']!=literature.manifest_hash(origin.steps)
            or value['body_hash']!=current.body_hash or not isinstance(current.request_key,str)
            or value['instructions_hash']!=hashlib.sha256(current.instructions.encode()).hexdigest()
            or value['key_hash']!=hashlib.sha256(current.request_key.encode()).hexdigest()
            or not isinstance(current.steps,list) or value['prefix']!=origin.steps
            or current.steps[:4]!=value['prefix'] or current.stage!=4
            or not scene_pipeline_intent.valid(db,current) or not scene_resume._v2_preflight_valid(db,current)):
            return False
        proof=style(db,origin,require_current_config=require_current_config)
        if not proof or proof['review_result_id']!=value['style_result_id'] or proof['review_result_hash']!=value['style_result_hash']:
            return False
        if require_current_config:
            from . import inplace_resume, providers
            if not providers.try_lock_model_configuration(db) or not inplace_resume._routing_current(db,current):return False
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False
