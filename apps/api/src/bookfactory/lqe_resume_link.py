"""Guarded continuation after the primary review of an existing scene.

This experimental path is disabled by default. A link is never sufficient on
its own: current source, route, predecessor evidence and the PostgreSQL fence
must be checked again before sending or applying a response.
"""
import copy
import json
import os
from sqlalchemy import CheckConstraint, ForeignKey, Integer, JSON, String, UniqueConstraint, event, select, text
from sqlalchemy.orm import Mapped, mapped_column
from .db import Base
from . import literature

METHOD='lqe-quality-prefix-link-v1'
TARGET_STAGE=5
GUARD_METHOD='lqe-resume-source-fence-v1'
ENABLED=os.getenv('BOOKFACTORY_LQE_RESUME_ENABLED','false').strip().casefold()=='true'


class LqeResumeLink(Base):
    __tablename__='lqe_resume_links'
    __table_args__=(UniqueConstraint('run_id',name='uq_lqe_resume_link_run'),
                    UniqueConstraint('origin_run_id','target_stage',name='uq_lqe_resume_link_origin_stage'),
                    CheckConstraint('target_stage=5',name='ck_lqe_resume_link_target'),
                    CheckConstraint('origin_run_id<>run_id',name='ck_lqe_resume_link_distinct'))
    id:Mapped[str]=mapped_column(String(36),primary_key=True,default=literature.uid)
    project_id:Mapped[str]=mapped_column(ForeignKey('literature_projects.id'),index=True)
    scene_id:Mapped[str]=mapped_column(ForeignKey('literature_scenes.id'))
    origin_run_id:Mapped[str]=mapped_column(ForeignKey('editorial_runs.id'))
    run_id:Mapped[str]=mapped_column(ForeignKey('editorial_runs.id'))
    target_stage:Mapped[int]=mapped_column(Integer)
    snapshot:Mapped[dict]=mapped_column(JSON)
    snapshot_hash:Mapped[str]=mapped_column(String(64))


@event.listens_for(LqeResumeLink,'before_update')
@event.listens_for(LqeResumeLink,'before_delete')
def _immutable(*_args):
    raise ValueError('Literary resume link is immutable')


def known_terminal_attempt(rows):
    """An incomplete later delivery is enough to make transfer unsafe."""
    try:
        primary=[r for r in rows if r.kind=='quality_result' and isinstance(r.data,dict)
                 and r.data.get('method')=='scene-quality-result-v1']
        starts=[r for r in rows if r.kind=='start' and isinstance(r.data,dict)]
        expected=['extractor','continuity_reviewer','style_reviewer','quality']
        starts.sort(key=lambda row:row.fence)
        return bool(len(primary)==1 and type(primary[0].fence) is int
                    and len(starts)==4 and [r.data.get('role') for r in starts]==expected
                    and len({r.fence for r in starts})==4
                    and {r.fence for r in rows}=={r.fence for r in starts}
                    and starts[-1].fence==primary[0].fence
                    and all(type(r.fence) is int and r.fence<=primary[0].fence for r in rows))
    except (TypeError,AttributeError):
        return False


def storage_installed(db):
    """Verify that persisted links actually have the migration's PG fence."""
    if db.get_bind().dialect.name!='postgresql': return False
    rows=db.execute(text('''SELECT p.prosrc,p.proconfig,p.prosecdef,t.tgtype,t.tgargs
        FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
        JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
        JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid
        JOIN pg_catalog.pg_namespace pn ON pn.oid=p.pronamespace
        WHERE n.nspname=current_schema() AND pn.nspname=current_schema()
        AND c.relname='lqe_resume_links' AND t.tgname='lqe_resume_links_immutable'
        AND p.proname='prevent_lqe_resume_link_mutation' AND p.pronargs=0
        AND NOT t.tgisinternal AND t.tgenabled IN ('O','A') AND t.tgqual IS NULL''')).all()
    return bool(len(rows)==1 and rows[0][0].strip()=="BEGIN RAISE EXCEPTION 'lqe resume link is immutable'; END;"
                and rows[0][1]==['search_path=pg_catalog'] and not rows[0][2]
                and rows[0][3]==27 and bytes(rows[0][4])==b'')


def matching_route(origin,continuation):
    """Compare precisely the JSON forms persisted for both immutable routes."""
    try:
        if (not isinstance(origin,dict) or not isinstance(continuation,dict)
            or continuation.get('lqe_resume_guard_method')!=GUARD_METHOD
            or continuation.get('specialist_guard_method')!='specialist-source-fence-v1'
            or origin.get('specialist_guard_method') not in (None,'specialist-source-fence-v1')):
            return False
        normal=lambda value:json.loads(json.dumps(value,ensure_ascii=False,allow_nan=False))
        excluded=('lqe_resume_guard_method','specialist_guard_method')
        if origin.get('lqe_resume_guard_method') is not None:
            return False
        return normal({k:v for k,v in origin.items() if k not in excluded})==normal(
            {k:v for k,v in continuation.items() if k not in excluded})
    except (ValueError,TypeError):
        return False


def candidate(db,origin,continuation,*,consumed=False,reconstruct=True):
    """Prepare evidence only; this read-only function creates no authority.

    Both live configuration and the original complete evidence chain are
    rechecked. Calling this function does not attach or dispatch anything.
    """
    from . import (inplace_resume, scene_initial_provenance, scene_pipeline_intent,
                   scene_pipeline_preflight, scene_resume, scene_stage_evidence)
    from .archive_evidence import check_sensitive
    if (not origin or not continuation or origin.id==continuation.id or origin.kind!='write'
        or continuation.kind!='write' or origin.status!=('cancelled' if consumed else 'paused_user') or origin.error is not None
        or origin.project_id!=continuation.project_id or origin.scene_id!=continuation.scene_id
        or continuation.retry_of!=origin.id or origin.stage!=TARGET_STAGE or continuation.stage!=TARGET_STAGE
        or not isinstance(origin.routing,dict) or not isinstance(origin.source,dict)
        or origin.routing.get('sequence')!=list(scene_initial_provenance.SEQUENCE)
        or origin.routing.get('specialists') or origin.routing.get('provisional_base')
        or not scene_resume.known_origin_history(origin)
        or origin.source!=continuation.source
        or not matching_route(origin.routing,continuation.routing)
        or origin.instructions!=continuation.instructions or not isinstance(origin.steps,list)
        or len(origin.steps)!=TARGET_STAGE or not isinstance(continuation.steps,list)
        or len(continuation.steps) not in (TARGET_STAGE,TARGET_STAGE+1)
        or continuation.steps[:TARGET_STAGE]!=origin.steps
        or (len(continuation.steps)==TARGET_STAGE+1 and
            (not isinstance(continuation.steps[-1],dict)
             or continuation.steps[-1].get('role')!='quality_verifier'
             or continuation.steps[-1].get('stage_index')!=TARGET_STAGE))
        or not inplace_resume.current_evidence(db,origin,reconstruct=reconstruct)
        or not scene_initial_provenance.valid(db,origin,TARGET_STAGE,origin.fence+1,require_current=True)):
        raise ValueError('Не подтверждён перенос литературного префикса')
    rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
        scene_stage_evidence.SceneStageEvidence.run_id==origin.id)
        .order_by(scene_stage_evidence.SceneStageEvidence.fence,scene_stage_evidence.SceneStageEvidence.kind)).all()
    # A target-stage wire can exist without a corresponding Run.steps entry
    # when the worker dies. Never launch another verifier in that case.
    if not known_terminal_attempt(rows):
        raise ValueError('У исходной задачи есть последующая или неизвестная попытка')
    evidence=[{k:copy.deepcopy(getattr(row,k)) for k in ('id','project_id','run_id','fence','kind','data','data_hash')}
              for row in rows]
    intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
        scene_pipeline_intent.ScenePipelineIntent.run_id==origin.id))
    if not intent or intent.project_id!=origin.project_id:
        raise ValueError('Не найдено исходное намерение конвейера')
    checkpoint=None
    if origin.routing.get('local_checkpoint_method') is not None:
        checkpoint=db.scalar(select(scene_pipeline_preflight.SceneLocalCheckpoint).where(
            scene_pipeline_preflight.SceneLocalCheckpoint.run_id==origin.id,
            scene_pipeline_preflight.SceneLocalCheckpoint.stage_index==0))
        if not checkpoint or not scene_pipeline_preflight.checkpoint_matches(db,origin,origin.steps[0]):
            raise ValueError('Не найдена контрольная точка локального этапа')
    snapshot={'method':METHOD,'project_id':origin.project_id,'scene_id':origin.scene_id,
              'origin_run_id':origin.id,'run_id':continuation.id,'target_stage':TARGET_STAGE,
              'source':copy.deepcopy(origin.source),'routing':copy.deepcopy(origin.routing),
              'prefix':copy.deepcopy(origin.steps),'origin_fence':origin.fence,'evidence':evidence,
              'origin_intent':{'id':intent.id,'data':copy.deepcopy(intent.intent),'hash':intent.intent_hash},
              'local_checkpoint':None if checkpoint is None else {'id':checkpoint.id,'stage_index':checkpoint.stage_index,
                    'record':copy.deepcopy(checkpoint.record),'hash':checkpoint.record_hash}}
    check_sensitive(snapshot)
    if len(json.dumps(snapshot,ensure_ascii=False,allow_nan=False).encode('utf-8'))>4*1024*1024:
        raise ValueError('Доказательства литературного префикса слишком велики')
    return snapshot


def valid(db,run):
    """Revalidate origin and immutable link immediately before a verifier call.

    No restored archive or synthetic receipt confers permission to dispatch.
    """
    from . import jobs, scene_pipeline_intent, specialist_source_guard
    try:
        if (not ENABLED or not storage_installed(db) or not specialist_source_guard.installed(db)
            or not scene_pipeline_intent.valid(db,run) or run.stage!=TARGET_STAGE
            or not isinstance(run.routing,dict) or run.routing.get('lqe_resume_guard_method')!=GUARD_METHOD):
            return False
        row=db.scalar(select(LqeResumeLink).where(LqeResumeLink.run_id==run.id))
        if (not row or row.project_id!=run.project_id or row.scene_id!=run.scene_id
            or row.target_stage!=TARGET_STAGE or not isinstance(row.snapshot,dict)
            or literature.manifest_hash(row.snapshot)!=row.snapshot_hash): return False
        with db.no_autoflush:
            origin=db.scalar(select(jobs.Run).where(jobs.Run.id==row.origin_run_id)
                .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        return candidate(db,origin,run,consumed=True,reconstruct=True)==row.snapshot
    except (ValueError,TypeError,KeyError,AttributeError):
        return False
