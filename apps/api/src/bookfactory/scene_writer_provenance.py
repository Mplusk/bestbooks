"""Verify one writer snapshot transition; this alone does not resume a run.

Callers must lock the Project/Run and revalidate the current draft head. The
portable verifier is shared with archive export. Multi-edit chains deliberately
remain unsupported until their complete archive dependency graph is portable.
"""
import os
from sqlalchemy import select

from . import literature, scene_pipeline_intent, scene_stage_evidence

# This opt-in must match in all processes and remains off by default.
ENABLED = os.getenv('BOOKFACTORY_SCENE_WRITER_PIPELINE_ENABLED','false').strip().casefold()=='true'


def provider_receipt(record):
    return isinstance(record,dict) and record.get('transport') == 'provider'


def valid_single_writer_transition(db,run):
    return valid_single_writer_history(db,run,run.source,run.stage,run.fence,require_current=True)


def valid_extractor_after_writer(db,run,source,stage_index,fence,*,require_current,completing_guard_id=None):
    if not valid_single_writer_history(db,run,source,stage_index,fence,require_current=require_current,completing_guard_id=completing_guard_id):
        return False
    transitions=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
        scene_stage_evidence.SceneStageEvidence.run_id==run.id,
        scene_stage_evidence.SceneStageEvidence.kind=='transition')).all()
    return len(transitions)==1 and type(fence) is int and transitions[0].fence<fence


def valid_single_writer_history(db,run,source,stage_index,fence,*,require_current=False,completing_guard_id=None):
    """Verify historical writer output without treating it as a new call.

    Non-current validation is only suitable for linking a late receipt or
    archive; it never asserts that the current head remains writable.
    """
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage

    try:
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        if not intent or not scene_pipeline_intent.valid(db,run,intent):
            return False
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        transitions=[row for row in rows if row.kind=='transition']
        if len(transitions)!=1:
            return False
        transition=transitions[0]
        data=transition.data
        if (transition.project_id!=run.project_id or not isinstance(data,dict)
            or data.get('method') not in {'scene-writer-transition-candidate-v1','scene-branch-writer-transition-candidate-v1'}
            or data.get('after_source')!=source or type(fence) is not int or transition.fence>fence
            or type(stage_index) is not int or (require_current and run.source!=source)):
            return False
        group=[row for row in rows if row.fence==transition.fence]
        starts=[row for row in group if row.kind=='start']
        receipts=[row for row in group if row.kind=='receipt']
        if (len(starts)!=1 or len(receipts)!=1 or starts[0].data.get('stage_index',stage_index)>=stage_index
            or not provider_receipt(receipts[0].data.get('response'))):
            return False
        before=db.get(literature.Revision,intent.intent['initial_source']['scene_revision_id'])
        after=db.get(literature.Revision,data.get('after_revision_id'))
        accepted_id=starts[0].data.get('accepted_revision_id')
        accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
        scene=db.get(literature.Scene,run.scene_id)
        branch=data.get('method')=='scene-branch-writer-transition-candidate-v1'
        if branch:
            from .branches import BranchHead
            from . import scene_branch_contract
            head=db.get(BranchHead,(source.get('branch_id'),run.scene_id))
            scope_ok=(not require_current or scene_branch_contract.current(db,run,intent.intent.get('branch_ancestry'),completing_fence_id=completing_guard_id))
        else:
            head=scene_stage_evidence._main_head(db,run.project_id,run.scene_id)
            scope_ok=(not require_current or bool(scene and scene.revision_id==after.id and scene.accepted_revision_id==accepted_id))
        if (not after or not scene or scene.project_id!=run.project_id or not head or not scope_ok
            or (require_current and (head.draft_revision_id!=after.id or head.accepted_revision_id!=accepted_id))):
            return False
        portable=capture_intent(db,intent,run,before)
        capture_stage(group,portable,before,after,accepted_revision=accepted)
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False
