"""Conservative verification of candidate reviewer evidence; no execution path yet."""
import hashlib
import json
import copy
from types import SimpleNamespace

from sqlalchemy import select
from . import literature, stage_checkpoints
from .jobs import Run


def _verified_predecessor(db, current, old, plan):
    """For now support only one extractor, independently verified as reused."""
    from .jobs import valid_reused_extraction
    previous = plan.get('predecessor_snapshot')
    if not isinstance(previous, list) or len(previous) != 1 or len(current.steps) != 1:
        return False
    original, copied = previous[0], current.steps[0]
    if (not isinstance(original, dict) or not isinstance(copied, dict)
        or original.get('role') != 'extractor' or original.get('status') != 'succeeded'
        or copied.get('role') != 'extractor' or copied.get('status') != 'reused'
        or copied.get('origin_run_id') != old.id or old.steps[:1] != previous):
        return False
    normalized = {k:v for k,v in copied.items() if k not in {'origin_run_id', 'reused_for_manifest_hash'}}
    normalized['status'] = 'succeeded'
    return normalized == original and valid_reused_extraction(db, current, copied)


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
    if (not old or not project or project.status != 'active' or old.id == current.id or old.kind != 'review' or current.kind != 'review'
        or old.project_id != current.project_id or old.scene_id != current.scene_id
        or plan.project_id != current.project_id or old.status not in {'succeeded', 'paused_review'} or old.error is not None
        or current.status != 'running' or current.stage != plan.stage_index
        or not isinstance(old.steps, list) or not isinstance(current.steps, list)
        or any(not isinstance(s, dict) or s.get('error') == 'unknown_remote_outcome'
               or s.get('status') in {'failed', 'deferred', 'unknown_remote_outcome', 'invalid_quote', 'checkpoint_invalid'} for s in old.steps)
        or p.get('role') != role or role not in {'continuity_reviewer', 'style_reviewer'}
        or (require_builder and p.get('request_builder_sha256') != stage_checkpoints.review_request_contract_hash())
        or p.get('source_snapshot') != current.source or p.get('routing_snapshot') != current.routing
        or p.get('source_manifest_hash') != literature.manifest_hash(current.source)
        or p.get('routing_hash') != literature.manifest_hash(current.routing)
        or p.get('binding_hash') != literature.manifest_hash(binding)
        or binding.get('provider') not in {'ollama', 'deepseek', 'openai', 'gigachat'}
        or any(p.get(key) != value for key, value in hashes.items())):
        return None
    if not _verified_predecessor(db, current, old, p):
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
    return {'origin_run_id':old.id, 'origin_plan_id':plan.id, 'origin_checkpoint_id':checkpoint.id,
            'origin_record_hash':checkpoint.commitment['record_hash'], 'record':records[0]}


def materialize(db, current, plan_id, role, binding, payload, prompt, schema, fence):
    """Prepare reused output and fresh Validation in the caller's transaction.

    This function is not connected to a worker or HTTP route.  The caller
    must hold the run lock and append the returned record in this transaction.
    """
    candidate = verified_candidate(db, current, plan_id, role, binding, payload, prompt, schema)
    if not candidate or current.fence != fence:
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
            status='running',stage=row.stage_index,source=run.source,routing=run.routing,steps=run.steps[:indices[0]],instructions=run.instructions)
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
