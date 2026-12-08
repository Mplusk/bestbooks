"""Durable, in-place continuation of verified scene pipeline boundaries."""
import copy
import hashlib
import json
import os
from types import SimpleNamespace

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import ForeignKey, Integer, JSON, String, UniqueConstraint, event, select
from sqlalchemy.orm import Mapped, mapped_column

from . import literature, scene_pipeline_intent
from .db import Base, get_db

router=APIRouter(tags=['scene resume'])
read_router=APIRouter(tags=['scene resume'])
METHOD='inplace-resume-v1'


class InplaceResumeDecision(Base):
    __tablename__='scene_inplace_resume_decisions'
    __table_args__=(UniqueConstraint('project_id','key_hash',name='uq_inplace_resume_key'),
                    UniqueConstraint('run_id','stage','fence',name='uq_inplace_resume_fence'))
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=literature.uid)
    project_id: Mapped[str]=mapped_column(ForeignKey('literature_projects.id'),index=True)
    run_id: Mapped[str]=mapped_column(ForeignKey('editorial_runs.id'),index=True)
    key_hash: Mapped[str]=mapped_column(String(64))
    stage: Mapped[int]=mapped_column(Integer)
    fence: Mapped[int]=mapped_column(Integer)
    snapshot: Mapped[dict]=mapped_column(JSON)
    snapshot_hash: Mapped[str]=mapped_column(String(64))


@event.listens_for(InplaceResumeDecision,'before_update')
@event.listens_for(InplaceResumeDecision,'before_delete')
def _immutable(*_args):
    raise ValueError('Inplace resume decision is immutable')


def snapshot(run,key_hash):
    value={'method':METHOD,'project_id':run.project_id,'run_id':run.id,'scene_id':run.scene_id,
            'stage':run.stage,'fence':run.fence,'source_hash':literature.manifest_hash(run.source),
            'routing_hash':literature.manifest_hash(run.routing),'steps_hash':literature.manifest_hash(run.steps),
            'key_hash':key_hash,'source':copy.deepcopy(run.source),'routing':copy.deepcopy(run.routing),
            'steps':copy.deepcopy(run.steps)}
    from .archive_evidence import check_sensitive
    check_sensitive(value)
    if len(json.dumps(value,ensure_ascii=False).encode())>4*1024*1024:
        raise ValueError('История продолжения слишком велика')
    return value


def _unstarted_pipeline(db, run):
    from . import jobs, providers, review_inplace_resume, scene_execution_dag
    from . import scene_pipeline_preflight, scene_stage_evidence
    from .campaigns import Campaign

    if (run.kind not in {'write', 'review'} or run.retry_of is not None or run.fence != 0
        or run.steps != [] or run.error is not None or not isinstance(run.routing, dict)
        or not isinstance(run.source, dict) or run.routing.get('batch_draft') is not None
        or run.routing.get('local_checkpoint_method') != 'scene-local-checkpoint-v1'
        or not scene_stage_evidence.ENABLED or not review_inplace_resume.storage_installed(db)):
        return False
    intent = db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
        scene_pipeline_intent.ScenePipelineIntent.run_id == run.id))
    if (not intent or not scene_pipeline_intent.valid(db, run, intent)
        or intent.intent['initial_source'] != run.source or intent.intent['initial_routing'] != run.routing
        or not scene_execution_dag.valid_frozen_graph(intent.intent.get('execution_graph'), run.kind, run.routing)
        or db.scalar(select(Campaign.id).where(Campaign.job_id == run.id).limit(1))
        or db.scalar(select(scene_stage_evidence.SceneStageEvidence.id).where(
            scene_stage_evidence.SceneStageEvidence.run_id == run.id).limit(1))
        or db.scalar(select(scene_pipeline_preflight.SceneLocalCheckpoint.id).where(
            scene_pipeline_preflight.SceneLocalCheckpoint.run_id == run.id).limit(1))):
        return False
    return (providers.try_lock_model_configuration(db) and _routing_current(db, run)
            and jobs.current_run_source(db, run) == run.source)


def _before_first_editor(db, run):
    from . import jobs, lqe_edits, providers, scene_editor_resume, scene_initial_provenance
    from . import scene_stage_evidence, scene_writer_provenance, specialist_source_guard

    initial = list(scene_initial_provenance.SEQUENCE)
    if (run.kind != 'write' or run.stage != len(initial) or run.source.get('branch_id') is not None
        or run.routing.get('sequence') != [*initial, 'editor']
        or run.routing.get('editor_regression_guard_method') != scene_editor_resume.GUARD_METHOD
        or run.routing.get('provisional_base') is not None or run.error is not None
        or len(run.steps) != run.stage or not scene_editor_resume.ENABLED or not scene_stage_evidence.ENABLED
        or not scene_writer_provenance.ENABLED or not specialist_source_guard.installed(db)
        or not scene_pipeline_intent.valid_stage_cursor(run, {'sequence': initial})
        or not lqe_edits.targets(run) or lqe_edits.repair_limit_reason(run)):
        return False
    starts = db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
        scene_stage_evidence.SceneStageEvidence.run_id == run.id,
        scene_stage_evidence.SceneStageEvidence.kind == 'start')).all()
    if any(not isinstance(row.data, dict) or type(row.data.get('stage_index')) is not int
           or not 0 <= row.data['stage_index'] < run.stage for row in starts):
        return False
    prefix = SimpleNamespace(
        **{key: getattr(run, key) for key in ('id', 'kind', 'project_id', 'scene_id', 'body_hash',
                                              'status', 'error', 'source', 'steps')},
        routing={**run.routing, 'sequence': initial},
    )
    return (providers.try_lock_model_configuration(db) and _routing_current(db, run)
            and jobs.current_run_source(db, run) == run.source
            and scene_initial_provenance.valid(db, prefix, run.stage, run.fence + 1, require_current=True))


def current_evidence(db,run,*,reconstruct=True):
    """Rebuild route and verify completed nodes; never issues provider calls."""
    from . import jobs, providers, scene_pipeline_preflight, scene_review_provenance, scene_stage_evidence, scene_writer_provenance
    try:
        from .scene_resume import known_origin_history
        if not known_origin_history(run): return False
        if type(run.stage) is int and run.stage == 0:
            return _unstarted_pipeline(db, run)
        if isinstance(run.source,dict) and run.source.get('branch_id') is not None:
            from . import scene_branch_inplace_resume
            return scene_branch_inplace_resume.current_evidence(db,run,reconstruct=reconstruct)
        if run.kind=='review':
            from . import review_inplace_resume
            return review_inplace_resume.current_evidence(db,run)
        from . import scene_specialist_provenance
        if scene_specialist_provenance.specialist_sequence(run.routing):
            return scene_specialist_provenance.current_evidence(db,run)
        sequence=run.routing.get('sequence') if isinstance(run.routing,dict) else None
        if run.stage == 6 and isinstance(sequence, list) and sequence[6:] == ['editor']:
            return _before_first_editor(db, run)
        if (isinstance(run.routing,dict) and run.routing.get('editor_regression_guard_method')=='editor-regression-source-fence-v1'
            and run.stage==8 and isinstance(sequence,list) and sequence[-1:] == ['regression_original']):
            from . import scene_editor_resume, specialist_source_guard
            return bool(scene_editor_resume.ORIGINAL_AVAILABLE and scene_editor_resume.ENABLED
                        and specialist_source_guard.installed(db) and scene_editor_resume.original_candidate(db,run)
                        and jobs.current_run_source(db,run)==run.source and _routing_current(db,run))
        if isinstance(run.routing,dict) and run.routing.get('editor_regression_guard_method')=='editor-regression-source-fence-v1' and run.stage==7:
            from . import scene_editor_resume, specialist_source_guard
            return bool(scene_editor_resume.ENABLED and specialist_source_guard.installed(db)
                        and scene_editor_resume.candidate(db,run)
                        and jobs.current_run_source(db,run)==run.source
                        and providers.try_lock_model_configuration(db) and _routing_current(db,run))
        if run.routing.get('local_checkpoint_method') is not None:
            if (run.routing.get('local_checkpoint_method')!='scene-local-checkpoint-v1'
                or not scene_stage_evidence.ENABLED or not isinstance(run.steps,list)
                or any(not scene_pipeline_preflight.checkpoint_matches(db,run,step)
                       for step in run.steps if isinstance(step,dict) and step.get('role')==scene_pipeline_preflight.ROLE)):
                return False
        from . import scene_edit_resume
        if (type(run.stage) is int and run.stage in scene_edit_resume.NEXT_EARLY_RESUME_STAGES
            and sequence==(scene_edit_resume.NEXT_SEQUENCE[:run.stage+1] if run.stage in {15,16,17}
                           else scene_edit_resume.NEXT_SEQUENCE)):
            return scene_edit_resume.valid_second_early_resume(db,run,reconstruct=reconstruct)
        if isinstance(run.routing,dict) and run.routing.get('provisional_base'):
            from . import scene_edit_resume, scene_editor_resume
            if run.routing.get('editor_regression_guard_method')==scene_editor_resume.GUARD_METHOD:
                if not scene_editor_resume.ENABLED: return False
                if (type(run.stage) is int and isinstance(sequence,list) and 0<=run.stage<len(sequence)
                    and sequence[run.stage] in scene_edit_resume.POSTEDIT_ROLES):
                    return scene_edit_resume.valid_boundary(db,run,reconstruct=reconstruct)
            return bool(scene_stage_evidence.ENABLED and scene_writer_provenance.ENABLED
                        and scene_edit_resume.valid(db,run,reconstruct=reconstruct))
        from . import scene_initial_provenance
        if sequence==list(scene_initial_provenance.SEQUENCE):
            if (not scene_stage_evidence.ENABLED or not scene_writer_provenance.ENABLED or run.kind!='write'
                or not scene_pipeline_intent.non_google_routes(run.routing) or type(run.stage) is not int
                or not 1<=run.stage<=5 or len(run.steps)!=run.stage or run.error is not None
                or any(not isinstance(s,dict) or s.get('role')!=sequence[i] or s.get('stage_index')!=i
                       or s.get('status')!='succeeded' or s.get('error') is not None for i,s in enumerate(run.steps))
                or jobs.current_run_source(db,run)!=run.source
                or not scene_initial_provenance.valid(db,run,run.stage,run.fence+1,require_current=True)
                or not providers.try_lock_model_configuration(db)): return False
            if not reconstruct: return _routing_current(db,run)
            savepoint=db.begin_nested()
            try:
                body=jobs.TaskInput(project_id=run.project_id,scene_id=run.scene_id,kind='write',
                                    instructions=run.instructions,scene_pipeline=scene_pipeline_intent.METHOD)
                scratch=jobs.start(db,body,key='inplace-check-'+literature.uid(),retry_of=run.id,commit=False)
                rebuilt=copy.deepcopy(scratch.routing); source=copy.deepcopy(scratch.source)
            finally:
                savepoint.rollback()
            # The normal start path produces tuples before database JSON
            # serialization. Compare their persisted form, not Python's
            # transient tuple/list representation.
            rebuilt=json.loads(json.dumps(rebuilt,ensure_ascii=False,allow_nan=False))
            return bool(source==run.source and rebuilt==run.routing)
        if (run.kind!='write' or run.source.get('branch_id') is not None
            or run.routing.get('scene_pipeline')!=scene_pipeline_intent.METHOD
            or not scene_pipeline_intent.non_google_routes(run.routing)
            or not isinstance(sequence,list) or sequence[:5]!=['writer','scene_local_preflight','extractor','continuity_reviewer','style_reviewer']
            or type(run.stage) is not int or run.stage not in {1,2,3,4,5,6}
            or not isinstance(run.steps,list) or len(run.steps)!=run.stage
            or run.error is not None or any(not isinstance(s,dict) or s.get('role')!=sequence[i]
                or s.get('stage_index')!=i or s.get('status')!='succeeded' or s.get('error') is not None
                for i,s in enumerate(run.steps))): return False
        if not scene_pipeline_intent.valid(db,run) or jobs.current_run_source(db,run)!=run.source:
            return False
        if not scene_writer_provenance.ENABLED or not scene_stage_evidence.ENABLED:
            return False
        if not scene_writer_provenance.valid_single_writer_history(db,run,run.source,run.stage,run.fence+1,require_current=True):
            return False
        if run.stage>=2:
            revision=db.get(literature.Revision,run.source.get('scene_revision_id'))
            if not scene_pipeline_preflight.verify(run.steps[1],run.source,run.project_id,run.scene_id,1,revision): return False
        if run.stage>=3:
            ids=run.steps[2].get('extraction',{}).get('ids')
            if not isinstance(ids,list) or len(set(ids))!=len(ids): return False
            with db.no_autoflush:
                facts=db.scalars(select(literature.Fact).where(literature.Fact.id.in_(ids))
                    .order_by(literature.Fact.id).with_for_update(skip_locked=True).execution_options(populate_existing=True)).all() if ids else []
            if len(facts)!=len(ids) or not scene_review_provenance.valid_extractor_predecessor(
                db,run,run.source,run.stage,run.fence+1,require_current=True): return False
        if run.stage>=4:
            validation_id=run.steps[3].get('validation_id')
            with db.no_autoflush:
                validation=db.scalar(select(literature.Validation).where(literature.Validation.id==validation_id)
                    .with_for_update(skip_locked=True).execution_options(populate_existing=True))
            if not validation or not scene_review_provenance.valid_continuity_predecessor(
                db,run,run.source,run.stage,run.fence+1,require_current=True): return False
        if run.stage>=5:
            if not scene_review_provenance.valid_style_predecessor(
                db,run,run.source,run.stage,run.fence+1,require_current=True): return False
        if run.stage>=6:
            if not scene_review_provenance.valid_quality_predecessor(
                db,run,run.source,run.stage,run.fence+1,require_current=True): return False
        if not providers.try_lock_model_configuration(db): return False
        if not reconstruct: return _routing_current(db,run)
        # Reconstruct the actual route with the ordinary start path in a
        # savepoint; it is rolled back and cannot enqueue or call a model.
        savepoint=db.begin_nested()
        try:
            body=jobs.TaskInput(project_id=run.project_id,scene_id=run.scene_id,kind='write',
                                instructions=run.instructions,scene_pipeline=scene_pipeline_intent.METHOD)
            scratch=jobs.start(db,body,key='inplace-check-'+literature.uid(),retry_of=run.id,
                               commit=False,writer_resume_origin_id=run.id)
            rebuilt=copy.deepcopy(scratch.routing); source=copy.deepcopy(scratch.source)
        finally:
            savepoint.rollback()
        fields=('bindings','configuration','preset','sources','software_version','version','local_checkpoint_method',
                'triage_method','extraction_span_method','fact_state_review_method')
        from .writer_resume import author_identity, equivalent_source
        return bool(equivalent_source(run.source,source,author_identity(db,run)) and rebuilt.get('sequence')==sequence[1:]
                    and all(rebuilt.get(key)==run.routing.get(key) for key in fields))
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError):
        return False


def _routing_current(db,run):
    """Conservative read-only preview; POST independently rebuilds the route."""
    from . import jobs, providers, settings, semantic
    from .capabilities import manual, smallest_limit
    try:
        routing=run.routing
        scene=db.get(literature.Scene,run.scene_id)
        if not scene or scene.project_id!=run.project_id: return False
        profile=providers.effective(db,run.project_id,scene.book_id)
        normalized=lambda value:json.loads(json.dumps(value,ensure_ascii=False,allow_nan=False))
        if (routing.get('preset')!=profile.get('preset') or routing.get('sources')!=profile.get('sources')
            or routing.get('configuration')!=normalized(settings.snapshot(db))
            or routing.get('software_version')!=os.environ.get('APP_VERSION','development')
            or routing.get('story_event_world_snapshot')!=normalized(semantic.world_snapshot(db,run.project_id))): return False
        frozen=routing.get('bindings')
        if not isinstance(frozen,dict): return False
        def contains(saved,current):
            if isinstance(current,dict):
                if not isinstance(saved,dict): return False
                if 'family' in current and current['family'] is None and saved.get('family') is not None:
                    # The normal start path resolves an explicitly saved default to its API family.
                    _,_,family=providers.get_binding(db,current)
                    current={**current,'family':family}
                return all(k in saved and contains(saved[k],v) for k,v in current.items())
            if isinstance(current,list):
                return isinstance(saved,list) and len(saved)==len(current) and all(contains(a,b) for a,b in zip(saved,current))
            return saved==current
        if any(role not in frozen or not contains(frozen[role],choice) for role,choice in profile['bindings'].items()): return False
        # The complete declared profile was compared above. Write jobs freeze
        # operational metadata only for participating or future editor roles;
        # unrelated planner/architect entries are intentionally left raw.
        if run.kind == 'review':
            checked_roles = jobs.PIPELINES['review']
        elif run.kind == 'write':
            from . import lqe_specialists
            required=set(jobs.PIPELINES['write']) | {'quality','quality_verifier'}
            required.update(role for role in ('editor','regression_reviewer','regression_previous','regression_original') if role in frozen)
            required.update(lqe_specialists.passes(frozen))
            required.add(lqe_specialists.terminal(frozen))
            sequence=routing.get('sequence')
            if not isinstance(sequence,list): return False
            required.update(role for role in sequence if role in frozen)
            # Never silently skip an extra binding carrying frozen metadata.
            markers={'provider','credential_generation','resolved_model','capability_revision','catalog_output_limit'}
            for role,choice in frozen.items():
                if not isinstance(choice,dict) or not isinstance(choice.get('fallbacks',[]),list): return False
                targets=[choice,*choice.get('fallbacks',[])]
                if any(not isinstance(target,dict) for target in targets): return False
                if any(markers.intersection(target) for target in targets): required.add(role)
            checked_roles=required
        else:
            checked_roles = frozen
        for role in checked_roles:
            choice = frozen.get(role)
            if not isinstance(choice,dict) or not isinstance(choice.get('fallbacks',[]),list): return False
            for binding in (choice,*choice.get('fallbacks',[])):
                conn,model,family=providers.get_binding(db,binding)
                profile_row=manual(db,conn.id,model.model,family)
                limits=profile_row.flags if profile_row else {}
                expected={'provider':conn.provider,'family':family,'credential_generation':conn.generation,
                    'resolved_model':(model.probes or {}).get('resolved/'+family),
                    'input_limit':limits.get('input_limit',model.input_limit),'shared_window':limits.get('shared_window'),
                    'capability_revision':profile_row.id if profile_row else None,
                    'catalog_output_limit':smallest_limit(limits.get('output_limit'),model.output_limit)}
                # Only routes enriched at job creation can be verified here.
                if any(binding.get(k)!=v for k,v in expected.items()): return False
                if role in {'writer','extractor','continuity_reviewer','style_reviewer','quality','quality_verifier'}:
                    providers.require_operation(conn,model,family,role,operation='stream' if role=='writer' else 'structured')
        return True
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError):
        return False


def valid_decision(db,run,decision):
    try:
        if (not decision or decision.project_id!=run.project_id or decision.run_id!=run.id
            or decision.stage!=run.stage or decision.fence!=run.fence
            or not isinstance(decision.snapshot,dict) or literature.manifest_hash(decision.snapshot)!=decision.snapshot_hash
            or decision.snapshot!=snapshot(run,decision.key_hash)):
            return False
    except (ValueError,TypeError,KeyError,AttributeError,UnicodeEncodeError):
        return False
    return current_evidence(db,run)


def _campaign_preview_reason(db, run):
    """Explain exclusions of the dedicated checkpoint route only."""
    from . import scene_specialist_provenance
    from .campaigns import Campaign

    if run.kind not in {'write', 'review'} or not isinstance(run.source, dict) or not isinstance(run.routing, dict):
        return None
    if not (run.stage == 0 or run.kind == 'review' or run.source.get('branch_id') is not None
            or scene_specialist_provenance.specialist_sequence(run.routing)):
        return None
    campaign = db.scalar(select(Campaign).where(
        Campaign.job_id == run.id, Campaign.project_id == run.project_id).limit(1))
    if not campaign:
        return None
    mode = campaign.config_snapshot.get('campaign_workflow_mode') if isinstance(campaign.config_snapshot, dict) else None
    if mode == 'batch_draft' or campaign.status in {'pause_requested', 'paused_user', 'paused_provider'}:
        return 'Откройте кампанию на странице «Главы» и нажмите «Продолжить». Кампания возобновит текущую задачу с сохранёнными этапами.'
    return 'Эта задача входит в кампанию. Нажмите «Продолжить» в управлении задачей, чтобы запустить текущий этап с сохранёнными результатами.'


@read_router.get('/jobs/{run_id}/resume-here')
def resume_availability(run_id: str,db=Depends(get_db)):
    """Never creates a Run or sends a model request; POST rechecks atomically."""
    from . import jobs, scene_resume
    run=db.get(jobs.Run,run_id)
    if not run: raise HTTPException(404,'Задание не найдено')
    literature.project(db,run.project_id)
    if not scene_resume.ENABLED:
        code,reason='disabled','Продолжение отключено настройкой сервера'
    elif run.status!='paused_user':
        code,reason='not_paused','Продолжить можно только приостановленное пользователем задание'
    elif type(run.stage) is not int or run.stage<0:
        code,reason='unsupported_stage','Для этого этапа безопасное продолжение пока недоступно'
    elif not current_evidence(db,run,reconstruct=False):
        reason = _campaign_preview_reason(db, run)
        if reason:
            code = 'unsupported_stage'
        else:
            code,reason='unverified','Не подтверждены этапы, версия сцены или текущие настройки моделей'
    else:
        code,reason='ready','Этапы и текущие настройки подтверждены; перед запуском они будут проверены повторно'
    return {'available':code=='ready','stage_index':run.stage,'reason_code':code,'reason':reason}


@router.post('/jobs/{run_id}/resume-here/{stage_index}',status_code=202)
def resume_here(run_id: str,stage_index: int,idempotency_key: str=Header(min_length=1,max_length=128),db=Depends(get_db)):
    from . import jobs, scene_resume
    run=db.get(jobs.Run,run_id)
    if not run: raise HTTPException(404,'Задание не найдено')
    literature.project(db,run.project_id,writable=True)
    run=db.scalar(select(jobs.Run).where(jobs.Run.id==run_id).with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if not run: raise HTTPException(409,'Исходное задание изменяется')
    key_hash=hashlib.sha256(idempotency_key.encode()).hexdigest()
    prior=db.scalar(select(InplaceResumeDecision).where(InplaceResumeDecision.project_id==run.project_id,
                                                        InplaceResumeDecision.key_hash==key_hash))
    if prior:
        if prior.run_id!=run.id or prior.stage!=stage_index or literature.manifest_hash(prior.snapshot)!=prior.snapshot_hash:
            raise HTTPException(409,'Ключ связан с другим продолжением')
        return jobs.show(run,True)
    if (not scene_resume.ENABLED or run.status!='paused_user' or run.stage!=stage_index
        or not current_evidence(db,run)):
        raise HTTPException(409,'Этап или его зависимости не подтверждены')
    boundary=db.scalar(select(InplaceResumeDecision).where(
        InplaceResumeDecision.run_id==run.id,InplaceResumeDecision.stage==run.stage,
        InplaceResumeDecision.fence==run.fence))
    try:
        value=snapshot(run,boundary.key_hash if boundary else key_hash)
    except (ValueError,TypeError,KeyError,AttributeError,UnicodeEncodeError) as exc:
        raise HTTPException(409,'Нельзя безопасно сохранить решение о продолжении') from exc
    digest=literature.manifest_hash(value)
    if boundary:
        if boundary.project_id!=run.project_id or boundary.snapshot!=value or boundary.snapshot_hash!=digest:
            raise HTTPException(409,'Ранее сохранённое решение о продолжении изменилось')
    else:
        db.add(InplaceResumeDecision(project_id=run.project_id,run_id=run.id,key_hash=key_hash,
                                     stage=run.stage,fence=run.fence,snapshot=value,snapshot_hash=digest))
    run.inplace_resume_fence=run.fence
    run.status,run.error,run.lease,run.due='queued',None,0,0
    jobs.log(db,run); db.commit()
    return jobs.show(run,True)
