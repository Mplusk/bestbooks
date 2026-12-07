"""Verify a single provisional edit before continuing its original Run."""
import copy
import json
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import select

from . import literature, scene_edit_provenance, scene_initial_provenance, scene_pipeline_intent, scene_pipeline_preflight, scene_stage_evidence

INITIAL=list(scene_initial_provenance.SEQUENCE)
SEQUENCE=[*INITIAL,'editor','regression_previous',*INITIAL]
ORIGINAL_SEQUENCE=[*INITIAL,'editor','regression_previous','regression_original',*INITIAL]
NEXT_SEQUENCE=[*ORIGINAL_SEQUENCE,'editor','regression_previous','regression_original',*INITIAL]
NEXT_RESUME_STAGES={21:'style_reviewer',22:'quality',23:'quality_verifier'}
NEXT_EARLY_RESUME_STAGES={15:'editor',16:'regression_previous',17:'regression_original',
                          18:'scene_local_preflight',19:'extractor',20:'continuity_reviewer'}
POSTEDIT_ROLES={'extractor','continuity_reviewer','style_reviewer','quality','quality_verifier'}


def valid_boundary(db, run, *, active_fence=None, reconstruct=False):
    """Narrow post-edit call boundary; an ambiguous prior send is never retried."""
    from . import scene_editor_resume, specialist_source_guard
    try:
        guard=None
        if active_fence is not None:
            guard=db.scalar(select(specialist_source_guard.SpecialistSourceFence).where(
                specialist_source_guard.SpecialistSourceFence.run_id==run.id,
                specialist_source_guard.SpecialistSourceFence.fence==active_fence))
            if guard is not None and (guard.project_id!=run.project_id or guard.status!='running'):
                return False
        sequence=run.routing.get('sequence') if isinstance(run.routing,dict) else None
        if sequence==NEXT_SEQUENCE and run.stage in NEXT_RESUME_STAGES:
            return active_fence is None and valid_second_review_resume(db,run,reconstruct=reconstruct)
        first=8 if sequence==SEQUENCE else 9 if sequence==ORIGINAL_SEQUENCE else None
        if (not scene_editor_resume.ENABLED or not isinstance(run.routing,dict)
            or run.routing.get('editor_regression_guard_method')!=scene_editor_resume.GUARD_METHOD
            or not run.routing.get('provisional_base') or first is None
            or type(run.stage) is not int or not first+1<=run.stage<=first+5
            or sequence[run.stage] not in POSTEDIT_ROLES
            or run.status not in ({'running','pause_requested'} if active_fence is not None else {'paused_user','queued'})
            or not valid(db,run,reconstruct=reconstruct,completing_fence_id=guard.id if guard else None)):
            return False
        starts=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id,
            scene_stage_evidence.SceneStageEvidence.kind=='start')).all()
        attempts=[row for row in starts if isinstance(row.data,dict)
                  and row.data.get('stage_index')==run.stage]
        from . import scene_quote_retry
        if sequence[run.stage] in scene_quote_retry.ROLES:
            return scene_quote_retry.authorized_attempts(db,run,active_fence,require_current_start=True)
        return (not attempts if active_fence is None else
                type(active_fence) is int and len(attempts)==1 and attempts[0].fence==active_fence)
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def valid_second_review_resume(db,run,*,reconstruct=True):
    """Resume a specific unstarted second-cycle review only with its proof."""
    return _valid_second_resume(db,run,NEXT_RESUME_STAGES,reconstruct=reconstruct)


def valid_second_early_resume(db,run,*,reconstruct=True):
    """Resume one explicitly supported, unstarted second-cycle boundary."""
    return _valid_second_resume(db,run,NEXT_EARLY_RESUME_STAGES,reconstruct=reconstruct)


def _valid_second_resume(db,run,stages,*,reconstruct=True):
    from . import jobs, lqe_edits, providers, scene_editor_resume, scene_writer_provenance, specialist_source_guard, scene_next_review_provenance
    from .inplace_resume import _routing_current
    try:
        routing=run.routing if isinstance(run.routing,dict) else {}
        expected_sequence=(NEXT_SEQUENCE[:run.stage+1] if type(run.stage) is int and run.stage in {15,16,17}
                           else NEXT_SEQUENCE)
        if (not scene_editor_resume.ENABLED or not scene_editor_resume.NEXT_AVAILABLE
            or not scene_editor_resume.next_scope_matches(run.project_id) or not scene_edit_provenance.ENABLED
            or not scene_stage_evidence.ENABLED or not scene_writer_provenance.ENABLED
            or not specialist_source_guard.installed(db) or run.kind!='write' or run.status not in {'paused_user','queued'}
            or run.error is not None or type(run.stage) is not int or run.stage not in stages
            or routing.get('sequence')!=expected_sequence or NEXT_SEQUENCE[run.stage]!=stages[run.stage]
            or not isinstance(run.source,dict) or run.source.get('branch_id') is not None
            or routing.get('editor_next_cycle_method')!=scene_editor_resume.NEXT_METHOD
            or routing.get('editor_regression_guard_method')!=scene_editor_resume.GUARD_METHOD
            or not scene_pipeline_intent.non_google_routes(routing) or not isinstance(run.steps,list)
            or len(run.steps)!=run.stage or any(not isinstance(step,dict) or step.get('role')!=NEXT_SEQUENCE[index]
                or step.get('stage_index')!=index or step.get('status')!='succeeded' or step.get('error') is not None
                for index,step in enumerate(run.steps))): return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        if not intent or not scene_pipeline_intent.valid(db,run,intent): return False
        checks={15:scene_edit_provenance.valid_first_verifier_before_next_edit,
                16:scene_editor_resume.next_candidate,
                17:scene_editor_resume.next_original_candidate,
                18:scene_edit_provenance.valid_second_edit_transition,
                19:scene_edit_provenance.valid_second_extractor_boundary,
                20:scene_edit_provenance.valid_second_extraction_predecessor,
                21:scene_edit_provenance.valid_second_continuity_predecessor,
                22:scene_next_review_provenance.valid,23:scene_next_review_provenance.valid}
        attempts=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id,
            scene_stage_evidence.SceneStageEvidence.kind=='start')).all()
        from . import scene_quote_retry
        if run.stage in {22,23}:
            if not scene_quote_retry.authorized_attempts(db,run): return False
        elif any(not isinstance(row.data,dict) or row.data.get('stage_index')==run.stage for row in attempts): return False
        if run.stage==18 and db.scalar(select(scene_pipeline_preflight.SceneLocalCheckpoint.id).where(
            scene_pipeline_preflight.SceneLocalCheckpoint.run_id==run.id,
            scene_pipeline_preflight.SceneLocalCheckpoint.stage_index==run.stage)) is not None: return False
        initial_source=intent.intent['initial_source']; initial_routing=intent.intent['initial_routing']
        if (initial_routing.get('sequence')!=INITIAL or routing.get('provisional_base')!=initial_source.get('scene_revision_id')
            or {k:v for k,v in routing.items() if k not in {'sequence','provisional_base'}}!=
               {k:v for k,v in initial_routing.items() if k!='sequence'}
            or not checks[run.stage](db,run)
            or not providers.try_lock_model_configuration(db) or not _routing_current(db,run)): return False
        if not reconstruct:
            preview=jobs.scene_context(db,run.project_id,run.scene_id,run.source.get('branch_id'),
                                       revision_override=run.source.get('scene_revision_id'))
            return preview==run.source
        with lqe_edits.provisional(db,run):
            if jobs.current_run_source(db,run)!=run.source: return False
        savepoint=db.begin_nested()
        try:
            body=jobs.TaskInput(project_id=run.project_id,scene_id=run.scene_id,kind='write',
                                instructions=run.instructions,scene_pipeline=scene_pipeline_intent.METHOD)
            scratch=jobs.start(db,body,key='inplace-second-edit-'+literature.uid(),retry_of=run.id,commit=False)
            rebuilt=copy.deepcopy(scratch.routing); source=copy.deepcopy(scratch.source)
        finally:
            savepoint.rollback()
        rebuilt=json.loads(json.dumps(rebuilt,ensure_ascii=False,allow_nan=False))
        return bool(source==initial_source and rebuilt==initial_routing)
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError):
        return False


def valid(db,run,*,reconstruct=True,completing_fence_id=None):
    from . import jobs, lqe_edits, providers
    try:
        sequence=run.routing.get('sequence') if isinstance(run.routing,dict) else None
        first=8 if sequence==SEQUENCE else 9 if sequence==ORIGINAL_SEQUENCE else None
        if (not scene_edit_provenance.ENABLED or run.kind!='write' or first is None
            or type(run.stage) is not int or not first<=run.stage<=first+5 or run.error is not None
            or not isinstance(run.steps,list) or len(run.steps)!=run.stage
            or any(not isinstance(s,dict) or s.get('role')!=sequence[i] or s.get('stage_index')!=i
                   or s.get('status')!='succeeded' or s.get('error') is not None for i,s in enumerate(run.steps))): return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        if not intent or not scene_pipeline_intent.valid(db,run,intent): return False
        initial_source=intent.intent['initial_source']; initial_routing=intent.intent['initial_routing']
        if (initial_routing.get('sequence')!=INITIAL or not initial_source.get('text','').strip()
            or run.routing.get('provisional_base')!=initial_source.get('scene_revision_id')
            or {k:v for k,v in run.routing.items() if k not in {'sequence','provisional_base'}}!=
               {k:v for k,v in initial_routing.items() if k!='sequence'}): return False
        original=SimpleNamespace(**{key:getattr(run,key) for key in ('id','kind','project_id','scene_id','body_hash','status','error')},
            source=initial_source,routing=initial_routing,steps=run.steps[:6])
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        transitions=[r for r in rows if r.kind=='transition']
        if len(transitions)!=1 or transitions[0].data.get('method')!='scene-editor-transition-candidate-v1': return False
        transition=transitions[0]
        if not scene_initial_provenance.valid(db,original,6,transition.fence,require_current=True): return False
        if run.stage>=first+1:
            revision=db.get(literature.Revision,run.source.get('scene_revision_id'))
            if not scene_pipeline_preflight.verify(run.steps[first],run.source,run.project_id,run.scene_id,first,revision): return False
        if run.stage>=first+2:
            extract=[r for r in rows if r.kind=='extract_result' and r.fence>transition.fence]
            if len(extract)!=1: return False
            facts=extract[0].data.get('facts')
            if not isinstance(facts,list) or any(not isinstance(x,dict) or not isinstance(x.get('id'),str) for x in facts): return False
            ids=[x['id'] for x in facts]
            reports=[r.data.get('validation') for r in rows if r.kind=='review_result' and r.fence>transition.fence]
            if len(set(ids))!=len(ids) or any(not isinstance(x,dict) or not isinstance(x.get('id'),str) for x in reports): return False
            report_ids=[x['id'] for x in reports]
            if len(set(report_ids))!=len(report_ids) or any(
                isinstance(item,literature.Fact) and item.id in ids or isinstance(item,literature.Validation) and item.id in report_ids
                for collection in (db.dirty,db.new,db.deleted) for item in collection): return False
            with db.no_autoflush:
                locked=db.scalars(select(literature.Fact).where(literature.Fact.id.in_(ids)).order_by(literature.Fact.id)
                    .with_for_update(skip_locked=True).execution_options(populate_existing=True)).all() if ids else []
                validations=db.scalars(select(literature.Validation).where(literature.Validation.id.in_(report_ids)).order_by(literature.Validation.id)
                    .with_for_update(skip_locked=True).execution_options(populate_existing=True)).all() if report_ids else []
            if len(locked)!=len(ids) or len(validations)!=len(report_ids): return False
        # Each later verifier checks its entire prefix after saved effects are locked.
        check = {
            first+2: scene_edit_provenance.valid_extraction_predecessor,
            first+3: scene_edit_provenance.valid_continuity_predecessor,
            first+4: scene_edit_provenance.valid_style_predecessor,
            first+5: scene_edit_provenance.valid_quality_predecessor,
        }.get(run.stage, scene_edit_provenance.valid_single_edit_history)
        if not check(db,run,run.source,run.stage,run.fence+1,require_current=True): return False
        if not providers.try_lock_model_configuration(db,completing_specialist_fence=completing_fence_id): return False
        if not reconstruct:
            from .inplace_resume import _routing_current
            # Build the candidate context without moving either database head.
            # POST still performs the full transactional pointer and route check.
            preview=jobs.scene_context(db,run.project_id,run.scene_id,run.source.get('branch_id'),
                                       revision_override=run.source.get('scene_revision_id'))
            return preview==run.source and _routing_current(db,run)
        if run.status not in {'queued','paused_user'}: return False
        with lqe_edits.provisional(db,run):
            if jobs.current_run_source(db,run)!=run.source: return False
        savepoint=db.begin_nested()
        try:
            body=jobs.TaskInput(project_id=run.project_id,scene_id=run.scene_id,kind='write',
                                instructions=run.instructions,scene_pipeline=scene_pipeline_intent.METHOD)
            scratch=jobs.start(db,body,key='inplace-edit-check-'+literature.uid(),retry_of=run.id,commit=False)
            rebuilt=copy.deepcopy(scratch.routing); source=copy.deepcopy(scratch.source)
        finally:
            savepoint.rollback()
        rebuilt=json.loads(json.dumps(rebuilt,ensure_ascii=False,allow_nan=False))
        return bool(source==initial_source and rebuilt==initial_routing)
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError):
        return False
