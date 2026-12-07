"""Bounded same-run resume of a proven writer on an unchanged child branch.

This path never resumes a campaign, rewrites canon, or treats archive data as
executable. The existing worker rechecks its immutable decision before dispatch.
"""
import copy
import json
from sqlalchemy import select
from fastapi import HTTPException
from . import literature, lqe_specialists, scene_pipeline_intent

SEQUENCE = ['writer', 'scene_local_preflight', 'extractor', 'continuity_reviewer',
            'style_reviewer', 'quality', 'quality_verifier']


def specialist_sequence(route):
    bindings = route.get('bindings')
    if not isinstance(bindings, dict) or not route.get('specialists') or route.get('batch_draft'):
        return None
    passes = lqe_specialists.passes(bindings)
    sequence = [*SEQUENCE[:-2], *passes, *SEQUENCE[-2:]]
    from . import branch_observations
    if passes and (lqe_specialists.terminal(bindings) == 'literary_critic' or branch_observations.valid(route)) and route.get('sequence') == sequence:
        return sequence
    return None


def current_evidence(db, run, *, reconstruct=True):
    from . import (jobs, providers, scene_branch_contract, scene_pipeline_preflight,
                   scene_review_provenance, scene_stage_evidence, scene_writer_provenance,
                   scene_branch_specialist_provenance, specialist_source_guard, inplace_resume, writer_resume)
    from .campaigns import Campaign
    try:
        route=run.routing
        expert_sequence = specialist_sequence(route) if isinstance(route, dict) else None
        sequence = expert_sequence or SEQUENCE
        from . import branch_final_stage
        terminal=(isinstance(route,dict) and route.get('branch_defer_final_method')==branch_final_stage.METHOD
                  and branch_final_stage.ENABLED and sequence==SEQUENCE and run.stage==len(sequence))
        if (not isinstance(run.source,dict) or not run.source.get('branch_id')
            or not isinstance(route,dict) or route.get('sequence')!=sequence
            or run.kind!='write' or type(run.stage) is not int or not (1<=run.stage<len(sequence) or terminal)
            or not isinstance(run.steps,list) or len(run.steps)!=run.stage or run.error is not None
            or any(not isinstance(step,dict) or step.get('role')!=sequence[i]
                   or step.get('stage_index')!=i or step.get('status')!='succeeded'
                   or step.get('error') is not None for i,step in enumerate(run.steps))
            or db.scalar(select(Campaign.id).where(Campaign.job_id==run.id).limit(1))
            or not scene_branch_contract.ENABLED or not scene_writer_provenance.ENABLED
            or not scene_stage_evidence.ENABLED or not specialist_source_guard.installed(db)
            or route.get('scene_pipeline')!=scene_pipeline_intent.METHOD
            or route.get('scene_branch_pipeline')!=scene_branch_contract.METHOD
            or route.get('branch_writer_guard_method')!=scene_branch_contract.WRITER_FENCE_METHOD
            or route.get('local_checkpoint_method')!='scene-local-checkpoint-v1'
            or not scene_pipeline_intent.non_google_routes(route)
            or not scene_pipeline_intent.valid(db,run) or jobs.current_run_source(db,run)!=run.source
            or not scene_writer_provenance.valid_single_writer_history(
                db,run,run.source,run.stage,run.fence+1,require_current=True)):
            return False
        if run.stage>=2:
            preflight=run.steps[1]
            revision=db.get(literature.Revision,run.source.get('scene_revision_id'))
            if (not scene_pipeline_preflight.checkpoint_matches(db,run,preflight)
                or not scene_pipeline_preflight.verify(preflight,run.source,run.project_id,run.scene_id,1,revision)):
                return False
        if run.stage>=3 and not scene_review_provenance.valid_extractor_predecessor(
            db,run,run.source,run.stage,run.fence+1,require_current=True): return False
        if run.stage>=4 and not scene_review_provenance.valid_continuity_predecessor(
            db,run,run.source,run.stage,run.fence+1,require_current=True): return False
        if expert_sequence:
            if not scene_branch_specialist_provenance.route_supported(db, run):
                return False
            if run.stage >= 5 and not scene_branch_specialist_provenance.valid_predecessors(
                db, run, run.fence + 1, require_current=True):
                return False
            starts = db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
                scene_stage_evidence.SceneStageEvidence.run_id == run.id,
                scene_stage_evidence.SceneStageEvidence.kind == 'start')).all()
            if any(not isinstance(row.data, dict) or type(row.data.get('stage_index')) is not int
                   or row.data['stage_index'] >= run.stage for row in starts):
                return False
            # Preserve the original writer route. Reconstructing as a new run
            # from an existing draft would omit the writer and its evidence.
            return bool(providers.try_lock_model_configuration(db) and inplace_resume._routing_current(db, run))
        if run.stage>=5 and not scene_review_provenance.valid_style_predecessor(
            db,run,run.source,run.stage,run.fence+1,require_current=True): return False
        if run.stage>=6 and not scene_review_provenance.valid_quality_predecessor(
            db,run,run.source,run.stage,run.fence+1,require_current=True): return False
        if terminal and not scene_review_provenance.valid_verifier_predecessor(
            db,run,run.source,run.stage,run.fence+1,require_current=True): return False
        if terminal:
            starts=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
                scene_stage_evidence.SceneStageEvidence.run_id==run.id,
                scene_stage_evidence.SceneStageEvidence.kind=='start')).all()
            expected={(i,role) for i,role in enumerate(sequence) if role!='scene_local_preflight'}
            actual=[(r.data.get('stage_index'),r.data.get('role')) for r in starts if isinstance(r.data,dict)]
            if len(actual)!=len(starts) or len(actual)!=len(expected) or set(actual)!=expected: return False
            guards=db.scalars(select(specialist_source_guard.SpecialistSourceFence).where(
                specialist_source_guard.SpecialistSourceFence.run_id==run.id)).all()
            if len(guards)!=len(starts) or {g.fence for g in guards}!={s.fence for s in starts}: return False
            for guard in guards:
                wire=db.scalar(select(scene_stage_evidence.SceneStageEvidence).where(
                    scene_stage_evidence.SceneStageEvidence.run_id==run.id,
                    scene_stage_evidence.SceneStageEvidence.fence==guard.fence,
                    scene_stage_evidence.SceneStageEvidence.kind=='wire'))
                if (guard.project_id!=run.project_id or guard.status!='completed' or not wire
                    or wire.id!=guard.wire_id or wire.data_hash!=guard.wire_hash
                    or not isinstance(wire.data,dict) or wire.data.get('source_fence',{}).get('id')!=guard.id
                    or db.scalar(select(specialist_source_guard.SpecialistSourceFenceRelease.id).where(
                        specialist_source_guard.SpecialistSourceFenceRelease.fence_id==guard.id))): return False
        if not providers.try_lock_model_configuration(db): return False
        if not reconstruct: return inplace_resume._routing_current(db,run)
        savepoint=db.begin_nested()
        try:
            body=jobs.TaskInput(project_id=run.project_id,scene_id=run.scene_id,kind='write',
                branch_id=run.source['branch_id'],instructions=run.instructions,
                scene_pipeline=scene_pipeline_intent.METHOD)
            scratch=jobs.start(db,body,key='inplace-branch-check-'+literature.uid(),retry_of=run.id,
                               commit=False,writer_resume_origin_id=run.id)
            rebuilt=copy.deepcopy(scratch.routing); source=copy.deepcopy(scratch.source)
        finally:
            savepoint.rollback()
        rebuilt=json.loads(json.dumps(rebuilt,ensure_ascii=False,allow_nan=False))
        fields=('bindings','configuration','preset','sources','software_version','version','local_checkpoint_method',
                'triage_method','extraction_span_method','fact_state_review_method','scene_branch_pipeline',
                'branch_writer_guard_method','specialist_guard_method')
        return bool(writer_resume.equivalent_source(run.source,source,writer_resume.author_identity(db,run))
                    and rebuilt.get('sequence')==SEQUENCE[1:]
                    and all(rebuilt.get(key)==route.get(key) for key in fields))
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError):
        return False
