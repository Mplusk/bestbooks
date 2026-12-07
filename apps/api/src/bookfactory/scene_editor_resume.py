"""Read-only evidence check for the editor → regression boundary.

This check is not a permission to call a provider or to apply a candidate.
It proves only the existing main-scene prefix, source and editor evidence.
"""
import os
from types import SimpleNamespace
from uuid import UUID
from sqlalchemy import select
from . import scene_edit_provenance, scene_initial_provenance, scene_pipeline_intent

ENABLED = os.getenv('BOOKFACTORY_EDITOR_PIPELINE_ENABLED','false').strip().casefold()=='true'
ORIGINAL_AVAILABLE = os.getenv('BOOKFACTORY_ORIGINAL_REGRESSION_ENABLED','false').strip().casefold()=='true'
GUARD_METHOD = 'editor-regression-source-fence-v1'
# Opt-in remains disabled by default; a canonical project ID narrows its scope.
NEXT_AVAILABLE = os.getenv('BOOKFACTORY_EDITOR_NEXT_CYCLE_ENABLED','false').strip().casefold()=='true'
NEXT_PROJECT_ID = os.getenv('BOOKFACTORY_EDITOR_NEXT_CYCLE_PROJECT_ID','').strip()
NEXT_METHOD = 'editor-next-cycle-prototype-v1'


def next_scope_configured():
    if not NEXT_PROJECT_ID: return True  # Explicit enable with no ID covers compatible projects.
    try: return str(UUID(NEXT_PROJECT_ID))==NEXT_PROJECT_ID
    except (ValueError,TypeError,AttributeError): return False


def next_scope_matches(project_id):
    return bool(next_scope_configured() and (not NEXT_PROJECT_ID or project_id==NEXT_PROJECT_ID))


def next_cycle_eligible(run,ancestry):
    """Only the independently proven main-scene/original-baseline route."""
    routing=run.routing if isinstance(run.routing,dict) else {}
    source=run.source if isinstance(run.source,dict) else {}
    return bool(NEXT_AVAILABLE and ENABLED and ORIGINAL_AVAILABLE and next_scope_matches(run.project_id)
        and run.kind=='write' and source.get('branch_id') is None
        and isinstance(source.get('text'),str) and source['text'].strip()
        and routing.get('sequence')==list(scene_initial_provenance.SEQUENCE)
        and not routing.get('specialists') and not routing.get('batch_draft')
        and isinstance(ancestry,dict) and ancestry.get('head_id')==source.get('scene_revision_id')
        and isinstance(ancestry.get('baseline_id'),str) and ancestry['baseline_id']!=ancestry['head_id'])


def unsupported_cursor(run):
    """Explicitly stop edit branches that lack a durable protected proof."""
    routing=run.routing if isinstance(run.routing,dict) else {}
    sequence=routing.get('sequence')
    if (routing.get('editor_regression_guard_method')!=GUARD_METHOD or not isinstance(sequence,list)
        or type(run.stage) is not int or not 0<=run.stage<len(sequence)):
        return False
    role=sequence[run.stage]
    return (role=='regression_original' and not ORIGINAL_AVAILABLE or role=='editor' and run.stage!=6
            and not (NEXT_AVAILABLE and routing.get('editor_next_cycle_method')==NEXT_METHOD))


def candidate(db, run, *, active_fence=None):
    from . import scene_resume, scene_stage_evidence, scene_writer_provenance
    try:
        initial=list(scene_initial_provenance.SEQUENCE)
        if (not scene_edit_provenance.ENABLED or not scene_stage_evidence.ENABLED
            or not scene_writer_provenance.ENABLED or run.kind!='write'
            or run.status not in ({'running','pause_requested'} if active_fence is not None else {'paused_user','queued'})
            or run.error is not None or not isinstance(run.source,dict) or run.source.get('branch_id') is not None
            or not isinstance(run.routing,dict) or run.routing.get('sequence')!=[*initial,'editor','regression_previous']
            or type(run.stage) is not int or run.stage!=7 or not scene_resume.known_origin_history(run)
            or not isinstance(run.steps,list) or len(run.steps)!=run.stage
            or any(not isinstance(s,dict) or s.get('role')!=([*initial,'editor'][i])
                   or s.get('stage_index')!=i or s.get('status')!='succeeded' or s.get('error') is not None
                   for i,s in enumerate(run.steps))): return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        if not intent or not scene_pipeline_intent.valid(db,run,intent): return False
        source=intent.intent['initial_source']; routing=intent.intent['initial_routing']
        if (run.source!=source or routing.get('sequence')!=initial
            or run.routing.get('provisional_base') is not None
            or {k:v for k,v in run.routing.items() if k!='sequence'}!=
               {k:v for k,v in routing.items() if k!='sequence'}): return False
        original=SimpleNamespace(**{key:getattr(run,key) for key in ('id','kind','project_id','scene_id','body_hash','status','error')},
            source=source,routing=routing,steps=run.steps[:6])
        if not scene_initial_provenance.valid(db,original,6,run.fence+1,require_current=True): return False
        if not scene_edit_provenance.valid_editor_before_regression(db,run): return False
        # A previous sent request at this boundary may have incurred a cost or
        # changed remote state even if Run.steps has no corresponding record.
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        editors=[row for row in rows if row.kind=='edit_candidate' and isinstance(row.data,dict)]
        if len(editors)!=1 or editors[0].data.get('record')!=run.steps[6]: return False
        starts=[row for row in rows if isinstance(row.data,dict) and row.kind=='start'
                and row.data.get('role')=='regression_previous']
        if active_fence is None:
            if starts: return False
        elif (type(active_fence) is not int or len(starts)!=1 or starts[0].fence!=active_fence): return False
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def original_candidate(db,run,*,active_fence=None):
    """Verify the first comparison before considering the baseline comparison.

    This read-only result is not yet a dispatch permit; the caller must also
    hold the source/configuration fence and prove the outgoing request.
    """
    from . import literature, providers, scene_resume, scene_stage_evidence, scene_writer_provenance
    from . import specialist_source_guard
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage
    try:
        initial=list(scene_initial_provenance.SEQUENCE)
        sequence=[*initial,'editor','regression_previous','regression_original']
        if (not ENABLED or not scene_edit_provenance.ENABLED or not scene_stage_evidence.ENABLED
            or not scene_writer_provenance.ENABLED or run.kind!='write' or run.error is not None
            or run.status not in ({'running','pause_requested'} if active_fence is not None else {'paused_user','queued'})
            or type(run.stage) is not int or run.stage!=8 or not isinstance(run.routing,dict)
            or run.routing.get('sequence')!=sequence or run.routing.get('editor_regression_guard_method')!=GUARD_METHOD
            or run.routing.get('provisional_base') is not None or not isinstance(run.source,dict)
            or run.source.get('branch_id') is not None or not scene_resume.known_origin_history(run)
            or not isinstance(run.steps,list) or len(run.steps)!=8
            or any(not isinstance(step,dict) or step.get('role')!=sequence[index]
                   or step.get('stage_index')!=index or step.get('status')!='succeeded' or step.get('error') is not None
                   for index,step in enumerate(run.steps))): return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        if not intent or not scene_pipeline_intent.valid(db,run,intent): return False
        source=intent.intent['initial_source']; routing=intent.intent['initial_routing']; ancestry=intent.intent.get('editor_ancestry')
        if (source!=run.source or routing.get('sequence')!=initial or not isinstance(ancestry,dict)
            or ancestry.get('baseline_id') in (None,source.get('scene_revision_id'))
            or not isinstance(ancestry.get('baseline_text'),str)
            or run.steps[7].get('regression',{}).get('status')!='PENDING'
            or {k:v for k,v in run.routing.items() if k!='sequence'}!={k:v for k,v in routing.items() if k!='sequence'}): return False
        fields=('id','kind','project_id','scene_id','body_hash','status','error','fence','source')
        prefix=SimpleNamespace(**{key:getattr(run,key) for key in fields},routing={**run.routing,'sequence':sequence[:8]},
                               stage=7,steps=run.steps[:7])
        initial_view=SimpleNamespace(**{key:getattr(run,key) for key in ('id','kind','project_id','scene_id','body_hash','status','error')},
                                     source=source,routing=routing,steps=run.steps[:6])
        if (not scene_initial_provenance.valid(db,initial_view,6,run.fence+1,require_current=True)
            or not scene_edit_provenance.valid_editor_before_regression(db,prefix)): return False
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        editors=[row for row in rows if row.kind=='edit_candidate' and isinstance(row.data,dict)
                 and row.data.get('record')==run.steps[6]]
        results=[row for row in rows if row.kind=='regression' and isinstance(row.data,dict)
                 and row.data.get('record')==run.steps[7]]
        if len(editors)!=1 or len(results)!=1 or editors[0].fence>=results[0].fence: return False
        first=[row for row in rows if row.fence==results[0].fence]
        starts=[row for row in first if row.kind=='start']; receipts=[row for row in first if row.kind=='receipt']
        if (len(starts)!=1 or len(receipts)!=1 or starts[0].data.get('role')!='regression_previous'
            or starts[0].data.get('predecessor_snapshot')!=run.steps[:7]
            or not scene_writer_provenance.provider_receipt(receipts[0].data.get('response'))): return False
        revision=db.get(literature.Revision,source['scene_revision_id'])
        accepted_id=starts[0].data.get('accepted_revision_id')
        accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
        entry={key:getattr(editors[0],key) for key in ('id','project_id','run_id','fence','kind','data','data_hash')}
        capture_stage(first,capture_intent(db,intent,run,revision),revision,editor_entry=entry,accepted_revision=accepted)
        sent=[row for row in rows if row.kind=='start' and isinstance(row.data,dict)
              and row.data.get('role')=='regression_original']
        if (active_fence is None and sent or active_fence is not None
            and (type(active_fence) is not int or len(sent)!=1 or sent[0].fence!=active_fence)): return False
        guard=(db.scalar(select(specialist_source_guard.SpecialistSourceFence).where(
            specialist_source_guard.SpecialistSourceFence.run_id==run.id,
            specialist_source_guard.SpecialistSourceFence.fence==active_fence)) if active_fence is not None else None)
        if guard is not None and (guard.project_id!=run.project_id or guard.status!='running'): return False
        return providers.try_lock_model_configuration(db,completing_specialist_fence=guard.id if guard else None)
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def next_candidate(db,run,*,active_fence=None,return_proof=False,provisional_scope=False,allow_result=False,historical=False):
    """Prove the second editor's response; this alone permits no dispatch."""
    from . import scene_stage_evidence, scene_writer_provenance, specialist_source_guard
    from .portable_scene_stage import capture_editor_after_verifier
    try:
        if (allow_result and active_fence is not None and isinstance(run.steps,list)
            and type(run.stage) is int and len(run.steps)==run.stage+1):
            record=run.steps[-1]
            if (not isinstance(record,dict) or record.get('role')!='regression_previous'
                or record.get('stage_index')!=run.stage or record.get('status')!='succeeded'): return False
            names=('id','kind','project_id','scene_id','body_hash','status','error','fence','source','routing','stage')
            run=SimpleNamespace(**{key:getattr(run,key) for key in names},steps=run.steps[:-1])
        sequence=run.routing.get('sequence') if isinstance(run.routing,dict) else None
        if (not NEXT_AVAILABLE or not ENABLED or not scene_edit_provenance.ENABLED or not scene_stage_evidence.ENABLED
            or not scene_writer_provenance.ENABLED or run.kind!='write' or run.error is not None
            or run.routing.get('editor_next_cycle_method')!=NEXT_METHOD
            or run.status not in ({'running','pause_requested'} if active_fence is not None else {'queued','paused_user'})
            or active_fence is not None and (type(active_fence) is not int or active_fence!=run.fence)
            or not isinstance(sequence,list) or type(run.stage) is not int or run.stage<2 or run.stage>=len(sequence)
            or sequence[run.stage]!='regression_previous' or sequence[run.stage-1]!='editor'
            or not isinstance(run.steps,list) or len(run.steps)!=run.stage): return False
        current=run.steps[-1]
        if (not isinstance(current,dict) or current.get('role')!='editor' or current.get('status')!='succeeded'
            or current.get('stage_index')!=run.stage-1): return False
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        matches=[row for row in rows if row.kind=='edit_candidate' and isinstance(row.data,dict)
                 and row.data.get('record')==current and row.project_id==run.project_id]
        if len(matches)!=1: return False
        edit=matches[0]; previous_fence=edit.fence
        if type(previous_fence) is not int or previous_fence>run.fence: return False
        names=('id','kind','project_id','scene_id','body_hash','error','source','routing')
        previous=SimpleNamespace(**{key:getattr(run,key) for key in names},status='running',
                                 stage=run.stage-1,fence=previous_fence,steps=run.steps[:-1])
        evidence=scene_edit_provenance.valid_first_verifier_before_next_edit(
            db,previous,active_fence=previous_fence,return_proof=True,provisional_scope=provisional_scope,historical=historical)
        if not isinstance(evidence,dict): return False
        group=[row for row in rows if row.fence==previous_fence]
        receipts=[row for row in group if row.kind=='receipt']
        if len(receipts)!=1 or not scene_writer_provenance.provider_receipt(receipts[0].data.get('response')): return False
        bundle=capture_editor_after_verifier(group,**evidence)
        bundle['source_fence_history']=specialist_source_guard.archive_snapshot(db,bundle)
        specialist_source_guard.verify_archive(bundle)
        if not isinstance(bundle.get('source_fence_history'),dict) or bundle['source_fence_history'].get('status')!='completed':
            return False
        starts=[row for row in rows if row.kind=='start' and isinstance(row.data,dict)
                and row.data.get('stage_index')==run.stage]
        if active_fence is None:
            if starts: return False
        elif len(starts)>1 or starts and starts[0].fence!=active_fence: return False
        if return_proof: return {'previous':evidence,'editor':bundle}
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def next_original_candidate(db,run,*,active_fence=None,return_proof=False,provisional_scope=False,allow_result=False,historical=False):
    """Prove the second PENDING comparison before the original baseline."""
    from . import scene_stage_evidence, scene_writer_provenance, specialist_source_guard
    from .portable_scene_stage import capture_regression_after_next_editor
    try:
        if (allow_result and active_fence is not None and isinstance(run.steps,list)
            and type(run.stage) is int and len(run.steps)==run.stage+1):
            record=run.steps[-1]
            if (not isinstance(record,dict) or record.get('role')!='regression_original'
                or record.get('stage_index')!=run.stage or record.get('status')!='succeeded'): return False
            names=('id','kind','project_id','scene_id','body_hash','status','error','fence','source','routing','stage')
            run=SimpleNamespace(**{key:getattr(run,key) for key in names},steps=run.steps[:-1])
        sequence=run.routing.get('sequence') if isinstance(run.routing,dict) else None
        if (not NEXT_AVAILABLE or not ORIGINAL_AVAILABLE or not ENABLED or run.kind!='write' or run.error is not None
            or run.routing.get('editor_next_cycle_method')!=NEXT_METHOD
            or run.status not in ({'running','pause_requested'} if active_fence is not None else {'queued','paused_user'})
            or active_fence is not None and (type(active_fence) is not int or active_fence!=run.fence)
            or not isinstance(sequence,list) or type(run.stage) is not int or run.stage<2 or run.stage>=len(sequence)
            or sequence[run.stage]!='regression_original' or sequence[run.stage-1]!='regression_previous'
            or not isinstance(run.steps,list) or len(run.steps)!=run.stage): return False
        current=run.steps[-1]
        if (not isinstance(current,dict) or current.get('role')!='regression_previous' or current.get('status')!='succeeded'
            or current.get('stage_index')!=run.stage-1 or current.get('regression',{}).get('status')!='PENDING'): return False
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        matches=[row for row in rows if row.kind=='regression' and isinstance(row.data,dict)
                 and row.data.get('record')==current and row.project_id==run.project_id]
        if len(matches)!=1: return False
        result=matches[0]; prior_fence=result.fence
        if type(prior_fence) is not int or prior_fence>run.fence: return False
        names=('id','kind','project_id','scene_id','body_hash','error','source','routing')
        previous=SimpleNamespace(**{key:getattr(run,key) for key in names},status='running',
                                 stage=run.stage-1,fence=prior_fence,steps=run.steps[:-1])
        proof=next_candidate(db,previous,active_fence=prior_fence,return_proof=True,provisional_scope=provisional_scope,historical=historical)
        if not isinstance(proof,dict): return False
        group=[row for row in rows if row.fence==prior_fence]
        receipts=[row for row in group if row.kind=='receipt']
        if len(receipts)!=1 or not scene_writer_provenance.provider_receipt(receipts[0].data.get('response')): return False
        bundle=capture_regression_after_next_editor(group,next_editor=proof['editor'],**proof['previous'])
        bundle['source_fence_history']=specialist_source_guard.archive_snapshot(db,bundle)
        specialist_source_guard.verify_archive(bundle)
        if not isinstance(bundle.get('source_fence_history'),dict) or bundle['source_fence_history'].get('status')!='completed':
            return False
        starts=[row for row in rows if row.kind=='start' and isinstance(row.data,dict)
                and row.data.get('stage_index')==run.stage]
        if active_fence is None:
            if starts: return False
        elif len(starts)>1 or starts and starts[0].fence!=active_fence: return False
        if return_proof: return {'previous':proof,'regression':bundle}
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False
