"""Verify one editor/regression transition without promoting its draft.

This opt-in only permits a local preflight. It is not a resume permit for
model calls and cannot promote a revision or a fact into canon.
"""
from sqlalchemy import select
from . import literature, scene_pipeline_intent, scene_stage_evidence

ENABLED = False


def valid_single_edit_transition(db, run):
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage
    from .scene_writer_provenance import provider_receipt
    try:
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        if not intent or not scene_pipeline_intent.valid(db,run,intent): return False
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        transitions=[row for row in rows if row.kind=='transition']
        if len(transitions)!=1: return False
        transition=transitions[0]; data=transition.data
        if (transition.project_id!=run.project_id or not isinstance(data,dict)
            or data.get('method')!='scene-editor-transition-candidate-v1'
            or data.get('after_source')!=run.source or transition.fence>run.fence): return False
        group=[row for row in rows if row.fence==transition.fence]
        starts=[row for row in group if row.kind=='start']; receipts=[row for row in group if row.kind=='receipt']
        regressions=[row for row in group if row.kind=='regression']
        if (len(starts)!=1 or len(receipts)!=1 or len(regressions)!=1
            or starts[0].data.get('stage_index',run.stage)>=run.stage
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
        if (not before or not after or not scene or not head or scene.project_id!=run.project_id
            or base!=before.id or scene.revision_id!=base or head.draft_revision_id!=base
            or scene.accepted_revision_id!=accepted_id or head.accepted_revision_id!=accepted_id): return False
        portable=capture_intent(db,intent,run,before)
        capture_stage(editor_rows,portable,before,accepted_revision=accepted)
        editor_entry={'id':editor.id,'project_id':editor.project_id,'run_id':editor.run_id,
                      'fence':editor.fence,'kind':editor.kind,'data':editor.data,'data_hash':editor.data_hash}
        capture_stage(group,portable,before,after,editor_entry,accepted)
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False
