"""Prerequisite evidence for review after a newly written scene.

This verifies history only and does not authorize or start a model call.
"""
from sqlalchemy import select
from . import literature, scene_pipeline_intent, scene_stage_evidence, scene_writer_provenance


def different_writer_model(db,run,review_identity):
    from .jobs import quality_identity_overlap
    rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
        scene_stage_evidence.SceneStageEvidence.run_id==run.id,
        scene_stage_evidence.SceneStageEvidence.kind=='transition')).all()
    if len(rows)!=1: return False
    receipt=db.scalar(select(scene_stage_evidence.SceneStageEvidence).where(
        scene_stage_evidence.SceneStageEvidence.run_id==run.id,
        scene_stage_evidence.SceneStageEvidence.fence==rows[0].fence,
        scene_stage_evidence.SceneStageEvidence.kind=='receipt'))
    raw=receipt.data.get('response') if receipt and isinstance(receipt.data,dict) else None
    name=raw.get('actual_model') if isinstance(raw,dict) else None
    if (not isinstance(name,str) or not name.strip() or not isinstance(review_identity,dict)
        or not any(isinstance(review_identity.get(key),str) and review_identity[key].strip()
                   for key in ('model','resolved_model'))): return False
    return not quality_identity_overlap({'model':name},review_identity)


def valid_extractor_predecessor(db,run,source,stage_index,fence,*,require_current):
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage, capture_extractor_after_writer
    from .portable_story_event import FACT_FIELDS
    try:
        if not scene_writer_provenance.valid_extractor_after_writer(
            db,run,source,stage_index,fence,require_current=require_current):
            return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        writes=[row for row in rows if row.kind=='transition']
        extracts=[row for row in rows if row.kind=='extract_result']
        if len(writes)!=1 or len(extracts)!=1:
            return False
        writer,result=writes[0],extracts[0]
        if (writer.project_id!=run.project_id or result.project_id!=run.project_id
            or type(fence) is not int or writer.fence>=result.fence or result.fence>=fence):
            return False
        writer_rows=[row for row in rows if row.fence==writer.fence]
        extract_rows=[row for row in rows if row.fence==result.fence]
        starts=[row for row in extract_rows if row.kind=='start']
        receipts=[row for row in extract_rows if row.kind=='receipt']
        if (len(starts)!=1 or len(receipts)!=1 or starts[0].data.get('role')!='extractor'
            or starts[0].data.get('source')!=source or starts[0].data.get('stage_index',stage_index)>=stage_index
            or not scene_writer_provenance.provider_receipt(receipts[0].data.get('response'))):
            return False
        record=result.data.get('record') if isinstance(result.data,dict) else None
        facts=result.data.get('facts') if isinstance(result.data,dict) else None
        if (not isinstance(record,dict) or not isinstance(facts,list)
            or record.get('extraction',{}).get('status')!='PROPOSED'
            or record.get('extraction',{}).get('rejected')
            or (require_current and sum(step==record for step in (run.steps or []))!=1)):
            return False
        if require_current:
            for saved in facts:
                fact=db.get(literature.Fact,saved.get('id')) if isinstance(saved,dict) else None
                if not fact or any(getattr(fact,key)!=saved[key] for key in FACT_FIELDS):
                    return False
        original=db.get(literature.Revision,intent.intent['initial_source']['scene_revision_id'])
        revision=db.get(literature.Revision,source['scene_revision_id'])
        accepted_id=starts[0].data.get('accepted_revision_id')
        accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
        portable=capture_intent(db,intent,run,original)
        writer_bundle=capture_stage(writer_rows,portable,original,revision,accepted_revision=accepted)
        capture_extractor_after_writer(extract_rows,portable,revision,writer_bundle,original,accepted)
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def valid_continuity_predecessor(db,run,source,stage_index,fence,*,require_current):
    """Verify the complete writer, extraction and continuity evidence chain."""
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import (capture as capture_stage, capture_extractor_after_writer,
                                       capture_continuity_after_writer)
    try:
        if not valid_extractor_predecessor(db,run,source,stage_index,fence,require_current=require_current):
            return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        writers=[x for x in rows if x.kind=='transition']
        extracts=[x for x in rows if x.kind=='extract_result']
        reviews=[x for x in rows if x.kind=='review_result' and x.data.get('method')=='scene-continuity-result-v1']
        if len(writers)!=1 or len(extracts)!=1 or len(reviews)!=1: return False
        writer,extract,review=writers[0],extracts[0],reviews[0]
        if not writer.fence<extract.fence<review.fence<fence: return False
        record=review.data.get('record'); saved=review.data.get('validation')
        if not isinstance(record,dict) or not isinstance(saved,dict): return False
        if require_current:
            validation=db.get(literature.Validation,saved.get('id'))
            if (not validation or sum(step==record for step in (run.steps or []))!=1
                or any(getattr(validation,k)!=saved[k] for k in ('id','project_id','scene_id','revision_id','status','coverage','issues'))):
                return False
        groups=lambda f:[x for x in rows if x.fence==f]
        starts=[x for x in groups(review.fence) if x.kind=='start']
        if len(starts)!=1 or starts[0].data.get('stage_index',stage_index)>=stage_index: return False
        original=db.get(literature.Revision,intent.intent['initial_source']['scene_revision_id'])
        revision=db.get(literature.Revision,source['scene_revision_id'])
        accepted_id=starts[0].data.get('accepted_revision_id')
        accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
        portable=capture_intent(db,intent,run,original)
        w=capture_stage(groups(writer.fence),portable,original,revision,accepted_revision=accepted)
        e=capture_extractor_after_writer(groups(extract.fence),portable,revision,w,original,accepted)
        capture_continuity_after_writer(groups(review.fence),portable,revision,e,w,original,accepted)
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False
