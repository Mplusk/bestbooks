"""Experimental specialist dependencies; never authorizes publication."""
import os
from sqlalchemy import select
from . import literature, scene_initial_provenance, scene_pipeline_intent, scene_stage_evidence, scene_writer_provenance

ENABLED=os.getenv('BOOKFACTORY_SCENE_SPECIALIST_PIPELINE_ENABLED','false').strip().casefold()=='true'


def valid_predecessors(db,run,fence,*,require_current):
    """Verify initial human scene, core receipts and every earlier specialist."""
    from . import lqe_specialists
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage
    try:
        routing=run.routing; sequence=routing.get('sequence'); stage=run.stage
        passes=lqe_specialists.passes(routing.get('bindings',{}))
        prefix=list(scene_initial_provenance.SEQUENCE[:4])
        expert_end=4+len(passes)
        if (not ENABLED or not scene_stage_evidence.ENABLED or not scene_writer_provenance.ENABLED
            or run.kind!='write' or not isinstance(sequence,list) or not passes
            or sequence!=prefix+passes+['quality','quality_verifier']
            or type(stage) is not int or not 4<=stage<=expert_end+1
            or not isinstance(run.steps,list) or len(run.steps) not in {stage,stage+1}
            or (len(run.steps)==stage+1 and (run.status not in {'running','pause_requested'}
                or not isinstance(run.steps[-1],dict) or run.steps[-1].get('stage_index')!=stage))
            or not scene_initial_provenance.valid(db,run,4,fence,require_current=require_current,specialist_core=True)):
            return False
        revision=db.get(literature.Revision,run.source.get('scene_revision_id'))
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        portable=capture_intent(db,intent,run,revision)
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        scene=db.get(literature.Scene,run.scene_id)
        core=[]
        for index in (1,2,3):
            matches=[row for row in rows if row.kind in {'extract_result','review_result'} and isinstance(row.data,dict)
                     and row.data.get('record')==run.steps[index]]
            if len(matches)!=1: return False
            core.append(matches[0].fence)
        if core!=sorted(core) or len(set(core))!=len(core): return False
        prior_fence=core[-1]
        for index in range(4,min(stage,expert_end)):
            record=run.steps[index]
            results=[row for row in rows if row.kind=='special_result' and isinstance(row.data,dict)
                     and row.data.get('record')==record]
            if len(results)!=1: return False
            result=results[0]; group=[row for row in rows if row.fence==result.fence]
            starts=[row for row in group if row.kind=='start']; receipts=[row for row in group if row.kind=='receipt']
            if (not isinstance(record,dict) or record.get('role')!=sequence[index] or record.get('stage_index')!=index
                or record.get('status')!='succeeded' or len(starts)!=1 or len(receipts)!=1
                or starts[0].data.get('stage_index')!=index or starts[0].data.get('role')!=sequence[index]
                or starts[0].data.get('predecessor_snapshot')!=run.steps[:index]
                or not scene_writer_provenance.provider_receipt(receipts[0].data.get('response'))
                or not prior_fence<result.fence<fence): return False
            accepted_id=starts[0].data.get('accepted_revision_id')
            if require_current and (not scene or accepted_id!=scene.accepted_revision_id): return False
            accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
            capture_stage(group,portable,revision,accepted_revision=accepted)
            prior_fence=result.fence
        if stage==expert_end+1:
            record=run.steps[expert_end]
            results=[row for row in rows if row.kind=='quality_result' and isinstance(row.data,dict)
                     and row.data.get('method')=='scene-quality-result-v1' and row.data.get('record')==record]
            if len(results)!=1: return False
            result=results[0]; group=[row for row in rows if row.fence==result.fence]
            starts=[row for row in group if row.kind=='start']; receipts=[row for row in group if row.kind=='receipt']
            if (not isinstance(record,dict) or record.get('role')!='quality' or record.get('stage_index')!=expert_end
                or record.get('status')!='succeeded' or len(starts)!=1 or len(receipts)!=1
                or starts[0].data.get('stage_index')!=expert_end or starts[0].data.get('role')!='quality'
                or starts[0].data.get('predecessor_snapshot')!=run.steps[:expert_end]
                or not scene_writer_provenance.provider_receipt(receipts[0].data.get('response'))
                or not prior_fence<result.fence<fence): return False
            accepted_id=starts[0].data.get('accepted_revision_id')
            if require_current and (not scene or accepted_id!=scene.accepted_revision_id): return False
            accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
            capture_stage(group,portable,revision,accepted_revision=accepted)
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False
