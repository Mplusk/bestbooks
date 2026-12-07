"""Durable, in-place continuation of a narrowly verified writer pipeline."""
import copy
import hashlib
import json

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import ForeignKey, Integer, JSON, String, UniqueConstraint, event, select
from sqlalchemy.orm import Mapped, mapped_column

from . import literature, scene_pipeline_intent
from .db import Base, get_db

router=APIRouter(tags=['scene resume'])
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


def current_evidence(db,run):
    """Rebuild route and verify completed nodes; never issues provider calls."""
    from . import jobs, providers, scene_pipeline_preflight, scene_review_provenance, scene_stage_evidence, scene_writer_provenance
    try:
        sequence=run.routing.get('sequence') if isinstance(run.routing,dict) else None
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
        fields=('bindings','configuration','preset','sources','software_version','version',
                'triage_method','extraction_span_method','fact_state_review_method')
        from .writer_resume import author_identity, equivalent_source
        return bool(equivalent_source(run.source,source,author_identity(db,run)) and rebuilt.get('sequence')==sequence[1:]
                    and all(rebuilt.get(key)==run.routing.get(key) for key in fields))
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
    try: value=snapshot(run,key_hash)
    except (ValueError,TypeError,KeyError,AttributeError,UnicodeEncodeError) as exc:
        raise HTTPException(409,'Нельзя безопасно сохранить решение о продолжении') from exc
    db.add(InplaceResumeDecision(project_id=run.project_id,run_id=run.id,key_hash=key_hash,
                                 stage=run.stage,fence=run.fence,snapshot=value,snapshot_hash=literature.manifest_hash(value)))
    run.inplace_resume_fence=run.fence
    run.status,run.error,run.lease,run.due='queued',None,0,0
    jobs.log(db,run); db.commit()
    return jobs.show(run,True)
