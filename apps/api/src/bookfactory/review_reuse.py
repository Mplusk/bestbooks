"""Guarded continuity reviewer reuse with verifiable materialised effects."""
import hashlib
import json
import copy
from types import SimpleNamespace

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import select
from . import literature, stage_checkpoints
from .jobs import Run
from .db import get_db

router = APIRouter(tags=['review-reuse'])
# The same explicit opt-in controls both checkpoint creation and reuse. No
# automatic fallback sends a new paid request when reuse fails.
REVIEW_REUSE_ENABLED = stage_checkpoints.REVIEW_CHECKPOINTS_AVAILABLE


def origin_identity(run, role, record):
    """Use the production identity guard before allocating a reuse Run."""
    from .jobs import quality_identity_overlap
    identity = literature.scene_step_identity(run, role, record)
    if not identity:
        return None
    try:
        binding = run.routing['bindings'][role]
        index = record.get('fallback_index')
        if index is not None:
            binding = binding['fallbacks'][index]
        expected = binding.get('resolved_model') or binding.get('model')
        if not quality_identity_overlap({'model':expected}, {'model':identity.get('actual_model')}):
            return None
        return identity
    except (AttributeError,KeyError,TypeError,IndexError):
        return None


def _intent_value(run, marker):
    basic = {'origin_run_id','plan_id','stage_index'}
    if (not isinstance(marker,dict) or set(marker) not in (basic,basic | {'target_stage'})
        or ('target_stage' in marker and marker['target_stage'] != 2)
        or not isinstance(run.request_key,str) or not run.request_key or not isinstance(run.body_hash,str)
        or run.retry_of != marker['origin_run_id'] or type(marker['stage_index']) is not int):
        raise ValueError('Некорректное намерение повторной проверки')
    try:
        routing = json.loads(json.dumps(run.routing,allow_nan=False))
    except (ValueError,TypeError) as exc:
        raise ValueError('Некорректный снимок назначений') from exc
    return {'method':'review-reuse-intent-v1','project_id':run.project_id,'run_id':run.id,
            'origin_run_id':marker['origin_run_id'],'plan_id':marker['plan_id'],'stage_index':marker['stage_index'],
            **({'target_stage':2} if marker.get('target_stage') == 2 else {}),
            'body_hash':run.body_hash,'key_sha256':hashlib.sha256(run.request_key.encode()).hexdigest(),
            'source_hash':literature.manifest_hash(run.source),'routing_hash':literature.manifest_hash(routing)}


def create_intent(db, run, marker):
    value = _intent_value(run,marker)
    row = stage_checkpoints.StageReuseIntent(id=literature.uid(),project_id=run.project_id,run_id=run.id,
        origin_run_id=marker['origin_run_id'],plan_id=marker['plan_id'],stage_index=marker['stage_index'],
        intent=value,intent_hash=literature.manifest_hash(value))
    db.add(row); db.flush()
    return row


def valid_intent(db, run):
    try:
        row = db.scalar(select(stage_checkpoints.StageReuseIntent).where(stage_checkpoints.StageReuseIntent.run_id == run.id))
        marker = run.routing.get('review_reuse') if isinstance(run.routing,dict) else None
        plan = db.get(stage_checkpoints.StageAttemptPlan,row.plan_id) if row else None
        return bool(row and plan and plan.project_id == run.project_id and plan.run_id == row.origin_run_id
                    and plan.stage_index == row.stage_index and row.project_id == run.project_id and isinstance(row.intent,dict)
                    and row.origin_run_id == marker.get('origin_run_id') and row.plan_id == marker.get('plan_id')
                    and row.stage_index == marker.get('stage_index') and row.intent == _intent_value(run,marker)
                    and row.intent_hash == literature.manifest_hash(row.intent))
    except (AttributeError,KeyError,TypeError,ValueError):
        return False


def valid_existing_lookup(db, run, origin_id, stage_index):
    """Authenticate a read-only idempotency lookup without relying on the old checkpoint."""
    try:
        row = db.scalar(select(stage_checkpoints.StageReuseIntent).where(stage_checkpoints.StageReuseIntent.run_id == run.id))
        marker = run.routing.get('review_reuse') if isinstance(run.routing,dict) else None
        chain = db.scalar(select(stage_checkpoints.StageReuseChainIntent).where(
            stage_checkpoints.StageReuseChainIntent.run_id == run.id,
            stage_checkpoints.StageReuseChainIntent.stage_index == 2))
        chain_ok = (stage_index == 1 and not chain and isinstance(marker,dict) and 'target_stage' not in marker) or bool(
            stage_index == 2 and row and chain and isinstance(marker,dict) and marker.get('target_stage') == 2 and chain.project_id == run.project_id
            and chain.parent_intent_id == row.id and isinstance(chain.intent,dict)
            and chain.intent.get('project_id') == run.project_id and chain.intent.get('run_id') == run.id
            and chain.intent.get('stage_index') == 2 and chain.intent.get('plan_id') == chain.plan_id
            and chain.intent.get('source_hash') == literature.manifest_hash(run.source)
            and chain.intent.get('routing_hash') == literature.manifest_hash(run.routing)
            and chain.intent.get('origin_run_id') == origin_id
            and chain.intent.get('parent_intent_id') == row.id and chain.intent.get('parent_intent_hash') == row.intent_hash
            and chain.intent_hash == literature.manifest_hash(chain.intent))
        return bool(row and chain_ok and row.project_id == run.project_id and row.run_id == run.id
                    and row.origin_run_id == origin_id and row.stage_index == 1
                    and row.plan_id == marker.get('plan_id') and marker.get('origin_run_id') == origin_id
                    and marker.get('stage_index') == 1 and run.retry_of == origin_id
                    and row.intent == _intent_value(run,marker) and row.intent_hash == literature.manifest_hash(row.intent))
    except (AttributeError,KeyError,TypeError,ValueError):
        return False


def safe_initial_resume(db, run):
    """Only a disabled-before-first-attempt run may resume without new delivery."""
    from . import jobs
    try:
        marker = run.routing.get('review_reuse') if isinstance(run.routing,dict) else None
        project = db.get(literature.Project,run.project_id)
        chain = db.scalar(select(stage_checkpoints.StageReuseChainIntent).where(
            stage_checkpoints.StageReuseChainIntent.run_id == run.id))
        if isinstance(marker,dict) and marker.get('target_stage') == 2:
            from . import review_reuse_chain
            chain_ok = bool(chain and review_reuse_chain.ENABLED and review_reuse_chain.valid(db,run))
        else:
            chain_ok = not chain
        permitted_error = (run.error == 'Повторная проверка недоступна или назначена модель Google'
                           or (isinstance(marker,dict) and marker.get('target_stage') == 2
                               and run.error == 'Не подтверждены зависимости повторной проверки стиля'))
        return bool(REVIEW_REUSE_ENABLED and stage_checkpoints.REVIEW_CHECKPOINTS_AVAILABLE
            and run.kind == 'review' and run.status == 'paused_review'
            and permitted_error
            and run.fence == 0 and run.stage == 1 and isinstance(marker,dict)
            and marker.get('stage_index') == 1 and valid_intent(db,run) and chain_ok
            and project and project.status == 'active' and non_google_routes(run.routing)
            and isinstance(run.steps,list) and len(run.steps) == 1
            and jobs.valid_reused_extraction(db,run,run.steps[0])
            and jobs.current_run_source(db,run) == run.source
            and not db.scalar(select(stage_checkpoints.StageAttemptPlan.id).where(stage_checkpoints.StageAttemptPlan.run_id == run.id))
            and not db.scalar(select(stage_checkpoints.StageAttemptDispatch.id).where(stage_checkpoints.StageAttemptDispatch.run_id == run.id))
            and not db.scalar(select(stage_checkpoints.StageReuseDecision.id).where(stage_checkpoints.StageReuseDecision.run_id == run.id)))
    except (AttributeError,KeyError,TypeError,ValueError,HTTPException):
        return False


def non_google_routes(routing):
    """All potentially executed stages and every fallback must be non-Google."""
    if not isinstance(routing,dict) or not isinstance(routing.get('sequence'),list) or not isinstance(routing.get('bindings'),dict):
        return False
    allowed = {'openai','deepseek','gigachat','ollama'}
    for role in routing['sequence']:
        binding = routing['bindings'].get(role)
        if not isinstance(binding,dict) or not isinstance(binding.get('fallbacks',[]),list):
            return False
        for choice in [binding,*binding.get('fallbacks',[])]:
            if not isinstance(choice,dict) or not isinstance(choice.get('provider'),str) or choice['provider'].casefold() not in allowed:
                return False
    return True


@router.post('/jobs/{run_id}/resume-review-from/{stage_index}', status_code=202)
def resume_review(run_id: str, stage_index: int, idempotency_key: str = Header(min_length=1, max_length=128), db=Depends(get_db)):
    return _resume_review(run_id, stage_index, idempotency_key, db)


def _resume_review(run_id, stage_index, idempotency_key, db, *, commit=True, external_body_hash=None):
    from . import jobs
    old = db.get(Run, run_id)
    if not old:
        raise HTTPException(404, 'Задание не найдено')
    if not isinstance(old.source,dict) or not old.source.get('scene_revision_id'):
        raise HTTPException(409, 'Не подтверждена исходная версия')
    identity_body=jobs.TaskInput(project_id=old.project_id, scene_id=old.scene_id, kind='review',
        instructions=old.instructions, reuse_extraction_run_id=old.id,
        reuse_expected_revision_id=old.source['scene_revision_id'])
    expected_body_hash=external_body_hash or hashlib.sha256(identity_body.model_dump_json(exclude_none=True).encode()).hexdigest()
    existing_run = db.scalar(select(Run).where(Run.project_id == old.project_id, Run.request_key == idempotency_key))
    if existing_run:
        if existing_run.body_hash!=expected_body_hash or not valid_existing_lookup(db,existing_run,run_id,stage_index):
            raise HTTPException(409, 'Ключ запроса уже связан с другой задачей')
        return jobs.show(existing_run, True)
    if not REVIEW_REUSE_ENABLED:
        raise HTTPException(409, 'Повторное использование проверяющего пока недоступно')
    # Serialise different keys for one project before acquiring any Run lock.
    # Other paths may lock Run first, so that second lock must not wait.
    literature.project(db, old.project_id, writable=True)
    old = db.scalar(select(Run).where(Run.id == run_id).with_for_update(skip_locked=True)
                    .execution_options(populate_existing=True))
    if not old:
        raise HTTPException(409, 'Исходная задача изменяется; повторите запрос')
    from . import review_reuse_chain
    if stage_index == 2 and not review_reuse_chain.ENABLED:
        raise HTTPException(409, 'Повтор проверки стиля пока недоступен')
    if (old.kind != 'review' or old.status != 'succeeded' or old.error is not None
        or not isinstance(old.source,dict) or old.source.get('branch_id') or stage_index not in {1,2}):
        raise HTTPException(409, 'Доступна только повторная проверка основной ветки с завершённым извлечением')
    cp = db.scalar(select(stage_checkpoints.StageCheckpoint).where(
        stage_checkpoints.StageCheckpoint.project_id == old.project_id,
        stage_checkpoints.StageCheckpoint.run_id == old.id,
        stage_checkpoints.StageCheckpoint.stage_index == 1))
    if not cp or not isinstance(cp.commitment,dict):
        raise HTTPException(409, 'Не найдена контрольная точка проверяющего')
    plan = db.get(stage_checkpoints.StageAttemptPlan, cp.commitment.get('plan_id'))
    if (not plan or plan.run_id != old.id or plan.project_id != old.project_id or plan.stage_index != 1
        or not isinstance(plan.plan,dict) or plan.plan.get('role') != 'continuity_reviewer'):
        raise HTTPException(409, 'Неподдерживаемый этап проверки')
    # Do not persist an immutable intent for corrupted or incomplete evidence.
    # list_checkpoints verifies the plan, dispatch, record, and Validation.
    checked = stage_checkpoints.list_checkpoints(old.id, db)
    if not any(item.get('stage_index') == 1 and item.get('role') == 'continuity_reviewer'
               for item in checked.get('checkpoints', [])):
        raise HTTPException(409, 'Контрольная точка проверяющего повреждена')
    # The checkpoint's linked Validation must still be a faithful rendering of
    # the exact output, not merely a row with matching IDs.
    from .portable_stage_checkpoint import build as build_stage_evidence
    dispatch = db.get(stage_checkpoints.StageAttemptDispatch, cp.commitment.get('dispatch_id'))
    validation = db.get(literature.Validation, cp.commitment.get('validation_id'))
    try:
        if not dispatch or not validation:
            raise ValueError('Неполная история проверки')
        build_stage_evidence(old,plan,dispatch,cp,validation)
        records = [step for step in old.steps if isinstance(step,dict)
                   and step.get('stage_index') == 1 and step.get('role') == 'continuity_reviewer'
                   and literature.manifest_hash(step) == cp.commitment.get('record_hash')]
        if len(records) != 1 or not origin_identity(old, 'continuity_reviewer', records[0]):
            raise ValueError('Исходная модель или транспорт не подтверждены')
    except (ValueError,TypeError,KeyError,AttributeError) as exc:
        raise HTTPException(409, 'Не подтверждён исходный отчёт проверяющего') from exc
    body = jobs.TaskInput(project_id=old.project_id, scene_id=old.scene_id, kind='review',
        instructions=old.instructions, reuse_extraction_run_id=old.id,
        reuse_expected_revision_id=old.source.get('scene_revision_id'))
    marker = {'origin_run_id':old.id, 'plan_id':plan.id, 'stage_index':1,
              **({'target_stage':2} if stage_index == 2 else {})}
    body_hash = expected_body_hash
    existing_run = db.scalar(select(Run).where(Run.project_id == old.project_id, Run.request_key == idempotency_key))
    if existing_run:
        if (existing_run.body_hash != body_hash or existing_run.retry_of != old.id
            or not isinstance(existing_run.routing,dict) or existing_run.routing.get('review_reuse') != marker
            or not valid_existing_lookup(db,existing_run,old.id,stage_index)):
            raise HTTPException(409, 'Ключ запроса уже связан с другой задачей')
        return jobs.show(existing_run, True)
    if db.scalar(select(stage_checkpoints.StageReuseIntent.id).where(
        stage_checkpoints.StageReuseIntent.project_id == old.project_id,
        stage_checkpoints.StageReuseIntent.origin_run_id == old.id,
        stage_checkpoints.StageReuseIntent.plan_id == plan.id,
        stage_checkpoints.StageReuseIntent.stage_index == 1).limit(1)):
        raise HTTPException(409, 'Повтор этой проверки уже создан; откройте исходную задачу')
    other_runs = db.scalars(select(Run).where(Run.project_id == old.project_id,
                                              Run.scene_id == old.scene_id, Run.retry_of == old.id)).all()
    for other in other_runs:
        if isinstance(other.routing,dict) and other.routing.get('review_reuse') == marker:
            raise HTTPException(409, 'Повтор этой проверки уже создан; откройте задачу ' + other.id)
    current = jobs.start(db, body, key=idempotency_key, retry_of=old.id, commit=False)
    if external_body_hash is not None:
        # Pin the caller's opt-in request before the immutable reuse intent is written.
        current.body_hash=external_body_hash
    if not non_google_routes(current.routing):
        raise HTTPException(409, 'Для повторной проверки назначьте только модели без Google, включая резервные')
    existing = current.routing.get('review_reuse') if isinstance(current.routing,dict) else None
    if existing is not None and existing != marker:
        raise HTTPException(409, 'Ключ запроса уже связан с другой контрольной точкой')
    # SQL JSON columns normalise tuples and dictionary keys when persisted.
    # Compare exactly the JSON value that will be stored, not Python-only
    # tuple/list differences in the freshly constructed object.
    try:
        persisted_routing = json.loads(json.dumps({k:v for k,v in current.routing.items() if k != 'review_reuse'}, allow_nan=False))
    except (TypeError, ValueError):
        raise HTTPException(409, 'Некорректный снимок назначений') from None
    if (current.retry_of != old.id or current.stage != 1 or current.source != plan.plan.get('source_snapshot')
        or persisted_routing != plan.plan.get('routing_snapshot')):
        raise HTTPException(409, 'Исходный контекст или назначения изменились')
    # Store the same JSON-normalised value that was compared above; otherwise
    # freshly created Python tuples can differ from a persisted snapshot.
    current.routing = {**persisted_routing, 'review_reuse':marker}
    create_intent(db,current,marker)
    if stage_index == 2:
        style_checkpoint = db.scalar(select(stage_checkpoints.StageCheckpoint).where(
            stage_checkpoints.StageCheckpoint.project_id == old.project_id,
            stage_checkpoints.StageCheckpoint.run_id == old.id,stage_checkpoints.StageCheckpoint.stage_index == 2))
        style_plan = db.get(stage_checkpoints.StageAttemptPlan,style_checkpoint.commitment.get('plan_id')) if style_checkpoint and isinstance(style_checkpoint.commitment,dict) else None
        try:
            if not style_plan:
                raise ValueError('Не найдена контрольная точка стиля')
            review_reuse_chain.attach(db,current,style_plan)
        except (ValueError,TypeError,KeyError,AttributeError) as exc:
            raise HTTPException(409, 'Не подтверждены зависимости проверки стиля') from exc
    if commit:
        db.commit()
    return jobs.show(current, True)


def _verified_predecessor(db, current, old, plan):
    """Verify extractor and, for a style candidate, the reused continuity review."""
    from .jobs import valid_reused_extraction
    previous = plan.get('predecessor_snapshot')
    expected_count = 2 if plan.get('role') == 'style_reviewer' else 1
    if (not isinstance(previous, list) or len(previous) != expected_count
        or len(current.steps) != expected_count or not isinstance(old.steps,list)
        or old.steps[:expected_count] != previous):
        return False
    original, copied = previous[0], current.steps[0]
    if (not isinstance(original, dict) or not isinstance(copied, dict)
        or original.get('role') != 'extractor' or original.get('status') != 'succeeded'
        or copied.get('role') != 'extractor' or copied.get('status') != 'reused'
        or copied.get('origin_run_id') != old.id):
        return False
    normalized = {k:v for k,v in copied.items() if k not in {'origin_run_id', 'reused_for_manifest_hash'}}
    normalized['status'] = 'succeeded'
    if normalized != original or not valid_reused_extraction(db, current, copied):
        return False
    if expected_count == 1:
        return True
    original_review, copied_review = previous[1], current.steps[1]
    return bool(isinstance(original_review,dict) and isinstance(copied_review,dict)
                and original_review.get('role') == copied_review.get('role') == 'continuity_reviewer'
                and original_review.get('status') == 'succeeded' and copied_review.get('status') == 'reused'
                and copied_review.get('origin_run_id') == old.id
                and copied_review.get('origin_record_hash') == literature.manifest_hash(original_review)
                and valid_materialized(db,current,'continuity_reviewer',copied_review))


def verified_candidate(db, current, plan_id, role, binding, payload, prompt, schema):
    """Return the original record only for exact, independently verifiable inputs.

    This function does not create a Validation, mutate a Run, or authorize a
    caller to mark a reused stage as a new provider response.
    """
    hashes = {'request_hash':hashlib.sha256(payload.encode()).hexdigest(),
              'prompt_hash':hashlib.sha256(prompt.encode()).hexdigest(),
              'schema_hash':hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest() if schema else None}
    return _candidate_for_hashes(db, current, plan_id, role, binding, hashes, True)


def _candidate_for_hashes(db, current, plan_id, role, binding, hashes, require_builder):
    plan = db.get(stage_checkpoints.StageAttemptPlan, plan_id)
    if not plan or not isinstance(plan.plan, dict):
        return None
    p = plan.plan
    old = db.get(Run, plan.run_id)
    project = db.get(literature.Project, current.project_id)
    routing = {k:v for k,v in current.routing.items() if k != 'review_reuse'} if isinstance(current.routing,dict) else None
    marker = current.routing.get('review_reuse') if isinstance(current.routing,dict) else None
    marker_ok = bool(old and isinstance(marker,dict) and marker.get('origin_run_id') == old.id
                     and marker.get('plan_id') == plan.id and marker.get('stage_index') == plan.stage_index
                     and set(marker) in ({'origin_run_id','plan_id','stage_index'},
                                         {'origin_run_id','plan_id','stage_index','target_stage'}))
    if marker_ok and marker.get('target_stage') == 2:
        from . import review_reuse_chain
        marker_ok = review_reuse_chain.valid(db,current)
    if role == 'style_reviewer' and plan.stage_index == 2:
        from . import review_reuse_chain
        chain = db.scalar(select(stage_checkpoints.StageReuseChainIntent).where(
            stage_checkpoints.StageReuseChainIntent.run_id == current.id,
            stage_checkpoints.StageReuseChainIntent.stage_index == 2))
        marker_ok = bool(chain and chain.plan_id == plan.id and review_reuse_chain.valid(db,current))
    if (not old or not project or project.status != 'active' or old.id == current.id or old.kind != 'review' or current.kind != 'review'
        or old.project_id != current.project_id or old.scene_id != current.scene_id
        or plan.project_id != current.project_id or old.status not in {'succeeded', 'paused_review'} or old.error is not None
        or not marker_ok
        or current.status != 'running' or current.stage != plan.stage_index
        or not isinstance(old.steps, list) or not isinstance(current.steps, list)
        or any(not isinstance(s, dict) or s.get('error') == 'unknown_remote_outcome'
               or s.get('status') in {'failed', 'deferred', 'unknown_remote_outcome', 'invalid_quote', 'checkpoint_invalid'} for s in old.steps)
        or p.get('role') != role or role not in {'continuity_reviewer', 'style_reviewer'}
        or (require_builder and p.get('request_builder_sha256') != stage_checkpoints.review_request_contract_hash())
        or p.get('source_snapshot') != current.source or p.get('routing_snapshot') != routing
        or p.get('source_manifest_hash') != literature.manifest_hash(current.source)
        or p.get('routing_hash') != literature.manifest_hash(routing)
        or p.get('binding_hash') != literature.manifest_hash(binding)
        or binding.get('provider') not in {'ollama', 'deepseek', 'openai', 'gigachat'}
        or any(p.get(key) != value for key, value in hashes.items())):
        return None
    if not _verified_predecessor(db, current, old, p):
        return None
    # Compare a content key built independently from this attempt's inputs.
    # Provenance metadata on the reused extractor is validated above, then
    # normalised to the original successful predecessor for input hashing.
    # _verified_predecessor has already checked each materialised dependency
    # against this exact original prefix, including its reuse provenance.
    previous = [literature.manifest_hash(step) for step in old.steps[:len(current.steps)]]
    actual_plan = {**p, 'project_id':current.project_id, 'scene_id':current.scene_id,
                   'revision_id':current.source.get('scene_revision_id'), 'stage_index':current.stage,
                   'role':role, 'source_manifest_hash':literature.manifest_hash(current.source),
                   'routing_hash':literature.manifest_hash(routing), 'binding_hash':literature.manifest_hash(binding),
                   'predecessor_hashes':previous, **hashes}
    try:
        if stage_checkpoints.review_content_key(p) != stage_checkpoints.review_content_key(actual_plan):
            return None
        from .scene_checkpoint_key import review_input_hash
        if review_input_hash(p) != review_input_hash(actual_plan):
            return None
    except (ValueError,TypeError):
        return None
    dispatches = db.scalars(select(stage_checkpoints.StageAttemptDispatch).where(
        stage_checkpoints.StageAttemptDispatch.project_id == current.project_id,
        stage_checkpoints.StageAttemptDispatch.run_id == old.id)).all()
    if any(not any(step.get('attempt_fence') == dispatch.fence for step in old.steps) for dispatch in dispatches):
        return None
    checkpoint = db.scalar(select(stage_checkpoints.StageCheckpoint).where(
        stage_checkpoints.StageCheckpoint.project_id == current.project_id,
        stage_checkpoints.StageCheckpoint.run_id == old.id,
        stage_checkpoints.StageCheckpoint.stage_index == plan.stage_index))
    if not checkpoint or not isinstance(checkpoint.commitment, dict) or checkpoint.commitment.get('plan_id') != plan.id:
        return None
    try:
        # This checks immutable plan, dispatch, output, exact record and its
        # materialized Validation. It does not interpret archived evidence.
        stage_checkpoints.list_checkpoints(old.id, db)
    except Exception:
        return None
    records = [s for s in old.steps if isinstance(s, dict) and s.get('stage_index') == plan.stage_index
               and s.get('role') == role and s.get('status') == 'succeeded'
               and literature.manifest_hash(s) == checkpoint.commitment.get('record_hash')]
    if len(records) != 1 or not literature.scene_step_identity(old, role, records[0]):
        return None
    from .jobs import quality_identity_overlap
    expected_model = binding.get('resolved_model') or binding.get('model')
    if not quality_identity_overlap({'model':expected_model}, {'model':records[0].get('actual_model')}):
        return None
    return {'origin_run_id':old.id, 'origin_plan_id':plan.id, 'origin_checkpoint_id':checkpoint.id,
            'origin_record_hash':checkpoint.commitment['record_hash'], 'record':records[0]}


def materialize(db, current, plan_id, role, binding, payload, prompt, schema, fence):
    """Prepare reused output and fresh Validation in the caller's transaction.

    The worker holds the run lock and appends the returned record in the same
    transaction; the HTTP route only schedules the guarded attempt.
    """
    plan = db.get(stage_checkpoints.StageAttemptPlan, plan_id)
    # Caller holds the current Run and project. A busy origin must not create
    # a lock cycle with another transaction; fail closed instead of waiting.
    origin = db.scalar(select(Run).where(Run.id == plan.run_id).with_for_update(skip_locked=True)
                       .execution_options(populate_existing=True)) if plan else None
    if not origin:
        raise ValueError('Исходная проверка изменяется или недоступна')
    candidate = verified_candidate(db, current, plan_id, role, binding, payload, prompt, schema)
    if not candidate or current.fence != fence or not valid_intent(db,current):
        raise ValueError('Не подтверждено повторное использование проверки')
    old = candidate['record']
    old_validation = db.get(literature.Validation, old.get('validation_id'))
    if (not old_validation or old_validation.project_id != current.project_id
        or old_validation.scene_id != current.scene_id or old_validation.revision_id != current.source.get('scene_revision_id')):
        raise ValueError('Не подтверждён исходный отчёт')
    new_validation_id = literature.save_ai_review(db, current.project_id, current.scene_id,
        current.source['scene_revision_id'], role, old['output'], current.source.get('branch_id'))
    new_validation = db.get(literature.Validation, new_validation_id)
    if (not new_validation or new_validation.status != old_validation.status
        or new_validation.coverage != old_validation.coverage or new_validation.issues != old_validation.issues):
        raise ValueError('Исходный и восстановленный отчёты отличаются')
    decision_id = literature.uid()
    record = {**copy.deepcopy(old), 'status':'reused', 'validation_id':new_validation_id,
              'origin_run_id':candidate['origin_run_id'], 'origin_plan_id':plan_id,
              'origin_checkpoint_id':candidate['origin_checkpoint_id'],
              'origin_record_hash':candidate['origin_record_hash'], 'reuse_decision_id':decision_id, 'reuse_fence':fence}
    decision = {'method':'review-reuse-v1', 'project_id':current.project_id, 'run_id':current.id,
                'stage_index':current.stage, 'role':role, 'fence':fence,
                'origin_run_id':candidate['origin_run_id'], 'origin_plan_id':plan_id,
                'origin_checkpoint_id':candidate['origin_checkpoint_id'], 'origin_record_hash':candidate['origin_record_hash'],
                'source_hash':literature.manifest_hash(current.source), 'routing_hash':literature.manifest_hash(current.routing),
                'predecessor_hashes':[literature.manifest_hash(x) for x in current.steps],
                'record_hash':literature.manifest_hash(record), 'validation_id':new_validation_id}
    db.add(stage_checkpoints.StageReuseDecision(id=decision_id,project_id=current.project_id,run_id=current.id,
        stage_index=current.stage,decision=decision,decision_hash=literature.manifest_hash(decision)))
    db.flush()
    return record


def valid_materialized(db, run, role, record):
    """Re-verify origin and materialized side effects without a provider call."""
    try:
        if not valid_intent(db,run): return False
        row = db.get(stage_checkpoints.StageReuseDecision, record.get('reuse_decision_id'))
        if not row or not isinstance(row.decision, dict): return False
        d = row.decision
        if (row.project_id != run.project_id or row.run_id != run.id or row.stage_index != record.get('stage_index')
            or literature.manifest_hash(d) != row.decision_hash or d.get('method') != 'review-reuse-v1'
            or d.get('run_id') != run.id or d.get('project_id') != run.project_id or d.get('role') != role
            or d.get('stage_index') != row.stage_index or d.get('record_hash') != literature.manifest_hash(record)
            or type(d.get('fence')) is not int or d.get('fence') != record.get('reuse_fence')
            or type(run.fence) is not int or run.fence < d['fence']
            or d.get('source_hash') != literature.manifest_hash(run.source) or d.get('routing_hash') != literature.manifest_hash(run.routing)):
            return False
        indices = [i for i, step in enumerate(run.steps) if isinstance(step,dict) and step.get('reuse_decision_id') == row.id]
        if len(indices) != 1 or d.get('predecessor_hashes') != [literature.manifest_hash(x) for x in run.steps[:indices[0]]]: return False
        plan = db.get(stage_checkpoints.StageAttemptPlan, d.get('origin_plan_id'))
        if not plan or not isinstance(plan.plan,dict): return False
        p = plan.plan
        proxy = SimpleNamespace(id=run.id,project_id=run.project_id,scene_id=run.scene_id,kind=run.kind,
            status='running',stage=row.stage_index,source=run.source,routing=run.routing,steps=run.steps[:indices[0]],instructions=run.instructions,
            request_key=run.request_key,body_hash=run.body_hash,retry_of=run.retry_of,fence=run.fence)
        primary = run.routing.get('bindings',{}).get(role,{})
        index = record.get('fallback_index')
        binding = primary if index is None else primary.get('fallbacks',[])[index]
        hashes = {key:p.get(key) for key in ('request_hash','prompt_hash','schema_hash')}
        candidate = _candidate_for_hashes(db,proxy,plan.id,role,binding,hashes,False)
        if not candidate or any(d.get(key) != candidate.get(key) for key in ('origin_run_id','origin_plan_id','origin_checkpoint_id','origin_record_hash')): return False
        original = candidate['record']
        expected = {**copy.deepcopy(original), 'status':'reused', 'validation_id':d.get('validation_id'),
                    'origin_run_id':d['origin_run_id'], 'origin_plan_id':d['origin_plan_id'],
                    'origin_checkpoint_id':d['origin_checkpoint_id'], 'origin_record_hash':d['origin_record_hash'],
                    'reuse_decision_id':row.id, 'reuse_fence':d['fence']}
        if record != expected: return False
        old_v, new_v = db.get(literature.Validation,original.get('validation_id')), db.get(literature.Validation,d.get('validation_id'))
        return bool(old_v and new_v and new_v.project_id == run.project_id and new_v.scene_id == run.scene_id
                    and new_v.revision_id == run.source.get('scene_revision_id') and new_v.status == old_v.status
                    and new_v.coverage == old_v.coverage and new_v.issues == old_v.issues)
    except (AttributeError, KeyError, TypeError, ValueError, IndexError):
        return False


def reviewer_identity(db, run, role, record):
    """Return the origin's actual model only after complete reuse validation."""
    if not valid_materialized(db, run, role, record):
        return None
    origin = db.get(Run, record['origin_run_id'])
    if not origin or not isinstance(origin.steps, list):
        return None
    matches = [step for step in origin.steps if isinstance(step,dict)
               and literature.manifest_hash(step) == record.get('origin_record_hash')]
    return literature.scene_step_identity(origin, role, matches[0]) if len(matches) == 1 else None
