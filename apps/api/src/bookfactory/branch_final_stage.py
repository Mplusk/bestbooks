"""Opt-in local final gate for a single proven, non-campaign branch writer."""
import os
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from . import literature

METHOD='branch-final-local-v1'
ENABLED=os.getenv('BOOKFACTORY_BRANCH_FINAL_DEFER_ENABLED','false').strip().casefold()=='true'


def clear_for_defer(db,run):
    """Leave findings, editing and unknown cases on their existing path."""
    from . import jobs, lqe_independent
    try:
        reviews=jobs.recent_verified_reviews(db,run)
        findings=[f for step in reviews for f in step['output']['findings']]
        plans=[step['output']['plan_compliance'] for step in reviews if 'plan_compliance' in step['output']]
        primary,_=lqe_independent.earlier(run)
        independent=run.steps[-1]
        if independent.get('role')!='quality_verifier': return False
        return (not any(not f['quote'] or f['quote'] not in run.source['text']
                        or f['severity'] in {'major','blocker'} for f in findings)
                and not any(p['status']!='PASS' or not p['quote'] or p['quote'] not in run.source['text'] for p in plans)
                and not primary['quality'].get('blockers')
                and not independent['verification_quality'].get('blockers'))
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def run_local(db,run):
    from . import (jobs, inplace_resume, scene_branch_inplace_resume, scene_execution_dag,
                   scene_final_checkpoint, scene_pipeline_intent, scene_pipeline_preflight,
                   scene_resume, scene_stage_evidence)
    try:
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        if (not ENABLED or not scene_resume.known_origin_history(run)
            or not scene_pipeline_intent.valid(db,run,intent)
            or not scene_execution_dag.terminal_allowed(run,intent.intent)
            or not scene_branch_inplace_resume.current_evidence(db,run)
            or not inplace_resume._routing_current(db,run)):
            raise ValueError('Final branch source or evidence changed')
        with scene_pipeline_preflight._guarded_source(db,run) as source:
            if source!=run.source or not clear_for_defer(db,run):
                raise ValueError('Final branch source or findings changed')
            rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
                scene_stage_evidence.SceneStageEvidence.run_id==run.id,
                scene_stage_evidence.SceneStageEvidence.kind=='quality_result')).all()
            independent=[r for r in rows if isinstance(r.data,dict)
                         and r.data.get('method')=='scene-quality-verifier-result-v1']
            if len(independent)!=1: raise ValueError('Independent result missing')
            with db.begin_nested():
                report=literature.final_validate(db,run.project_id,run.scene_id,source['scene_revision_id'],source,run.steps,run=run)
                scene_final_checkpoint.capture(db,run,report)
                scene_stage_evidence.capture_final_result(db,run,independent[0].fence,report)
                run.steps=[*run.steps,{'role':'final_validate','status':report['status'],'output':jsonable_encoder(report)}]
                run.status,run.error=(('succeeded',None) if report['status']=='PASS' else
                                      ('paused_review','Нужна проверка автора: '+report['status']))
                run.lease,run.due=0,0
                jobs.log(db,run)
    except scene_pipeline_preflight.BusySource:
        run.status,run.error,run.lease,run.due='queued',None,0,jobs.now()+5
        jobs.log(db,run)
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError,SQLAlchemyError):
        run.status,run.error,run.lease='paused_review','Не подтверждены источник или доказательства итоговой проверки ветки',0
        jobs.log(db,run)
