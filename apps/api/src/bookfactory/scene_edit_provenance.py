"""Verify one editor/regression transition without promoting its draft.

This opt-in only permits a local preflight. It is not a resume permit for
model calls and cannot promote a revision or a fact into canon.
"""
import os
from sqlalchemy import select
from fastapi import HTTPException
from . import literature, scene_pipeline_intent, scene_stage_evidence

ENABLED = os.getenv('BOOKFACTORY_EDITOR_PIPELINE_ENABLED','false').strip().casefold()=='true'


def valid_editor_before_regression(db,run):
    """Recheck an editor checkpoint before requeueing a paused regression."""
    from . import jobs, scene_writer_provenance
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage
    try:
        if (not ENABLED or not scene_stage_evidence.ENABLED or not scene_writer_provenance.ENABLED
            or not isinstance(run.routing,dict) or not isinstance(run.routing.get('sequence'),list)
            or type(run.stage) is not int or run.stage<1 or run.stage>=len(run.routing['sequence'])
            or run.routing['sequence'][run.stage]!='regression_previous'
            or not scene_pipeline_intent.non_google_routes(run.routing)
            or not isinstance(run.steps,list)
            or any(isinstance(s,dict) and (s.get('error')=='unknown_remote_outcome'
                   or s.get('status')=='unknown_remote_outcome') for s in run.steps)):
            return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        if not intent or not scene_pipeline_intent.valid(db,run,intent): return False
        source=intent.intent['initial_source']
        if run.source!=source or jobs.current_run_source(db,run)!=source: return False
        revision=db.get(literature.Revision,source['scene_revision_id'])
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        edits=[row for row in rows if row.kind=='edit_candidate']
        steps=[step for step in run.steps if isinstance(step,dict) and step.get('role')=='editor'
               and step.get('stage_index')==run.stage-1 and step.get('status')=='succeeded']
        if (len(edits)!=1 or edits[0].fence>run.fence or not isinstance(edits[0].data,dict)
            or len(steps)!=1 or edits[0].data.get('record')!=steps[0]): return False
        group=[row for row in rows if row.fence==edits[0].fence]
        starts=[row for row in group if row.kind=='start']
        receipts=[row for row in group if row.kind=='receipt']
        if (len(starts)!=1 or len(receipts)!=1 or starts[0].data.get('role')!='editor'
            or starts[0].data.get('stage_index')!=run.stage-1
            or not scene_writer_provenance.provider_receipt(receipts[0].data.get('response'))): return False
        accepted_id=starts[0].data.get('accepted_revision_id')
        accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
        scene=db.get(literature.Scene,run.scene_id)
        head=scene_stage_evidence._main_head(db,run.project_id,run.scene_id)
        if (not revision or not scene or not head or scene.project_id!=run.project_id
            or run.routing.get('provisional_base',revision.id)!=revision.id or scene.revision_id!=revision.id
            or head.draft_revision_id!=revision.id or scene.accepted_revision_id!=accepted_id
            or head.accepted_revision_id!=accepted_id): return False
        capture_stage(group,capture_intent(db,intent,run,revision),revision,accepted_revision=accepted)
        return True
    except (ValueError,TypeError,KeyError,AttributeError,HTTPException):
        return False


def valid_single_edit_transition(db, run):
    return valid_single_edit_history(db,run,run.source,run.stage,run.fence+1,require_current=True)


def valid_extractor_after_edit(db,run,source,stage_index,fence,*,require_current,provisional_scope=False):
    return valid_single_edit_history(db,run,source,stage_index,fence,require_current=require_current,
                                     provisional_scope=provisional_scope)


def valid_single_edit_history(db,run,source,stage_index,fence,*,require_current,provisional_scope=False):
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage
    from .scene_writer_provenance import provider_receipt
    try:
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        if not intent or not scene_pipeline_intent.valid(db,run,intent): return False
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id,
            scene_stage_evidence.SceneStageEvidence.fence<fence)).all()
        transitions=[row for row in rows if row.kind=='transition']
        if len(transitions)!=1: return False
        transition=transitions[0]; data=transition.data
        if (transition.project_id!=run.project_id or not isinstance(data,dict)
            or data.get('method')!='scene-editor-transition-candidate-v1'
            or data.get('after_source')!=source or type(fence) is not int or transition.fence>=fence
            or type(stage_index) is not int or (require_current and run.source!=source)): return False
        group=[row for row in rows if row.fence==transition.fence]
        starts=[row for row in group if row.kind=='start']; receipts=[row for row in group if row.kind=='receipt']
        regressions=[row for row in group if row.kind=='regression']
        if (len(starts)!=1 or len(receipts)!=1 or len(regressions)!=1
            or starts[0].data.get('stage_index',stage_index)>=stage_index
            or not provider_receipt(receipts[0].data.get('response'))): return False
        regression=regressions[0]; candidates=[row for row in rows if row.id==regression.data.get('editor_id')]
        if len(candidates)!=1 or candidates[0].kind!='edit_candidate': return False
        editor=candidates[0]; editor_rows=[row for row in rows if row.fence==editor.fence]
        editor_receipts=[row for row in editor_rows if row.kind=='receipt']
        if len(editor_receipts)!=1 or not provider_receipt(editor_receipts[0].data.get('response')): return False
        before=db.get(literature.Revision,intent.intent['initial_source']['scene_revision_id'])
        after=db.get(literature.Revision,data.get('after_revision_id'))
        accepted_id=starts[0].data.get('accepted_revision_id')
        accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
        scene=db.get(literature.Scene,run.scene_id); head=scene_stage_evidence._main_head(db,run.project_id,run.scene_id)
        base=run.routing.get('provisional_base')
        expected_head=after.id if provisional_scope and after else base
        if (not before or not after or not scene or not head or scene.project_id!=run.project_id
            or base!=before.id or (require_current and (scene.revision_id!=expected_head or head.draft_revision_id!=expected_head
            or scene.accepted_revision_id!=accepted_id or head.accepted_revision_id!=accepted_id))): return False
        portable=capture_intent(db,intent,run,before)
        capture_stage(editor_rows,portable,before,accepted_revision=accepted)
        editor_entry={'id':editor.id,'project_id':editor.project_id,'run_id':editor.run_id,
                      'fence':editor.fence,'kind':editor.kind,'data':editor.data,'data_hash':editor.data_hash}
        capture_stage(group,portable,before,after,editor_entry,accepted)
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def different_editor_model(db,run,identity):
    from .jobs import quality_identity_overlap
    rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
        scene_stage_evidence.SceneStageEvidence.run_id==run.id,
        scene_stage_evidence.SceneStageEvidence.kind=='edit_candidate')).all()
    if len(rows)!=1 or not isinstance(identity,dict): return False
    record=rows[0].data.get('record',{})
    actual=record.get('actual_model')
    if not isinstance(actual,str) or not actual.strip(): return False
    if not any(isinstance(identity.get(k),str) and identity[k].strip() for k in ('model','resolved_model')): return False
    return not quality_identity_overlap({'model':actual},identity)


def valid_extraction_predecessor(db,run,source,stage_index,fence,*,require_current,provisional_scope=False):
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage, capture_extractor_after_edit
    from .portable_story_event import FACT_FIELDS
    from .scene_writer_provenance import provider_receipt
    try:
        if not valid_single_edit_history(db,run,source,stage_index,fence,require_current=require_current,
                                         provisional_scope=provisional_scope): return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id,
            scene_stage_evidence.SceneStageEvidence.fence<fence)).all()
        edits=[r for r in rows if r.kind=='edit_candidate']; transitions=[r for r in rows if r.kind=='transition']
        results=[r for r in rows if r.kind=='extract_result' and len(transitions)==1 and r.fence>transitions[0].fence]
        if len(edits)!=1 or len(transitions)!=1 or len(results)!=1: return False
        edit,transition,result=edits[0],transitions[0],results[0]
        if not edit.fence<transition.fence<result.fence<fence: return False
        groups=lambda f:[r for r in rows if r.fence==f]
        starts=[r for r in groups(result.fence) if r.kind=='start']
        receipts=[r for r in groups(result.fence) if r.kind=='receipt']
        record=result.data.get('record'); facts=result.data.get('facts')
        if (len(starts)!=1 or len(receipts)!=1 or starts[0].data.get('role')!='extractor'
            or starts[0].data.get('source')!=source or starts[0].data.get('stage_index',stage_index)>=stage_index
            or not provider_receipt(receipts[0].data.get('response')) or not isinstance(record,dict)
            or not isinstance(facts,list) or record.get('extraction',{}).get('status')!='PROPOSED'
            or record.get('extraction',{}).get('rejected')
            or (require_current and sum(step==record for step in (run.steps or []))!=1)): return False
        if require_current:
            for saved in facts:
                fact=db.get(literature.Fact,saved.get('id')) if isinstance(saved,dict) else None
                if not fact or any(getattr(fact,key)!=saved[key] for key in FACT_FIELDS): return False
        before=db.get(literature.Revision,intent.intent['initial_source']['scene_revision_id'])
        revision=db.get(literature.Revision,source['scene_revision_id'])
        accepted_id=starts[0].data.get('accepted_revision_id')
        accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
        portable=capture_intent(db,intent,run,before)
        editor_bundle=capture_stage(groups(edit.fence),portable,before,accepted_revision=accepted)
        editor_entry={'id':edit.id,'project_id':edit.project_id,'run_id':edit.run_id,'fence':edit.fence,
                      'kind':edit.kind,'data':edit.data,'data_hash':edit.data_hash}
        regression_bundle=capture_stage(groups(transition.fence),portable,before,revision,editor_entry,accepted)
        capture_extractor_after_edit(groups(result.fence),portable,revision,regression_bundle,editor_bundle,before,accepted)
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def valid_continuity_predecessor(db,run,source,stage_index,fence,*,require_current,provisional_scope=False):
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import (capture as capture_stage, capture_extractor_after_edit,
                                       capture_continuity_after_edit)
    try:
        if not valid_extraction_predecessor(db,run,source,stage_index,fence,require_current=require_current,
                                            provisional_scope=provisional_scope): return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id,
            scene_stage_evidence.SceneStageEvidence.fence<fence)).all()
        edits=[r for r in rows if r.kind=='edit_candidate']; transitions=[r for r in rows if r.kind=='transition']
        results=[r for r in rows if r.kind=='extract_result' and len(transitions)==1 and r.fence>transitions[0].fence]
        reviews=[r for r in rows if r.kind=='review_result' and r.data.get('method')=='scene-continuity-result-v1' and len(transitions)==1 and r.fence>transitions[0].fence]
        if len(edits)!=1 or len(transitions)!=1 or len(results)!=1 or len(reviews)!=1: return False
        edit,transition,result,review=edits[0],transitions[0],results[0],reviews[0]
        if not edit.fence<transition.fence<result.fence<review.fence<fence: return False
        record=review.data.get('record'); saved=review.data.get('validation')
        if not isinstance(record,dict) or not isinstance(saved,dict): return False
        if require_current:
            validation=db.get(literature.Validation,saved.get('id'))
            if (not validation or sum(step==record for step in (run.steps or []))!=1
                or any(getattr(validation,k)!=saved[k] for k in ('id','project_id','scene_id','revision_id','status','coverage','issues'))):
                return False
        groups=lambda f:[r for r in rows if r.fence==f]
        starts=[r for r in groups(review.fence) if r.kind=='start']
        if len(starts)!=1 or starts[0].data.get('stage_index',stage_index)>=stage_index: return False
        before=db.get(literature.Revision,intent.intent['initial_source']['scene_revision_id'])
        revision=db.get(literature.Revision,source['scene_revision_id'])
        accepted_id=starts[0].data.get('accepted_revision_id')
        accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
        portable=capture_intent(db,intent,run,before)
        e=capture_stage(groups(edit.fence),portable,before,accepted_revision=accepted)
        editor_entry={'id':edit.id,'project_id':edit.project_id,'run_id':edit.run_id,'fence':edit.fence,
                      'kind':edit.kind,'data':edit.data,'data_hash':edit.data_hash}
        r=capture_stage(groups(transition.fence),portable,before,revision,editor_entry,accepted)
        x=capture_extractor_after_edit(groups(result.fence),portable,revision,r,e,before,accepted)
        capture_continuity_after_edit(groups(review.fence),portable,revision,x,r,e,before,accepted)
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def valid_style_predecessor(db,run,source,stage_index,fence,*,require_current,provisional_scope=False):
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import (capture as capture_stage, capture_extractor_after_edit,
                                       capture_continuity_after_edit, capture_style_after_edit)
    try:
        if not valid_continuity_predecessor(db,run,source,stage_index,fence,require_current=require_current,
                                           provisional_scope=provisional_scope): return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id,
            scene_stage_evidence.SceneStageEvidence.fence<fence)).all()
        edits=[r for r in rows if r.kind=='edit_candidate']; transitions=[r for r in rows if r.kind=='transition']
        extracts=[r for r in rows if r.kind=='extract_result' and len(transitions)==1 and r.fence>transitions[0].fence]
        continuity=[r for r in rows if r.kind=='review_result' and r.data.get('method')=='scene-continuity-result-v1' and len(transitions)==1 and r.fence>transitions[0].fence]
        style=[r for r in rows if r.kind=='review_result' and r.data.get('method')=='scene-style-result-v1' and len(transitions)==1 and r.fence>transitions[0].fence]
        if any(len(x)!=1 for x in (edits,transitions,extracts,continuity,style)): return False
        edit,transition,extract,review,style=edits[0],transitions[0],extracts[0],continuity[0],style[0]
        if not edit.fence<transition.fence<extract.fence<review.fence<style.fence<fence: return False
        record=style.data.get('record'); saved=style.data.get('validation')
        if not isinstance(record,dict) or not isinstance(saved,dict): return False
        if require_current:
            validation=db.get(literature.Validation,saved.get('id'))
            if (not validation or sum(step==record for step in (run.steps or []))!=1
                or any(getattr(validation,k)!=saved[k] for k in ('id','project_id','scene_id','revision_id','status','coverage','issues'))): return False
        groups=lambda f:[r for r in rows if r.fence==f]
        starts=[r for r in groups(style.fence) if r.kind=='start']
        if len(starts)!=1 or starts[0].data.get('stage_index',stage_index)>=stage_index: return False
        before=db.get(literature.Revision,intent.intent['initial_source']['scene_revision_id'])
        revision=db.get(literature.Revision,source['scene_revision_id'])
        accepted_id=starts[0].data.get('accepted_revision_id')
        accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
        portable=capture_intent(db,intent,run,before)
        e=capture_stage(groups(edit.fence),portable,before,accepted_revision=accepted)
        editor_entry={'id':edit.id,'project_id':edit.project_id,'run_id':edit.run_id,'fence':edit.fence,
                      'kind':edit.kind,'data':edit.data,'data_hash':edit.data_hash}
        r=capture_stage(groups(transition.fence),portable,before,revision,editor_entry,accepted)
        x=capture_extractor_after_edit(groups(extract.fence),portable,revision,r,e,before,accepted)
        c=capture_continuity_after_edit(groups(review.fence),portable,revision,x,r,e,before,accepted)
        capture_style_after_edit(groups(style.fence),portable,revision,c,x,r,e,before,accepted)
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def valid_quality_predecessor(db,run,source,stage_index,fence,*,require_current,provisional_scope=False):
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import (capture as capture_stage, capture_extractor_after_edit,
        capture_continuity_after_edit, capture_style_after_edit, capture_quality_after_edit)
    try:
        if not valid_style_predecessor(db,run,source,stage_index,fence,require_current=require_current,
                                       provisional_scope=provisional_scope): return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id,
            scene_stage_evidence.SceneStageEvidence.fence<fence)).all()
        edits=[r for r in rows if r.kind=='edit_candidate']; transitions=[r for r in rows if r.kind=='transition']
        extracts=[r for r in rows if r.kind=='extract_result' and len(transitions)==1 and r.fence>transitions[0].fence]
        continuity=[r for r in rows if r.kind=='review_result' and r.data.get('method')=='scene-continuity-result-v1' and len(transitions)==1 and r.fence>transitions[0].fence]
        styles=[r for r in rows if r.kind=='review_result' and r.data.get('method')=='scene-style-result-v1' and len(transitions)==1 and r.fence>transitions[0].fence]
        qualities=[r for r in rows if r.kind=='quality_result' and r.data.get('method')=='scene-quality-result-v1' and len(transitions)==1 and r.fence>transitions[0].fence]
        if any(len(x)!=1 for x in (edits,transitions,extracts,continuity,styles,qualities)): return False
        edit,transition,extract,review,style,quality=(x[0] for x in (edits,transitions,extracts,continuity,styles,qualities))
        if not edit.fence<transition.fence<extract.fence<review.fence<style.fence<quality.fence<fence: return False
        record=quality.data.get('record')
        if not isinstance(record,dict) or (require_current and sum(step==record for step in (run.steps or []))!=1): return False
        groups=lambda f:[r for r in rows if r.fence==f]
        starts=[r for r in groups(quality.fence) if r.kind=='start']
        if len(starts)!=1 or starts[0].data.get('stage_index',stage_index)>=stage_index: return False
        before=db.get(literature.Revision,intent.intent['initial_source']['scene_revision_id'])
        revision=db.get(literature.Revision,source['scene_revision_id'])
        accepted_id=starts[0].data.get('accepted_revision_id')
        accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
        portable=capture_intent(db,intent,run,before)
        e=capture_stage(groups(edit.fence),portable,before,accepted_revision=accepted)
        editor_entry={'id':edit.id,'project_id':edit.project_id,'run_id':edit.run_id,'fence':edit.fence,
                      'kind':edit.kind,'data':edit.data,'data_hash':edit.data_hash}
        r=capture_stage(groups(transition.fence),portable,before,revision,editor_entry,accepted)
        x=capture_extractor_after_edit(groups(extract.fence),portable,revision,r,e,before,accepted)
        c=capture_continuity_after_edit(groups(review.fence),portable,revision,x,r,e,before,accepted)
        st=capture_style_after_edit(groups(style.fence),portable,revision,c,x,r,e,before,accepted)
        capture_quality_after_edit(groups(quality.fence),portable,revision,st,c,x,r,e,before,accepted)
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def _historical_effects_current(db,run,extract,continuity,style,quality,verifier):
    """Lock and compare persisted first-cycle effects when its head is historical."""
    from .portable_story_event import FACT_FIELDS
    effects=(extract,continuity,style,quality,verifier)
    if any(not isinstance(row.data,dict) or not isinstance(row.data.get('record'),dict)
           or sum(step==row.data['record'] for step in run.steps)!=1 for row in effects): return False
    facts=extract.data.get('facts'); validations=[continuity.data.get('validation'),style.data.get('validation')]
    if (not isinstance(facts,list) or any(not isinstance(x,dict) or not isinstance(x.get('id'),str) for x in facts)
        or any(not isinstance(x,dict) or not isinstance(x.get('id'),str) for x in validations)): return False
    ids=[x['id'] for x in facts]; report_ids=[x['id'] for x in validations]
    if (len(set(ids))!=len(ids) or len(set(report_ids))!=len(report_ids)
        or any(isinstance(item,literature.Fact) and item.id in ids
               or isinstance(item,literature.Validation) and item.id in report_ids
               for collection in (db.dirty,db.new,db.deleted) for item in collection)): return False
    with db.no_autoflush:
        locked=db.scalars(select(literature.Fact).where(literature.Fact.id.in_(ids)).order_by(literature.Fact.id)
                          .with_for_update(skip_locked=True).execution_options(populate_existing=True)).all() if ids else []
        reports=db.scalars(select(literature.Validation).where(literature.Validation.id.in_(report_ids)).order_by(literature.Validation.id)
                           .with_for_update(skip_locked=True).execution_options(populate_existing=True)).all()
    if len(locked)!=len(ids) or len(reports)!=len(report_ids): return False
    actual_facts={item.id:item for item in locked}; actual_reports={item.id:item for item in reports}
    for saved in facts:
        item=actual_facts[saved['id']]
        if any(getattr(item,key)!=saved.get(key) for key in FACT_FIELDS): return False
    fields=('id','project_id','scene_id','revision_id','status','coverage','issues')
    for saved in validations:
        item=actual_reports[saved['id']]
        if any(getattr(item,key)!=saved.get(key) for key in fields): return False
    return True


def valid_first_verifier_before_next_edit(db,run,*,return_proof=False,active_fence=None,provisional_scope=False,allow_result=False,historical=False):
    """Read-only proof of the first cycle's verifier, never a dispatch permit.

    This is the first building block for a later editor cycle. The caller must
    still validate the new editor's own request, source fence and attempt limit.
    """
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import (capture as capture_stage, capture_extractor_after_edit,
        capture_continuity_after_edit, capture_style_after_edit, capture_quality_after_edit,
        capture_quality_verifier_after_edit)
    from .scene_writer_provenance import provider_receipt
    from . import specialist_source_guard
    try:
        if (allow_result and active_fence is not None and isinstance(run.steps,list)
            and type(run.stage) is int and len(run.steps)==run.stage+1):
            record=run.steps[-1]
            if (not isinstance(record,dict) or record.get('role')!='editor'
                or record.get('stage_index')!=run.stage or record.get('status')!='succeeded'): return False
            from types import SimpleNamespace
            names=('id','kind','project_id','scene_id','body_hash','status','error','fence','source','routing','stage')
            run=SimpleNamespace(**{key:getattr(run,key) for key in names},steps=run.steps[:-1])
        sequence=run.routing.get('sequence') if isinstance(run.routing,dict) else None
        if (not ENABLED or run.kind!='write' or run.error is not None
            or run.status not in ({'running','pause_requested'} if active_fence is not None else {'queued','paused_user'})
            or active_fence is not None and (type(active_fence) is not int or active_fence!=run.fence)
            or not isinstance(sequence,list)
            or type(run.stage) is not int or run.stage<1 or run.stage>=len(sequence)
            or sequence[run.stage]!='editor' or sequence[run.stage-1]!='quality_verifier'
            or not isinstance(run.steps,list) or len(run.steps)!=run.stage): return False
        limit_fence=active_fence if active_fence is not None else run.fence+1
        if not valid_quality_predecessor(db,run,run.source,run.stage,limit_fence,require_current=not historical,
                                         provisional_scope=provisional_scope): return False
        from . import lqe_edits
        if (not lqe_edits.targets(run) or lqe_edits.repeated_reason(run) or lqe_edits.repair_limit_reason(run)
            or lqe_edits.cross_run_repair_reason(db,run)): return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        attempts=[r for r in rows if r.kind=='start' and isinstance(r.data,dict)
                  and r.data.get('stage_index')==run.stage]
        if (active_fence is None and attempts or active_fence is not None and
            (len(attempts)>1 or attempts and attempts[0].fence!=active_fence)): return False
        prior_rows=[row for row in rows if row.fence<limit_fence]
        edits=[r for r in prior_rows if r.kind=='edit_candidate']
        transitions=[r for r in prior_rows if r.kind=='transition']
        if len(edits)!=1 or len(transitions)!=1: return False
        transition=transitions[0]
        results=[(kind,method) for kind,method in (('extract_result','scene-extractor-result-v1'),
            ('review_result','scene-continuity-result-v1'),('review_result','scene-style-result-v1'),
            ('quality_result','scene-quality-result-v1'),('quality_result','scene-quality-verifier-result-v1'))]
        groups_by_result=[]
        for kind,method in results:
            found=[r for r in prior_rows if r.kind==kind and isinstance(r.data,dict)
                   and r.data.get('method')==method and r.fence>transition.fence]
            if len(found)!=1: return False
            groups_by_result.append(found[0])
        edit=edits[0]; extract,continuity,style,quality,verifier=groups_by_result
        if historical and not _historical_effects_current(db,run,extract,continuity,style,quality,verifier): return False
        if not edit.fence<transition.fence<extract.fence<continuity.fence<style.fence<quality.fence<verifier.fence<=run.fence:
            return False
        record=verifier.data.get('record')
        if (not isinstance(record,dict) or record!=run.steps[-1] or record.get('role')!='quality_verifier'
            or record.get('stage_index')!=run.stage-1 or record.get('status')!='succeeded'): return False
        groups=lambda f:[r for r in rows if r.fence==f]
        starts=[r for r in groups(verifier.fence) if r.kind=='start']
        receipts=[r for r in groups(verifier.fence) if r.kind=='receipt']
        if (len(starts)!=1 or len(receipts)!=1 or starts[0].data.get('predecessor_snapshot')!=run.steps[:-1]
            or not provider_receipt(receipts[0].data.get('response'))): return False
        wires=[row for row in groups(verifier.fence) if row.kind=='wire']
        guard=db.scalar(select(specialist_source_guard.SpecialistSourceFence).where(
            specialist_source_guard.SpecialistSourceFence.run_id==run.id,
            specialist_source_guard.SpecialistSourceFence.fence==verifier.fence))
        if (len(wires)!=1 or not guard or guard.project_id!=run.project_id or guard.status!='completed'
            or guard.wire_id!=wires[0].id or guard.wire_hash!=wires[0].data_hash): return False
        before=db.get(literature.Revision,intent.intent['initial_source']['scene_revision_id'])
        revision=db.get(literature.Revision,run.source['scene_revision_id'])
        accepted_id=starts[0].data.get('accepted_revision_id')
        accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
        portable=capture_intent(db,intent,run,before)
        e=capture_stage(groups(edit.fence),portable,before,accepted_revision=accepted)
        entry={'id':edit.id,'project_id':edit.project_id,'run_id':edit.run_id,'fence':edit.fence,
               'kind':edit.kind,'data':edit.data,'data_hash':edit.data_hash}
        r=capture_stage(groups(transition.fence),portable,before,revision,entry,accepted)
        x=capture_extractor_after_edit(groups(extract.fence),portable,revision,r,e,before,accepted)
        c=capture_continuity_after_edit(groups(continuity.fence),portable,revision,x,r,e,before,accepted)
        st=capture_style_after_edit(groups(style.fence),portable,revision,c,x,r,e,before,accepted)
        q=capture_quality_after_edit(groups(quality.fence),portable,revision,st,c,x,r,e,before,accepted)
        v=capture_quality_verifier_after_edit(groups(verifier.fence),portable,revision,q,st,c,x,r,e,before,accepted)
        if return_proof:
            v['source_fence_history']=specialist_source_guard.archive_snapshot(db,v)
            specialist_source_guard.verify_archive(v)
            return {'intent':portable,'revision':revision,'quality':q,'style':st,'continuity':c,
                    'extractor':x,'regression':r,'editor':e,'original_revision':before,
                    'accepted_revision':accepted,'verifier':v}
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def valid_second_edit_transition(db,run,*,provisional_scope=False,return_proof=False):
    """Prove an unpromoted second revision before its local preflight only."""
    from types import SimpleNamespace
    from . import jobs, scene_editor_resume, specialist_source_guard
    from .portable_scene_stage import capture_original_after_next_regression
    try:
        sequence=run.routing.get('sequence') if isinstance(run.routing,dict) else None
        if (not scene_editor_resume.NEXT_AVAILABLE or not ENABLED or run.kind!='write' or run.error is not None
            or run.status not in {'queued','paused_user'} or not isinstance(sequence,list)
            or run.routing.get('editor_next_cycle_method')!=scene_editor_resume.NEXT_METHOD
            or not run.routing.get('provisional_base') or type(run.stage) is not int or run.stage<1
            or run.stage>=len(sequence) or sequence[run.stage]!='scene_local_preflight'
            or sequence[run.stage-1]!='regression_original' or not isinstance(run.steps,list)
            or len(run.steps)!=run.stage): return False
        last=run.steps[-1]
        if (not isinstance(last,dict) or last.get('role')!='regression_original' or last.get('status')!='succeeded'
            or last.get('stage_index')!=run.stage-1 or last.get('regression',{}).get('status')!='PASS'
            or last.get('result_revision_id')!=run.source.get('scene_revision_id')): return False
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        transitions=[row for row in rows if row.kind=='transition' and isinstance(row.data,dict)
                     and row.data.get('after_source')==run.source and row.project_id==run.project_id]
        if len(transitions)!=1 or transitions[0].fence!=run.fence: return False
        transition=transitions[0]; old_source=transition.data.get('before_source')
        if not isinstance(old_source,dict): return False
        names=('id','kind','project_id','scene_id','body_hash','error','routing')
        previous=SimpleNamespace(**{key:getattr(run,key) for key in names},status='running',
                                 source=old_source,stage=run.stage-1,fence=transition.fence,steps=run.steps[:-1])
        proof=scene_editor_resume.next_original_candidate(db,previous,active_fence=transition.fence,return_proof=True,
                                                           historical=provisional_scope)
        if not isinstance(proof,dict): return False
        before=proof['previous']['previous']; group=[row for row in rows if row.fence==transition.fence]
        result=[row for row in group if row.kind=='regression']
        if len(result)!=1 or {k:v for k,v in last.items() if k!='result_revision_id'}!=result[0].data.get('record'):
            return False
        revision=db.get(literature.Revision,run.source.get('scene_revision_id'))
        bundle=capture_original_after_next_regression(group,next_regression=proof['regression'],
            next_editor=proof['previous']['editor'],after_revision=revision,**before)
        bundle['source_fence_history']=specialist_source_guard.archive_snapshot(db,bundle)
        specialist_source_guard.verify_archive(bundle)
        if not isinstance(bundle.get('source_fence_history'),dict) or bundle['source_fence_history'].get('status')!='completed':
            return False
        scene=db.get(literature.Scene,run.scene_id)
        head=scene_stage_evidence._main_head(db,run.project_id,run.scene_id)
        original=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        base=run.routing['provisional_base']
        if (not scene or not head or not original or not isinstance(original.intent,dict)
            or base!=original.intent.get('initial_source',{}).get('scene_revision_id')
            or scene.revision_id!=(revision.id if provisional_scope else base)
            or head.draft_revision_id!=(revision.id if provisional_scope else base)
            or scene.accepted_revision_id!=head.accepted_revision_id
            or scene.accepted_revision_id!=transition.data.get('accepted_revision_id')): return False
        if jobs.scene_context(db,run.project_id,run.scene_id,revision_override=revision.id)!=run.source: return False
        if return_proof: return {'original':bundle,'prior':proof,'revision':revision}
        return True
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError):
        return False


def valid_second_extractor_boundary(db,run,*,active_fence=None,provisional_scope=False,allow_result=False,return_proof=False):
    """Prove preflight and both edit cycles before extracting the second revision."""
    from types import SimpleNamespace
    from . import scene_pipeline_preflight
    try:
        if (allow_result and active_fence is not None and isinstance(run.steps,list)
            and type(run.stage) is int and len(run.steps)==run.stage+1):
            record=run.steps[-1]
            if (not isinstance(record,dict) or record.get('role')!='extractor'
                or record.get('stage_index')!=run.stage or record.get('status')!='succeeded'): return False
            names=('id','kind','project_id','scene_id','body_hash','status','error','fence','source','routing','stage')
            run=SimpleNamespace(**{key:getattr(run,key) for key in names},steps=run.steps[:-1])
        sequence=run.routing.get('sequence') if isinstance(run.routing,dict) else None
        if (run.error is not None or run.status not in ({'running','pause_requested'} if active_fence is not None else {'queued','paused_user'})
            or active_fence is not None and (type(active_fence) is not int or active_fence!=run.fence)
            or not isinstance(sequence,list) or type(run.stage) is not int or run.stage<1 or run.stage>=len(sequence)
            or sequence[run.stage]!='extractor' or sequence[run.stage-1]!='scene_local_preflight'
            or not isinstance(run.steps,list) or len(run.steps)!=run.stage): return False
        local=run.steps[-1]
        if (not isinstance(local,dict) or local.get('role')!='scene_local_preflight' or local.get('status')!='succeeded'
            or local.get('stage_index')!=run.stage-1 or not scene_pipeline_preflight.checkpoint_matches(db,run,local)): return False
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        transitions=[row for row in rows if row.kind=='transition' and isinstance(row.data,dict)
                     and row.data.get('after_source')==run.source and row.project_id==run.project_id]
        if len(transitions)!=1: return False
        names=('id','kind','project_id','scene_id','body_hash','error','source','routing')
        previous=SimpleNamespace(**{key:getattr(run,key) for key in names},status='queued',
                                 stage=run.stage-1,fence=transitions[0].fence,steps=run.steps[:-1])
        evidence=valid_second_edit_transition(db,previous,provisional_scope=provisional_scope,return_proof=True)
        if not isinstance(evidence,dict) or not scene_pipeline_preflight.verify(
            local,run.source,run.project_id,run.scene_id,run.stage-1,evidence['revision']): return False
        attempts=[row for row in rows if row.kind=='start' and isinstance(row.data,dict)
                  and row.data.get('stage_index')==run.stage]
        if active_fence is None:
            if attempts: return False
        elif len(attempts)>1 or attempts and attempts[0].fence!=active_fence: return False
        return evidence if return_proof else True
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError):
        return False


def valid_second_extraction_predecessor(db,run,*,active_fence=None,provisional_scope=False,allow_result=False,return_proof=False):
    """Verify saved extraction and its citation-backed facts before continuity."""
    from types import SimpleNamespace
    from . import scene_writer_provenance, specialist_source_guard
    from .portable_scene_stage import capture_extractor_after_second_edit
    from .portable_story_event import FACT_FIELDS
    try:
        if (allow_result and active_fence is not None and isinstance(run.steps,list)
            and type(run.stage) is int and len(run.steps)==run.stage+1):
            record=run.steps[-1]
            if (not isinstance(record,dict) or record.get('role')!='continuity_reviewer'
                or record.get('stage_index')!=run.stage or record.get('status')!='succeeded'): return False
            names=('id','kind','project_id','scene_id','body_hash','status','error','fence','source','routing','stage')
            run=SimpleNamespace(**{key:getattr(run,key) for key in names},steps=run.steps[:-1])
        sequence=run.routing.get('sequence') if isinstance(run.routing,dict) else None
        if (run.error is not None or run.status not in ({'running','pause_requested'} if active_fence is not None else {'queued','paused_user'})
            or active_fence is not None and (type(active_fence) is not int or active_fence!=run.fence)
            or not isinstance(sequence,list) or type(run.stage) is not int or run.stage<1 or run.stage>=len(sequence)
            or sequence[run.stage]!='continuity_reviewer' or sequence[run.stage-1]!='extractor'
            or not isinstance(run.steps,list) or len(run.steps)!=run.stage): return False
        current=run.steps[-1]
        if (not isinstance(current,dict) or current.get('role')!='extractor' or current.get('status')!='succeeded'
            or current.get('stage_index')!=run.stage-1 or current.get('extraction',{}).get('status')!='PROPOSED'
            or current.get('extraction',{}).get('rejected')): return False
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        found=[row for row in rows if row.kind=='extract_result' and isinstance(row.data,dict)
               and row.project_id==run.project_id and row.data.get('record')==current]
        if len(found)!=1 or type(found[0].fence) is not int or found[0].fence>run.fence: return False
        result=found[0]; previous_fence=result.fence
        names=('id','kind','project_id','scene_id','body_hash','error','source','routing')
        previous=SimpleNamespace(**{key:getattr(run,key) for key in names},status='running',
                                 stage=run.stage-1,fence=previous_fence,steps=run.steps[:-1])
        evidence=valid_second_extractor_boundary(db,previous,active_fence=previous_fence,
                                                  provisional_scope=provisional_scope,return_proof=True)
        if not isinstance(evidence,dict): return False
        group=[row for row in rows if row.fence==previous_fence]
        receipts=[row for row in group if row.kind=='receipt']
        if len(receipts)!=1 or not scene_writer_provenance.provider_receipt(receipts[0].data.get('response')): return False
        bundle=capture_extractor_after_second_edit(group,evidence['revision'],evidence['original'],evidence['prior'])
        bundle['source_fence_history']=specialist_source_guard.archive_snapshot(db,bundle)
        specialist_source_guard.verify_archive(bundle)
        if not isinstance(bundle.get('source_fence_history'),dict) or bundle['source_fence_history'].get('status')!='completed':
            return False
        facts=result.data.get('facts')
        if not isinstance(facts,list) or any(not isinstance(item,dict) or not isinstance(item.get('id'),str) for item in facts): return False
        ids=[item['id'] for item in facts]
        if len(set(ids))!=len(ids) or any(isinstance(item,literature.Fact) and item.id in ids
            for collection in (db.dirty,db.new,db.deleted) for item in collection): return False
        with db.no_autoflush:
            locked=db.scalars(select(literature.Fact).where(literature.Fact.id.in_(ids)).order_by(literature.Fact.id)
                              .with_for_update(skip_locked=True).execution_options(populate_existing=True)).all() if ids else []
        if len(locked)!=len(ids): return False
        actual={item.id:item for item in locked}
        if any(any(getattr(actual[item['id']],key)!=item.get(key) for key in FACT_FIELDS) for item in facts): return False
        starts=[row for row in rows if row.kind=='start' and isinstance(row.data,dict)
                and row.data.get('stage_index')==run.stage]
        if active_fence is None:
            if starts: return False
        elif len(starts)>1 or starts and starts[0].fence!=active_fence: return False
        return {'previous':evidence,'extractor':bundle} if return_proof else True
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError):
        return False


def different_second_cycle_editors(db,run,identity):
    """Require a reviewer different from both proven editorial model receipts."""
    from .jobs import quality_identity_overlap
    if not isinstance(identity,dict) or not any(isinstance(identity.get(k),str) and identity[k].strip()
                                                for k in ('model','resolved_model')): return False
    rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
        scene_stage_evidence.SceneStageEvidence.run_id==run.id,
        scene_stage_evidence.SceneStageEvidence.kind=='edit_candidate')).all()
    if len(rows)!=2: return False
    actual=[row.data.get('record',{}).get('actual_model') if isinstance(row.data,dict) else None for row in rows]
    return all(isinstance(model,str) and model.strip() and not quality_identity_overlap({'model':model},identity)
               for model in actual)


def valid_second_continuity_predecessor(db,run,*,active_fence=None,provisional_scope=False,allow_result=False,return_proof=False):
    """Prove the second continuity review and its unchanged validation before style."""
    from types import SimpleNamespace
    from . import scene_writer_provenance, specialist_source_guard
    from .portable_scene_stage import capture_continuity_after_second_edit
    try:
        if (allow_result and active_fence is not None and isinstance(run.steps,list)
            and type(run.stage) is int and len(run.steps)==run.stage+1):
            record=run.steps[-1]
            if (not isinstance(record,dict) or record.get('role')!='style_reviewer'
                or record.get('stage_index')!=run.stage or record.get('status')!='succeeded'): return False
            names=('id','kind','project_id','scene_id','body_hash','status','error','fence','source','routing','stage')
            run=SimpleNamespace(**{key:getattr(run,key) for key in names},steps=run.steps[:-1])
        sequence=run.routing.get('sequence') if isinstance(run.routing,dict) else None
        if (run.error is not None or run.status not in ({'running','pause_requested'} if active_fence is not None else {'queued','paused_user'})
            or active_fence is not None and (type(active_fence) is not int or active_fence!=run.fence)
            or not isinstance(sequence,list) or type(run.stage) is not int or run.stage<1 or run.stage>=len(sequence)
            or sequence[run.stage]!='style_reviewer' or sequence[run.stage-1]!='continuity_reviewer'
            or not isinstance(run.steps,list) or len(run.steps)!=run.stage): return False
        current=run.steps[-1]
        if (not isinstance(current,dict) or current.get('role')!='continuity_reviewer' or current.get('status')!='succeeded'
            or current.get('stage_index')!=run.stage-1): return False
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        found=[row for row in rows if row.kind=='review_result' and isinstance(row.data,dict)
               and row.data.get('method')=='scene-continuity-result-v1' and row.project_id==run.project_id
               and row.data.get('record')==current]
        if len(found)!=1 or type(found[0].fence) is not int or found[0].fence>run.fence: return False
        result=found[0]; previous_fence=result.fence
        names=('id','kind','project_id','scene_id','body_hash','error','source','routing')
        previous=SimpleNamespace(**{key:getattr(run,key) for key in names},status='running',
                                 stage=run.stage-1,fence=previous_fence,steps=run.steps[:-1])
        evidence=valid_second_extraction_predecessor(db,previous,active_fence=previous_fence,
                                                      provisional_scope=provisional_scope,return_proof=True)
        if not isinstance(evidence,dict): return False
        group=[row for row in rows if row.fence==previous_fence]
        receipts=[row for row in group if row.kind=='receipt']
        if len(receipts)!=1 or not scene_writer_provenance.provider_receipt(receipts[0].data.get('response')): return False
        earlier=evidence['previous']
        bundle=capture_continuity_after_second_edit(group,earlier['revision'],evidence['extractor'],earlier['original'],earlier['prior'])
        bundle['source_fence_history']=specialist_source_guard.archive_snapshot(db,bundle)
        specialist_source_guard.verify_archive(bundle)
        if not isinstance(bundle.get('source_fence_history'),dict) or bundle['source_fence_history'].get('status')!='completed':
            return False
        saved=result.data.get('validation')
        fields=('id','project_id','scene_id','revision_id','status','coverage','issues')
        if not isinstance(saved,dict) or not isinstance(saved.get('id'),str): return False
        if any(isinstance(item,literature.Validation) and item.id==saved['id']
               for collection in (db.dirty,db.new,db.deleted) for item in collection): return False
        with db.no_autoflush:
            validation=db.scalar(select(literature.Validation).where(literature.Validation.id==saved['id'])
                                 .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if not validation or any(getattr(validation,key)!=saved.get(key) for key in fields): return False
        starts=[row for row in rows if row.kind=='start' and isinstance(row.data,dict)
                and row.data.get('stage_index')==run.stage]
        if active_fence is None:
            if starts: return False
        elif len(starts)>1 or starts and starts[0].fence!=active_fence: return False
        return {'previous':evidence,'continuity':bundle} if return_proof else True
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError):
        return False
