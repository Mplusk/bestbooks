"""Opt-in matching review reuse, before any new extraction or model call.

Only legacy main-branch review with explicit book/revision pins is supported.
All candidate execution and fresh Validation materialization remain in the
existing review reuse protocol; no checkpoint output is applied here.
"""
import hashlib

from fastapi import HTTPException
from sqlalchemy import select

from . import literature, review_reuse, stage_checkpoints
from .campaigns import uncertain_campaign_run


def queue_auto_review(db, data, key):
    from . import jobs
    if (data.kind!='review' or not key or not data.scene_id or not data.expected_book_id
        or not data.expected_revision_id or data.branch_id is not None or data.instructions
        or data.comparison is not None or data.routing_override is not None
        or data.reuse_extraction_run_id is not None or data.reuse_expected_revision_id is not None
        or data.scene_pipeline is not None or data.review_cache not in {'reuse_only','reuse_or_fresh'}):
        raise HTTPException(422,'Автопоиск доступен для проверки основной ветки с книгой, версией и ключом запроса')
    body_hash=hashlib.sha256(data.model_dump_json(exclude_none=True).encode()).hexdigest()
    literature.project(db,data.project_id,writable=True)
    existing=db.scalar(select(jobs.Run).where(jobs.Run.project_id==data.project_id,jobs.Run.request_key==key))
    if existing is not None:
        marker=existing.routing.get('review_reuse') if isinstance(existing.routing,dict) else None
        if (existing.body_hash!=body_hash or existing.scene_id!=data.scene_id or existing.kind!='review'
            or (marker is not None and (not existing.retry_of
                or not review_reuse.valid_existing_lookup(db,existing,existing.retry_of,1)))
            or (marker is None and existing.retry_of is not None)):
            raise HTTPException(409,'Ключ запроса уже связан с другой задачей')
        return jobs.show(existing,True)
    scene=literature.scene(db,data.project_id,data.scene_id)
    if scene.book_id!=data.expected_book_id or scene.revision_id!=data.expected_revision_id:
        raise HTTPException(409,'Книга или версия сцены изменилась')
    # Bounded scan. A truncated history cannot prove that fresh delivery is safe.
    history=db.scalars(select(jobs.Run).where(jobs.Run.project_id==data.project_id,
        jobs.Run.scene_id==data.scene_id,jobs.Run.kind=='review').order_by(jobs.Run.created_at.desc(),jobs.Run.id.desc())
        .limit(201)).all()
    if len(history)>200: raise HTTPException(409,'История проверки слишком велика для безопасного автопоиска')
    relevant=[run for run in history if isinstance(run.source,dict)
              and run.source.get('scene_revision_id')==data.expected_revision_id
              and run.source.get('branch_id') is None]
    unsafe=any(run.status=='unknown_remote_outcome' or uncertain_campaign_run(run) for run in relevant)
    # Even a reused continuity result eventually proceeds to a style call. A
    # hidden unknown in that review history must not be redelivered indirectly.
    if unsafe:
        raise HTTPException(409,'В истории проверки есть неизвестный исход или исчерпанный лимит попыток')
    if review_reuse.REVIEW_REUSE_ENABLED and stage_checkpoints.REVIEW_CHECKPOINTS_AVAILABLE:
        for origin in relevant:
            if origin.status!='succeeded' or origin.error is not None or origin.instructions:
                continue
            try:
                checkpoints=stage_checkpoints.list_checkpoints(origin.id,db)
                candidate=next((x for x in checkpoints['checkpoints'] if x['stage_index']==1
                    and x['role']=='continuity_reviewer' and x['resume_candidate']
                    and stage_checkpoints._searchable_transport(x['transport'])),None)
                if candidate is None: continue
                with db.begin_nested():
                    result=review_reuse._resume_review(origin.id,1,key,db,commit=False,
                                                       external_body_hash=body_hash)
                db.commit()
                return result
            except (HTTPException,ValueError,TypeError,KeyError,AttributeError):
                # No provider call occurred. The nested transaction discards a
                # rejected candidate and any tentative run/intent atomically.
                continue
    if data.review_cache!='reuse_or_fresh':
        raise HTTPException(409,'Подходящий подтверждённый результат не найден; новая проверка не разрешена')
    try:
        fresh=jobs.start(db,data,key=key,commit=False)
        if not review_reuse.non_google_routes(fresh.routing):
            raise HTTPException(409,'Для проверки нужны модели без Google, включая резервные')
        db.commit()
    except Exception:
        db.rollback()
        raise
    return jobs.show(fresh,True)
