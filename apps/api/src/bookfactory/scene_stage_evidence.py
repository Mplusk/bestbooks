"""Experimental append-only evidence for opted-in editor/comparison calls.

This module does not authorize applying a response or changing a source. The
feature remains disabled until portable archive and PostgreSQL checks pass.
"""
from __future__ import annotations

import copy
import hashlib
import json

from sqlalchemy import JSON, Integer, String, UniqueConstraint, event, select, text
from sqlalchemy.orm import Mapped, mapped_column

from . import literature, scene_pipeline_intent
from .archive_evidence import check_sensitive
from .db import Base

ENABLED = False
ROLES = frozenset({'editor', 'regression_previous', 'regression_original'})


def archive_receipt_lock(db, project_id, *, wait):
    """Serialize export with receipt; the receipt owns neither Project nor Run."""
    if db.get_bind().dialect.name != 'postgresql':
        return True
    key='bookfactory-scene-stage:'+project_id
    if wait:
        db.execute(text("SET LOCAL lock_timeout = '2s'"))
        db.execute(text('SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))'),{'key':key})
        return True
    return bool(db.scalar(text('SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))'),{'key':key}))


class SceneStageEvidence(Base):
    __tablename__ = 'scene_stage_evidence'
    __table_args__ = (UniqueConstraint('run_id', 'fence', 'kind', name='uq_scene_stage_evidence_attempt_kind'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=literature.uid)
    # Intentionally no foreign keys: a receipt must not wait on a Project row
    # held by an editor or deletion path after the provider has replied.
    project_id: Mapped[str] = mapped_column(String(36), index=True)
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    fence: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))
    data: Mapped[dict] = mapped_column(JSON)
    data_hash: Mapped[str] = mapped_column(String(64))


@event.listens_for(SceneStageEvidence, 'before_update')
@event.listens_for(SceneStageEvidence, 'before_delete')
def _immutable(*_args):
    raise ValueError('Scene stage evidence is immutable')


def _hashes(payload, prompt, schema):
    return {'request_hash': hashlib.sha256(payload.encode()).hexdigest(),
            'prompt_hash': hashlib.sha256(prompt.encode()).hexdigest(),
            'schema_hash': hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest() if schema else None}


def _append(db, project_id, run_id, fence, kind, value):
    check_sensitive(value)
    row=SceneStageEvidence(project_id=project_id,run_id=run_id,fence=fence,kind=kind,
                           data=copy.deepcopy(value),data_hash=literature.manifest_hash(value))
    db.add(row); db.flush()
    return row


def _checked_row(db, run_id, fence, kind):
    row=db.scalar(select(SceneStageEvidence).where(SceneStageEvidence.run_id==run_id,
                  SceneStageEvidence.fence==fence,SceneStageEvidence.kind==kind))
    if not row or not isinstance(row.data,dict) or literature.manifest_hash(row.data)!=row.data_hash:
        raise ValueError('Scene stage evidence missing or corrupted')
    return row


def _checked_origin(db, plan, delivery):
    """Check immutable request ownership without locking Run or Project.

    Late responses remain inert evidence even after the fence advances. This
    does not establish that the response is current or may be applied.
    """
    from . import jobs
    run=db.get(jobs.Run,plan.run_id)
    intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
        scene_pipeline_intent.ScenePipelineIntent.run_id==plan.run_id))
    p=plan.data; routing=p.get('routing'); source=p.get('source'); binding=p.get('binding')
    if (not run or not intent or not isinstance(intent.intent,dict) or not isinstance(routing,dict)
        or not isinstance(source,dict) or not isinstance(binding,dict)
        or plan.project_id!=run.project_id or delivery.project_id!=run.project_id
        or intent.project_id!=run.project_id or intent.run_id!=run.id
        or literature.manifest_hash(intent.intent)!=intent.intent_hash
        or intent.intent.get('method')!=scene_pipeline_intent.METHOD
        or intent.intent.get('source_hash')!=literature.manifest_hash(intent.intent.get('initial_source'))
        or intent.intent.get('routing_hash')!=literature.manifest_hash(intent.intent.get('initial_routing'))
        or p.get('intent_id')!=intent.id or p.get('intent_hash')!=intent.intent_hash
        or p.get('project_id')!=run.project_id or p.get('run_id')!=run.id
        or p.get('scene_id')!=run.scene_id or p.get('revision_id')!=source.get('scene_revision_id')
        or p.get('fence')!=plan.fence or intent.intent.get('body_hash')!=run.body_hash
        or intent.intent.get('project_id')!=run.project_id or intent.intent.get('scene_id')!=run.scene_id
        or intent.intent.get('run_id')!=run.id or source!=intent.intent.get('initial_source')
        or delivery.data.get('plan_id')!=plan.id or delivery.data.get('plan_hash')!=plan.data_hash):
        raise ValueError('Scene stage evidence does not belong to this run')
    initial=intent.intent.get('initial_routing'); sequence=routing.get('sequence'); stage=p.get('stage_index')
    if (not isinstance(initial,dict) or not isinstance(initial.get('sequence'),list)
        or not isinstance(sequence,list) or type(stage) is not int or stage<0 or stage>=len(sequence)
        or sequence[stage]!=p.get('role') or p.get('role') not in ROLES
        or sequence[:len(initial['sequence'])]!=initial['sequence']
        or any(routing.get(k)!=initial.get(k) for k in ('bindings','configuration','preset','sources','software_version'))
        or not scene_pipeline_intent.non_google_routes(routing)):
        raise ValueError('Scene stage routing does not match intent')
    primary=routing.get('bindings',{}).get(p['role'])
    choices=[primary,*primary.get('fallbacks',[])] if isinstance(primary,dict) else []
    if binding not in choices:
        raise ValueError('Scene stage model is not authorized by intent')
    expected={'method':'scene-stage-dispatch-v1','plan_id':plan.id,'plan_hash':plan.data_hash,
              'request_hash':p.get('request_hash'),'prompt_hash':p.get('prompt_hash'),'schema_hash':p.get('schema_hash')}
    if delivery.data!=expected:
        raise ValueError('Scene stage dispatch does not match its plan')
    return run,intent


def prepare(run_id, fence, role, binding, payload, prompt, schema):
    from . import jobs
    from .stage_checkpoints import review_request_contract_hash
    if role not in ROLES: raise ValueError('Unsupported stage')
    with jobs.SessionLocal.begin() as db:
        project_id=db.scalar(select(jobs.Run.project_id).where(jobs.Run.id==run_id))
        project=db.scalar(select(literature.Project).where(literature.Project.id==project_id)
                          .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        run=db.scalar(select(jobs.Run).where(jobs.Run.id==run_id)
                      .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if (not project or project.status!='active' or not run or run.project_id!=project_id
            or run.status!='running' or run.fence!=fence or not scene_pipeline_intent.valid(db,run)
            or run.routing.get('sequence',[])[run.stage]!=role or jobs.current_run_source(db,run)!=run.source):
            raise ValueError('Scene stage request is stale')
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run_id))
        if run.source != intent.intent.get('initial_source'):
            raise ValueError('Scene source transition is not authorized')
        value={'method':'scene-stage-plan-v1','project_id':project_id,'run_id':run_id,'scene_id':run.scene_id,
               'revision_id':run.source.get('scene_revision_id'),'stage_index':run.stage,'fence':fence,'role':role,
               'intent_id':intent.id,'intent_hash':intent.intent_hash,'source':copy.deepcopy(run.source),
               'routing':copy.deepcopy(run.routing),'binding':copy.deepcopy(binding),
               'predecessor_snapshot':copy.deepcopy(run.steps),'payload':payload,'prompt':prompt,'schema':copy.deepcopy(schema),
               'request_builder_sha256':review_request_contract_hash(),**_hashes(payload,prompt,schema)}
        _append(db,project_id,run_id,fence,'plan',value)


def dispatch(run_id, fence, payload, prompt, schema):
    from . import jobs
    with jobs.SessionLocal.begin() as db:
        plan=_checked_row(db,run_id,fence,'plan')
        project=db.scalar(select(literature.Project).where(literature.Project.id==plan.project_id)
                          .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        run=db.scalar(select(jobs.Run).where(jobs.Run.id==run_id)
                      .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if (not project or project.status!='active' or not run or run.fence!=fence or run.status!='running'
            or run.project_id!=plan.project_id or run.source!=plan.data.get('source')
            or run.routing!=plan.data.get('routing') or run.steps!=plan.data.get('predecessor_snapshot')
            or jobs.current_run_source(db,run)!=run.source
            or any(plan.data.get(k)!=v for k,v in _hashes(payload,prompt,schema).items())):
            raise ValueError('Scene stage delivery no longer matches plan')
        from .stage_checkpoints import review_request_contract_hash
        if (plan.data.get('payload')!=payload or plan.data.get('prompt')!=prompt or plan.data.get('schema')!=schema
            or plan.data.get('request_builder_sha256')!=review_request_contract_hash()):
            raise ValueError('Scene stage request builder changed')
        _append(db,plan.project_id,run_id,fence,'dispatch',{'method':'scene-stage-dispatch-v1',
                'plan_id':plan.id,'plan_hash':plan.data_hash,**_hashes(payload,prompt,schema)})


def wire(run_id, fence, value):
    """Record exact adapter input metadata before transport, never an approval."""
    from . import jobs
    from .semantic_raw_receipt import verify_wire
    with jobs.SessionLocal.begin() as db:
        plan=_checked_row(db,run_id,fence,'plan'); delivery=_checked_row(db,run_id,fence,'dispatch')
        _checked_origin(db,plan,delivery)
        project=db.scalar(select(literature.Project).where(literature.Project.id==plan.project_id)
                          .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        run=db.scalar(select(jobs.Run).where(jobs.Run.id==run_id)
                      .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if (not project or project.status!='active' or not run or run.status!='running' or run.fence!=fence
            or not scene_pipeline_intent.valid(db,run) or run.source!=plan.data.get('source')
            or run.routing!=plan.data.get('routing') or run.steps!=plan.data.get('predecessor_snapshot')
            or jobs.current_run_source(db,run)!=run.source):
            raise ValueError('Scene stage source changed before transport')
        if not archive_receipt_lock(db,plan.project_id,wait=False):
            raise ValueError('Scene stage evidence is being exported')
        if (delivery.project_id!=plan.project_id or delivery.data.get('plan_id')!=plan.id
            or delivery.data.get('plan_hash')!=plan.data_hash):
            raise ValueError('Scene stage dispatch is invalid')
        mapping={'route':plan.data.get('binding'),'source_hash':delivery.data.get('request_hash'),
                 'prompt_sha256':delivery.data.get('prompt_hash'),'schema_sha256':delivery.data.get('schema_hash')}
        verify_wire(value,literature.manifest_hash(value),mapping)
        if value.get('request_builder_sha256')!=plan.data.get('request_builder_sha256'):
            raise ValueError('Scene stage transport builder changed')
        _append(db,plan.project_id,run_id,fence,'wire',{'method':'scene-stage-wire-v1',
                'plan_id':plan.id,'plan_hash':plan.data_hash,'dispatch_id':delivery.id,
                'dispatch_hash':delivery.data_hash,'verification':'unverified_adapter_metadata','wire':copy.deepcopy(value)})
    return True


def receipt(run_id, fence, raw):
    """Store a non-authoritative response without waiting on the project row."""
    from . import jobs
    with jobs.SessionLocal.begin() as db:
        plan=_checked_row(db,run_id,fence,'plan'); delivery=_checked_row(db,run_id,fence,'dispatch')
        _checked_origin(db,plan,delivery)
        archive_receipt_lock(db,plan.project_id,wait=True)
        if (plan.project_id!=delivery.project_id or delivery.data.get('plan_id')!=plan.id
            or delivery.data.get('plan_hash')!=plan.data_hash or not isinstance(raw,dict)
            or raw.get('role')!=plan.data.get('role') or raw.get('provider')!=plan.data.get('binding',{}).get('provider')
            or raw.get('model')!=plan.data.get('binding',{}).get('model')
            or raw.get('transport') not in {'test','provider'} or not isinstance(raw.get('raw_response'),str)
            or raw.get('source_hash')!=delivery.data.get('request_hash')
            or raw.get('prompt_sha256')!=delivery.data.get('prompt_hash')
            or raw.get('schema_sha256')!=delivery.data.get('schema_hash')):
            raise ValueError('Scene stage receipt does not match delivery')
        from .semantic_raw_receipt import MAX_RAW_RESPONSE_BYTES
        if len(raw['raw_response'].encode('utf-8'))>MAX_RAW_RESPONSE_BYTES:
            raise ValueError('Scene stage receipt exceeds the size limit')
        wire_id=None; wire_hash=None
        route=db.scalar(select(SceneStageEvidence).where(SceneStageEvidence.run_id==run_id,
                        SceneStageEvidence.fence==fence,SceneStageEvidence.kind=='wire'))
        if raw['transport']=='provider' or route is not None:
            route=_checked_row(db,run_id,fence,'wire')
            if (route.project_id!=plan.project_id or route.data.get('plan_id')!=plan.id
                or route.data.get('dispatch_id')!=delivery.id or route.data.get('dispatch_hash')!=delivery.data_hash
                or route.data.get('verification')!='unverified_adapter_metadata'
                or not route.data.get('wire',{}).get('within_limit')):
                raise ValueError('Scene stage transport evidence missing')
            wire_id,wire_hash=route.id,route.data_hash
        _append(db,plan.project_id,run_id,fence,'receipt',{'method':'scene-stage-receipt-v1',
                'plan_id':plan.id,'plan_hash':plan.data_hash,'dispatch_id':delivery.id,
                'dispatch_hash':delivery.data_hash,'wire_id':wire_id,'wire_hash':wire_hash,'response':copy.deepcopy(raw)})
    return True
