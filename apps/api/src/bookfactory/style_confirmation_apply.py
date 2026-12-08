"""Apply an independently confirmed style candidate under the original fence.

Disabled until the full chain is enabled. Restored archive history is never a
task and cannot be used here. Every check and the resulting write share one
transaction; callers must roll back on every exception.
"""
import copy
from sqlalchemy import select
from . import jobs, literature, scene_pipeline_intent, scene_stage_evidence
from . import style_confirmation_journal as journal, style_confirmation_runner as runner
from . import style_confirmation_worker as worker


def _bundle(db,task,revision):
    from .portable_style_confirmation import capture
    rows=db.scalars(select(journal.StyleConfirmationEvidence).where(
        journal.StyleConfirmationEvidence.task_id==task.id)).all()
    release=db.scalar(select(journal.StyleConfirmationRelease).where(
        journal.StyleConfirmationRelease.task_id==task.id))
    value=capture(task,rows,release,revision)
    by_kind={row['kind']:row['data'] for row in value['entries']}
    if (value['status']!='succeeded' or release is not None
        or by_kind.get('raw',{}).get('transport')!='provider'
        or by_kind.get('result',{}).get('assessment')!='CONSISTENT'):
        raise ValueError('Независимое подтверждение не допускает продолжение')
    return value


def confirmed_current(db,run,result,*,completing_guard_id=None):
    """Recheck live journal, exact source and current route at every use."""
    from . import inplace_resume, specialist_source_guard
    from .branches import Branch, BranchHead
    try:
        if (not journal.ENABLED or not runner.ENABLED or not journal.installed(db)
            or not isinstance(result,dict) or result.get('method')!='scene-style-confirmed-result-v2'
            or not isinstance(result.get('confirmation'),dict)
            or not specialist_source_guard.lock(db,run.project_id,completing_fence_id=completing_guard_id)):
            return False
        saved=result['confirmation']
        task=db.scalar(select(journal.StyleConfirmationTask).where(
            journal.StyleConfirmationTask.id==saved.get('id')).with_for_update(skip_locked=True)
            .execution_options(populate_existing=True))
        scene=db.get(literature.Scene,run.scene_id)
        revision=db.get(literature.Revision,run.source.get('scene_revision_id'))
        branch_id=run.source.get('branch_id')
        branch=db.scalar(select(Branch).where(Branch.project_id==run.project_id,
            Branch.id==branch_id if branch_id else Branch.is_main.is_(True)))
        head=db.get(BranchHead,(branch.id,run.scene_id)) if branch else None
        if branch_id:
            from . import scene_branch_contract
            intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
            scope_ok=bool(intent and scene_branch_contract.current(db,run,intent.intent.get('branch_ancestry'),completing_fence_id=completing_guard_id))
        else:
            scope_ok=bool(scene and revision and scene.revision_id==revision.id
                          and head and head.accepted_revision_id==scene.accepted_revision_id)
        if (not task or task.project_id!=run.project_id or task.run_id!=run.id or task.scene_id!=run.scene_id
            or not scene or not head or not revision or not scope_ok or head.draft_revision_id!=revision.id
            or task.input.get('accepted_revision_id')!=head.accepted_revision_id
            or task.input.get('source')!=run.source or jobs.current_run_source(db,run)!=run.source
            or not inplace_resume._routing_current(db,run)
            or not specialist_source_guard.current_binding(db,task.input.get('binding'),task.input.get('route_role'))):
            return False
        return _bundle(db,task,revision)==saved
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def _resume_waiting_campaign(db, run):
    """Rejoin only the campaign waiting for this exact confirmed style step."""
    from fastapi import HTTPException
    from .campaigns import Campaign, _STYLE_CONFIRMATION_WAIT, _require_campaign_run_route

    # Apply already holds Run. A campaign dispatcher locks Campaign first, so
    # never wait for that row in the opposite order; roll back this apply and
    # let the dispatcher retry the already saved confirmation locally.
    ids = db.scalars(select(Campaign.id).where(Campaign.job_id == run.id,
        Campaign.project_id == run.project_id, Campaign.status == 'paused_review',
        Campaign.reason == _STYLE_CONFIRMATION_WAIT)).all()
    if not ids:
        return
    if len(ids) != 1:
        raise ValueError('Подтверждение связано с несколькими кампаниями')
    campaign = db.scalar(select(Campaign).where(Campaign.id == ids[0])
        .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if not campaign:
        raise ValueError('Кампания изменяется; применение подтверждения будет повторено')
    if campaign.status != 'paused_review' or campaign.reason != _STYLE_CONFIRMATION_WAIT:
        return
    snapshot = campaign.config_snapshot if isinstance(campaign.config_snapshot, dict) else {}
    cursor = campaign.cursor
    mode, policy = snapshot.get('campaign_workflow_mode'), snapshot.get('scene_pipeline_policy')
    scope_supported = ((campaign.branch_id is not None and policy == 'guarded_branch'
                        and mode in {'guided', 'semi_auto', 'batch_draft'})
                       or (campaign.branch_id is None and policy == 'guarded_main' and mode == 'guided'))
    if (campaign.project_id != run.project_id or campaign.job_id != run.id
        or campaign.kind != 'write' or run.kind != 'write'
        or not scope_supported or not isinstance(run.source, dict)
        or run.source.get('branch_id') != campaign.branch_id
        or not isinstance(campaign.scene_ids, list) or type(cursor) is not int
        or cursor < 0 or cursor >= len(campaign.scene_ids) or run.scene_id != campaign.scene_ids[cursor]
        or run.request_key != f'campaign:{campaign.id}:{cursor}'):
        raise ValueError('Не подтверждены границы связанной кампании')
    try:
        _require_campaign_run_route(campaign, run)
    except (HTTPException, KeyError, TypeError, AttributeError) as exc:
        raise ValueError('Не подтверждён маршрут связанной кампании') from exc
    campaign.status, campaign.reason = 'running', None


def apply(db,task_id):
    if not journal.ENABLED or not runner.ENABLED:
        raise ValueError('Подтверждение стиля отключено')
    task,run=worker._lock(db,task_id,states=('succeeded',))
    if not scene_stage_evidence.archive_receipt_lock(db,run.project_id,wait=False):
        raise ValueError('История занята экспортом')
    revision=db.get(literature.Revision,run.source.get('scene_revision_id'))
    confirmation=_bundle(db,task,revision)
    candidate=scene_stage_evidence._checked_row(db,run.id,run.fence,'style_candidate')
    plan=scene_stage_evidence._checked_row(db,run.id,run.fence,'plan')
    receipt=scene_stage_evidence._checked_row(db,run.id,run.fence,'receipt')
    original=candidate.data.get('record')
    if (not isinstance(original,dict) or not run.steps or run.steps[-1]!=original
        or confirmation['input']['challenge'].get('candidate_id')!=candidate.id
        or confirmation['input']['challenge'].get('candidate_hash')!=candidate.data_hash
        or db.scalar(select(scene_stage_evidence.SceneStageEvidence.id).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id,
            scene_stage_evidence.SceneStageEvidence.fence==run.fence,
            scene_stage_evidence.SceneStageEvidence.kind=='review_result'))):
        raise ValueError('Кандидат стиля изменён или уже применён')
    validation_id=literature.save_ai_review(db,run.project_id,run.scene_id,revision.id,
                                            'style_reviewer',original['output'],run.source.get('branch_id'))
    record={**copy.deepcopy(original),'status':'succeeded','validation_id':validation_id}
    validation=db.get(literature.Validation,validation_id)
    snapshot={key:getattr(validation,key) for key in ('id','project_id','scene_id','revision_id','status','coverage','issues')}
    scene_stage_evidence.verify_style_result(plan.data,receipt.data['response'],record,snapshot,revision)
    scene_stage_evidence._append(db,run.project_id,run.id,run.fence,'review_result',{
        'method':'scene-style-confirmed-result-v2','plan_id':plan.id,'plan_hash':plan.data_hash,
        'receipt_id':receipt.id,'receipt_hash':receipt.data_hash,'record':record,
        'validation':snapshot,'confirmation':confirmation})
    run.steps=[*run.steps[:-1],record]
    run.stage+=1
    run.status,run.error,run.lease,run.due='queued',None,0,0
    jobs.log(db,run)
    db.flush()
    # Rebuild the portable predecessor chain before committing the transition.
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import (capture,capture_extractor_after_writer,
        capture_continuity_after_writer,capture_style_after_writer)
    intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
    rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
    def one(kind,method=None):
        found=[row for row in rows if row.kind==kind and (method is None or row.data.get('method')==method)]
        if len(found)!=1: raise ValueError('Неполная цепочка подтверждения стиля')
        return found[0]
    writer=one('transition'); extractor=one('extract_result'); continuity=one('review_result','scene-continuity-result-v1')
    groups=lambda fence:[row for row in rows if row.fence==fence]
    initial=db.get(literature.Revision,intent.intent['initial_source']['scene_revision_id'])
    accepted_id=confirmation['input']['accepted_revision_id']
    accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
    frozen=capture_intent(db,intent,run,initial)
    w=capture(groups(writer.fence),frozen,initial,revision,accepted_revision=accepted)
    x=capture_extractor_after_writer(groups(extractor.fence),frozen,revision,w,initial,accepted)
    c=capture_continuity_after_writer(groups(continuity.fence),frozen,revision,x,w,initial,accepted)
    capture_style_after_writer(groups(run.fence),frozen,revision,c,x,w,initial,accepted)
    _resume_waiting_campaign(db, run)
    return validation_id
