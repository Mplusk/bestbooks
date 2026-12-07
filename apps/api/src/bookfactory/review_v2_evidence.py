"""Verify a review extractor's exact, portable predecessor before reuse.

This is deliberately read-only. It does not create a continuation or authorize
any new provider request. Synthetic receipts remain synthetic.
"""
from sqlalchemy import select

from . import literature, scene_pipeline_intent, scene_pipeline_preflight, scene_stage_evidence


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
