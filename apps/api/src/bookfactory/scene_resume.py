"""Experimental content-bound review resume; disabled until archive support is complete."""
import copy
import hashlib
import json
import os

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import ForeignKey, Integer, JSON, String, UniqueConstraint, event, select
from sqlalchemy.orm import Mapped, mapped_column

from . import literature, review_reuse, stage_checkpoints
from .db import Base, get_db

router = APIRouter(tags=['scene resume'])
ENABLED = os.getenv('BOOKFACTORY_SCENE_RESUME_ENABLED','false').strip().casefold()=='true'


class SceneResumeIntent(Base):
    __tablename__ = 'scene_resume_intents'
    __table_args__ = (UniqueConstraint('run_id', name='uq_scene_resume_run'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=literature.uid)
    project_id: Mapped[str] = mapped_column(ForeignKey('literature_projects.id'), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey('editorial_runs.id'), index=True)
    origin_run_id: Mapped[str] = mapped_column(ForeignKey('editorial_runs.id'))
    target_stage: Mapped[int] = mapped_column(Integer)
    intent: Mapped[dict] = mapped_column(JSON)
    intent_hash: Mapped[str] = mapped_column(String(64))


@event.listens_for(SceneResumeIntent, 'before_update')
@event.listens_for(SceneResumeIntent, 'before_delete')
def _immutable(*_args):
    raise ValueError('Scene resume intent is immutable')


def _snapshot(origin, current, target, key):
    if (origin.id == current.id or origin.project_id != current.project_id or origin.scene_id != current.scene_id
        or origin.kind != 'review' or current.kind != 'review' or origin.status != 'succeeded' or origin.error is not None
        or current.retry_of != origin.id or not isinstance(origin.source,dict) or origin.source != current.source
        or not isinstance(origin.routing,dict) or not isinstance(current.routing,dict)
        or not review_reuse.non_google_routes(current.routing) or type(target) is not int or target not in range(4)
        or not isinstance(current.steps,list) or not isinstance(origin.steps,list)
        or not isinstance(current.instructions,str) or current.instructions!=origin.instructions):
        raise ValueError('Неподходящий источник возобновления')
    clean_route=json.loads(json.dumps({k:v for k,v in current.routing.items() if k != 'review_reuse'},allow_nan=False))
    if clean_route != origin.routing or origin.routing.get('sequence') != ['extractor','continuity_reviewer','style_reviewer']:
        raise ValueError('Маршрут изменился')
    if current.stage != (0 if target == 0 else 1) or len(current.steps) != (0 if target == 0 else 1):
        raise ValueError('Неподходящий префикс этапов')
    return {'version':'scene-resume-v1','project_id':origin.project_id,'scene_id':origin.scene_id,
            'origin_run_id':origin.id,'run_id':current.id,'target_stage':target,
            'source_hash':literature.manifest_hash(current.source),'routing_hash':literature.manifest_hash(current.routing),
            'origin_steps_hash':literature.manifest_hash(origin.steps),
            'body_hash':current.body_hash,'instructions_hash':hashlib.sha256(current.instructions.encode()).hexdigest(),
            'prefix':copy.deepcopy(current.steps),'key_hash':hashlib.sha256(key.encode()).hexdigest()}


def valid(db, current, row, *, require_enabled=True, require_current_config=True):
    """Recheck immutable input and each materialised dependency before work."""
    from . import jobs, revalidation, review_reuse_chain
    try:
        value=row.intent
        # A previous query can leave an obsolete origin in the identity map.
        # Never overwrite pending edits or wait on another transaction while
        # holding the current Run and Project locks.
        if any(isinstance(item,jobs.Run) and item.id in {row.origin_run_id,current.id}
               for collection in (db.dirty,db.new,db.deleted) for item in collection):
            return False
        with db.no_autoflush:
            origin=db.scalar(select(jobs.Run).where(jobs.Run.id==row.origin_run_id)
                .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if isinstance(value,dict) and value.get('version')=='writer-resume-v1':
            from . import writer_resume
            return bool((not require_enabled or ENABLED) and origin and writer_resume.valid(
                db,origin,current,row,require_current=require_current_config))
        if ((require_enabled and not ENABLED) or not origin or not isinstance(value,dict)
            or set(value)!={'version','project_id','scene_id','origin_run_id','run_id','target_stage',
                'source_hash','routing_hash','origin_steps_hash','body_hash','instructions_hash','prefix','key_hash'}
            or literature.manifest_hash(value)!=row.intent_hash
            or value.get('version')!='scene-resume-v1' or value.get('project_id')!=current.project_id
            or value.get('scene_id')!=current.scene_id or value.get('origin_run_id')!=origin.id
            or value.get('run_id')!=current.id or value.get('target_stage')!=row.target_stage
            or row.project_id!=current.project_id or row.run_id!=current.id
            or current.retry_of!=origin.id or origin.project_id!=current.project_id or origin.scene_id!=current.scene_id
            or origin.kind!='review' or current.kind!='review' or origin.status!='succeeded' or origin.error is not None
            or not isinstance(current.instructions,str) or current.instructions!=origin.instructions
            or value.get('body_hash')!=current.body_hash
            or value.get('instructions_hash')!=hashlib.sha256(current.instructions.encode()).hexdigest()
            or not isinstance(current.request_key,str) or value.get('key_hash')!=hashlib.sha256(current.request_key.encode()).hexdigest()
            or origin.source!=current.source or value.get('source_hash')!=literature.manifest_hash(current.source)
            or value.get('routing_hash')!=literature.manifest_hash(current.routing)
            or value.get('origin_steps_hash')!=literature.manifest_hash(origin.steps)
            or not review_reuse.non_google_routes(current.routing)
            or {k:v for k,v in current.routing.items() if k!='review_reuse'}!=origin.routing
            or not isinstance(value.get('prefix'),list) or not isinstance(current.steps,list)
            or type(current.stage) is not int or current.stage<(0 if row.target_stage==0 else 1) or current.stage>3
            or current.steps[:len(value['prefix'])]!=value['prefix']):
            return False
        if row.target_stage:
            if len(value['prefix'])!=1 or not jobs.valid_reused_extraction(db,current,value['prefix'][0]): return False
            if require_current_config:
                scene=db.get(literature.Scene,current.scene_id)
                if not scene or not revalidation._routing_is_current(db,current.project_id,scene,origin,current.source): return False
        elif value['prefix']:
            return False
        if row.target_stage in (2,3) and not review_reuse.valid_intent(db,current): return False
        if row.target_stage==3 and not review_reuse_chain.valid(db,current): return False
        return row.target_stage in range(4)
    except (ValueError,TypeError,KeyError,AttributeError,HTTPException):
        return False


@router.post('/jobs/{run_id}/resume-from/{stage_index}',status_code=202)
def resume(run_id: str, stage_index: int, idempotency_key: str = Header(min_length=1,max_length=128), db=Depends(get_db)):
    """Resume review at indices 0..3; unsupported stages fail closed."""
    from . import jobs
    origin=db.get(jobs.Run,run_id)
    if not origin: raise HTTPException(404,'Задание не найдено')
    literature.project(db,origin.project_id,writable=True)
    origin=db.scalar(select(jobs.Run).where(jobs.Run.id==run_id).with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if not origin: raise HTTPException(409,'Исходное задание изменяется')
    existing=db.scalar(select(jobs.Run).where(jobs.Run.project_id==origin.project_id,jobs.Run.request_key==idempotency_key))
    if existing:
        row=db.scalar(select(SceneResumeIntent).where(SceneResumeIntent.run_id==existing.id))
        if (not row or not isinstance(row.intent,dict) or row.origin_run_id!=run_id or row.target_stage!=stage_index
            or row.project_id!=origin.project_id or row.intent_hash!=literature.manifest_hash(row.intent)
            or row.intent.get('run_id')!=existing.id or row.intent.get('origin_run_id')!=origin.id
            or row.intent.get('key_hash')!=hashlib.sha256(idempotency_key.encode()).hexdigest()):
            raise HTTPException(409,'Ключ запроса уже связан с другой задачей')
        return jobs.show(existing,True)
    if not ENABLED:
        raise HTTPException(409,'Возобновление этого конвейера пока недоступно')
    if type(stage_index) is not int or stage_index not in range(4):
        raise HTTPException(409,'Этап пока не поддерживается')
    if origin.kind=='write':
        if stage_index!=1:
            raise HTTPException(409,'Доступно только продолжение после написания')
        from . import writer_resume
        if origin.status=='paused_user':
            from .campaigns import Campaign
            if db.scalar(select(Campaign.id).where(Campaign.job_id==origin.id).limit(1)):
                raise HTTPException(409,'Продолжение запуска кампании требует сохранения её состояния')
        from .scene_pipeline_intent import METHOD as PIPELINE_METHOD
        body=jobs.TaskInput(project_id=origin.project_id,scene_id=origin.scene_id,kind='write',
                            instructions=origin.instructions,scene_pipeline=PIPELINE_METHOD)
        try:
            current=jobs.start(db,body,key=idempotency_key,retry_of=origin.id,commit=False,
                               writer_resume_origin_id=origin.id)
            value=writer_resume.snapshot(db,origin,current,idempotency_key)
            db.add(SceneResumeIntent(project_id=current.project_id,run_id=current.id,origin_run_id=origin.id,
                target_stage=stage_index,intent=value,intent_hash=literature.manifest_hash(value)))
            if origin.status=='paused_user':
                # The locked origin and its sole completed writer step are
                # transferred atomically. It cannot be resumed independently
                # while the new continuation is queued or running.
                origin.status,origin.error,origin.due,origin.lease='cancelled',None,0,0
                jobs.log(db,origin)
            db.flush()
        except (ValueError,TypeError,KeyError,AttributeError,HTTPException) as exc:
            db.rollback()
            raise HTTPException(409,'Не подтверждён переход после написания') from exc
        db.commit()
        return jobs.show(current,True)
    if stage_index in (2,3):
        result=review_reuse._resume_review(run_id,stage_index-1,idempotency_key,db,commit=False)
        current=db.get(jobs.Run,result['id'])
    else:
        body=jobs.TaskInput(project_id=origin.project_id,scene_id=origin.scene_id,kind='review',
            instructions=origin.instructions,**({'reuse_extraction_run_id':origin.id,
                'reuse_expected_revision_id':origin.source.get('scene_revision_id')} if stage_index==1 else {}))
        current=jobs.start(db,body,key=idempotency_key,retry_of=origin.id,commit=False)
    try:
        intent=_snapshot(origin,current,stage_index,idempotency_key)
        if stage_index and not jobs.valid_reused_extraction(db,current,current.steps[0]):
            raise ValueError('Не подтверждено исходное извлечение')
        if stage_index:
            from . import revalidation
            scene=db.get(literature.Scene,current.scene_id)
            if not scene or not revalidation._routing_is_current(db,current.project_id,scene,origin,current.source):
                raise ValueError('Настройки модели изменились')
        db.add(SceneResumeIntent(project_id=current.project_id,run_id=current.id,origin_run_id=origin.id,
            target_stage=stage_index,intent=intent,intent_hash=literature.manifest_hash(intent)))
        db.flush()
    except (ValueError,TypeError,KeyError,AttributeError) as exc:
        db.rollback()
        raise HTTPException(409,'Не подтверждены зависимости возобновления') from exc
    db.commit()
    return jobs.show(current,True)
