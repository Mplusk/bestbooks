"""A durable, local-only final review stage; provider calls are never made here."""
import os
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from . import literature

METHOD='review-final-local-v1'
ENABLED=os.getenv('BOOKFACTORY_REVIEW_FINAL_DEFER_ENABLED','false').strip().casefold()=='true'


def run_local(db,run):
    """Rebuild all prerequisites before atomically saving a final result."""
    from . import jobs,review_v2_evidence,scene_final_checkpoint,scene_pipeline_preflight,scene_stage_evidence
    from . import providers,inplace_resume
    failure_reason='Итоговый этап недоступен для этого задания'
    try:
        if (not ENABLED or run.kind!='review' or not isinstance(run.routing,dict)
            or run.routing.get('review_defer_final_method')!=METHOD or run.stage!=len(run.routing.get('sequence',[]))
            or not scene_stage_evidence.ENABLED):
            raise ValueError('Final stage is unavailable')
        failure_reason='Не удалось подтвердить актуальные назначения и подключения проверяющих'
        if not providers.try_lock_model_configuration(db) or not inplace_resume._routing_current(db,run):
            raise ValueError('Current reviewer configuration could not be verified')
        failure_reason='Не подтверждено сохранённое решение о продолжении'
        decision=db.scalar(select(inplace_resume.InplaceResumeDecision).where(
            inplace_resume.InplaceResumeDecision.run_id==run.id,
            inplace_resume.InplaceResumeDecision.stage==run.stage,
            inplace_resume.InplaceResumeDecision.fence==run.fence))
        resume_ref=None
        if decision is not None:
            if not inplace_resume.valid_decision(db,run,decision):
                raise ValueError('Final continuation decision changed')
            resume_ref={'method':'review-final-inplace-v1','id':decision.id,
                        'snapshot_hash':decision.snapshot_hash,'fence':decision.fence}
        failure_reason='Не подтверждены версия сцены или доказательства предыдущих проверок'
        with scene_pipeline_preflight._guarded_source(db,run) as source:
            if source!=run.source or not review_v2_evidence.style(db,run):
                raise ValueError('Final stage source or evidence changed')
            recent=jobs.recent_verified_reviews(db,run)
            findings=[f for step in recent for f in step['output']['findings']]
            plans=[step['output']['plan_compliance'] for step in recent if 'plan_compliance' in step['output']]
            unverified=any(p['status']=='PASS' and (not p['quote'] or p['quote'] not in source['text']) for p in plans)
            unverified=unverified or any(not f['quote'] or f['quote'] not in source['text'] for f in findings)
            blocked=any(p['status']!='PASS' for p in plans) or any(f['severity'] in {'major','blocker'} for f in findings)
            failure_reason='Не удалось сохранить итоговый отчёт для этой версии сцены'
            with db.begin_nested():
                report=literature.final_validate(db,run.project_id,run.scene_id,source['scene_revision_id'],source,run.steps,run=run)
                if resume_ref is None:
                    scene_final_checkpoint.capture(db,run,report)
                else:
                    scene_final_checkpoint.capture(db,run,report,resume_ref)
                run.steps=[*run.steps,{'role':'final_validate','status':report['status'],'output':jsonable_encoder(report)}]
                if unverified:
                    run.status,run.error='paused_review','Проверяющий не подтвердил цитату'
                elif blocked:
                    run.status,run.error='paused_review','Остаются замечания или не достигнуты пороги качества'
                elif report['status']!='PASS':
                    run.status,run.error='paused_review','Итоговая проверка не пройдена'
                else:
                    run.status,run.error='succeeded',None
                run.lease,run.due=0,0
                jobs.log(db,run)
                if report['status']=='PASS' and run.status=='succeeded':
                    from .semantic_guard_bundle import record_if_available
                    try:
                        with db.begin_nested():
                            record_if_available(db,run,report['id'])
                    except (ValueError,TypeError,KeyError,AttributeError,HTTPException,SQLAlchemyError):
                        pass
    except scene_pipeline_preflight.BusySource:
        run.status,run.error,run.lease,run.due='queued',None,0,jobs.now()+5
        jobs.log(db,run)
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError,SQLAlchemyError):
        run.status,run.error,run.lease='paused_review',failure_reason,0
        jobs.log(db,run)
