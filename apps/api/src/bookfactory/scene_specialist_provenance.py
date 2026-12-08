"""Experimental specialist dependencies; never authorizes publication."""
import os
from sqlalchemy import select
from . import literature, scene_initial_provenance, scene_pipeline_intent, scene_stage_evidence, scene_writer_provenance

ENABLED=os.getenv('BOOKFACTORY_SCENE_SPECIALIST_PIPELINE_ENABLED','false').strip().casefold()=='true'


def specialist_sequence(routing):
    from . import lqe_specialists

    if not isinstance(routing, dict) or not routing.get('specialists') or not isinstance(routing.get('bindings'), dict):
        return None
    passes = lqe_specialists.passes(routing['bindings'])
    sequence = [*scene_initial_provenance.SEQUENCE[:4], *passes, *scene_initial_provenance.SEQUENCE[4:]]
    return sequence if passes and routing.get('sequence') == sequence else None


def guarded_sequence(routing, source):
    sequence = specialist_sequence(routing)
    if (not sequence or not isinstance(source, dict) or source.get('branch_id') is not None
        or not isinstance(source.get('text'), str) or not source['text'].strip()
        or routing.get('scene_pipeline') != scene_pipeline_intent.METHOD
        or routing.get('local_checkpoint_method') != 'scene-local-checkpoint-v1'
        or routing.get('specialist_guard_method') != 'specialist-source-fence-v1'
        or any(routing.get(key) is not None for key in ('batch_draft', 'provisional_base', 'scene_branch_pipeline'))
        or not scene_pipeline_intent.non_google_routes(routing)):
        return None
    return sequence


def current_evidence(db, run):
    """Prove the untouched remainder of an existing-text specialist route."""
    from . import inplace_resume, jobs, providers, scene_pipeline_preflight, specialist_source_guard
    from .campaigns import Campaign

    sequence = guarded_sequence(run.routing, run.source)
    stage = run.stage
    if (not sequence or run.kind != 'write' or run.status not in {'paused_user', 'queued'} or run.error is not None
        or type(stage) is not int or not 1<=stage<len(sequence) or type(run.fence) is not int or run.fence<0
        or not isinstance(run.steps, list) or len(run.steps)!=stage
        or any(not isinstance(step, dict) or step.get('role')!=sequence[index] or step.get('stage_index')!=index
               or step.get('status')!='succeeded' or step.get('error') is not None for index, step in enumerate(run.steps))
        or not scene_pipeline_preflight.checkpoint_matches(db, run, run.steps[0])
        or db.scalar(select(Campaign.id).where(Campaign.job_id==run.id).limit(1))
        or not specialist_source_guard.lock(db, run.project_id)
        or not providers.try_lock_model_configuration(db) or not inplace_resume._routing_current(db, run)
        or jobs.current_run_source(db, run)!=run.source):
        return False

    starts = db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
        scene_stage_evidence.SceneStageEvidence.run_id==run.id, scene_stage_evidence.SceneStageEvidence.kind=='start')).all()
    expected = set(enumerate(sequence[1:stage], 1))
    actual = []
    for row in starts:
        if (row.project_id!=run.project_id or not isinstance(row.data, dict)
            or type(row.data.get('stage_index')) is not int or type(row.fence) is not int or not 0<row.fence<=run.fence):
            return False
        actual.append((row.data['stage_index'], row.data.get('role')))
    if len(actual)!=len(expected) or set(actual)!=expected:
        return False
    return valid_predecessors(db, run, run.fence+1, require_current=True, require_guard=True)


def _require_completed_guard(db, bundle):
    from . import specialist_source_guard

    bundle['source_fence_history'] = specialist_source_guard.archive_snapshot(db, bundle)
    specialist_source_guard.verify_archive(bundle)
    guard = bundle['source_fence_history']
    if not guard or guard['status'] != 'completed' or guard['release'] is not None:
        raise ValueError('Исход этапа специалиста не подтверждён')


def valid_predecessors(db,run,fence,*,require_current,require_guard=False):
    """Verify initial human scene, core receipts and every earlier specialist."""
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage
    try:
        sequence=specialist_sequence(run.routing); stage=run.stage
        expert_end=len(sequence)-2 if sequence else 0
        if (not ENABLED or not scene_stage_evidence.ENABLED or not scene_writer_provenance.ENABLED
            or run.kind!='write' or not sequence or type(stage) is not int or not 1<=stage<=expert_end+1
            or not isinstance(run.steps,list) or len(run.steps) not in {stage,stage+1}
            or (len(run.steps)==stage+1 and (run.status not in {'running','pause_requested'}
                or not isinstance(run.steps[-1],dict) or run.steps[-1].get('stage_index')!=stage))
            or not scene_initial_provenance.valid(db,run,min(stage,4),fence,require_current=require_current,specialist_core=True)):
            return False
        if stage<4: return True
        revision=db.get(literature.Revision,run.source.get('scene_revision_id'))
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        portable=capture_intent(db,intent,run,revision)
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        scene=db.get(literature.Scene,run.scene_id)
        core=[]
        for index in (1,2,3):
            matches=[row for row in rows if row.kind in {'extract_result','review_result'} and isinstance(row.data,dict)
                     and row.data.get('record')==run.steps[index]]
            if len(matches)!=1: return False
            core.append(matches[0].fence)
        if core!=sorted(core) or len(set(core))!=len(core): return False
        prior_fence=core[-1]
        for index in range(4,min(stage,expert_end)):
            record=run.steps[index]
            results=[row for row in rows if row.kind=='special_result' and isinstance(row.data,dict)
                     and row.data.get('record')==record]
            if len(results)!=1: return False
            result=results[0]; group=[row for row in rows if row.fence==result.fence]
            starts=[row for row in group if row.kind=='start']; receipts=[row for row in group if row.kind=='receipt']
            if (not isinstance(record,dict) or record.get('role')!=sequence[index] or record.get('stage_index')!=index
                or record.get('status')!='succeeded' or len(starts)!=1 or len(receipts)!=1
                or starts[0].data.get('stage_index')!=index or starts[0].data.get('role')!=sequence[index]
                or starts[0].data.get('predecessor_snapshot')!=run.steps[:index]
                or not scene_writer_provenance.provider_receipt(receipts[0].data.get('response'))
                or not prior_fence<result.fence<fence): return False
            accepted_id=starts[0].data.get('accepted_revision_id')
            if require_current and (not scene or accepted_id!=scene.accepted_revision_id): return False
            accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
            bundle=capture_stage(group,portable,revision,accepted_revision=accepted)
            if require_guard: _require_completed_guard(db,bundle)
            prior_fence=result.fence
        if stage==expert_end+1:
            record=run.steps[expert_end]
            results=[row for row in rows if row.kind=='quality_result' and isinstance(row.data,dict)
                     and row.data.get('method')=='scene-quality-result-v1' and row.data.get('record')==record]
            if len(results)!=1: return False
            result=results[0]; group=[row for row in rows if row.fence==result.fence]
            starts=[row for row in group if row.kind=='start']; receipts=[row for row in group if row.kind=='receipt']
            if (not isinstance(record,dict) or record.get('role')!='quality' or record.get('stage_index')!=expert_end
                or record.get('status')!='succeeded' or len(starts)!=1 or len(receipts)!=1
                or starts[0].data.get('stage_index')!=expert_end or starts[0].data.get('role')!='quality'
                or starts[0].data.get('predecessor_snapshot')!=run.steps[:expert_end]
                or not scene_writer_provenance.provider_receipt(receipts[0].data.get('response'))
                or not prior_fence<result.fence<fence): return False
            accepted_id=starts[0].data.get('accepted_revision_id')
            if require_current and (not scene or accepted_id!=scene.accepted_revision_id): return False
            accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
            bundle=capture_stage(group,portable,revision,accepted_revision=accepted)
            if require_guard: _require_completed_guard(db,bundle)
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False
