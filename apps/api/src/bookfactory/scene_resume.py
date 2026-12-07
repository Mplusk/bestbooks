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


def known_origin_history(run):
    """Reject unknown deliveries even when the run's headline says success.

    This only detects stored uncertainty. It does not validate stage evidence,
    model identity, the current source, or grant permission to resume.
    """
    return delivery_problem(run) is None


def delivery_problem(run):
    values = [getattr(run, 'status', None), getattr(run, 'error', None)]
    steps = getattr(run, 'steps', None)
    malformed = not isinstance(steps, list)
    for step in steps if not malformed else ():
        if not isinstance(step, dict):
            malformed = True
            continue
        values.extend((step.get('status'), step.get('error')))
        attempts = step.get('attempts')
        if attempts is None:
            continue
        if not isinstance(attempts, list):
            malformed = True
            continue
        for attempt in attempts:
            if not isinstance(attempt, dict):
                malformed = True
                continue
            values.extend(attempt.get(key) for key in ('status', 'error', 'outcome'))
    for code in ('unknown_remote_outcome', 'attempt_budget_exhausted', 'retry_after_unrepresentable'):
        if code in values:
            return code
    if malformed or any(value is not None and not isinstance(value, str) for value in values):
        return 'История запуска не допускает повтор'
    return None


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


def _v2_review_route(routing):
    from . import scene_pipeline_intent
    return (isinstance(routing,dict) and routing.get('scene_pipeline')==scene_pipeline_intent.METHOD
            and routing.get('sequence')==['scene_local_preflight','extractor','continuity_reviewer','style_reviewer']
            and scene_pipeline_intent.non_google_routes(routing))


def _supported_route(routing, target):
    if isinstance(routing,dict) and routing.get('scene_pipeline') is not None:
        return target in (0,1) and _v2_review_route(routing)
    return review_reuse.non_google_routes(routing)


def _v2_preflight_valid(db, run):
    from . import scene_pipeline_preflight as local
    if not isinstance(run.steps,list) or not isinstance(run.source,dict): return False
    records=[s for s in run.steps if isinstance(s,dict) and s.get('stage_index')==0]
    if len(records)!=1: return False
    record=records[0]
    revision=db.get(literature.Revision,run.source.get('scene_revision_id'))
    if record.get('status')!='succeeded' or not local.verify(record,run.source,run.project_id,run.scene_id,0,revision):
        return False
    method=run.routing.get('local_checkpoint_method')
    return method is None or method=='scene-local-checkpoint-v1' and local.checkpoint_matches(db,run,record)


def _v2_unstarted_extractor(db,run):
    """Only a pause before any extractor attempt can be transferred."""
    from . import scene_stage_evidence
    from .campaigns import Campaign
    return bool(run.stage==1 and isinstance(run.steps,list) and len(run.steps)==1
                and not db.scalar(select(scene_stage_evidence.SceneStageEvidence.id).where(
                    scene_stage_evidence.SceneStageEvidence.run_id==run.id).limit(1))
                and not db.scalar(select(Campaign.id).where(Campaign.job_id==run.id).limit(1)))


def _snapshot(origin, current, target, key):
    paused=(origin.status=='paused_user' and target==1 and _v2_review_route(origin.routing))
    if (origin.id == current.id or origin.project_id != current.project_id or origin.scene_id != current.scene_id
        or origin.kind != 'review' or current.kind != 'review' or (origin.status != 'succeeded' and not paused) or origin.error is not None
        or not known_origin_history(origin)
        or current.retry_of != origin.id or not isinstance(origin.source,dict) or origin.source != current.source
        or not isinstance(origin.routing,dict) or not isinstance(current.routing,dict)
        or not _supported_route(current.routing,target) or type(target) is not int or target not in range(4)
        or not isinstance(current.steps,list) or not isinstance(origin.steps,list)
        or not isinstance(current.instructions,str) or current.instructions!=origin.instructions):
        raise ValueError('Неподходящий источник возобновления')
    clean_route=json.loads(json.dumps({k:v for k,v in current.routing.items() if k != 'review_reuse'},allow_nan=False))
    if (clean_route != origin.routing or not (origin.routing.get('sequence') == ['extractor','continuity_reviewer','style_reviewer']
        or target in (0,1) and _v2_review_route(origin.routing))):
        raise ValueError('Маршрут изменился')
    if current.stage != (0 if target == 0 else 1) or len(current.steps) != (0 if target == 0 else 1):
        raise ValueError('Неподходящий префикс этапов')
    return {'version':'scene-resume-paused-v2' if paused else 'scene-resume-v1','project_id':origin.project_id,'scene_id':origin.scene_id,
            'origin_run_id':origin.id,'run_id':current.id,'target_stage':target,
            'source_hash':literature.manifest_hash(current.source),'routing_hash':literature.manifest_hash(current.routing),
            'origin_steps_hash':literature.manifest_hash(origin.steps),
            'body_hash':current.body_hash,'instructions_hash':hashlib.sha256(current.instructions.encode()).hexdigest(),
            'prefix':copy.deepcopy(current.steps),'key_hash':hashlib.sha256(key.encode()).hexdigest()}


def valid(db, current, row, *, require_enabled=True, require_current_config=True, completing_guard_id=None):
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
        if not origin or not known_origin_history(origin): return False
        if isinstance(value,dict) and value.get('version')=='writer-resume-v1':
            from . import writer_resume
            return bool((not require_enabled or ENABLED) and origin and writer_resume.valid(
                db,origin,current,row,require_current=require_current_config,completing_guard_id=completing_guard_id))
        if isinstance(value,dict) and value.get('version')=='scene-resume-extract-v3':
            from . import review_v2_evidence
            return bool((not require_enabled or ENABLED) and review_v2_evidence.valid_link(
                db,current,row,origin,require_current_config=require_current_config,completing_guard_id=completing_guard_id))
        if isinstance(value,dict) and value.get('version')=='scene-resume-continuity-v1':
            from . import review_v2_evidence
            return bool((not require_enabled or ENABLED) and review_v2_evidence.valid_continuity_link(
                db,current,row,origin,require_current_config=require_current_config,completing_guard_id=completing_guard_id))
        if isinstance(value,dict) and value.get('version')=='scene-resume-final-pending-v1':
            from . import review_v2_evidence
            return bool((not require_enabled or ENABLED) and review_v2_evidence.valid_pending_final_link(
                db,current,row,origin,require_current_config=require_current_config))
        if isinstance(value,dict) and value.get('version')=='scene-resume-final-terminal-v1':
            from . import review_terminal_reuse
            return bool((not require_enabled or ENABLED) and review_terminal_reuse.valid_link(
                db,current,row,origin,require_current_config=require_current_config))
        paused=isinstance(value,dict) and value.get('version')=='scene-resume-paused-v2'
        if ((require_enabled and not ENABLED) or not origin or not isinstance(value,dict)
            or set(value)!={'version','project_id','scene_id','origin_run_id','run_id','target_stage',
                'source_hash','routing_hash','origin_steps_hash','body_hash','instructions_hash','prefix','key_hash'}
            or literature.manifest_hash(value)!=row.intent_hash
            or value.get('version') not in {'scene-resume-v1','scene-resume-paused-v2'} or value.get('project_id')!=current.project_id
            or value.get('scene_id')!=current.scene_id or value.get('origin_run_id')!=origin.id
            or value.get('run_id')!=current.id or value.get('target_stage')!=row.target_stage
            or row.project_id!=current.project_id or row.run_id!=current.id
            or current.retry_of!=origin.id or origin.project_id!=current.project_id or origin.scene_id!=current.scene_id
            or origin.kind!='review' or current.kind!='review' or origin.status!=('cancelled' if paused else 'succeeded') or origin.error is not None
            or not isinstance(current.instructions,str) or current.instructions!=origin.instructions
            or value.get('body_hash')!=current.body_hash
            or value.get('instructions_hash')!=hashlib.sha256(current.instructions.encode()).hexdigest()
            or not isinstance(current.request_key,str) or value.get('key_hash')!=hashlib.sha256(current.request_key.encode()).hexdigest()
            or origin.source!=current.source or value.get('source_hash')!=literature.manifest_hash(current.source)
            or value.get('routing_hash')!=literature.manifest_hash(current.routing)
            or value.get('origin_steps_hash')!=literature.manifest_hash(origin.steps)
            or not _supported_route(current.routing,row.target_stage)
            or {k:v for k,v in current.routing.items() if k!='review_reuse'}!=origin.routing
            or not isinstance(value.get('prefix'),list) or not isinstance(current.steps,list)
            or type(current.stage) is not int or current.stage<(0 if row.target_stage==0 else 1)
            or current.stage>(4 if _v2_review_route(current.routing) else 3)
            or current.steps[:len(value['prefix'])]!=value['prefix']):
            return False
        if _v2_review_route(current.routing):
            from . import scene_pipeline_intent
            if (row.target_stage not in (0,1) or not scene_pipeline_intent.valid(db,origin) or not _v2_preflight_valid(db,origin)
                or not scene_pipeline_intent.valid(db,current)): return False
            if row.target_stage==1:
                if (current.routing.get('local_checkpoint_method')!='scene-local-checkpoint-v1'
                    or current.routing.get('review_extractor_guard_method')!='review-extractor-source-fence-v1'
                    or not _v2_preflight_valid(db,current) or value['prefix']!=origin.steps[:1]): return False
                if require_current_config:
                    from . import specialist_source_guard
                    if not specialist_source_guard.installed(db): return False
        if paused and (row.target_stage!=1 or not _v2_review_route(current.routing)
                       or not _v2_unstarted_extractor(db,origin)): return False
        if row.target_stage:
            if len(value['prefix'])!=1: return False
            if not _v2_review_route(current.routing) and not jobs.valid_reused_extraction(db,current,value['prefix'][0]): return False
            if require_current_config:
                if _v2_review_route(current.routing):
                    from . import inplace_resume, providers
                    if not providers.try_lock_model_configuration(db,completing_specialist_fence=completing_guard_id) or not inplace_resume._routing_current(db,current): return False
                else:
                    scene=db.get(literature.Scene,current.scene_id)
                    if not scene or not revalidation._routing_is_current(db,current.project_id,scene,origin,current.source): return False
        elif value['prefix']:
            return False
        if row.target_stage in (2,3) and not review_reuse.valid_intent(db,current): return False
        if row.target_stage==3 and not review_reuse_chain.valid(db,current): return False
        return row.target_stage in range(4)
    except (ValueError,TypeError,KeyError,AttributeError,HTTPException):
        return False


@router.get('/jobs/{run_id}/resume-options')
def resume_options(run_id: str, db=Depends(get_db)):
    """List narrow existing paths, not a promise that a checkpoint is valid."""
    from . import jobs, review_reuse_chain
    origin=db.get(jobs.Run,run_id)
    if not origin: raise HTTPException(404,'Задание не найдено')
    literature.project(db,origin.project_id)
    if origin.kind=='write':
        from . import lqe_resume_link, scene_initial_provenance, scene_pipeline_intent, scene_pipeline_preflight, scene_stage_evidence, scene_writer_provenance, specialist_source_guard
        route=origin.routing if isinstance(origin.routing,dict) else {}
        steps=origin.steps if isinstance(origin.steps,list) else []
        if origin.status=='paused_user' and origin.stage==1:
            from . import writer_resume
            from .campaigns import Campaign
            branch=origin.source.get('branch_id') if isinstance(origin.source,dict) else None
            candidate=bool(ENABLED and scene_stage_evidence.ENABLED and scene_writer_provenance.ENABLED
                and origin.error is None and len(steps)==1 and isinstance(steps[0],dict)
                and steps[0].get('role')=='writer' and steps[0].get('status')=='succeeded'
                and known_origin_history(origin) and scene_pipeline_intent.non_google_routes(route)
                and not db.scalar(select(Campaign.id).where(Campaign.job_id==origin.id).limit(1))
                and (not branch or specialist_source_guard.installed(db)))
            if candidate:
                try:
                    writer_resume.author_identity(db,origin)
                    candidate=writer_resume.reviewers_resolved_independent(db,origin,route)
                except (ValueError,TypeError,KeyError,AttributeError):
                    candidate=False
            return {'method':'writer-resume-options-v1','run_id':run_id,'executable_graph':False,
                'options':[{'stage_index':1,'role':'scene_local_preflight','target_kind':'write',
                    'branch_id':branch,'candidate':candidate,'completed_result_recorded':candidate,
                    'reason':('Черновик автора сохранён; сервер повторно проверит исходные данные и продолжит с локальной проверки.' if candidate
                              else 'Переход после написания не подтверждён: проверьте состояние задачи, модели и исходную ветку.')}],
                'limitations':['Актуальность источника и назначений проверяется при создании задания.']}
        reasons=[]
        if not ENABLED or not lqe_resume_link.ENABLED or not scene_stage_evidence.ENABLED or not scene_writer_provenance.ENABLED:
            reasons.append('Продолжение литературной проверки отключено.')
        elif not lqe_resume_link.storage_installed(db) or not specialist_source_guard.installed(db):
            reasons.append('Защита источника или хранилище продолжения недоступны.')
        if (origin.status!='paused_user' or origin.error is not None or origin.stage!=5
            or not isinstance(origin.source,dict) or origin.source.get('branch_id') is not None
            or route.get('sequence')!=list(scene_initial_provenance.SEQUENCE)
            or route.get('specialists') or route.get('provisional_base') or not known_origin_history(origin)
            or not scene_pipeline_intent.non_google_routes(route)):
            reasons.append('Задача не остановлена перед независимой литературной проверкой или исход не подтверждён.')
        sequence=scene_initial_provenance.SEQUENCE
        complete=(len(steps)==5 and all(isinstance(step,dict) and step.get('role')==sequence[index]
            and step.get('stage_index')==index and step.get('status')=='succeeded'
            and step.get('error') is None for index,step in enumerate(steps)))
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==origin.id)).all()
        receipts=[row for row in rows if row.kind=='receipt' and isinstance(row.data,dict)
                  and scene_writer_provenance.provider_receipt(row.data.get('response'))]
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent.id).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==origin.id,
            scene_pipeline_intent.ScenePipelineIntent.project_id==origin.project_id))
        checkpoint=db.scalar(select(scene_pipeline_preflight.SceneLocalCheckpoint.id).where(
            scene_pipeline_preflight.SceneLocalCheckpoint.run_id==origin.id,
            scene_pipeline_preflight.SceneLocalCheckpoint.project_id==origin.project_id,
            scene_pipeline_preflight.SceneLocalCheckpoint.stage_index==0))
        if (not complete or len(receipts)!=4 or not intent or not checkpoint
            or any(row.project_id!=origin.project_id for row in rows)
            or not lqe_resume_link.known_terminal_attempt(rows)):
            reasons.append('Не найдены все записи исходных этапов или есть неизвестная последующая попытка.')
        from .campaigns import Campaign
        if db.scalar(select(Campaign.id).where(Campaign.job_id==origin.id).limit(1)):
            reasons.append('Продолжение кампании требует сохранения её состояния.')
        return {'method':'lqe-resume-options-v1','run_id':run_id,'options':[{'stage_index':5,
            'role':'quality_verifier','candidate':not reasons,'completed_result_recorded':bool(complete),
            'reason':' '.join(reasons) if reasons else 'Предварительный кандидат; сервер повторно проверит исходные данные, маршрут и доказательства.'}],
            'executable_graph':False,'limitations':['Поддержан только переход к независимой литературной проверке.',
                'Список предварительный и не подтверждает актуальность или право на публикацию.']}
    if origin.kind=='review' and _v2_review_route(origin.routing):
        from . import scene_pipeline_intent
        basic=bool(ENABLED and origin.status in {'succeeded','paused_user'} and origin.error is None
                   and isinstance(origin.source,dict) and not origin.source.get('branch_id')
                   and known_origin_history(origin) and scene_pipeline_intent.valid(db,origin)
                   and _v2_preflight_valid(db,origin))
        paused=origin.status=='paused_user'
        from . import scene_stage_evidence, specialist_source_guard
        reuse=bool(basic and (not paused or _v2_unstarted_extractor(db,origin)) and scene_stage_evidence.ENABLED
                   and origin.routing.get('local_checkpoint_method')=='scene-local-checkpoint-v1'
                   and origin.routing.get('review_extractor_guard_method')=='review-extractor-source-fence-v1'
                   and specialist_source_guard.installed(db))
        from . import review_v2_evidence
        extract_ready=bool(basic and specialist_source_guard.installed(db)
                           and (not paused or review_v2_evidence.paused_after_extractor(db,origin))
                           and review_v2_evidence.extractor(db,origin))
        continuity_ready=bool(basic and specialist_source_guard.installed(db)
                              and (not paused or review_v2_evidence.paused_after_continuity(db,origin))
                              and review_v2_evidence.continuity(db,origin))
        from . import review_final_stage
        final_ready=bool(basic and paused and review_final_stage.ENABLED and origin.stage==4
                         and len(origin.steps)==4 and origin.routing.get('review_defer_final_method')==review_final_stage.METHOD
                         and specialist_source_guard.installed(db) and review_v2_evidence.style(db,origin))
        return {'method':'review-resume-v2-options-v1','run_id':run_id,
                'options':[{'stage_index':0,'role':'scene_local_preflight','candidate':bool(basic and not paused),
                    'completed_result_recorded':any(isinstance(s,dict) and s.get('role')=='scene_local_preflight'
                        and s.get('status')=='succeeded' for s in origin.steps),
                    'reason':('Проверка начнётся заново с локального этапа; прежние результаты не переносятся.' if basic
                              else 'Не подтверждены условия повторного запуска.')},
                    {'stage_index':1,'role':'extractor','candidate':reuse,'completed_result_recorded':bool(reuse),
                     'reason':('Подтверждённый локальный результат переносится; извлечение и последующие проверки выполняются заново.' if reuse
                               else 'Не подтверждена неизменяемая локальная контрольная точка.')},
                    {'stage_index':2,'role':'continuity_reviewer','candidate':extract_ready,'completed_result_recorded':extract_ready,
                     'reason':('Подтверждённое извлечение переносится, проверка канона выполняется заново.' if extract_ready
                               else 'Не подтверждены ответ провайдера и актуальные факты извлечения.')},
                    {'stage_index':3,'role':'style_reviewer','candidate':continuity_ready,'completed_result_recorded':continuity_ready,
                     'reason':('Подтверждённая проверка канона переносится; проверка стиля выполняется заново.' if continuity_ready
                               else 'Не подтверждены ответ провайдера и актуальная проверка канона.')},
                    {'stage_index':4,'role':'final_validate','candidate':final_ready,'completed_result_recorded':final_ready,
                     'reason':('Подтверждённый префикс переносится; итог выполняется локально без модели.' if final_ready
                               else 'Нет остановленного итогового этапа с подтверждённым стилем.')}],
                'executable_graph':False,'limitations':['Поддержан ограниченный набор этапов проверки.',
                    'Актуальность источника и назначений проверяется при создании задания.']}
    names=('extractor','continuity_reviewer','style_reviewer','final_validate')
    options=[]
    route=origin.routing if isinstance(origin.routing,dict) else {}
    sequence=route.get('sequence')
    history=origin.steps if isinstance(origin.steps,list) else []
    basic=bool(ENABLED and origin.kind=='review' and origin.status=='succeeded' and origin.error is None
               and isinstance(origin.source,dict) and not origin.source.get('branch_id')
               and sequence==list(names[:3]) and known_origin_history(origin)
               and review_reuse.non_google_routes(route))
    checkpoints={}
    if basic and review_reuse.REVIEW_REUSE_ENABLED and stage_checkpoints.REVIEW_CHECKPOINTS_AVAILABLE:
        summary=stage_checkpoints.list_checkpoints(origin.id,db)
        checkpoints={item['stage_index']:item for item in summary['checkpoints']
                     if item.get('resume_candidate') and item.get('transport')=='provider'}
    # This GET only filters obvious impossibilities. POST rebuilds all source,
    # route and evidence under locks before it creates or enqueues anything.
    for index,name in enumerate(names):
        records=[step for step in history if isinstance(step,dict) and step.get('role')==name
                 and (step.get('status')=='succeeded' if index<3 else step.get('status') in {'PASS','FAIL','INCONCLUSIVE'})]
        available=basic and len(records)==1
        if index>=1:
            extractors=[step for step in history if isinstance(step,dict) and step.get('role')=='extractor'
                        and jobs.reusable_extractor_identity(origin,step)]
            available=available and len(extractors)==1
        if index>=2: available=available and 1 in checkpoints
        if index>=3: available=available and review_reuse_chain.ENABLED and 2 in checkpoints
        options.append({'stage_index':index,'role':name,'candidate':bool(available),
                        'completed_result_recorded':len(records)==1,
                        'reason':('Для запуска требуется повторная проверка зависимостей и текущих настроек.' if available
                                  else 'Этап или необходимые условия повторного использования не подтверждены.')})
    return {'method':'review-resume-options-v1','run_id':run_id,'options':options,'executable_graph':False,
            'limitations':['Показаны только четыре ограниченных этапа завершённой проверки основной ветки.',
                           'Это предварительный список, не подтверждение актуальности или права повторного использования.',
                           'Другие этапы, редактирование и произвольное ветвление пока не поддерживаются.']}


def _resume_guarded_terminal(db,origin,key,*,requested_data):
    """Prepare a local-final continuation from a completed proof, without committing."""
    from . import jobs, review_terminal_reuse, review_final_stage, specialist_source_guard
    from . import scene_stage_evidence, scene_pipeline_preflight as local
    origin=db.scalar(select(jobs.Run).where(jobs.Run.id==origin.id).with_for_update(skip_locked=True)
                     .execution_options(populate_existing=True))
    if (not origin or not ENABLED or not review_final_stage.ENABLED or not _v2_review_route(origin.routing)
        or origin.status != 'succeeded' or origin.error is not None or not scene_stage_evidence.ENABLED
        or not specialist_source_guard.installed(db) or not review_terminal_reuse.proof(db,origin)):
        raise ValueError('Completed review is not reusable')
    body=requested_data
    if (body.project_id!=origin.project_id or body.scene_id!=origin.scene_id or body.kind!='review'
        or body.instructions!=origin.instructions or body.scene_pipeline!='local-preflight-v1' or body.branch_id is not None):
        raise ValueError('Continuation request differs')
    current=jobs.start(db,body,key=key,retry_of=origin.id,commit=False)
    current.routing=json.loads(json.dumps(current.routing,ensure_ascii=False,allow_nan=False))
    if not _v2_preflight_valid(db,origin) or current.source!=origin.source:
        raise ValueError('Local preflight changed')
    local.checkpoint(db,current,origin.steps[0])
    current.steps=copy.deepcopy(origin.steps[:4]); current.stage=4
    intent=review_terminal_reuse.build_link(db,origin,current,key)
    db.add(SceneResumeIntent(project_id=current.project_id,run_id=current.id,origin_run_id=origin.id,
        target_stage=4,intent=intent,intent_hash=literature.manifest_hash(intent)))
    db.flush()
    return current


def _resume_guarded_continuity(db,origin,key,*,requested_data=None):
    """Prepare a stage-3 continuation without committing the caller's transaction."""
    from . import jobs, review_v2_evidence, specialist_source_guard, scene_stage_evidence, scene_pipeline_preflight as local
    paused=origin.status=='paused_user'
    if (not ENABLED or not _v2_review_route(origin.routing)
        or origin.status not in {'succeeded','paused_user'} or origin.error is not None
        or not scene_stage_evidence.ENABLED or not specialist_source_guard.installed(db)
        or paused and not review_v2_evidence.paused_after_continuity(db,origin)):
        raise ValueError('Продолжение после проверки канона недоступно')
    body=requested_data or jobs.TaskInput(project_id=origin.project_id,scene_id=origin.scene_id,kind='review',
                                           instructions=origin.instructions,scene_pipeline='local-preflight-v1')
    if (body.project_id!=origin.project_id or body.scene_id!=origin.scene_id or body.kind!='review'
        or body.instructions!=origin.instructions or body.scene_pipeline!='local-preflight-v1' or body.branch_id is not None):
        raise ValueError('Запрос продолжения не соответствует источнику')
    current=jobs.start(db,body,key=key,retry_of=origin.id,commit=False)
    current.routing=json.loads(json.dumps(current.routing,ensure_ascii=False,allow_nan=False))
    if not _v2_preflight_valid(db,origin) or current.source!=origin.source:
        raise ValueError('Не подтверждён preflight')
    local.checkpoint(db,current,origin.steps[0])
    current.steps=copy.deepcopy(origin.steps[:3]); current.stage=3
    intent=review_v2_evidence.continuity_link(db,origin,current,key,was_paused=paused)
    db.add(SceneResumeIntent(project_id=current.project_id,run_id=current.id,origin_run_id=origin.id,
        target_stage=3,intent=intent,intent_hash=literature.manifest_hash(intent)))
    if paused:
        origin.status,origin.error,origin.due,origin.lease='cancelled',None,0,0
        jobs.log(db,origin)
    db.flush()
    return current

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
        if stage_index==5:
            from . import lqe_resume_link
            link=db.scalar(select(lqe_resume_link.LqeResumeLink).where(lqe_resume_link.LqeResumeLink.run_id==existing.id))
            if (not link or link.origin_run_id!=origin.id or link.project_id!=origin.project_id
                or link.scene_id!=origin.scene_id or link.target_stage!=stage_index
                or link.snapshot_hash!=literature.manifest_hash(link.snapshot)):
                raise HTTPException(409,'Ключ запроса уже связан с другой задачей')
            return jobs.show(existing,True)
        row=db.scalar(select(SceneResumeIntent).where(SceneResumeIntent.run_id==existing.id))
        if (not row or not isinstance(row.intent,dict) or row.origin_run_id!=run_id or row.target_stage!=stage_index
            or row.project_id!=origin.project_id or row.intent_hash!=literature.manifest_hash(row.intent)
            or row.intent.get('run_id')!=existing.id or row.intent.get('origin_run_id')!=origin.id
            or row.intent.get('key_hash')!=hashlib.sha256(idempotency_key.encode()).hexdigest()):
            raise HTTPException(409,'Ключ запроса уже связан с другой задачей')
        return jobs.show(existing,True)
    if not ENABLED:
        raise HTTPException(409,'Возобновление этого конвейера пока недоступно')
    if stage_index==5:
        from . import lqe_resume_link
        from .campaigns import Campaign
        from .scene_pipeline_intent import METHOD as PIPELINE_METHOD
        from sqlalchemy.exc import IntegrityError
        if (not lqe_resume_link.ENABLED or origin.kind!='write' or origin.status!='paused_user'
            or db.scalar(select(Campaign.id).where(Campaign.job_id==origin.id).limit(1))):
            raise HTTPException(409,'Литературное продолжение пока недоступно')
        body=jobs.TaskInput(project_id=origin.project_id,scene_id=origin.scene_id,kind='write',
                            instructions=origin.instructions,scene_pipeline=PIPELINE_METHOD)
        try:
            current=jobs.start(db,body,key=idempotency_key,retry_of=origin.id,commit=False,
                               lqe_resume_origin_id=origin.id)
            current.stage=stage_index
            current.steps=copy.deepcopy(origin.steps)
            value=lqe_resume_link.candidate(db,origin,current,reconstruct=True)
            db.add(lqe_resume_link.LqeResumeLink(project_id=current.project_id,scene_id=current.scene_id,
                run_id=current.id,origin_run_id=origin.id,target_stage=stage_index,
                snapshot=value,snapshot_hash=literature.manifest_hash(value)))
            origin.status,origin.error,origin.due,origin.lease='cancelled',None,0,0
            jobs.log(db,origin)
            db.flush()
        except (ValueError,TypeError,KeyError,AttributeError,HTTPException,IntegrityError) as exc:
            db.rollback()
            raise HTTPException(409,'Не подтверждён литературный префикс') from exc
        db.commit()
        return jobs.show(current,True)
    if type(stage_index) is not int or stage_index not in range(5):
        raise HTTPException(409,'Этап пока не поддерживается')
    if not known_origin_history(origin):
        raise HTTPException(409,'История исходной задачи содержит неизвестный исход или исчерпанный лимит попыток')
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
                            branch_id=origin.source.get('branch_id') if isinstance(origin.source,dict) else None,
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
    if _v2_review_route(origin.routing) and stage_index==4:
        from . import review_v2_evidence, specialist_source_guard, scene_stage_evidence, scene_pipeline_preflight as local, review_final_stage
        if (not review_final_stage.ENABLED or origin.status!='paused_user' or origin.error is not None
            or not scene_stage_evidence.ENABLED or not specialist_source_guard.installed(db)):
            raise HTTPException(409,'Итоговое продолжение недоступно')
        body=jobs.TaskInput(project_id=origin.project_id,scene_id=origin.scene_id,kind='review',
                            instructions=origin.instructions,scene_pipeline='local-preflight-v1')
        try:
            current=jobs.start(db,body,key=idempotency_key,retry_of=origin.id,commit=False)
            current.routing=json.loads(json.dumps(current.routing,ensure_ascii=False,allow_nan=False))
            if not _v2_preflight_valid(db,origin) or current.source!=origin.source:
                raise ValueError('Не подтверждён preflight')
            local.checkpoint(db,current,origin.steps[0])
            current.steps=copy.deepcopy(origin.steps);current.stage=4
            intent=review_v2_evidence.pending_final_link(db,origin,current,idempotency_key)
            db.add(SceneResumeIntent(project_id=current.project_id,run_id=current.id,origin_run_id=origin.id,
                target_stage=4,intent=intent,intent_hash=literature.manifest_hash(intent)))
            origin.status,origin.error,origin.due,origin.lease='cancelled',None,0,0
            jobs.log(db,origin);db.flush()
        except (ValueError,TypeError,KeyError,AttributeError,HTTPException) as exc:
            db.rollback()
            raise HTTPException(409,'Не подтверждён источник итоговой проверки') from exc
        db.commit()
        return jobs.show(current,True)
    if _v2_review_route(origin.routing) and stage_index==2:
        from . import review_v2_evidence, specialist_source_guard, scene_stage_evidence, scene_pipeline_preflight as local
        paused=origin.status=='paused_user'
        if (origin.status not in {'succeeded','paused_user'} or origin.error is not None
            or not scene_stage_evidence.ENABLED or not specialist_source_guard.installed(db)
            or paused and not review_v2_evidence.paused_after_extractor(db,origin)):
            raise HTTPException(409,'Продолжение после извлечения недоступно')
        body=jobs.TaskInput(project_id=origin.project_id,scene_id=origin.scene_id,kind='review',
                            instructions=origin.instructions,scene_pipeline='local-preflight-v1')
        try:
            current=jobs.start(db,body,key=idempotency_key,retry_of=origin.id,commit=False)
            current.routing=json.loads(json.dumps(current.routing,ensure_ascii=False,allow_nan=False))
            if not _v2_preflight_valid(db,origin) or current.source!=origin.source:
                raise ValueError('Не подтверждён preflight')
            local.checkpoint(db,current,origin.steps[0])
            current.steps=copy.deepcopy(origin.steps[:2]);current.stage=2
            intent=review_v2_evidence.extractor_link(db,origin,current,idempotency_key,was_paused=paused)
            db.add(SceneResumeIntent(project_id=current.project_id,run_id=current.id,origin_run_id=origin.id,
                target_stage=2,intent=intent,intent_hash=literature.manifest_hash(intent)))
            if paused:
                origin.status,origin.error,origin.due,origin.lease='cancelled',None,0,0
                jobs.log(db,origin)
            db.flush()
        except (ValueError,TypeError,KeyError,AttributeError,HTTPException) as exc:
            db.rollback()
            raise HTTPException(409,'Не подтверждён источник извлечения') from exc
        db.commit()
        return jobs.show(current,True)
    if _v2_review_route(origin.routing) and stage_index==3:
        try:
            current=_resume_guarded_continuity(db,origin,idempotency_key)
        except (ValueError,TypeError,KeyError,AttributeError,HTTPException) as exc:
            db.rollback()
            raise HTTPException(409,'Не подтверждена проверка канона') from exc
        db.commit()
        return jobs.show(current,True)
    if _v2_review_route(origin.routing) and stage_index not in (0,1):
        raise HTTPException(409,'Повторное использование результатов этого графа пока недоступно')
    if stage_index in (2,3):
        result=review_reuse._resume_review(run_id,stage_index-1,idempotency_key,db,commit=False)
        current=db.get(jobs.Run,result['id'])
    else:
        pipeline = _v2_review_route(origin.routing)
        body=jobs.TaskInput(project_id=origin.project_id,scene_id=origin.scene_id,kind='review',
            instructions=origin.instructions,**({'scene_pipeline':'local-preflight-v1'} if pipeline else {}),
            **({'reuse_extraction_run_id':origin.id,
                'reuse_expected_revision_id':origin.source.get('scene_revision_id')} if stage_index==1 and not pipeline else {}))
        current=jobs.start(db,body,key=idempotency_key,retry_of=origin.id,commit=False)
    try:
        if _v2_review_route(current.routing) and stage_index==1:
            from . import scene_stage_evidence, scene_pipeline_preflight as local, specialist_source_guard
            if (not scene_stage_evidence.ENABLED or current.routing.get('local_checkpoint_method')!='scene-local-checkpoint-v1'
                or current.routing.get('review_extractor_guard_method')!='review-extractor-source-fence-v1'
                or not specialist_source_guard.installed(db)
                or not _v2_preflight_valid(db,origin) or current.source!=origin.source):
                raise ValueError('Не подтверждена исходная локальная контрольная точка')
            if origin.status=='paused_user' and not _v2_unstarted_extractor(db,origin):
                raise ValueError('Приостановленное извлечение уже выполнялось или входит в кампанию')
            local.checkpoint(db,current,origin.steps[0])
            current.steps=[copy.deepcopy(origin.steps[0])]; current.stage=1
        intent=_snapshot(origin,current,stage_index,idempotency_key)
        if _v2_review_route(current.routing):
            from . import scene_pipeline_intent
            if not scene_pipeline_intent.valid(db,origin) or not _v2_preflight_valid(db,origin) or not scene_pipeline_intent.valid(db,current):
                raise ValueError('Не подтверждён снимок конвейера')
        if stage_index and not _v2_review_route(current.routing) and not jobs.valid_reused_extraction(db,current,current.steps[0]):
            raise ValueError('Не подтверждено исходное извлечение')
        if stage_index and not _v2_review_route(current.routing):
            from . import revalidation
            scene=db.get(literature.Scene,current.scene_id)
            if not scene or not revalidation._routing_is_current(db,current.project_id,scene,origin,current.source):
                raise ValueError('Настройки модели изменились')
        db.add(SceneResumeIntent(project_id=current.project_id,run_id=current.id,origin_run_id=origin.id,
            target_stage=stage_index,intent=intent,intent_hash=literature.manifest_hash(intent)))
        if intent['version']=='scene-resume-paused-v2':
            origin.status,origin.error,origin.due,origin.lease='cancelled',None,0,0
            jobs.log(db,origin)
        db.flush()
    except (ValueError,TypeError,KeyError,AttributeError) as exc:
        db.rollback()
        raise HTTPException(409,'Не подтверждены зависимости возобновления') from exc
    db.commit()
    return jobs.show(current,True)
