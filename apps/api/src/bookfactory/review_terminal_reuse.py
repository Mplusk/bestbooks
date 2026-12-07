"""Immutable, evidence-backed reuse of a completed main-branch review.

No provider request is made or inferred by this module. The original run and
its receipts remain untouched; the continuation must rebuild its local final.
"""
import copy
import hashlib

from fastapi import HTTPException
from sqlalchemy import select, text

from . import literature

METHOD = 'scene-resume-final-terminal-v1'


def storage_installed(db):
    """Require the real PostgreSQL append-only resume-intent trigger."""
    if db.get_bind().dialect.name != 'postgresql': return False
    rows=db.execute(text('''SELECT p.proname,p.prosrc,p.proconfig,p.prosecdef,t.tgtype,t.tgargs
        FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
        JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid
        JOIN pg_catalog.pg_namespace pn ON pn.oid=p.pronamespace
        WHERE n.nspname=current_schema() AND pn.nspname=current_schema() AND c.relname='scene_resume_intents'
          AND t.tgname='scene_resume_intents_immutable' AND NOT t.tgisinternal AND t.tgenabled IN ('O','A')
          AND t.tgqual IS NULL AND p.pronargs=0''')).all()
    return bool(len(rows)==1 and rows[0][0]=='protect_scene_resume_intents'
        and rows[0][1].strip()=="BEGIN RAISE EXCEPTION 'Scene resume intent is immutable'; END;"
        and rows[0][2] is None and rows[0][3] is False and rows[0][4]==27 and bytes(rows[0][5])==b'')


def _known_history(db, current):
    """Recheck bounded same-revision delivery history before local finalization."""
    from . import auto_review_reuse, jobs
    from .campaigns import uncertain_campaign_run
    rows=db.scalars(select(jobs.Run).where(jobs.Run.project_id==current.project_id,
        jobs.Run.scene_id==current.scene_id,jobs.Run.kind.in_(('review','write')))
        .order_by(jobs.Run.created_at.desc(),jobs.Run.id.desc()).limit(201)).all()
    if len(rows)>200: return False
    relevant=[run for run in rows if isinstance(run.source,dict)
              and run.source.get('scene_revision_id')==current.source.get('scene_revision_id')
              and run.source.get('branch_id') is None]
    return (not any(run.status=='unknown_remote_outcome' or uncertain_campaign_run(run) for run in relevant)
            and not auto_review_reuse._unresolved_delivery(db,relevant))


def proof(db, origin, *, require_current_config=True):
    from . import (jobs, review_final_stage, review_v2_evidence, scene_pipeline_intent, scene_resume,
                   scene_pipeline_preflight, portable_scene_final_checkpoint)
    from .campaigns import Campaign
    try:
        if (origin.kind != 'review' or origin.status != 'succeeded' or origin.error is not None
            or not isinstance(origin.source, dict) or origin.source.get('branch_id') is not None
            or origin.routing.get('review_defer_final_method') != review_final_stage.METHOD
            or origin.stage != 4 or not isinstance(origin.steps, list) or len(origin.steps) != 5
            or not isinstance(origin.steps[4], dict) or origin.steps[4].get('role') != 'final_validate'
            or origin.steps[4].get('status') != 'PASS'
            or not isinstance(origin.steps[4].get('output'), dict)
            or origin.steps[4]['output'].get('status') != 'PASS'
            or db.scalar(select(Campaign.id).where(Campaign.job_id == origin.id).limit(1))):
            return None
        # Always reference the original protected style receipt, never build an
        # unbounded chain of terminal-only continuations pointing to each other.
        prior_link=db.scalar(select(scene_resume.SceneResumeIntent).where(scene_resume.SceneResumeIntent.run_id==origin.id))
        if prior_link and isinstance(prior_link.intent,dict) and prior_link.intent.get('version')==METHOD:
            return None
        style = review_v2_evidence.style(db, origin, require_current_config=require_current_config)
        if not style or jobs.current_run_source(db, origin) != origin.source:
            return None
        result = origin.steps[4]['output']
        revision = db.get(literature.Revision, origin.source.get('scene_revision_id'))
        validation = db.scalar(select(literature.Validation).where(literature.Validation.id == result.get('id'))
                               .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        intent = db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id == origin.id))
        points = db.scalars(select(scene_pipeline_preflight.SceneLocalCheckpoint).where(
            scene_pipeline_preflight.SceneLocalCheckpoint.run_id == origin.id,
            scene_pipeline_preflight.SceneLocalCheckpoint.stage_index == 4)).all()
        if len(points) != 1 or not scene_pipeline_intent.valid(db, origin, intent):
            return None
        portable_scene_final_checkpoint.capture(points[0], origin, intent, revision, validation)
        return {'style_result_id': style['review_result_id'], 'style_result_hash': style['review_result_hash'],
                'final_checkpoint_id': points[0].id, 'final_checkpoint_hash': points[0].record_hash}
    except (HTTPException, ValueError, TypeError, KeyError, AttributeError):
        return None


def build_link(db, origin, current, key):
    from . import inplace_resume, jobs, providers, review_final_stage, scene_pipeline_intent, scene_resume
    if (origin.id == current.id or current.retry_of != origin.id or origin.project_id != current.project_id
        or origin.scene_id != current.scene_id or current.kind != 'review' or current.stage != 4
        or current.steps != origin.steps[:4] or current.source != origin.source or current.routing != origin.routing
        or current.instructions != origin.instructions or current.routing.get('review_defer_final_method') != review_final_stage.METHOD
        or not storage_installed(db) or not scene_resume._v2_preflight_valid(db, current) or not scene_pipeline_intent.valid(db, current)
        or not providers.try_lock_model_configuration(db) or not inplace_resume._routing_current(db, current)
        or jobs.current_run_source(db, current) != current.source):
        raise ValueError('Terminal review continuation changed')
    evidence = proof(db, origin)
    if not evidence:
        raise ValueError('Terminal review evidence is not current')
    return {'version': METHOD, 'project_id': current.project_id, 'scene_id': current.scene_id,
            'origin_run_id': origin.id, 'run_id': current.id, 'target_stage': 4,
            'source_hash': literature.manifest_hash(current.source),
            'routing_hash': literature.manifest_hash(current.routing),
            'origin_steps_hash': literature.manifest_hash(origin.steps), 'body_hash': current.body_hash,
            'instructions_hash': hashlib.sha256(current.instructions.encode()).hexdigest(),
            'key_hash': hashlib.sha256(key.encode()).hexdigest(), 'prefix': copy.deepcopy(current.steps),
            **evidence}


def valid_link(db, current, row, origin, *, require_current_config=True):
    from . import inplace_resume, providers, review_final_stage, scene_pipeline_intent, scene_resume
    try:
        value = row.intent
        fields = {'version','project_id','scene_id','origin_run_id','run_id','target_stage','source_hash','routing_hash',
                  'origin_steps_hash','body_hash','instructions_hash','key_hash','prefix','style_result_id',
                  'style_result_hash','final_checkpoint_id','final_checkpoint_hash'}
        if (not isinstance(value, dict) or set(value) != fields or value['version'] != METHOD
            or literature.manifest_hash(value) != row.intent_hash or row.target_stage != 4 or value['target_stage'] != 4
            or origin.id == current.id or row.project_id != current.project_id or row.run_id != current.id or row.origin_run_id != origin.id
            or current.retry_of != origin.id or (value['project_id'],value['scene_id'],value['run_id'],value['origin_run_id']) !=
               (current.project_id,current.scene_id,current.id,origin.id)
            or origin.status != 'succeeded' or origin.error is not None or len(origin.steps) != 5
            or current.source != origin.source or current.routing != origin.routing or current.instructions != origin.instructions
            or current.routing.get('review_defer_final_method') != review_final_stage.METHOD
            or value['source_hash'] != literature.manifest_hash(current.source)
            or value['routing_hash'] != literature.manifest_hash(current.routing)
            or value['origin_steps_hash'] != literature.manifest_hash(origin.steps)
            or value['body_hash'] != current.body_hash or not isinstance(current.request_key, str)
            or value['instructions_hash'] != hashlib.sha256(current.instructions.encode()).hexdigest()
            or value['key_hash'] != hashlib.sha256(current.request_key.encode()).hexdigest()
            or not isinstance(current.steps, list) or value['prefix'] != origin.steps[:4]
            or current.steps[:4] != value['prefix'] or current.stage != 4
            or not scene_pipeline_intent.valid(db, current) or not scene_resume._v2_preflight_valid(db, current)
            or (require_current_config and (not storage_installed(db) or not _known_history(db,current)))):
            return False
        evidence = proof(db, origin, require_current_config=require_current_config)
        if not evidence or any(value[key] != item for key, item in evidence.items()):
            return False
        if require_current_config and (not providers.try_lock_model_configuration(db)
                                       or not inplace_resume._routing_current(db, current)):
            return False
        return True
    except (HTTPException, ValueError, TypeError, KeyError, AttributeError):
        return False
