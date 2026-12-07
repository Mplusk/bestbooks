"""Prove the completed prefix of an unchanged, nonempty scene pipeline."""
from sqlalchemy import select

from . import literature, scene_pipeline_intent, scene_pipeline_preflight, scene_stage_evidence, scene_writer_provenance

SEQUENCE=('scene_local_preflight','extractor','continuity_reviewer','style_reviewer','quality','quality_verifier')


def valid(db,run,stage,fence,*,require_current,specialist_core=False):
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage
    from .portable_story_event import FACT_FIELDS
    from .lqe_independent import independent_source_author
    try:
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        if (not intent or not scene_pipeline_intent.valid(db,run,intent) or run.source!=intent.intent.get('initial_source')
            or not run.source.get('text','').strip() or run.source.get('branch_id') is not None
            or run.routing.get('provisional_base') or type(stage) is not int or not 1<=stage<=6
            or type(fence) is not int): return False
        if specialist_core:
            sequence=run.routing.get('sequence')
            if (stage!=4 or not isinstance(sequence,list) or sequence[:4]!=list(SEQUENCE[:4])
                or not run.routing.get('specialists') or len(run.steps)<4): return False
        elif (run.routing.get('specialists') or run.routing.get('sequence')!=list(SEQUENCE)
              or len(run.steps) not in {stage,stage+1}): return False
        revision=db.get(literature.Revision,run.source.get('scene_revision_id'))
        if not scene_pipeline_preflight.verify(run.steps[0],run.source,run.project_id,run.scene_id,0,revision): return False
        scene=db.get(literature.Scene,run.scene_id); head=scene_stage_evidence._main_head(db,run.project_id,run.scene_id)
        if not scene or not head or scene.revision_id!=revision.id or head.draft_revision_id!=revision.id or scene.accepted_revision_id!=head.accepted_revision_id: return False
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        kinds={1:('extract_result','scene-extractor-result-v1'),2:('review_result','scene-continuity-result-v1'),
               3:('review_result','scene-style-result-v1'),4:('quality_result','scene-quality-result-v1'),
               5:('quality_result','scene-quality-verifier-result-v1')}
        selected=[]
        for index in range(1,stage):
            kind,method=kinds[index]
            matches=[r for r in rows if r.kind==kind and r.fence<fence and isinstance(r.data,dict) and r.data.get('method')==method]
            if len(matches)!=1: return False
            result=matches[0]; group=[r for r in rows if r.fence==result.fence]
            starts=[r for r in group if r.kind=='start']; receipts=[r for r in group if r.kind=='receipt']
            if (len(starts)!=1 or len(receipts)!=1 or result.fence>=fence
                or not scene_writer_provenance.provider_receipt(receipts[0].data.get('response'))
                or starts[0].data.get('stage_index')!=index or starts[0].data.get('role')!=SEQUENCE[index]
                or starts[0].data.get('predecessor_snapshot')!=run.steps[:index]
                or result.data.get('record')!=run.steps[index]): return False
            if index>=2 and not independent_source_author(run.source,run.steps[index]): return False
            selected.append((result,group,starts[0]))
        if any(a[0].fence>=b[0].fence for a,b in zip(selected,selected[1:])): return False
        if require_current and selected:
            facts=selected[0][0].data.get('facts')
            if not isinstance(facts,list) or any(not isinstance(x,dict) or not isinstance(x.get('id'),str) for x in facts): return False
            ids=[x['id'] for x in facts]; reports=[x[0].data.get('validation') for x in selected[1:3]]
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
            byid={x.id:x for x in locked}; byreport={x.id:x for x in validations}
            if any(set(saved)!=set(FACT_FIELDS) or any(getattr(byid[saved['id']],k)!=saved[k] for k in FACT_FIELDS) for saved in facts): return False
            if any(any(getattr(byreport[s['id']],k)!=s[k] for k in ('id','project_id','scene_id','revision_id','status','coverage','issues')) for s in reports): return False
        portable=capture_intent(db,intent,run,revision)
        for result,group,start in selected:
            accepted_id=start.data.get('accepted_revision_id')
            if require_current and accepted_id!=scene.accepted_revision_id: return False
            accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
            capture_stage(group,portable,revision,accepted_revision=accepted)
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False
