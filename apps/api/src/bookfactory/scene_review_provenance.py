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


def valid_extractor_predecessor(db,run,source,stage_index,fence,*,require_current,completing_guard_id=None):
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage, capture_extractor_after_writer
    from .portable_story_event import FACT_FIELDS
    try:
        if not scene_writer_provenance.valid_extractor_after_writer(
            db,run,source,stage_index,fence,require_current=require_current,completing_guard_id=completing_guard_id):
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


def valid_continuity_predecessor(db,run,source,stage_index,fence,*,require_current,completing_guard_id=None):
    """Verify the complete writer, extraction and continuity evidence chain."""
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import (capture as capture_stage, capture_extractor_after_writer,
                                       capture_continuity_after_writer)
    try:
        if not valid_extractor_predecessor(db,run,source,stage_index,fence,require_current=require_current,completing_guard_id=completing_guard_id):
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


def _writer_quality_chain(db,run,source,stage_index,fence,*,require_current,quality,completing_guard_id=None):
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import (capture as capture_stage, capture_extractor_after_writer,
        capture_continuity_after_writer, capture_style_after_writer, capture_quality_after_writer)
    try:
        if not valid_continuity_predecessor(db,run,source,stage_index,fence,require_current=require_current,completing_guard_id=completing_guard_id): return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        writes=[r for r in rows if r.kind=='transition']; extracts=[r for r in rows if r.kind=='extract_result']
        continuity=[r for r in rows if r.kind=='review_result' and r.data.get('method')=='scene-continuity-result-v1']
        styles=[r for r in rows if r.kind=='review_result' and r.data.get('method') in
                {'scene-style-result-v1','scene-style-confirmed-result-v2'}]
        qualities=[r for r in rows if r.kind=='quality_result' and r.data.get('method')=='scene-quality-result-v1']
        groups=(writes,extracts,continuity,styles,*([qualities] if quality else []))
        if any(len(x)!=1 for x in groups): return False
        chosen=[x[0] for x in groups]
        if any(a.fence>=b.fence for a,b in zip(chosen,chosen[1:])) or chosen[-1].fence>=fence: return False
        for result in chosen:
            receipts=[row for row in rows if row.fence==result.fence and row.kind=='receipt']
            if (len(receipts)!=1 or not isinstance(receipts[0].data,dict)
                or not scene_writer_provenance.provider_receipt(receipts[0].data.get('response'))): return False
        if require_current:
            facts=extracts[0].data.get('facts')
            if not isinstance(facts,list) or any(not isinstance(x,dict) or not isinstance(x.get('id'),str) for x in facts): return False
            ids=[x['id'] for x in facts]
            reports=[continuity[0].data.get('validation'),styles[0].data.get('validation')]
            if len(set(ids))!=len(ids) or any(not isinstance(x,dict) or not isinstance(x.get('id'),str) for x in reports): return False
            report_ids=[x['id'] for x in reports]
            if len(set(report_ids))!=2 or any(
                isinstance(item,literature.Validation) and item.id in report_ids or isinstance(item,literature.Fact) and item.id in ids
                for collection in (db.dirty,db.new,db.deleted) for item in collection): return False
            with db.no_autoflush:
                locked_facts=db.scalars(select(literature.Fact).where(literature.Fact.id.in_(ids)).order_by(literature.Fact.id)
                    .with_for_update(skip_locked=True).execution_options(populate_existing=True)).all() if ids else []
                locked_reports=db.scalars(select(literature.Validation).where(literature.Validation.id.in_(report_ids)).order_by(literature.Validation.id)
                    .with_for_update(skip_locked=True).execution_options(populate_existing=True)).all()
            if len(locked_facts)!=len(ids) or len(locked_reports)!=2: return False
            if not valid_continuity_predecessor(db,run,source,stage_index,fence,require_current=True,completing_guard_id=completing_guard_id): return False
        style=styles[0]; record=style.data.get('record'); saved=style.data.get('validation')
        if not isinstance(record,dict) or not isinstance(saved,dict): return False
        if style.data.get('method')=='scene-style-confirmed-result-v2':
            from .style_confirmation_apply import confirmed_current
            if not confirmed_current(db,run,style.data,completing_guard_id=completing_guard_id): return False
        if require_current:
            validation=db.get(literature.Validation,saved.get('id'))
            if (not validation or sum(s==record for s in run.steps)!=1
                or any(getattr(validation,k)!=saved[k] for k in ('id','project_id','scene_id','revision_id','status','coverage','issues'))): return False
            if quality and sum(s==qualities[0].data.get('record') for s in run.steps)!=1: return False
        by_fence=lambda f:[r for r in rows if r.fence==f]
        starts=[r for r in by_fence(chosen[-1].fence) if r.kind=='start']
        if len(starts)!=1 or starts[0].data.get('stage_index',stage_index)>=stage_index: return False
        before=db.get(literature.Revision,intent.intent['initial_source']['scene_revision_id'])
        revision=db.get(literature.Revision,source['scene_revision_id'])
        accepted_id=starts[0].data.get('accepted_revision_id')
        accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
        portable=capture_intent(db,intent,run,before)
        w=capture_stage(by_fence(writes[0].fence),portable,before,revision,accepted_revision=accepted)
        x=capture_extractor_after_writer(by_fence(extracts[0].fence),portable,revision,w,before,accepted)
        c=capture_continuity_after_writer(by_fence(continuity[0].fence),portable,revision,x,w,before,accepted)
        s=capture_style_after_writer(by_fence(style.fence),portable,revision,c,x,w,before,accepted)
        if quality: capture_quality_after_writer(by_fence(qualities[0].fence),portable,revision,s,c,x,w,before,accepted)
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def valid_style_predecessor(db,run,source,stage_index,fence,*,require_current,completing_guard_id=None):
    return _writer_quality_chain(db,run,source,stage_index,fence,require_current=require_current,quality=False,completing_guard_id=completing_guard_id)


def valid_quality_predecessor(db,run,source,stage_index,fence,*,require_current,completing_guard_id=None):
    return _writer_quality_chain(db,run,source,stage_index,fence,require_current=require_current,quality=True,completing_guard_id=completing_guard_id)


def valid_verifier_predecessor(db,run,source,stage_index,fence,*,require_current):
    """Verify the complete immutable writer-to-independent-review chain."""
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import (capture as capture_stage, capture_extractor_after_writer,
        capture_continuity_after_writer, capture_style_after_writer, capture_quality_after_writer,
        capture_quality_verifier_after_writer)
    try:
        if not valid_quality_predecessor(db,run,source,stage_index,fence,require_current=require_current): return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        def find(kind, method=None):
            found=[r for r in rows if r.kind==kind and (method is None or r.data.get('method') in method)]
            if len(found)!=1: raise ValueError('Missing or ambiguous predecessor')
            return found[0]
        w=find('transition'); x=find('extract_result')
        c=find('review_result',{'scene-continuity-result-v1'})
        s=find('review_result',{'scene-style-result-v1','scene-style-confirmed-result-v2'})
        q=find('quality_result',{'scene-quality-result-v1'})
        v=find('quality_result',{'scene-quality-verifier-result-v1'})
        selected=[w,x,c,s,q,v]
        if any(a.fence>=b.fence for a,b in zip(selected,selected[1:])) or v.fence>=fence: return False
        if require_current and sum(step==v.data.get('record') for step in run.steps)!=1: return False
        starts=[r for r in rows if r.fence==v.fence and r.kind=='start']
        receipts=[r for r in rows if r.fence==v.fence and r.kind=='receipt']
        if (len(starts)!=1 or starts[0].data.get('stage_index')!=stage_index-1
            or starts[0].data.get('source')!=source or len(receipts)!=1
            or not scene_writer_provenance.provider_receipt(receipts[0].data.get('response'))): return False
        groups=lambda r:[item for item in rows if item.fence==r.fence]
        before=db.get(literature.Revision,intent.intent['initial_source']['scene_revision_id'])
        revision=db.get(literature.Revision,source['scene_revision_id'])
        accepted_id=starts[0].data.get('accepted_revision_id')
        accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
        portable=capture_intent(db,intent,run,before)
        writer=capture_stage(groups(w),portable,before,revision,accepted_revision=accepted)
        extract=capture_extractor_after_writer(groups(x),portable,revision,writer,before,accepted)
        continuity=capture_continuity_after_writer(groups(c),portable,revision,extract,writer,before,accepted)
        style=capture_style_after_writer(groups(s),portable,revision,continuity,extract,writer,before,accepted)
        quality=capture_quality_after_writer(groups(q),portable,revision,style,continuity,extract,writer,before,accepted)
        capture_quality_verifier_after_writer(groups(v),portable,revision,quality,style,continuity,extract,writer,before,accepted)
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False
