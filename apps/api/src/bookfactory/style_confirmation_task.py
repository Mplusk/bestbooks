"""Freeze a narrowly supported style-confirmation source; feature is disabled.

No route invokes this module yet. It does not update canon or acceptance.
Only a single generated main-branch draft with a fully verified writer/review
journal is supported. Existing prose, edits and restored records fail closed.
"""
import copy
from sqlalchemy import select
from . import literature, style_confirmation_contract as contract, style_confirmation_journal as journal
from . import style_confirmation_runner as runner


def frozen_inputs(db,run):
    from . import jobs, scene_pipeline_intent, scene_review_provenance, scene_stage_evidence, scene_writer_provenance
    from . import specialist_source_guard, inplace_resume, style_provisional
    from .archive_evidence import check_sensitive
    from .branches import Branch, BranchHead
    try:
        if (not journal.ENABLED or not runner.ENABLED or not scene_stage_evidence.ENABLED
            or not scene_writer_provenance.ENABLED or not journal.installed(db)
            or not run or run.kind!='write' or run.status!='paused_review'
            or run.error!='Ожидается независимое подтверждение проверки стиля'
            or not isinstance(run.routing,dict) or not isinstance(run.source,dict) or not isinstance(run.steps,list)
            or run.routing.get('provisional_base')
            or any(not isinstance(s,dict) or s.get('role')=='editor'
                   or s.get('status')=='unknown_remote_outcome' or s.get('error')=='unknown_remote_outcome' for s in run.steps)
            or not scene_pipeline_intent.valid(db,run) or not inplace_resume._routing_current(db,run)
            or jobs.current_run_source(db,run)!=run.source):
            raise ValueError('Unsupported or stale style source')
        scene=db.get(literature.Scene,run.scene_id)
        revision=db.get(literature.Revision,run.source.get('scene_revision_id'))
        branch_id=run.source.get('branch_id')
        branch=db.scalar(select(Branch).where(Branch.project_id==run.project_id,
            Branch.id==branch_id if branch_id else Branch.is_main.is_(True)))
        head=db.get(BranchHead,(branch.id,run.scene_id)) if branch else None
        accepted_id=head.accepted_revision_id if head else None
        if branch_id:
            from . import scene_branch_contract
            intent_row=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
            scope_ok=bool(intent_row and scene_branch_contract.current(db,run,intent_row.intent.get('branch_ancestry')))
        else:
            scope_ok=bool(scene and scene.revision_id==revision.id and scene.accepted_revision_id==accepted_id) if revision else False
        if (not scene or scene.project_id!=run.project_id or not revision or not head
            or head.draft_revision_id!=revision.id or not scope_ok):
            raise ValueError('Style scene head changed')
        rows={role:[s for s in run.steps if s.get('role')==role and s.get('status')==
                    ('provisional' if role=='style_reviewer' else 'succeeded')]
              for role in ('writer','extractor','style_reviewer')}
        if any(len(rows[role])!=1 for role in rows): raise ValueError('Ambiguous producer or verifier')
        style=rows['style_reviewer'][0]
        index=style.get('stage_index')
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        candidate=scene_stage_evidence._checked_row(db,run.id,run.fence,'style_candidate')
        plan_row=scene_stage_evidence._checked_row(db,run.id,run.fence,'plan')
        dispatch=scene_stage_evidence._checked_row(db,run.id,run.fence,'dispatch')
        receipt=scene_stage_evidence._checked_row(db,run.id,run.fence,'receipt')
        if (type(index) is not int or index!=run.stage or not intent
            or intent.intent.get('self_style_candidate_method')!='style-self-candidate-v1'
            or candidate.data.get('record')!=style or candidate.data.get('plan_id')!=plan_row.id
            or candidate.data.get('plan_hash')!=plan_row.data_hash or candidate.data.get('receipt_id')!=receipt.id
            or candidate.data.get('receipt_hash')!=receipt.data_hash
            or not scene_writer_provenance.provider_receipt(receipt.data.get('response'))
            or not scene_review_provenance.valid_continuity_predecessor(
                db,run,run.source,index,run.fence+1,require_current=True)):
            raise ValueError('Provisional style provenance is not confirmed')
        scene_stage_evidence._checked_origin(db,plan_row,dispatch)
        scene_stage_evidence.verify_style_candidate(plan_row.data,receipt.data['response'],style,revision)
        route_role,selected=style_provisional.verifier_route(run.routing)
        binding=copy.deepcopy(selected)
        if not isinstance(binding,dict) or not isinstance(route_role,str) or not specialist_source_guard.current_binding(db,binding,route_role):
            raise ValueError('Verifier route changed')
        producer_steps=[copy.deepcopy(rows[role][0]) for role in ('writer','extractor','style_reviewer')]
        challenge=contract.build_provisional_input(run.source,revision,style,candidate.id,candidate.data_hash)
        plan=runner.plan_for(challenge,binding,producer_steps)
        value={'method':'style-confirmation-task-v1','project_id':run.project_id,'scene_id':run.scene_id,
               'run_id':run.id,'run_fence':run.fence,'source':copy.deepcopy(run.source),
               'accepted_revision_id':accepted_id,'challenge':challenge,'producer_steps':producer_steps,
               'route_role':route_role,'binding':binding,'configuration':copy.deepcopy(run.routing.get('configuration')),
               'plan':plan}
        check_sensitive(value)
        return value
    except style_provisional.StyleRouteError:
        raise
    except (ValueError,TypeError,KeyError,AttributeError,IndexError) as exc:
        raise ValueError('Style source or independent reviewer could not be confirmed') from exc


def create(db,run):
    """Freeze under project, run, configuration and source locks."""
    from . import specialist_source_guard
    from .jobs import Run
    from .literature import manifest_hash, uid
    if not run or any(isinstance(item,Run) and item.id==run.id
                      for group in (db.dirty,db.new,db.deleted) for item in group):
        raise ValueError('Style run has uncommitted changes')
    with db.no_autoflush:
        project=db.scalar(select(literature.Project).where(literature.Project.id==run.project_id)
                          .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        locked=db.scalar(select(Run).where(Run.id==run.id).with_for_update(skip_locked=True)
                         .execution_options(populate_existing=True))
    if not project or project.status!='active' or not locked or locked.project_id!=project.id:
        raise ValueError('Style source is busy or archived')
    run=locked
    if not specialist_source_guard.lock(db,run.project_id):
        raise ValueError('Style source or configuration is busy')
    value=frozen_inputs(db,run)
    style_hash=value['challenge']['style_step_hash']
    existing=db.scalar(select(journal.StyleConfirmationTask).where(
        journal.StyleConfirmationTask.run_id==run.id,journal.StyleConfirmationTask.style_step_hash==style_hash))
    if existing:
        if existing.input_hash!=manifest_hash(value) or existing.input!=value:
            raise ValueError('Style confirmation already exists for a different frozen route')
        return existing
    row=journal.StyleConfirmationTask(id=uid(),project_id=run.project_id,scene_id=run.scene_id,
        run_id=run.id,style_step_hash=style_hash,input=value,input_hash=manifest_hash(value),
        status='queued',fence=0,error=None,lease=0)
    db.add(row); db.flush(); return row


def current(db,task,run):
    try:
        return bool(task and run and task.project_id==run.project_id and task.scene_id==run.scene_id
            and task.run_id==run.id and isinstance(task.input,dict)
            and task.input_hash==literature.manifest_hash(task.input)
            and task.style_step_hash==task.input.get('challenge',{}).get('style_step_hash')
            and frozen_inputs(db,run)==task.input)
    except (ValueError,TypeError,KeyError,AttributeError):
        return False
