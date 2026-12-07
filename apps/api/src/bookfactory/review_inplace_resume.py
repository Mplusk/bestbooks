"""Same-run protected review resume at verified pre-provider boundaries."""
from fastapi import HTTPException
from sqlalchemy import select, text

from . import literature


def storage_installed(db):
    """Require the actual append-only decision trigger, not only ORM hooks."""
    if db.get_bind().dialect.name!='postgresql': return False
    rows=db.execute(text('''SELECT p.proname,p.prosrc,p.proconfig,p.prosecdef,t.tgtype,t.tgargs
        FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
        JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid
        JOIN pg_catalog.pg_namespace pn ON pn.oid=p.pronamespace
        WHERE n.nspname=current_schema() AND pn.nspname=current_schema() AND c.relname='scene_inplace_resume_decisions'
          AND t.tgname='inplace_resume_immutable' AND NOT t.tgisinternal AND t.tgenabled IN ('O','A')
          AND t.tgqual IS NULL AND p.pronargs=0''')).all()
    return bool(len(rows)==1 and rows[0][0]=='protect_inplace_resume'
        and rows[0][1].strip()=="BEGIN RAISE EXCEPTION 'Inplace resume decision is immutable'; END;"
        and rows[0][2] is None and rows[0][3] is False and rows[0][4]==27 and bytes(rows[0][5])==b'')


def current_evidence(db,run):
    """Prove the completed prefix without authorizing an already sent call."""
    from . import (inplace_resume, jobs, providers, review_terminal_reuse, review_v2_evidence,
                   scene_pipeline_intent, scene_resume, scene_stage_evidence, specialist_source_guard)
    from .campaigns import Campaign
    try:
        if (run.kind!='review' or not isinstance(run.source,dict) or run.source.get('branch_id') is not None
            or not scene_resume._v2_review_route(run.routing) or run.stage not in (1,2,3,4) or run.error is not None
            or not isinstance(run.steps,list) or len(run.steps)!=run.stage
            or run.retry_of is not None or not scene_resume.known_origin_history(run)
            or not scene_stage_evidence.ENABLED or not specialist_source_guard.installed(db)
            or not storage_installed(db) or not scene_pipeline_intent.valid(db,run)
            or db.scalar(select(Campaign.id).where(Campaign.job_id==run.id).limit(1))
            or db.scalar(select(scene_resume.SceneResumeIntent.id).where(scene_resume.SceneResumeIntent.run_id==run.id).limit(1))
            or not review_terminal_reuse._known_history(db,run)
            or jobs.current_run_source(db,run)!=run.source
            or not providers.try_lock_model_configuration(db) or not inplace_resume._routing_current(db,run)):
            return False
        if run.stage==1:
            return bool(scene_resume._v2_unstarted_extractor(db,run) and scene_resume._v2_preflight_valid(db,run))
        if run.stage==2:
            return bool(review_v2_evidence.paused_after_extractor(db,run) and review_v2_evidence.extractor(db,run))
        if run.stage==3:
            return bool(review_v2_evidence.paused_after_continuity(db,run) and review_v2_evidence.continuity(db,run))
        from . import review_final_stage, scene_execution_dag, scene_pipeline_preflight
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        starts=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id,scene_stage_evidence.SceneStageEvidence.kind=='start')).all()
        return bool(review_final_stage.ENABLED and run.routing.get('review_defer_final_method')==review_final_stage.METHOD
            and intent and scene_execution_dag.terminal_allowed(run,intent.intent)
            and not db.scalar(select(scene_pipeline_preflight.SceneLocalCheckpoint.id).where(
                scene_pipeline_preflight.SceneLocalCheckpoint.run_id==run.id,
                scene_pipeline_preflight.SceneLocalCheckpoint.stage_index==4).limit(1))
            and all(isinstance(row.data,dict) and type(row.data.get('stage_index')) is int
                    and row.data['stage_index']<4 for row in starts)
            and review_v2_evidence.style(db,run))
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError):
        return False
