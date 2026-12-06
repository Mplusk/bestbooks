"""Dependent review-stage intent; execution remains closed until ZIP support."""
import os
from sqlalchemy import select

from . import literature, stage_checkpoints, review_reuse
from .archive_evidence import check_sensitive
from .jobs import Run

# Require both protocols explicitly. Keep this disabled until the worker,
# portable provenance and PostgreSQL checks have passed in the deployment.
ENABLED = (stage_checkpoints.REVIEW_CHECKPOINTS_AVAILABLE
           and os.getenv('BOOKFACTORY_REVIEW_REUSE_CHAIN_ENABLED','false').strip().casefold() == 'true')


def _value(db, run, parent, plan):
    from .portable_stage_checkpoint import build
    old = db.get(Run, parent.origin_run_id) if parent else None
    checkpoint = db.scalar(select(stage_checkpoints.StageCheckpoint).where(
        stage_checkpoints.StageCheckpoint.project_id == run.project_id,
        stage_checkpoints.StageCheckpoint.run_id == parent.origin_run_id,
        stage_checkpoints.StageCheckpoint.stage_index == 2)) if parent else None
    dispatch = db.get(stage_checkpoints.StageAttemptDispatch, checkpoint.commitment.get('dispatch_id')) if checkpoint and isinstance(checkpoint.commitment,dict) else None
    validation = db.get(literature.Validation, checkpoint.commitment.get('validation_id')) if checkpoint and isinstance(checkpoint.commitment,dict) else None
    p = plan.plan if plan else None
    parent_plan = db.get(stage_checkpoints.StageAttemptPlan, parent.plan_id) if parent else None
    parent_checkpoint = db.scalar(select(stage_checkpoints.StageCheckpoint).where(
        stage_checkpoints.StageCheckpoint.project_id == run.project_id,
        stage_checkpoints.StageCheckpoint.run_id == parent.origin_run_id,
        stage_checkpoints.StageCheckpoint.stage_index == 1)) if parent else None
    if (not parent or not old or not checkpoint or not dispatch or not validation or not isinstance(p,dict)
        or not parent_plan or not parent_checkpoint or not isinstance(parent_checkpoint.commitment,dict)
        or not review_reuse.valid_intent(db,run) or not review_reuse.non_google_routes(run.routing)
        or parent.project_id != run.project_id or parent.run_id != run.id or parent.stage_index != 1
        or not isinstance(parent.intent,dict) or parent.intent.get('target_stage') != 2
        or plan.project_id != run.project_id or plan.run_id != old.id or plan.stage_index != 2
        or p.get('role') != 'style_reviewer' or p.get('stage_index') != 2
        or p.get('source_snapshot') != run.source
        or p.get('routing_snapshot') != {k:v for k,v in run.routing.items() if k != 'review_reuse'}
        or not isinstance(old.steps,list) or len(old.steps) < 2 or p.get('predecessor_snapshot') != old.steps[:2]
        or parent_checkpoint.commitment.get('plan_id') != parent_plan.id
        or parent_checkpoint.commitment.get('record_hash') != literature.manifest_hash(old.steps[1])
        or (checkpoint.commitment or {}).get('plan_id') != plan.id
        or not isinstance(parent_plan.plan,dict)
        or parent_plan.plan.get('source_snapshot') != run.source):
        raise ValueError('Не подтверждён контекст этапа стиля')
    build(old,plan,dispatch,checkpoint,validation)
    parent_dispatch = db.get(stage_checkpoints.StageAttemptDispatch,parent_checkpoint.commitment.get('dispatch_id'))
    parent_validation = db.get(literature.Validation,parent_checkpoint.commitment.get('validation_id'))
    if not parent_dispatch or not parent_validation:
        raise ValueError('Не найдены доказательства проверки связности')
    build(old,parent_plan,parent_dispatch,parent_checkpoint,parent_validation)
    if not review_reuse.origin_identity(old,'continuity_reviewer',old.steps[1]):
        raise ValueError('Не подтверждена исходная проверка связности')
    records = [s for s in old.steps if isinstance(s,dict) and s.get('stage_index') == 2
               and s.get('role') == 'style_reviewer' and literature.manifest_hash(s) == checkpoint.commitment.get('record_hash')]
    if len(records) != 1 or not review_reuse.origin_identity(old,'style_reviewer',records[0]):
        raise ValueError('Не подтверждены модель и результат проверки стиля')
    return {'method':'review-reuse-chain-intent-v1','project_id':run.project_id,'run_id':run.id,
            'origin_run_id':old.id,'stage_index':2,'parent_intent_id':parent.id,'parent_intent_hash':parent.intent_hash,
            'plan_id':plan.id,'plan_hash':plan.plan_hash,'checkpoint_id':checkpoint.id,
            'checkpoint_hash':checkpoint.commitment_hash,'source_hash':literature.manifest_hash(run.source),
            'routing_hash':literature.manifest_hash(run.routing)}


def attach(db,run,plan):
    if not ENABLED:
        raise ValueError('Повтор проверки стиля пока недоступен')
    parent = db.scalar(select(stage_checkpoints.StageReuseIntent).where(stage_checkpoints.StageReuseIntent.run_id == run.id))
    value = _value(db,run,parent,plan)
    check_sensitive(value)
    row = stage_checkpoints.StageReuseChainIntent(project_id=run.project_id,run_id=run.id,
        parent_intent_id=parent.id,plan_id=plan.id,stage_index=2,intent=value,intent_hash=literature.manifest_hash(value))
    db.add(row); db.flush()
    return row


def valid(db,run):
    try:
        row = db.scalar(select(stage_checkpoints.StageReuseChainIntent).where(
            stage_checkpoints.StageReuseChainIntent.run_id == run.id,stage_checkpoints.StageReuseChainIntent.stage_index == 2))
        parent = db.get(stage_checkpoints.StageReuseIntent,row.parent_intent_id) if row else None
        plan = db.get(stage_checkpoints.StageAttemptPlan,row.plan_id) if row else None
        return bool(row and row.project_id == run.project_id and row.run_id == run.id and row.stage_index == 2
                    and row.intent == _value(db,run,parent,plan) and row.intent_hash == literature.manifest_hash(row.intent))
    except (AttributeError,KeyError,TypeError,ValueError):
        return False
