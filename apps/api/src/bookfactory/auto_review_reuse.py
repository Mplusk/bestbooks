"""Opt-in matching review reuse, before any new extraction or model call.

Only main-branch review with explicit book/revision pins is supported.
All candidate execution and fresh Validation materialization remain in the
existing review reuse protocol; no checkpoint output is applied here.
"""
import hashlib

from fastapi import HTTPException
from sqlalchemy import select

from . import literature, review_reuse, stage_checkpoints
from .campaigns import uncertain_campaign_run


def _unresolved_delivery(db, runs):
    """Fail closed if a dispatched call lacks its recorded terminal effect."""
    from . import scene_stage_evidence
    by_id={run.id:run for run in runs}
    if not by_id: return False
    dispatches=db.scalars(select(stage_checkpoints.StageAttemptDispatch).where(
        stage_checkpoints.StageAttemptDispatch.run_id.in_(by_id)).limit(2001)).all()
    if len(dispatches)>2000: return True
    for dispatch in dispatches:
        run=by_id[dispatch.run_id]
        plan=db.get(stage_checkpoints.StageAttemptPlan,dispatch.plan_id)
        steps=[step for step in run.steps if isinstance(step,dict) and step.get('attempt_fence')==dispatch.fence]
        if (dispatch.project_id!=run.project_id or not isinstance(dispatch.dispatch,dict)
            or literature.manifest_hash(dispatch.dispatch)!=dispatch.dispatch_hash
            or not plan or plan.run_id!=run.id or plan.project_id!=run.project_id or plan.fence!=dispatch.fence
            or not isinstance(plan.plan,dict) or literature.manifest_hash(plan.plan)!=plan.plan_hash
            or dispatch.dispatch!={'method':'review-stage-dispatch-v1','plan_id':plan.id,'plan_hash':plan.plan_hash,
                'request_hash':plan.plan.get('request_hash'),'prompt_hash':plan.plan.get('prompt_hash'),
                'schema_hash':plan.plan.get('schema_hash')}
            or len(steps)!=1 or steps[0].get('status')!='succeeded'
            or steps[0].get('error') is not None or steps[0].get('role')!=plan.plan.get('role')
            or steps[0].get('stage_index')!=plan.stage_index
            or steps[0].get('source_hash')!=plan.plan.get('request_hash')):
            return True
    rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
        scene_stage_evidence.SceneStageEvidence.run_id.in_(by_id),
        scene_stage_evidence.SceneStageEvidence.kind.in_(('plan','dispatch','wire','receipt','transition','extract_result','review_result','quality_result')))
        .limit(4001)).all()
    if len(rows)>4000: return True
    groups={}
    for row in rows:
        if (row.project_id!=by_id[row.run_id].project_id or not isinstance(row.data,dict)
            or literature.manifest_hash(row.data)!=row.data_hash):
            return True
        group=groups.setdefault((row.run_id,row.fence),{})
        if row.kind in group: return True
        group[row.kind]=row
    for (run_id,_),group in groups.items():
        if 'wire' not in group: continue
        plan=group.get('plan'); dispatch=group.get('dispatch'); wire=group['wire']; receipt=group.get('receipt')
        role=plan.data.get('role') if plan else None
        result_kind={'writer':'transition','extractor':'extract_result','continuity_reviewer':'review_result',
                     'style_reviewer':'review_result','quality':'quality_result','quality_verifier':'quality_result'}.get(role)
        result=group.get(result_kind) if result_kind else None
        record=result.data.get('record') if result else None
        if role=='writer' and receipt and result:
            raw=receipt.data.get('response')
            matching=sum(isinstance(step,dict) and step.get('role')=='writer'
                and step.get('status')=='succeeded' and step.get('result_revision_id')==result.data.get('after_revision_id')
                and isinstance(raw,dict) and step.get('output')==raw.get('raw_response')
                for step in by_id[run_id].steps)
        else:
            matching=sum(step==record for step in by_id[run_id].steps) if isinstance(record,dict) else 0
        if (not plan or not dispatch or not receipt or not result
            or dispatch.data.get('plan_id')!=plan.id or dispatch.data.get('plan_hash')!=plan.data_hash
            or wire.data.get('plan_id')!=plan.id or wire.data.get('plan_hash')!=plan.data_hash
            or wire.data.get('dispatch_id')!=dispatch.id or wire.data.get('dispatch_hash')!=dispatch.data_hash
            or receipt.data.get('plan_id')!=plan.id or receipt.data.get('plan_hash')!=plan.data_hash
            or receipt.data.get('dispatch_id')!=dispatch.id or receipt.data.get('dispatch_hash')!=dispatch.data_hash
            or receipt.data.get('wire_id')!=wire.id or receipt.data.get('wire_hash')!=wire.data_hash
            or result.data.get('plan_id')!=plan.id or result.data.get('plan_hash')!=plan.data_hash
            or result.data.get('receipt_id')!=receipt.id or result.data.get('receipt_hash')!=receipt.data_hash
            or matching!=1):
            return True
    return False


def queue_auto_review(db, data, key):
    from . import jobs
    if (data.kind!='review' or not key or not data.scene_id or not data.expected_book_id
        or not data.expected_revision_id or data.branch_id is not None or data.instructions
        or data.comparison is not None or data.routing_override is not None
        or data.reuse_extraction_run_id is not None or data.reuse_expected_revision_id is not None
        or data.scene_pipeline not in (None,'local-preflight-v1') or data.review_cache not in {'reuse_only','reuse_or_fresh'}):
        raise HTTPException(422,'Автопоиск доступен для проверки основной ветки с книгой, версией и ключом запроса')
    body_hash=hashlib.sha256(data.model_dump_json(exclude_none=True).encode()).hexdigest()
    literature.project(db,data.project_id,writable=True)
    existing=db.scalar(select(jobs.Run).where(jobs.Run.project_id==data.project_id,jobs.Run.request_key==key))
    if existing is not None:
        marker=existing.routing.get('review_reuse') if isinstance(existing.routing,dict) else None
        guarded=bool(data.scene_pipeline)
        link_ok=False
        if guarded and existing.retry_of:
            from . import scene_resume
            row=db.scalar(select(scene_resume.SceneResumeIntent).where(scene_resume.SceneResumeIntent.run_id==existing.id))
            value=row.intent if row and isinstance(row.intent,dict) else {}
            link_ok=bool(row and row.project_id==data.project_id and value.get('scene_id')==data.scene_id
                and row.origin_run_id==existing.retry_of and (row.target_stage,value.get('version')) in
                    ((3,'scene-resume-continuity-v1'),(4,'scene-resume-final-terminal-v1'))
                and value.get('run_id')==existing.id
                and value.get('project_id')==data.project_id and value.get('origin_run_id')==existing.retry_of
                and value.get('target_stage')==row.target_stage and value.get('body_hash')==body_hash
                and value.get('key_hash')==hashlib.sha256(key.encode()).hexdigest()
                and literature.manifest_hash(value)==row.intent_hash)
        if (existing.body_hash!=body_hash or existing.scene_id!=data.scene_id or existing.kind!='review'
            or (marker is not None and (guarded or not existing.retry_of
                or not review_reuse.valid_existing_lookup(db,existing,existing.retry_of,1)))
            or (marker is None and existing.retry_of is not None and not link_ok)):
            raise HTTPException(409,'Ключ запроса уже связан с другой задачей')
        return jobs.show(existing,True)
    scene=literature.scene(db,data.project_id,data.scene_id)
    if scene.book_id!=data.expected_book_id or scene.revision_id!=data.expected_revision_id:
        raise HTTPException(409,'Книга или версия сцены изменилась')
    # Bounded scan. A truncated history cannot prove that fresh delivery is safe.
    history=db.scalars(select(jobs.Run).where(jobs.Run.project_id==data.project_id,
        jobs.Run.scene_id==data.scene_id,jobs.Run.kind.in_(('review','write'))).order_by(jobs.Run.created_at.desc(),jobs.Run.id.desc())
        .limit(201)).all()
    if len(history)>200: raise HTTPException(409,'История проверки слишком велика для безопасного автопоиска')
    relevant=[run for run in history if isinstance(run.source,dict)
              and run.source.get('scene_revision_id')==data.expected_revision_id
              and run.source.get('branch_id') is None]
    try:
        unsafe=(any(run.status=='unknown_remote_outcome' or uncertain_campaign_run(run) for run in relevant)
                or _unresolved_delivery(db,relevant))
    except (ValueError,TypeError,KeyError,AttributeError):
        unsafe=True
    # Even a reused continuity result eventually proceeds to a style call. A
    # hidden unknown in that review history must not be redelivered indirectly.
    if unsafe:
        raise HTTPException(409,'В истории проверки есть неизвестный исход или исчерпанный лимит попыток')
    if data.scene_pipeline:
        from . import scene_resume, review_v2_evidence, review_terminal_reuse
        if scene_resume.ENABLED:
            # Prefer a complete, immutable PASS. A failure is rolled back and
            # leaves the established continuity-to-style fallback available.
            for origin in relevant:
                if (origin.kind!='review' or origin.status!='succeeded' or origin.error is not None
                    or origin.instructions or not scene_resume._v2_review_route(origin.routing)):
                    continue
                try:
                    with db.begin_nested():
                        evidence=review_terminal_reuse.proof(db,origin)
                        if not evidence: continue
                        current=scene_resume._resume_guarded_terminal(db,origin,key,requested_data=data)
                        from . import scene_stage_evidence, scene_pipeline_intent, scene_checkpoint_key
                        plans=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
                            scene_stage_evidence.SceneStageEvidence.run_id==origin.id,
                            scene_stage_evidence.SceneStageEvidence.kind=='plan')).all()
                        plans=[row for row in plans if isinstance(row.data,dict)
                               and row.data.get('role')=='style_reviewer' and row.data.get('stage_index')==3]
                        old_intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
                            scene_pipeline_intent.ScenePipelineIntent.run_id==origin.id))
                        new_intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
                            scene_pipeline_intent.ScenePipelineIntent.run_id==current.id))
                        if (len(plans)!=1 or not old_intent or not new_intent
                            or literature.manifest_hash(plans[0].data)!=plans[0].data_hash
                            or plans[0].data.get('request_builder_sha256')!=stage_checkpoints.review_request_contract_hash()):
                            raise ValueError('Style request builder changed')
                        saved=plans[0].data
                        rebuilt={**saved,'run_id':current.id,'intent_id':new_intent.id,
                            'intent_hash':new_intent.intent_hash,'source':current.source,'routing':current.routing,
                            'predecessor_snapshot':current.steps[:3]}
                        if scene_checkpoint_key.scene_input_hash(saved,old_intent.intent)!=scene_checkpoint_key.scene_input_hash(rebuilt,new_intent.intent):
                            raise ValueError('Style input fingerprint changed')
                    db.commit()
                    return jobs.show(current,True)
                except (HTTPException,ValueError,TypeError,KeyError,AttributeError):
                    continue
            for origin in relevant:
                if (origin.kind!='review' or origin.status!='succeeded' or origin.error is not None
                    or origin.instructions or not scene_resume._v2_review_route(origin.routing)):
                    continue
                try:
                    with db.begin_nested():
                        proof=review_v2_evidence.continuity(db,origin)
                        output=proof['record'].get('output') if proof else None
                        if (not isinstance(output,dict) or output.get('findings')!=[]
                            or output.get('plan_compliance',{}).get('status')!='PASS'
                            or output.get('extraction_coverage',{}).get('status')!='PASS'):
                            continue
                        current=scene_resume._resume_guarded_continuity(db,origin,key,requested_data=data)
                        # Reconstruct the content-addressed protected input only after
                        # the resume verifier has checked source, route and effects.
                        from . import scene_stage_evidence, scene_pipeline_intent, scene_checkpoint_key
                        plans=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
                            scene_stage_evidence.SceneStageEvidence.run_id==origin.id,
                            scene_stage_evidence.SceneStageEvidence.fence==proof['fence'],
                            scene_stage_evidence.SceneStageEvidence.kind=='plan')).all()
                        old_intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
                            scene_pipeline_intent.ScenePipelineIntent.run_id==origin.id))
                        new_intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
                            scene_pipeline_intent.ScenePipelineIntent.run_id==current.id))
                        if (len(plans)!=1 or not old_intent or not new_intent
                            or literature.manifest_hash(plans[0].data)!=plans[0].data_hash
                            or plans[0].data.get('request_builder_sha256')!=stage_checkpoints.review_request_contract_hash()):
                            raise ValueError('Не подтверждён построитель входа')
                        saved=plans[0].data
                        reconstructed={**saved,'run_id':current.id,'intent_id':new_intent.id,
                            'intent_hash':new_intent.intent_hash,'source':current.source,'routing':current.routing,
                            'predecessor_snapshot':current.steps[:2]}
                        if scene_checkpoint_key.scene_input_hash(saved,old_intent.intent)!=scene_checkpoint_key.scene_input_hash(reconstructed,new_intent.intent):
                            raise ValueError('Отпечаток входа проверки изменился')
                    db.commit()
                    return jobs.show(current,True)
                except (HTTPException,ValueError,TypeError,KeyError,AttributeError):
                    continue
    elif review_reuse.REVIEW_REUSE_ENABLED and stage_checkpoints.REVIEW_CHECKPOINTS_AVAILABLE:
        for origin in relevant:
            if origin.kind!='review' or origin.status!='succeeded' or origin.error is not None or origin.instructions:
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
