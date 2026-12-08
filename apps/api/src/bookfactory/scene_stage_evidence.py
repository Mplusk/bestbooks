"""Experimental append-only evidence for opted-in editor/comparison calls.

This module does not authorize applying a response or changing a source. The
feature remains disabled until portable archive and PostgreSQL checks pass.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os

from sqlalchemy import JSON, Integer, String, UniqueConstraint, event, select, text
from sqlalchemy.orm import Mapped, mapped_column

from . import literature, scene_pipeline_intent
from .archive_evidence import check_sensitive
from .db import Base
from . import lqe_specialists

ENABLED = os.getenv('BOOKFACTORY_SCENE_WRITER_PIPELINE_ENABLED','false').strip().casefold()=='true'
ROLES = frozenset({'writer', 'extractor', 'continuity_reviewer', 'style_reviewer',
                   'editor', 'regression_previous', 'regression_original', 'quality', 'quality_verifier', *lqe_specialists.ROLES})
KINDS = frozenset({'start','plan','dispatch','wire','receipt','edit_candidate','regression','transition','extract_result','review_result','quality_result','final_result','special_result','style_candidate','quote_reject','quote_retry'})


def _branch_specialist_source(db,run,role,fence,stage,*,require_current):
    from . import scene_branch_specialist_provenance
    return bool(run.routing.get('scene_branch_pipeline') and run.routing.get('specialists')
        and role in {*lqe_specialists.ROLES,'quality','quality_verifier'} and run.stage==stage
        and scene_branch_specialist_provenance.valid_predecessors(db,run,fence,require_current=require_current))


def _current_pipeline_source(db,run):
    from . import jobs
    if not run.routing.get('provisional_base'):
        return jobs.current_run_source(db,run)
    from .scene_pipeline_preflight import _guarded_source, BusySource
    try:
        with _guarded_source(db,run) as source:
            return copy.deepcopy(source)
    except BusySource as exc:
        raise ValueError('Provisional source is busy') from exc


def stable_writer_context(source):
    # Keep every context field unless its change is verified separately below.
    # New or text-derived fields fail closed until an explicit verifier exists.
    derived={'text','scene_revision_id','provider','style_scene_word_count','ollama_author'}
    return {key:value for key,value in source.items() if key not in derived}


def verified_writer_fields(before,after,before_revision,after_revision,author):
    from .lqe_independent import model_name
    def count(text):
        return sum(any(character.isalnum() for character in token) for token in text.split())
    if (before.get('provider')!=before_revision.provider or after.get('provider')!=after_revision.provider
        or after_revision.provider!=author.get('provider')
        or before.get('style_scene_word_count')!=count(before_revision.text)
        or after.get('style_scene_word_count')!=count(after_revision.text)):
        return False
    attributed=after.get('ollama_author')
    if attributed is not None:
        expected={'model':model_name(author.get('model')),'actual_model':model_name(author.get('actual_model'))}
        if after_revision.provider!='ollama' or attributed!=expected or not all(expected.values()): return False
    return True


def matching_actual_model(plan,raw):
    from .lqe_independent import model_name
    binding=plan.get('binding') if isinstance(plan,dict) else None
    if not isinstance(binding,dict) or not isinstance(raw,dict): return False
    expected=binding.get('resolved_model') or binding.get('model')
    return bool(model_name(expected) and model_name(expected)==model_name(raw.get('actual_model')))


def _main_head(db,project_id,scene_id):
    from .branches import Branch, BranchHead
    branch=db.scalar(select(Branch).where(Branch.project_id==project_id,Branch.is_main.is_(True)))
    return db.get(BranchHead,(branch.id,scene_id)) if branch else None


def _branch_head(db,run,intent):
    from . import scene_branch_contract
    from .branches import BranchHead
    frozen=intent.intent.get('branch_ancestry') if intent and isinstance(intent.intent,dict) else None
    if (run.routing.get('branch_writer_guard_method')!=scene_branch_contract.WRITER_FENCE_METHOD
        or not scene_branch_contract.current(db,run,frozen)):
        raise ValueError('Голова ветки или родительский снимок изменились')
    head=db.get(BranchHead,(run.source['branch_id'],run.scene_id))
    if not head: raise ValueError('Голова ветки недоступна')
    return head,frozen['accepted_revision_id']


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
    if kind not in KINDS:
        raise ValueError('Unsupported scene stage evidence type')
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


def _checked_origin(db, plan, delivery, *, provisional_scope=False):
    """Check immutable request ownership without locking Run or Project.

    Late responses remain inert evidence even after the fence advances. This
    does not establish that the response is current or may be applied.
    """
    from . import jobs
    run=db.get(jobs.Run,plan.run_id)
    start=_checked_row(db,plan.run_id,plan.fence,'start')
    intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
        scene_pipeline_intent.ScenePipelineIntent.run_id==plan.run_id))
    p=plan.data; routing=p.get('routing'); source=p.get('source'); binding=p.get('binding')
    if (set(p)!={'method','project_id','run_id','scene_id','revision_id','stage_index','fence','role','intent_id',
                 'intent_hash','source','routing','binding','accepted_revision_id','predecessor_snapshot','payload',
                 'prompt','schema','request_builder_sha256','request_hash','prompt_hash','schema_hash'}
        or p.get('method')!='scene-stage-plan-v1' or not isinstance(p.get('payload'),str)
        or not isinstance(p.get('prompt'),str) or (p.get('schema') is not None and not isinstance(p['schema'],dict))
        or not isinstance(p.get('request_builder_sha256'),str) or len(p['request_builder_sha256'])!=64
        or any(c not in '0123456789abcdef' for c in p['request_builder_sha256'])
        or any(p.get(k)!=v for k,v in _hashes(p['payload'],p['prompt'],p['schema']).items())
        or not run or not intent or not isinstance(intent.intent,dict) or not isinstance(routing,dict)
        or not isinstance(source,dict) or not isinstance(binding,dict)
        or plan.project_id!=run.project_id or delivery.project_id!=run.project_id or start.project_id!=run.project_id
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
        or intent.intent.get('run_id')!=run.id
        or delivery.data.get('plan_id')!=plan.id or delivery.data.get('plan_hash')!=plan.data_hash):
        raise ValueError('Scene stage evidence does not belong to this run')
    if source!=intent.intent.get('initial_source'):
        from . import scene_writer_provenance, scene_review_provenance, scene_edit_provenance, scene_editor_resume
        from . import scene_next_review_provenance
        role=p.get('role')
        if (not scene_writer_provenance.ENABLED or not (
            _branch_specialist_source(db,run,role,p.get('fence'),p.get('stage_index'),require_current=False)
            or
            role=='extractor' and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and run.routing.get('sequence',[])[:p.get('stage_index',0)].count('editor')>=2
            and scene_edit_provenance.valid_second_extractor_boundary(db,run,active_fence=p.get('fence'),
                provisional_scope=provisional_scope,allow_result=provisional_scope)
            or
            role=='continuity_reviewer' and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and run.routing.get('sequence',[])[:p.get('stage_index',0)].count('editor')==2
            and scene_edit_provenance.valid_second_extraction_predecessor(db,run,active_fence=p.get('fence'),
                provisional_scope=provisional_scope,allow_result=provisional_scope)
            or
            role=='style_reviewer' and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and run.routing.get('sequence',[])[:p.get('stage_index',0)].count('editor')==2
            and scene_edit_provenance.valid_second_continuity_predecessor(db,run,active_fence=p.get('fence'),
                provisional_scope=provisional_scope,allow_result=provisional_scope)
            or
            role in {'quality','quality_verifier'} and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and not run.routing.get('specialists') and run.routing.get('sequence',[])[:p.get('stage_index',0)].count('editor')==2
            and scene_next_review_provenance.valid(db,run,active_fence=p.get('fence'),
                provisional_scope=provisional_scope,allow_result=provisional_scope)
            or
            role=='regression_original' and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and scene_editor_resume.next_original_candidate(db,run,active_fence=p.get('fence'),
                provisional_scope=provisional_scope,allow_result=provisional_scope)
            or
            role=='regression_previous' and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and scene_editor_resume.next_candidate(db,run,active_fence=p.get('fence'),
                provisional_scope=provisional_scope,allow_result=provisional_scope)
            or
            role=='editor' and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and scene_edit_provenance.valid_first_verifier_before_next_edit(db,run,active_fence=p.get('fence'),
                provisional_scope=provisional_scope,allow_result=provisional_scope)
            or
            role=='extractor' and not run.routing.get('provisional_base') and scene_writer_provenance.valid_extractor_after_writer(
                db,run,source,p.get('stage_index'),p.get('fence'),require_current=False)
            or role=='extractor' and scene_edit_provenance.ENABLED and scene_edit_provenance.valid_extractor_after_edit(
                db,run,source,p.get('stage_index'),p.get('fence'),require_current=False)
            or role=='continuity_reviewer' and not run.routing.get('provisional_base') and scene_review_provenance.valid_extractor_predecessor(
                db,run,source,p.get('stage_index'),p.get('fence'),require_current=False)
            or role=='continuity_reviewer' and scene_edit_provenance.ENABLED and scene_edit_provenance.valid_extraction_predecessor(
                db,run,source,p.get('stage_index'),p.get('fence'),require_current=False)
            or role=='style_reviewer' and not run.routing.get('provisional_base') and scene_review_provenance.valid_continuity_predecessor(
                db,run,source,p.get('stage_index'),p.get('fence'),require_current=False)
            or role=='style_reviewer' and scene_edit_provenance.ENABLED and scene_edit_provenance.valid_continuity_predecessor(
                db,run,source,p.get('stage_index'),p.get('fence'),require_current=False)
            or role=='quality' and not run.routing.get('provisional_base') and not (run.routing.get('scene_branch_pipeline') and run.routing.get('specialists')) and scene_review_provenance.valid_style_predecessor(
                db,run,source,p.get('stage_index'),p.get('fence'),require_current=False)
            or role=='quality_verifier' and not run.routing.get('provisional_base') and not (run.routing.get('scene_branch_pipeline') and run.routing.get('specialists')) and scene_review_provenance.valid_quality_predecessor(
                db,run,source,p.get('stage_index'),p.get('fence'),require_current=False)
            or role=='quality' and scene_edit_provenance.ENABLED and scene_edit_provenance.valid_style_predecessor(
                db,run,source,p.get('stage_index'),p.get('fence'),require_current=False)
            or role=='quality_verifier' and scene_edit_provenance.ENABLED and scene_edit_provenance.valid_quality_predecessor(
                db,run,source,p.get('stage_index'),p.get('fence'),require_current=False))):
            raise ValueError('Scene stage source transition is not authorized')
    expected_start={'method':'scene-stage-start-v1','project_id':run.project_id,'run_id':run.id,'scene_id':run.scene_id,
        'fence':plan.fence,'stage_index':p.get('stage_index'),'role':p.get('role'),'intent_id':intent.id,
        'intent_hash':intent.intent_hash,'body_hash':run.body_hash,'accepted_revision_id':p.get('accepted_revision_id'),
        'source':source,'routing':routing,
        'binding':binding,'predecessor_snapshot':p.get('predecessor_snapshot')}
    if start.data!=expected_start:
        raise ValueError('Scene stage attempt has no matching immutable start')
    initial=intent.intent.get('initial_routing'); sequence=routing.get('sequence'); stage=p.get('stage_index')
    if (not isinstance(initial,dict) or not isinstance(initial.get('sequence'),list)
        or not isinstance(sequence,list) or type(stage) is not int or stage<0 or stage>=len(sequence)
        or sequence[stage]!=p.get('role') or p.get('role') not in ROLES
        or sequence[:len(initial['sequence'])]!=initial['sequence']
        or any(routing.get(k)!=initial.get(k) for k in ('bindings','configuration','preset','sources','software_version','scene_branch_pipeline','branch_writer_guard_method','batch_draft'))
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


def start_attempt(db,run,fence,role,binding):
    """Record dispatch authority in the same transaction that starts Run."""
    if (role not in ROLES or run.status!='running' or run.fence!=fence
        or not scene_pipeline_intent.valid(db,run) or run.routing.get('sequence',[])[run.stage]!=role):
        raise ValueError('Scene stage start is not authorized')
    intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
        scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
    if not intent: raise ValueError('Scene source transition is not authorized')
    if run.source!=intent.intent.get('initial_source'):
        from . import scene_writer_provenance, scene_review_provenance, scene_edit_provenance, scene_editor_resume
        from . import scene_next_review_provenance
        if (not scene_writer_provenance.ENABLED or not (
            _branch_specialist_source(db,run,role,fence,run.stage,require_current=True)
            or
            role=='extractor' and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and run.routing.get('sequence',[])[:run.stage].count('editor')>=2
            and scene_edit_provenance.valid_second_extractor_boundary(db,run,active_fence=fence,provisional_scope=True)
            or
            role=='continuity_reviewer' and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and run.routing.get('sequence',[])[:run.stage].count('editor')==2
            and scene_edit_provenance.valid_second_extraction_predecessor(db,run,active_fence=fence,provisional_scope=True)
            or
            role=='style_reviewer' and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and run.routing.get('sequence',[])[:run.stage].count('editor')==2
            and scene_edit_provenance.valid_second_continuity_predecessor(db,run,active_fence=fence,provisional_scope=True)
            or
            role in {'quality','quality_verifier'} and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and not run.routing.get('specialists') and run.routing.get('sequence',[])[:run.stage].count('editor')==2
            and scene_next_review_provenance.valid(db,run,active_fence=fence,provisional_scope=True)
            or
            role=='regression_original' and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and scene_editor_resume.next_original_candidate(db,run,active_fence=fence,provisional_scope=True)
            or
            role=='regression_previous' and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and scene_editor_resume.next_candidate(db,run,active_fence=fence,provisional_scope=True)
            or
            role=='editor' and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and scene_edit_provenance.valid_first_verifier_before_next_edit(db,run,active_fence=fence,provisional_scope=True)
            or
            role=='extractor' and not run.routing.get('provisional_base') and scene_writer_provenance.valid_extractor_after_writer(
                db,run,run.source,run.stage,fence,require_current=True)
            or role=='extractor' and scene_edit_provenance.ENABLED and scene_edit_provenance.valid_extractor_after_edit(
                db,run,run.source,run.stage,fence,require_current=True,provisional_scope=True)
            or role=='continuity_reviewer' and not run.routing.get('provisional_base') and scene_review_provenance.valid_extractor_predecessor(
                db,run,run.source,run.stage,fence,require_current=True)
            or role=='continuity_reviewer' and scene_edit_provenance.ENABLED and scene_edit_provenance.valid_extraction_predecessor(
                db,run,run.source,run.stage,fence,require_current=True,provisional_scope=True)
            or role=='style_reviewer' and not run.routing.get('provisional_base') and scene_review_provenance.valid_continuity_predecessor(
                db,run,run.source,run.stage,fence,require_current=True)
            or role=='style_reviewer' and scene_edit_provenance.ENABLED and scene_edit_provenance.valid_continuity_predecessor(
                db,run,run.source,run.stage,fence,require_current=True,provisional_scope=True)
            or role=='quality' and not run.routing.get('provisional_base') and not (run.routing.get('scene_branch_pipeline') and run.routing.get('specialists')) and scene_review_provenance.valid_style_predecessor(
                db,run,run.source,run.stage,fence,require_current=True)
            or role=='quality_verifier' and not run.routing.get('provisional_base') and not (run.routing.get('scene_branch_pipeline') and run.routing.get('specialists')) and scene_review_provenance.valid_quality_predecessor(
                db,run,run.source,run.stage,fence,require_current=True)
            or role=='quality' and scene_edit_provenance.ENABLED and scene_edit_provenance.valid_style_predecessor(
                db,run,run.source,run.stage,fence,require_current=True,provisional_scope=True)
            or role=='quality_verifier' and scene_edit_provenance.ENABLED and scene_edit_provenance.valid_quality_predecessor(
                db,run,run.source,run.stage,fence,require_current=True,provisional_scope=True))):
            raise ValueError('Scene source transition is not authorized')
    scene=db.get(literature.Scene,run.scene_id)
    if not scene or scene.project_id!=run.project_id: raise ValueError('Scene is not confirmed')
    if run.source.get('branch_id') is not None:
        head,accepted_id=_branch_head(db,run,intent)
    else:
        head=_main_head(db,run.project_id,run.scene_id); accepted_id=scene.accepted_revision_id
        if not head or accepted_id!=head.accepted_revision_id:
            raise ValueError('Accepted scene head is not confirmed')
    if accepted_id is not None:
        accepted=db.get(literature.Revision,accepted_id)
        if not accepted or accepted.scene_id!=run.scene_id or accepted.sha256!=literature.digest(accepted.text):
            raise ValueError('Accepted scene revision is invalid')
    primary=run.routing.get('bindings',{}).get(role)
    choices=[primary,*primary.get('fallbacks',[])] if isinstance(primary,dict) else []
    if binding not in choices: raise ValueError('Scene stage binding is not authorized')
    value={'method':'scene-stage-start-v1','project_id':run.project_id,'run_id':run.id,'scene_id':run.scene_id,
           'fence':fence,'stage_index':run.stage,'role':role,'intent_id':intent.id,'intent_hash':intent.intent_hash,
           'body_hash':run.body_hash,'accepted_revision_id':accepted_id,
           'source':copy.deepcopy(run.source),'routing':copy.deepcopy(run.routing),
           'binding':copy.deepcopy(binding),'predecessor_snapshot':copy.deepcopy(run.steps)}
    return _append(db,run.project_id,run.id,fence,'start',value)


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
            or run.routing.get('sequence',[])[run.stage]!=role or _current_pipeline_source(db,run)!=run.source):
            raise ValueError('Scene stage request is stale')
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run_id))
        if run.source != intent.intent.get('initial_source'):
            from . import scene_writer_provenance, scene_review_provenance, scene_edit_provenance, scene_editor_resume
            from . import scene_next_review_provenance
            if (not scene_writer_provenance.ENABLED or not (
                _branch_specialist_source(db,run,role,fence,run.stage,require_current=True)
                or
                role=='extractor' and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                and run.routing.get('sequence',[])[:run.stage].count('editor')>=2
                and scene_edit_provenance.valid_second_extractor_boundary(db,run,active_fence=fence)
                or
                role=='continuity_reviewer' and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                and run.routing.get('sequence',[])[:run.stage].count('editor')==2
                and scene_edit_provenance.valid_second_extraction_predecessor(db,run,active_fence=fence)
                or
                role=='style_reviewer' and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                and run.routing.get('sequence',[])[:run.stage].count('editor')==2
                and scene_edit_provenance.valid_second_continuity_predecessor(db,run,active_fence=fence)
                or
                role in {'quality','quality_verifier'} and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                and not run.routing.get('specialists') and run.routing.get('sequence',[])[:run.stage].count('editor')==2
                and scene_next_review_provenance.valid(db,run,active_fence=fence)
                or
                role=='regression_original' and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                and scene_editor_resume.next_original_candidate(db,run,active_fence=fence)
                or
                role=='regression_previous' and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                and scene_editor_resume.next_candidate(db,run,active_fence=fence)
                or
                role=='editor' and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                and scene_edit_provenance.valid_first_verifier_before_next_edit(db,run,active_fence=fence)
                or
                role=='extractor' and not run.routing.get('provisional_base') and scene_writer_provenance.valid_extractor_after_writer(
                    db,run,run.source,run.stage,fence,require_current=True)
                or role=='extractor' and scene_edit_provenance.ENABLED and scene_edit_provenance.valid_extractor_after_edit(
                    db,run,run.source,run.stage,fence,require_current=True)
                or role=='continuity_reviewer' and not run.routing.get('provisional_base') and scene_review_provenance.valid_extractor_predecessor(
                    db,run,run.source,run.stage,fence,require_current=True)
            or role=='continuity_reviewer' and scene_edit_provenance.ENABLED and scene_edit_provenance.valid_extraction_predecessor(
                db,run,run.source,run.stage,fence,require_current=True)
            or role=='style_reviewer' and not run.routing.get('provisional_base') and scene_review_provenance.valid_continuity_predecessor(
                db,run,run.source,run.stage,fence,require_current=True)
            or role=='style_reviewer' and scene_edit_provenance.ENABLED and scene_edit_provenance.valid_continuity_predecessor(
                db,run,run.source,run.stage,fence,require_current=True)
            or role=='quality' and not run.routing.get('provisional_base') and not (run.routing.get('scene_branch_pipeline') and run.routing.get('specialists')) and scene_review_provenance.valid_style_predecessor(
                db,run,run.source,run.stage,fence,require_current=True)
            or role=='quality_verifier' and not run.routing.get('provisional_base') and not (run.routing.get('scene_branch_pipeline') and run.routing.get('specialists')) and scene_review_provenance.valid_quality_predecessor(
                db,run,run.source,run.stage,fence,require_current=True)
            or role=='quality' and scene_edit_provenance.ENABLED and scene_edit_provenance.valid_style_predecessor(
                db,run,run.source,run.stage,fence,require_current=True)
            or role=='quality_verifier' and scene_edit_provenance.ENABLED and scene_edit_provenance.valid_quality_predecessor(
                db,run,run.source,run.stage,fence,require_current=True))):
                raise ValueError('Scene source transition is not authorized')
        start=_checked_row(db,run_id,fence,'start')
        if (start.project_id!=project_id or start.data.get('role')!=role or start.data.get('binding')!=binding
            or start.data.get('source')!=run.source or start.data.get('routing')!=run.routing
            or start.data.get('predecessor_snapshot')!=run.steps or start.data.get('intent_id')!=intent.id
            or start.data.get('intent_hash')!=intent.intent_hash or start.data.get('body_hash')!=run.body_hash
            or start.data.get('stage_index')!=run.stage or start.data.get('fence')!=fence):
            raise ValueError('Scene stage attempt has no matching immutable start')
        from . import scene_quote_retry
        scene_quote_retry.verify_retry_request(db,run,fence,role,binding,payload,prompt,schema)
        value={'method':'scene-stage-plan-v1','project_id':project_id,'run_id':run_id,'scene_id':run.scene_id,
               'revision_id':run.source.get('scene_revision_id'),'stage_index':run.stage,'fence':fence,'role':role,
               'intent_id':intent.id,'intent_hash':intent.intent_hash,'source':copy.deepcopy(run.source),
               'routing':copy.deepcopy(run.routing),'binding':copy.deepcopy(binding),
               'accepted_revision_id':start.data.get('accepted_revision_id'),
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
            or _current_pipeline_source(db,run)!=run.source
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
        from . import specialist_source_guard
        guarded=bool(run and specialist_source_guard.required(run.routing,plan.data.get('role')))
        if guarded and not specialist_source_guard.lock(db,plan.project_id):
            raise ValueError('Specialist source guard unavailable or busy')
        if (not project or project.status!='active' or not run or run.status!='running' or run.fence!=fence
            or not scene_pipeline_intent.valid(db,run) or run.source!=plan.data.get('source')
            or run.routing!=plan.data.get('routing') or run.steps!=plan.data.get('predecessor_snapshot')
            or _current_pipeline_source(db,run)!=run.source):
            raise ValueError('Scene stage source changed before transport')
        scene=db.get(literature.Scene,run.scene_id)
        if run.source.get('branch_id') is not None:
            intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
            head,accepted_id=_branch_head(db,run,intent)
        else:
            head=_main_head(db,run.project_id,run.scene_id); accepted_id=scene.accepted_revision_id if scene else None
        if (not scene or not head or accepted_id!=plan.data.get('accepted_revision_id')
            or head.accepted_revision_id!=plan.data.get('accepted_revision_id')):
            raise ValueError('Accepted scene head changed before transport')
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
        if guarded:
            from . import scene_specialist_provenance
            if run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1' and plan.data.get('role')=='editor':
                from . import scene_edit_provenance, scene_editor_resume, inplace_resume
                predecessors=(scene_editor_resume.NEXT_AVAILABLE and scene_edit_provenance.valid_first_verifier_before_next_edit(db,run,active_fence=fence)
                              and inplace_resume._routing_current(db,run))
            elif run.routing.get('editor_regression_guard_method')=='editor-regression-source-fence-v1' and plan.data.get('role')=='regression_previous':
                from . import scene_editor_resume, inplace_resume
                candidate=(scene_editor_resume.next_candidate(db,run,active_fence=fence)
                           if run.routing.get('provisional_base') is not None and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                           else scene_editor_resume.candidate(db,run,active_fence=fence))
                predecessors=bool(scene_editor_resume.ENABLED and candidate and inplace_resume._routing_current(db,run))
            elif run.routing.get('editor_regression_guard_method')=='editor-regression-source-fence-v1' and plan.data.get('role')=='regression_original':
                from . import scene_editor_resume, inplace_resume
                candidate=(scene_editor_resume.next_original_candidate(db,run,active_fence=fence)
                           if run.routing.get('provisional_base') is not None and run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                           else scene_editor_resume.original_candidate(db,run,active_fence=fence))
                predecessors=bool(scene_editor_resume.ENABLED and scene_editor_resume.ORIGINAL_AVAILABLE
                                  and candidate and inplace_resume._routing_current(db,run))
            elif (run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                  and run.routing.get('sequence',[])[:run.stage].count('editor')>=2 and plan.data.get('role')=='extractor'):
                from . import scene_edit_provenance, scene_editor_resume, inplace_resume
                from . import scene_pipeline_preflight
                predecessors=(scene_editor_resume.NEXT_AVAILABLE and scene_edit_provenance.valid_second_extractor_boundary(db,run,active_fence=fence)
                              and inplace_resume._routing_current(db,run)
                              and scene_pipeline_preflight.extraction_allowed(db,run) is True)
            elif (run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                  and run.routing.get('sequence',[])[:run.stage].count('editor')==2 and plan.data.get('role')=='continuity_reviewer'):
                from . import scene_edit_provenance, scene_editor_resume, inplace_resume
                predecessors=(scene_editor_resume.NEXT_AVAILABLE and scene_edit_provenance.valid_second_extraction_predecessor(
                    db,run,active_fence=fence) and inplace_resume._routing_current(db,run))
            elif (run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                  and run.routing.get('sequence',[])[:run.stage].count('editor')==2 and plan.data.get('role')=='style_reviewer'):
                from . import scene_edit_provenance, scene_editor_resume, inplace_resume
                predecessors=(scene_editor_resume.NEXT_AVAILABLE and scene_edit_provenance.valid_second_continuity_predecessor(
                    db,run,active_fence=fence) and inplace_resume._routing_current(db,run))
            elif (run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                  and not run.routing.get('specialists') and run.routing.get('sequence',[])[:run.stage].count('editor')==2
                  and plan.data.get('role') in {'quality','quality_verifier'}):
                from . import scene_next_review_provenance, scene_editor_resume, inplace_resume
                predecessors=(scene_editor_resume.NEXT_AVAILABLE and scene_next_review_provenance.valid(
                    db,run,active_fence=fence) and inplace_resume._routing_current(db,run))
            elif (run.routing.get('editor_regression_guard_method')=='editor-regression-source-fence-v1'
                  and run.routing.get('provisional_base') is not None
                  and plan.data.get('role') in {'extractor','continuity_reviewer','style_reviewer','quality','quality_verifier'}):
                from . import scene_edit_resume
                predecessors=scene_edit_resume.valid_boundary(db,run,active_fence=fence)
            elif run.routing.get('branch_writer_guard_method')=='scene-branch-writer-source-fence-v1' and plan.data.get('role')=='writer':
                from . import scene_branch_contract
                intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
                predecessors=bool(intent and run.stage==0 and scene_branch_contract.current(db,run,intent.intent.get('branch_ancestry')))
            elif run.routing.get('branch_writer_guard_method')=='scene-branch-writer-source-fence-v1' and plan.data.get('role')=='extractor':
                from . import scene_pipeline_preflight, scene_writer_provenance, scene_resume
                link=db.scalar(select(scene_resume.SceneResumeIntent).where(scene_resume.SceneResumeIntent.run_id==run.id))
                author=(scene_resume.valid(db,run,link) if link is not None and isinstance(link.intent,dict)
                        and link.intent.get('version')=='writer-resume-v1' else
                        scene_writer_provenance.valid_extractor_after_writer(db,run,run.source,run.stage,fence,require_current=True))
                predecessors=scene_pipeline_preflight.extraction_allowed(db,run) is True and author
            elif (run.routing.get('branch_writer_guard_method')=='scene-branch-writer-source-fence-v1'
                  and run.routing.get('specialists') and plan.data.get('role') in {*lqe_specialists.ROLES,'quality','quality_verifier'}):
                from . import scene_branch_specialist_provenance
                predecessors=scene_branch_specialist_provenance.valid_predecessors(db,run,fence,require_current=True)
            elif (run.routing.get('branch_writer_guard_method')=='scene-branch-writer-source-fence-v1'
                  and plan.data.get('role') in {'continuity_reviewer','style_reviewer','quality','quality_verifier'}
                  and run.retry_of):
                from . import writer_resume
                predecessors=writer_resume.stage_predecessor(db,run,plan.data['role'])
            elif run.routing.get('branch_writer_guard_method')=='scene-branch-writer-source-fence-v1' and plan.data.get('role')=='continuity_reviewer':
                from . import scene_review_provenance
                predecessors=scene_review_provenance.valid_extractor_predecessor(db,run,run.source,run.stage,fence,require_current=True)
            elif run.routing.get('branch_writer_guard_method')=='scene-branch-writer-source-fence-v1' and plan.data.get('role')=='style_reviewer':
                from . import scene_review_provenance
                predecessors=scene_review_provenance.valid_continuity_predecessor(db,run,run.source,run.stage,fence,require_current=True)
            elif run.routing.get('branch_writer_guard_method')=='scene-branch-writer-source-fence-v1' and plan.data.get('role') in {'quality','quality_verifier'}:
                from . import scene_review_provenance
                check=(scene_review_provenance.valid_style_predecessor if plan.data['role']=='quality'
                       else scene_review_provenance.valid_quality_predecessor)
                predecessors=check(db,run,run.source,run.stage,fence,require_current=True)
            elif run.routing.get('review_extractor_guard_method')=='review-extractor-source-fence-v1' and plan.data.get('role')=='extractor':
                from . import scene_pipeline_preflight, scene_resume
                predecessors=scene_pipeline_preflight.extraction_allowed(db,run) is True
                row=db.scalar(select(scene_resume.SceneResumeIntent).where(scene_resume.SceneResumeIntent.run_id==run.id))
                if row is not None: predecessors=bool(predecessors and scene_resume.valid(db,run,row))
            elif run.routing.get('review_extractor_guard_method')=='review-extractor-source-fence-v1' and plan.data.get('role')=='continuity_reviewer':
                from . import review_v2_evidence
                predecessors=review_v2_evidence.predecessor(db,run)
            elif run.routing.get('review_extractor_guard_method')=='review-extractor-source-fence-v1' and plan.data.get('role')=='style_reviewer':
                from . import scene_resume, review_v2_evidence
                row=db.scalar(select(scene_resume.SceneResumeIntent).where(scene_resume.SceneResumeIntent.run_id==run.id))
                predecessors=(scene_resume.valid(db,run,row) if row is not None and isinstance(row.intent,dict)
                              and row.intent.get('version')=='scene-resume-continuity-v1'
                              else bool(review_v2_evidence.continuity(db,run)))
            elif run.routing.get('lqe_resume_guard_method') is not None:
                from . import lqe_resume_link
                predecessors=lqe_resume_link.valid(db,run)
            else:
                predecessors=scene_specialist_provenance.valid_predecessors(db,run,fence,require_current=True)
            if (not specialist_source_guard.current_binding(db,plan.data.get('binding'),plan.data.get('role'))
                or not predecessors):
                raise ValueError('Specialist predecessor changed before transport')
        guard_id=literature.uid() if guarded and value.get('within_limit') else None
        data={'method':'scene-stage-wire-v1',
                'plan_id':plan.id,'plan_hash':plan.data_hash,'dispatch_id':delivery.id,
                'dispatch_hash':delivery.data_hash,'verification':'unverified_adapter_metadata','wire':copy.deepcopy(value)}
        if guard_id:
            data['source_fence']={'method':'specialist-source-fence-v1','id':guard_id,'run_id':run_id,'fence':fence}
        wire=_append(db,plan.project_id,run_id,fence,'wire',data)
        if guard_id:
            specialist_source_guard.begin(db,run,wire,guard_id)
    return True


def receipt(run_id, fence, raw):
    """Store a non-authoritative response without waiting on the project row."""
    from . import jobs
    with jobs.SessionLocal.begin() as db:
        return receipt_in_transaction(db,run_id,fence,raw,wait=True)


def receipt_in_transaction(db,run_id,fence,raw,*,wait):
    plan=_checked_row(db,run_id,fence,'plan'); delivery=_checked_row(db,run_id,fence,'dispatch')
    _checked_origin(db,plan,delivery)
    if not archive_receipt_lock(db,plan.project_id,wait=wait):
        raise ValueError('Scene stage archive is busy')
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
    from . import specialist_source_guard
    if (specialist_source_guard.required(plan.data.get('routing'),plan.data.get('role'))
        and not (plan.data.get('role') in {'extractor','continuity_reviewer','style_reviewer'} and plan.data.get('routing',{}).get('review_extractor_guard_method')=='review-extractor-source-fence-v1')
        and not (plan.data.get('role') in {'writer','extractor','continuity_reviewer','style_reviewer','quality','quality_verifier',*lqe_specialists.ROLES} and plan.data.get('routing',{}).get('branch_writer_guard_method')=='scene-branch-writer-source-fence-v1')
        and not (plan.data.get('role') in {'regression_previous','regression_original'} and plan.data.get('routing',{}).get('editor_regression_guard_method')=='editor-regression-source-fence-v1')
        and not (plan.data.get('role')=='editor' and plan.data.get('routing',{}).get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1')
        and not (plan.data.get('role') in {'extractor','continuity_reviewer','style_reviewer','quality','quality_verifier'}
                 and plan.data.get('routing',{}).get('editor_regression_guard_method')=='editor-regression-source-fence-v1'
                 and plan.data.get('routing',{}).get('provisional_base') is not None)):
        specialist_source_guard.complete(db,plan,route)
    _append(db,plan.project_id,run_id,fence,'receipt',{'method':'scene-stage-receipt-v1',
            'plan_id':plan.id,'plan_hash':plan.data_hash,'dispatch_id':delivery.id,
            'dispatch_hash':delivery.data_hash,'wire_id':wire_id,'wire_hash':wire_hash,'response':copy.deepcopy(raw)})
    return True

def verify_extractor_result(plan,raw,record,facts,revision):
    from types import SimpleNamespace
    from . import extraction_basis, extraction_quotes, jobs
    from .assertion_anchors import extraction_fingerprint
    from .portable_story_event import FACT_FIELDS
    try:
        source=plan['source']
        parsed=jobs.Extraction.model_validate_json(raw['raw_response']).model_dump()
        output=extraction_quotes.resolve(source['text'],parsed)
        ids=record['extraction']['ids']
        rejected=record['extraction'].get('rejected')
        reasons={'INVALID_PROPOSAL','INVALID_KNOWLEDGE_PROVENANCE','UNKNOWN_KNOWLEDGE_SOURCE','INVALID_OR_AMBIGUOUS_EVIDENCE'}
        if (not isinstance(rejected,list) or any(not isinstance(row,dict) or set(row)!={'index','reason'}
            or type(row['index']) is not int or row['index']<0 or row['index']>=len(output['facts'])
            or row['reason'] not in reasons for row in rejected)
            or len({row['index'] for row in rejected})!=len(rejected)
            or record['extraction'].get('status')!=('INCONCLUSIVE' if rejected else 'PROPOSED')):
            raise ValueError('Invalid rejected extraction results')
        rejected_ids={row['index'] for row in rejected}
        for row in rejected:
            if row['reason']=='INVALID_OR_AMBIGUOUS_EVIDENCE':
                quote=output['facts'][row['index']].get('quote')
                if isinstance(quote,str) and source['text'].count(quote)==1:
                    raise ValueError('Valid quote was marked rejected')
        saved_items=[item for index,item in enumerate(output['facts']) if index not in rejected_ids]
        basis_ids=extraction_basis.allowed_ids(source,plan['routing'].get('configuration',{}))
        if basis_ids is not None and any(item.get('basis_event_id') is not None
                                         and item['basis_event_id'] not in basis_ids for item in saved_items):
            raise ValueError('Unknown knowledge basis was saved')
        if (plan['role']!='extractor' or not matching_actual_model(plan,raw)
            or record.get('role')!='extractor' or record.get('status')!='succeeded'
            or record.get('output')!=output or not extraction_quotes.verify(source['text'],record)
            or any(record.get(k)!=raw.get(k) for k in ('provider','model','actual_model','transport','response_id'))
            or record.get('source_hash')!=plan['request_hash'] or record.get('prompt_sha256')!=plan['prompt_hash']
            or record.get('schema_sha256')!=plan['schema_hash']
            or record.get('target_revision_id')!=source['scene_revision_id']
            or record.get('source_manifest_hash')!=literature.manifest_hash(source)
            or not isinstance(ids,list) or not isinstance(facts,list)
            or len(ids)!=len(set(ids)) or len(ids)!=len(saved_items) or len(ids)!=len(facts)
            or not revision or revision.id!=source['scene_revision_id'] or revision.scene_id!=source['scene_id']
            or revision.text!=source['text'] or revision.sha256!=literature.digest(revision.text)):
            raise ValueError('Invalid extractor result')
        if jobs.extractor_quote_selection(plan['routing'].get('configuration',{})):
            if record.get('provider_output')!=parsed: raise ValueError('Invalid selected quote response')
        elif record.get('provider_output') is not None or any(x.get('source_quote_id') is not None for x in parsed['facts']):
            raise ValueError('Unexpected selected quote response')
        for saved,item,fact_id in zip(facts,saved_items,ids):
            if (not isinstance(saved,dict) or set(saved)!=set(FACT_FIELDS) or saved['id']!=fact_id
                or saved['project_id']!=source['project_id'] or saved['source_revision_id']!=revision.id
                or saved['source_type']!='model_extraction'
                or any(saved[k]!=item.get(k) for k in ('subject','predicate','value','quote','modality','holder','basis_event_id'))):
                raise ValueError('Invalid extracted fact')
            extraction_fingerprint(SimpleNamespace(**saved),revision)
    except Exception as exc:
        raise ValueError('Extractor result is not supported by its receipt') from exc
    return True


def capture_extractor_result(db,run,fence,record):
    from .portable_story_event import FACT_FIELDS
    plan=_checked_row(db,run.id,fence,'plan')
    dispatch=_checked_row(db,run.id,fence,'dispatch')
    receipt=_checked_row(db,run.id,fence,'receipt')
    second=(run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and run.routing.get('sequence',[])[:run.stage].count('editor')>=2)
    _checked_origin(db,plan,dispatch,provisional_scope=second)
    if (receipt.project_id!=run.project_id or receipt.data.get('plan_id')!=plan.id
        or receipt.data.get('plan_hash')!=plan.data_hash or receipt.data.get('dispatch_id')!=dispatch.id
        or receipt.data.get('dispatch_hash')!=dispatch.data_hash):
        raise ValueError('Extractor receipt does not match the recorded request')
    ids=record.get('extraction',{}).get('ids',[])
    facts=[db.get(literature.Fact,item) for item in ids]
    if any(fact is None for fact in facts): raise ValueError('Missing extracted fact')
    snapshot=[{key:getattr(fact,key) for key in FACT_FIELDS} for fact in facts]
    verify_extractor_result(plan.data,receipt.data.get('response'),record,snapshot,
                            db.get(literature.Revision,run.source.get('scene_revision_id')))
    return _append(db,run.project_id,run.id,fence,'extract_result',{
        'method':'scene-extractor-result-v1','plan_id':plan.id,'plan_hash':plan.data_hash,
        'receipt_id':receipt.id,'receipt_hash':receipt.data_hash,
        'record':copy.deepcopy(record),'facts':snapshot})


def verify_continuity_result(plan,raw,record,validation,revision):
    from . import jobs
    try:
        source=plan['source']
        routing=plan['routing']
        if routing.get('fact_state_review_method'):
            from .fact_state_review import METHOD as STATE_METHOD
            from .fact_span_coverage import METHOD as SPAN_METHOD
            if routing['fact_state_review_method']!=STATE_METHOD or routing.get('extraction_span_method')!=SPAN_METHOD:
                raise ValueError('Unsupported fact-state review contract')
            cls=jobs.FactStateContinuityReport
        else:
            cls=jobs.SpanContinuityReport if routing.get('extraction_span_method') else jobs.ContinuityReport
        output=cls.model_validate_json(raw['raw_response']).model_dump()
        issues=[{**finding,'evidence_status':'verified_quote' if finding.get('quote') and finding['quote'] in revision.text
                 else 'INVALID_EVIDENCE'} for finding in output['findings']]
        coverage={'role':'continuity_reviewer','branch_id':source.get('branch_id'),'summary':str(output.get('summary','')),
                  'reason':'Обязательные стадии и проверка evidence не завершены'}
        if (plan['role']!='continuity_reviewer' or not matching_actual_model(plan,raw)
            or record.get('role')!='continuity_reviewer' or record.get('status')!='succeeded'
            or record.get('output')!=output or any(record.get(k)!=raw.get(k)
                for k in ('provider','model','actual_model','transport','response_id'))
            or record.get('source_hash')!=plan['request_hash'] or record.get('prompt_sha256')!=plan['prompt_hash']
            or record.get('schema_sha256')!=plan['schema_hash']
            or record.get('target_revision_id')!=source['scene_revision_id']
            or record.get('source_manifest_hash')!=literature.manifest_hash(source)
            or not revision or revision.id!=source['scene_revision_id'] or revision.scene_id!=source['scene_id']
            or revision.text!=source['text'] or revision.sha256!=literature.digest(revision.text)
            or not isinstance(validation,dict) or set(validation)!={'id','project_id','scene_id','revision_id','status','coverage','issues'}
            or validation['id']!=record.get('validation_id') or validation['project_id']!=source['project_id']
            or validation['scene_id']!=source['scene_id'] or validation['revision_id']!=revision.id
            or validation['status']!='INCONCLUSIVE' or validation['coverage']!=coverage or validation['issues']!=issues):
            raise ValueError('Invalid continuity review result')
    except Exception as exc:
        raise ValueError('Continuity review does not match its receipt') from exc
    return True


def capture_continuity_result(db,run,fence,record):
    from . import jobs, scene_review_provenance
    plan=_checked_row(db,run.id,fence,'plan')
    dispatch=_checked_row(db,run.id,fence,'dispatch')
    receipt=_checked_row(db,run.id,fence,'receipt')
    second=(run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and run.routing.get('sequence',[])[:run.stage].count('editor')==2)
    _checked_origin(db,plan,dispatch,provisional_scope=second)
    if (receipt.project_id!=run.project_id or receipt.data.get('plan_id')!=plan.id
        or receipt.data.get('plan_hash')!=plan.data_hash or receipt.data.get('dispatch_id')!=dispatch.id
        or receipt.data.get('dispatch_hash')!=dispatch.data_hash):
        raise ValueError('Review receipt does not match the recorded request')
    if run.source!=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
        scene_pipeline_intent.ScenePipelineIntent.run_id==run.id)).intent.get('initial_source'):
        from . import scene_edit_provenance
        writer=scene_review_provenance.valid_extractor_predecessor(db,run,run.source,run.stage,fence,require_current=True)
        edit=(scene_edit_provenance.ENABLED and scene_edit_provenance.valid_extraction_predecessor(
            db,run,run.source,run.stage,fence,require_current=True,provisional_scope=True)) if not second else (
            scene_edit_provenance.ENABLED and scene_edit_provenance.valid_second_extraction_predecessor(
                db,run,active_fence=fence,provisional_scope=True,allow_result=True))
        if not writer and not edit: raise ValueError('Review extractor predecessor changed after dispatch')
        identity={'model':record.get('actual_model')}
        if not ((writer and scene_review_provenance.different_writer_model(db,run,identity)) or
                (edit and (scene_edit_provenance.different_second_cycle_editors(db,run,identity) if second
                           else scene_edit_provenance.different_editor_model(db,run,identity)))):
            raise ValueError('Review model is not independent from author')
    validation=db.get(literature.Validation,record.get('validation_id'))
    if not validation: raise ValueError('Missing review validation')
    snapshot={key:getattr(validation,key) for key in ('id','project_id','scene_id','revision_id','status','coverage','issues')}
    verify_continuity_result(plan.data,receipt.data.get('response'),record,snapshot,
                             db.get(literature.Revision,run.source.get('scene_revision_id')))
    return _append(db,run.project_id,run.id,fence,'review_result',{
        'method':'scene-continuity-result-v1','plan_id':plan.id,'plan_hash':plan.data_hash,
        'receipt_id':receipt.id,'receipt_hash':receipt.data_hash,
        'record':copy.deepcopy(record),'validation':snapshot})


def verify_style_result(plan,raw,record,validation,revision):
    from . import jobs
    try:
        source=plan['source']
        cls=(jobs.FactStateStyleReport if plan['routing'].get('fact_state_review_method') else
             jobs.SpanStyleReport if plan['routing'].get('extraction_span_method') else jobs.Report)
        output=cls.model_validate_json(raw['raw_response']).model_dump()
        issues=[{**finding,'evidence_status':'verified_quote' if finding.get('quote') and finding['quote'] in revision.text
                 else 'INVALID_EVIDENCE'} for finding in output['findings']]
        coverage={'role':'style_reviewer','branch_id':source.get('branch_id'),'summary':str(output.get('summary','')),
                  'reason':'Обязательные стадии и проверка evidence не завершены'}
        if (plan['role']!='style_reviewer' or not matching_actual_model(plan,raw)
            or record.get('role')!='style_reviewer' or record.get('status')!='succeeded'
            or record.get('output')!=output or any(record.get(k)!=raw.get(k)
                for k in ('provider','model','actual_model','transport','response_id'))
            or record.get('source_hash')!=plan['request_hash'] or record.get('prompt_sha256')!=plan['prompt_hash']
            or record.get('schema_sha256')!=plan['schema_hash']
            or record.get('target_revision_id')!=source['scene_revision_id']
            or record.get('source_manifest_hash')!=literature.manifest_hash(source)
            or not revision or revision.id!=source['scene_revision_id'] or revision.scene_id!=source['scene_id']
            or revision.text!=source['text'] or revision.sha256!=literature.digest(revision.text)
            or not isinstance(validation,dict) or set(validation)!={'id','project_id','scene_id','revision_id','status','coverage','issues'}
            or validation['id']!=record.get('validation_id') or validation['project_id']!=source['project_id']
            or validation['scene_id']!=source['scene_id'] or validation['revision_id']!=revision.id
            or validation['status']!='INCONCLUSIVE' or validation['coverage']!=coverage or validation['issues']!=issues):
            raise ValueError('Invalid continuity review result')
    except Exception as exc:
        raise ValueError('Style review does not match its receipt') from exc
    return True


def verify_style_candidate(plan,raw,record,revision):
    """Verify bytes and revision only; never treat a self-review as validation."""
    from . import jobs
    try:
        source=plan['source']
        cls=(jobs.FactStateStyleReport if plan['routing'].get('fact_state_review_method') else
             jobs.SpanStyleReport if plan['routing'].get('extraction_span_method') else jobs.Report)
        output=cls.model_validate_json(raw['raw_response']).model_dump()
        if (plan.get('role')!='style_reviewer' or not matching_actual_model(plan,raw)
            or record.get('role')!='style_reviewer' or record.get('status')!='provisional'
            or 'validation_id' in record or record.get('output')!=output
            or any(record.get(k)!=raw.get(k) for k in ('provider','model','actual_model','transport','response_id'))
            or record.get('source_hash')!=plan.get('request_hash') or record.get('prompt_sha256')!=plan.get('prompt_hash')
            or record.get('schema_sha256')!=plan.get('schema_hash')
            or record.get('target_revision_id')!=source.get('scene_revision_id')
            or record.get('source_manifest_hash')!=literature.manifest_hash(source)
            or not revision or revision.id!=source.get('scene_revision_id') or revision.scene_id!=source.get('scene_id')
            or revision.text!=source.get('text') or revision.sha256!=literature.digest(revision.text)):
            raise ValueError('Invalid provisional review')
    except Exception as exc:
        raise ValueError('Provisional style review does not match its receipt') from exc
    return True


def capture_style_candidate(db,run,fence,record):
    """Persist an untrusted self-review candidate, with no report or promotion."""
    from . import jobs, scene_review_provenance
    plan=_checked_row(db,run.id,fence,'plan'); dispatch=_checked_row(db,run.id,fence,'dispatch')
    receipt=_checked_row(db,run.id,fence,'receipt'); _checked_origin(db,plan,dispatch)
    intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
    if (not intent or intent.intent.get('self_style_candidate_method')!='style-self-candidate-v1'
        or receipt.project_id!=run.project_id or receipt.data.get('plan_id')!=plan.id
        or receipt.data.get('plan_hash')!=plan.data_hash or receipt.data.get('dispatch_id')!=dispatch.id
        or receipt.data.get('dispatch_hash')!=dispatch.data_hash
        or not scene_review_provenance.valid_continuity_predecessor(db,run,run.source,run.stage,fence,require_current=True)):
        raise ValueError('Provisional style predecessor is not confirmed')
    writers=[s for s in run.steps if isinstance(s,dict) and s.get('role')=='writer' and s.get('status')=='succeeded']
    if (len(writers)!=1 or not writers[0].get('actual_model') or not record.get('actual_model')
        or not jobs.quality_identity_overlap({'model':writers[0]['actual_model']},{'model':record['actual_model']})):
        raise ValueError('Provisional style review is not the author model')
    verify_style_candidate(plan.data,receipt.data.get('response'),record,db.get(literature.Revision,run.source.get('scene_revision_id')))
    return _append(db,run.project_id,run.id,fence,'style_candidate',{
        'method':'style-self-candidate-v1','plan_id':plan.id,'plan_hash':plan.data_hash,
        'receipt_id':receipt.id,'receipt_hash':receipt.data_hash,'record':copy.deepcopy(record)})


def capture_style_result(db,run,fence,record):
    from . import scene_review_provenance
    plan=_checked_row(db,run.id,fence,'plan')
    dispatch=_checked_row(db,run.id,fence,'dispatch')
    receipt=_checked_row(db,run.id,fence,'receipt')
    second=(run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and run.routing.get('sequence',[])[:run.stage].count('editor')==2)
    _checked_origin(db,plan,dispatch,provisional_scope=second)
    if (receipt.project_id!=run.project_id or receipt.data.get('plan_id')!=plan.id
        or receipt.data.get('plan_hash')!=plan.data_hash or receipt.data.get('dispatch_id')!=dispatch.id
        or receipt.data.get('dispatch_hash')!=dispatch.data_hash):
        raise ValueError('Review receipt does not match the recorded request')
    if run.source!=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
        scene_pipeline_intent.ScenePipelineIntent.run_id==run.id)).intent.get('initial_source'):
        from . import scene_edit_provenance
        writer=scene_review_provenance.valid_continuity_predecessor(db,run,run.source,run.stage,fence,require_current=True)
        edit=(scene_edit_provenance.ENABLED and scene_edit_provenance.valid_continuity_predecessor(
            db,run,run.source,run.stage,fence,require_current=True,provisional_scope=True)) if not second else (
            scene_edit_provenance.ENABLED and scene_edit_provenance.valid_second_continuity_predecessor(
                db,run,active_fence=fence,provisional_scope=True,allow_result=True))
        if not writer and not edit: raise ValueError('Review predecessor changed after dispatch')
        identity={'model':record.get('actual_model')}
        if not ((writer and scene_review_provenance.different_writer_model(db,run,identity)) or
                (edit and (scene_edit_provenance.different_second_cycle_editors(db,run,identity) if second
                           else scene_edit_provenance.different_editor_model(db,run,identity)))):
            raise ValueError('Review model is not independent from author')
    validation=db.get(literature.Validation,record.get('validation_id'))
    if not validation: raise ValueError('Missing review validation')
    snapshot={key:getattr(validation,key) for key in ('id','project_id','scene_id','revision_id','status','coverage','issues')}
    verify_style_result(plan.data,receipt.data.get('response'),record,snapshot,
                             db.get(literature.Revision,run.source.get('scene_revision_id')))
    return _append(db,run.project_id,run.id,fence,'review_result',{
        'method':'scene-style-result-v1','plan_id':plan.id,'plan_hash':plan.data_hash,
        'receipt_id':receipt.id,'receipt_hash':receipt.data_hash,
        'record':copy.deepcopy(record),'validation':snapshot})


def capture_specialist_result(db,run,fence,record):
    """Record one independently reproducible specialist observation."""
    from .scene_lqe_evidence import verify_specialist
    plan=_checked_row(db,run.id,fence,'plan')
    dispatch=_checked_row(db,run.id,fence,'dispatch')
    receipt=_checked_row(db,run.id,fence,'receipt')
    _checked_origin(db,plan,dispatch)
    if (receipt.project_id!=run.project_id or receipt.data.get('plan_id')!=plan.id
        or receipt.data.get('plan_hash')!=plan.data_hash or receipt.data.get('dispatch_id')!=dispatch.id
        or receipt.data.get('dispatch_hash')!=dispatch.data_hash):
        raise ValueError('Specialist receipt does not match the recorded request')
    verify_specialist(plan.data,receipt.data.get('response'),record,
                      db.get(literature.Revision,run.source.get('scene_revision_id')))
    return _append(db,run.project_id,run.id,fence,'special_result',{
        'method':'scene-specialist-result-v1','plan_id':plan.id,'plan_hash':plan.data_hash,
        'receipt_id':receipt.id,'receipt_hash':receipt.data_hash,'record':copy.deepcopy(record)})


def capture_quality_result(db,run,fence,record,*,writer_origin=None):
    from . import scene_edit_provenance, scene_lqe_evidence, scene_next_review_provenance
    plan=_checked_row(db,run.id,fence,'plan')
    dispatch=_checked_row(db,run.id,fence,'dispatch')
    receipt=_checked_row(db,run.id,fence,'receipt')
    second=(run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and not run.routing.get('specialists') and run.routing.get('sequence',[])[:run.stage].count('editor')==2)
    _checked_origin(db,plan,dispatch,provisional_scope=second)
    if (receipt.project_id!=run.project_id or receipt.data.get('plan_id')!=plan.id
        or receipt.data.get('plan_hash')!=plan.data_hash or receipt.data.get('dispatch_id')!=dispatch.id
        or receipt.data.get('dispatch_hash')!=dispatch.data_hash):
        raise ValueError('Literary receipt does not match request')
    if writer_origin is not None:
        from . import writer_resume, scene_review_provenance
        from . import scene_branch_specialist_provenance
        predecessor=(scene_branch_specialist_provenance.valid_predecessors(db,run,fence,require_current=True)
                     if writer_origin.id==run.id and run.routing.get('scene_branch_pipeline') and run.routing.get('specialists') else
                     scene_review_provenance.valid_style_predecessor(db,run,run.source,run.stage,fence,require_current=True)
                     if writer_origin.id==run.id else writer_resume.style_predecessor(db,run,writer_origin))
        if (not predecessor
            or not scene_review_provenance.different_writer_model(db,writer_origin,{'model':record.get('actual_model')})):
            raise ValueError('Literary predecessor or independent author changed')
    elif plan.data.get('source')==db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
        scene_pipeline_intent.ScenePipelineIntent.run_id==run.id)).intent.get('initial_source'):
        from . import scene_initial_provenance, scene_specialist_provenance, lqe_independent
        previous=(scene_specialist_provenance.valid_predecessors(db,run,fence,require_current=True)
                  if run.routing.get('specialists') else scene_initial_provenance.valid(db,run,run.stage,fence,require_current=True))
        if (not previous
            or not lqe_independent.independent_source_author(run.source,record)):
            raise ValueError('Literary predecessor or independent source author is not confirmed')
    else:
        previous=(scene_next_review_provenance.valid(db,run,active_fence=fence,provisional_scope=True,allow_result=True)
                  if second else scene_edit_provenance.valid_style_predecessor(db,run,run.source,run.stage,fence,
                                                                               require_current=True,provisional_scope=True))
        if not previous:
            raise ValueError('Literary predecessor changed after dispatch')
        identity={'model':record.get('actual_model')}
        if not (scene_edit_provenance.different_second_cycle_editors(db,run,identity) if second
                else scene_edit_provenance.different_editor_model(db,run,identity)):
            raise ValueError('Literary model is not independent from editor')
    scene_lqe_evidence.verify_primary(plan.data,receipt.data.get('response'),record,
                                     db.get(literature.Revision,run.source.get('scene_revision_id')))
    return _append(db,run.project_id,run.id,fence,'quality_result',{
        'method':'scene-quality-result-v1','plan_id':plan.id,'plan_hash':plan.data_hash,
        'receipt_id':receipt.id,'receipt_hash':receipt.data_hash,'record':copy.deepcopy(record)})


def capture_quality_verifier_result(db,run,fence,record,*,writer_origin=None):
    from . import scene_edit_provenance, scene_lqe_evidence, scene_next_review_provenance
    plan=_checked_row(db,run.id,fence,'plan')
    dispatch=_checked_row(db,run.id,fence,'dispatch')
    receipt=_checked_row(db,run.id,fence,'receipt')
    second=(run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
            and not run.routing.get('specialists') and run.routing.get('sequence',[])[:run.stage].count('editor')==2)
    _checked_origin(db,plan,dispatch,provisional_scope=second)
    if (receipt.project_id!=run.project_id or receipt.data.get('plan_id')!=plan.id
        or receipt.data.get('plan_hash')!=plan.data_hash or receipt.data.get('dispatch_id')!=dispatch.id
        or receipt.data.get('dispatch_hash')!=dispatch.data_hash):
        raise ValueError('Independent literary receipt does not match request')
    if writer_origin is not None:
        from . import writer_resume, scene_review_provenance
        from . import scene_branch_specialist_provenance
        predecessor=(scene_branch_specialist_provenance.valid_predecessors(db,run,fence,require_current=True)
                     if writer_origin.id==run.id and run.routing.get('scene_branch_pipeline') and run.routing.get('specialists') else
                     scene_review_provenance.valid_quality_predecessor(db,run,run.source,run.stage,fence,require_current=True)
                     if writer_origin.id==run.id else writer_resume.quality_predecessor(db,run,writer_origin))
        if (not predecessor
            or not scene_review_provenance.different_writer_model(db,writer_origin,{'model':record.get('actual_model')})):
            raise ValueError('Literary primary predecessor or author changed')
    elif plan.data.get('source')==db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
        scene_pipeline_intent.ScenePipelineIntent.run_id==run.id)).intent.get('initial_source'):
        from . import scene_initial_provenance, scene_specialist_provenance, lqe_independent
        if run.routing.get('lqe_resume_guard_method') is not None:
            from . import lqe_resume_link
            previous=lqe_resume_link.valid(db,run)
        else:
            previous=(scene_specialist_provenance.valid_predecessors(db,run,fence,require_current=True)
                      if run.routing.get('specialists') else scene_initial_provenance.valid(db,run,run.stage,fence,require_current=True))
        if (not previous
            or not lqe_independent.independent_source_author(run.source,record)):
            raise ValueError('Independent predecessor or source author is not confirmed')
    else:
        previous=(scene_next_review_provenance.valid(db,run,active_fence=fence,provisional_scope=True,allow_result=True)
                  if second else scene_edit_provenance.valid_quality_predecessor(db,run,run.source,run.stage,fence,
                                                                                 require_current=True,provisional_scope=True))
        if not previous:
            raise ValueError('Literary primary predecessor changed after dispatch')
        identity={'model':record.get('actual_model')}
        if not (scene_edit_provenance.different_second_cycle_editors(db,run,identity) if second
                else scene_edit_provenance.different_editor_model(db,run,identity)):
            raise ValueError('Independent literary model is the editor')
    verified_author=writer_resume.author_identity(db,writer_origin) if writer_origin is not None else None
    scene_lqe_evidence.verify_independent(plan.data,receipt.data.get('response'),record,
                                         db.get(literature.Revision,run.source.get('scene_revision_id')),
                                         verified_author=verified_author)
    return _append(db,run.project_id,run.id,fence,'quality_result',{
        'method':'scene-quality-verifier-result-v1','plan_id':plan.id,'plan_hash':plan.data_hash,
        'receipt_id':receipt.id,'receipt_hash':receipt.data_hash,'record':copy.deepcopy(record)})


def capture_final_result(db,run,fence,report):
    """Record the ordinary formal validation without accepting the scene."""
    quality=_checked_row(db,run.id,fence,'quality_result')
    if quality.data.get('method')!='scene-quality-verifier-result-v1' or not isinstance(report,dict):
        raise ValueError('Final validation lacks an independent literary result')
    validation=db.get(literature.Validation,report.get('id'))
    if (not validation or validation.project_id!=run.project_id or validation.scene_id!=run.scene_id
        or validation.revision_id!=run.source.get('scene_revision_id')
        or any(getattr(validation,k)!=report.get(k) for k in ('id','scene_id','revision_id','status','coverage','issues'))):
        raise ValueError('Final validation does not match the saved report')
    snapshot={key:copy.deepcopy(getattr(validation,key)) for key in
              ('id','project_id','scene_id','revision_id','status','coverage','issues')}
    return _append(db,run.project_id,run.id,fence,'final_result',{
        'method':'scene-final-result-v1','quality_id':quality.id,'quality_hash':quality.data_hash,
        'source_hash':literature.manifest_hash(run.source),'validation':snapshot})


def capture_writer_transition(db, run, fence, record, before_source, before_accepted):
    """Record an inert draft transition in the same transaction as the draft.

    It is not a permission to reuse checks or advance to the next snapshot.
    """
    from . import writer_text_context

    plan=_checked_row(db,run.id,fence,'plan')
    delivery=_checked_row(db,run.id,fence,'dispatch')
    response=_checked_row(db,run.id,fence,'receipt')
    _checked_origin(db,plan,delivery)
    raw=response.data.get('response')
    before=db.get(literature.Revision,before_source.get('scene_revision_id'))
    after=db.get(literature.Revision,record.get('result_revision_id'))
    scene=db.get(literature.Scene,run.scene_id)
    branch_id=before_source.get('branch_id')
    if branch_id is not None:
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        head,accepted_id=_branch_head(db,run,intent)
        scope_ok=(accepted_id==before_accepted and run.source.get('branch_id')==branch_id)
        method='scene-branch-writer-transition-candidate-v1'
    else:
        head=_main_head(db,run.project_id,run.scene_id)
        scope_ok=(bool(scene and head) and scene.accepted_revision_id==before_accepted
                  and scene.revision_id==after.id and head.accepted_revision_id==before_accepted)
        method='scene-writer-transition-candidate-v1'
    if (plan.data.get('role')!='writer' or plan.data.get('source')!=before_source
        or response.project_id!=run.project_id or response.data.get('plan_id')!=plan.id
        or response.data.get('plan_hash')!=plan.data_hash or response.data.get('dispatch_id')!=delivery.id
        or response.data.get('dispatch_hash')!=delivery.data_hash or not isinstance(raw,dict)
        or raw.get('raw_response')!=record.get('output') or raw.get('transport')!=record.get('transport')
        or not matching_actual_model(plan.data,raw)
        or raw.get('provider')!=record.get('provider') or raw.get('model')!=record.get('model')
        or raw.get('actual_model')!=record.get('actual_model') or not before or not after or not scene
        or before.scene_id!=run.scene_id or after.scene_id!=run.scene_id or after.parent_id!=before.id
        or before.sha256!=literature.digest(before.text) or after.sha256!=literature.digest(after.text)
        or after.text!=record.get('output') or run.source.get('scene_revision_id')!=after.id
        or run.source.get('text')!=after.text or not scope_ok
        or plan.data.get('accepted_revision_id')!=before_accepted
        or not head or head.draft_revision_id!=after.id or head.accepted_revision_id!=before_accepted
        or not verified_writer_fields(before_source,run.source,before,after,record)):
        raise ValueError('Writer draft transition is not supported by its receipt')
    value={'method':method,'status':'unverified_candidate',
           'project_id':run.project_id,'scene_id':run.scene_id,'run_id':run.id,'fence':fence,
           'plan_id':plan.id,'plan_hash':plan.data_hash,'receipt_id':response.id,'receipt_hash':response.data_hash,
           'before_revision_id':before.id,'after_revision_id':after.id,'before_source':copy.deepcopy(before_source),
           'after_source':copy.deepcopy(run.source),'accepted_revision_id':before_accepted}
    if stable_writer_context(before_source)!=stable_writer_context(run.source):
        proof=writer_text_context.capture(db,before_source,run.source)
        if not writer_text_context.verify(before_source,run.source,plan.data,proof):
            raise ValueError('Writer draft context projection is not supported by frozen source')
        value[writer_text_context.FIELD]=proof
    return _append(db,run.project_id,run.id,fence,'transition',value)


def verify_edit_candidate(plan, raw, record, *, ancestry=None):
    """Reconstruct a local edit from the frozen predecessor and exact reply."""
    from types import SimpleNamespace
    from . import lqe_edits
    if not isinstance(plan,dict) or not isinstance(raw,dict) or not isinstance(record,dict):
        raise ValueError('Missing editor candidate evidence')
    source=plan.get('source'); prior=plan.get('predecessor_snapshot')
    if not isinstance(source,dict) or not isinstance(prior,list) or not isinstance(source.get('protected'),list):
        raise ValueError('Invalid editor source')
    baseline_id=source.get('scene_revision_id'); baseline_text=source.get('text')
    if ancestry is not None:
        revisions=ancestry.get('revisions') if isinstance(ancestry,dict) else None
        pinned_text=(ancestry.get('baseline_text') if isinstance(ancestry,dict) else None)
        if pinned_text is None and isinstance(ancestry,dict) and ancestry.get('baseline_id')==source.get('scene_revision_id'):
            pinned_text=source.get('text')
        if (not isinstance(revisions,list) or not revisions or not isinstance(revisions[-1],dict)
            or ancestry.get('project_id')!=source.get('project_id') or ancestry.get('scene_id')!=source.get('scene_id')
            or ancestry.get('head_id')!=source.get('scene_revision_id') or ancestry.get('baseline_id')!=revisions[-1].get('id')
            or not isinstance(pinned_text,str)
            or literature.digest(pinned_text)!=revisions[-1].get('sha256')):
            raise ValueError('Editor baseline is not pinned to its ancestry')
        baseline_id=ancestry['baseline_id']; baseline_text=pinned_text
    response=lqe_edits.Edits.model_validate_json(raw.get('raw_response','')).model_dump()
    frozen=SimpleNamespace(source=source,steps=prior,routing=plan.get('routing') or {})
    issues=lqe_edits.targets(frozen)
    candidate=lqe_edits.apply(source['text'],lqe_edits.Edits.model_validate(response).edits,issues,source['protected'])
    labels=record.get('labels'); report=record.get('regression')
    if (plan.get('role')!='editor' or raw.get('role')!='editor' or record.get('role')!='editor'
        or not matching_actual_model(plan,raw)
        or record.get('status')!='succeeded' or record.get('revision_id')!=source.get('scene_revision_id')
        or record.get('stage_index')!=plan.get('stage_index') or record.get('source_manifest_hash')!=literature.manifest_hash(source)
        or response!=record.get('output') or candidate!=record.get('candidate')
        or any(record.get(k)!=raw.get(k) for k in ('provider','model','actual_model','transport'))
        or record.get('targets')!=[x['message'] for x in issues]
        or record.get('target_quotes')!=[x['quote'] for x in issues]
        or record.get('target_categories')!=[x.get('category','') for x in issues]
        or not isinstance(labels,dict) or set(labels)!={'regression_previous','regression_original'}
        or any(value not in {'A','B'} for value in labels.values())
        or not isinstance(report,dict) or report.get('status')!='PENDING'
        or report.get('previous_revision_id')!=source.get('scene_revision_id')
        or report.get('baseline_revision_id')!=baseline_id
        or report.get('reasons')!=[] or report.get('comparisons')!=[]):
        raise ValueError('Editor candidate does not match frozen evidence')
    old_words=lqe_edits.words(source['text']); baseline_words=lqe_edits.words(baseline_text); new_words=lqe_edits.words(candidate)
    if not old_words or not baseline_words or not new_words:
        raise ValueError('Editor candidate has no comparable text')
    change=100*lqe_edits.distance(old_words,new_words)/len(old_words)
    cumulative=100*lqe_edits.distance(baseline_words,new_words)/len(baseline_words)
    values=plan.get('routing',{}).get('configuration',{}).get('policies',{}).get('values',{})
    if (report.get('step_percent')!=change or report.get('cumulative_percent')!=cumulative
        or change>values.get('lqe_step_percent',15) or cumulative>values.get('lqe_total_percent',30)):
        raise ValueError('Editor change bounds do not match the candidate')
    statistics={key:lqe_edits.analyze_text(text) for key,text in
                (('previous',source['text']),('original',baseline_text),('candidate',candidate))}
    from .voice_signals import METHOD as VOICE_METHOD, observations
    if plan.get('routing',{}).get('voice_precheck_method')==VOICE_METHOD:
        for key,text in (('previous',source['text']),('original',baseline_text),('candidate',candidate)):
            statistics[key]['voice_observations']=observations(text)
    if report.get('statistics')!=statistics:
        raise ValueError('Editor statistics do not match the candidate')
    return True


def capture_edit_candidate(db, run, fence, record):
    plan=_checked_row(db,run.id,fence,'plan')
    delivery=_checked_row(db,run.id,fence,'dispatch')
    response=_checked_row(db,run.id,fence,'receipt')
    next_editor=(run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                 and run.routing.get('provisional_base') is not None)
    _,intent=_checked_origin(db,plan,delivery,provisional_scope=next_editor)
    if (response.project_id!=run.project_id or response.data.get('plan_id')!=plan.id
        or response.data.get('plan_hash')!=plan.data_hash or response.data.get('dispatch_id')!=delivery.id
        or response.data.get('dispatch_hash')!=delivery.data_hash):
        raise ValueError('Editor receipt does not match plan')
    from .portable_scene_pipeline_intent import capture as capture_intent
    ancestry=intent.intent.get('editor_ancestry')
    if ancestry is not None:
        capture_intent(db,intent,run,db.get(literature.Revision,intent.intent['initial_source']['scene_revision_id']))
    if next_editor:
        if not isinstance(ancestry,dict): raise ValueError('Missing original editor ancestry')
        ancestry=copy.deepcopy(ancestry); ancestry['head_id']=run.source.get('scene_revision_id')
    verify_edit_candidate(plan.data,response.data.get('response'),record,ancestry=ancestry)
    return _append(db,run.project_id,run.id,fence,'edit_candidate',{
        'method':'scene-editor-candidate-v1','status':'unverified_candidate',
        'plan_id':plan.id,'plan_hash':plan.data_hash,'receipt_id':response.id,
        'receipt_hash':response.data_hash,'record':copy.deepcopy(record)})


def verify_first_regression(plan, raw, editor, record, *, ancestry=None):
    """Recompute the first regression and retain PENDING for a separate baseline."""
    from .lqe_regression import PairReview, evaluate_pinned_pair
    from .planning import different_models
    from .lqe_independent import model_name
    source=plan.get('source'); routing=plan.get('routing'); edit=editor.get('record') if isinstance(editor,dict) else None
    if (not isinstance(source,dict) or not isinstance(routing,dict) or not isinstance(edit,dict)
        or plan.get('role')!='regression_previous' or raw.get('role')!='regression_previous'
        or not matching_actual_model(plan,raw)
        or record.get('role')!='regression_previous' or edit.get('role')!='editor'):
        raise ValueError('Regression evidence is incomplete')
    report=edit.get('regression'); labels=edit.get('labels'); candidate=edit.get('candidate')
    baseline=source.get('scene_revision_id') if ancestry is None else ancestry.get('baseline_id') if isinstance(ancestry,dict) else None
    if (not isinstance(report,dict) or report.get('status')!='PENDING'
        or report.get('baseline_revision_id')!=baseline
        or report.get('previous_revision_id')!=source.get('scene_revision_id')
        or not isinstance(labels,dict) or labels.get('regression_previous') not in {'A','B'}
        or not isinstance(candidate,str) or not different_models(edit,raw)
        or not model_name(edit.get('actual_model')) or not model_name(raw.get('actual_model'))
        or model_name(edit['actual_model'])==model_name(raw['actual_model'])):
        raise ValueError('Only an independent comparison with the pinned baseline is supported')
    output=PairReview.model_validate_json(raw.get('raw_response','')).model_dump()
    if (output!=record.get('output') or record.get('status')!='succeeded'
        or record.get('revision_id')!=source.get('scene_revision_id')
        or record.get('stage_index')!=plan.get('stage_index')
        or record.get('source_manifest_hash')!=literature.manifest_hash(source)
        or any(record.get(k)!=raw.get(k) for k in ('provider','model','actual_model','transport'))):
        raise ValueError('Regression result does not match the saved receipt')
    try: payload=json.loads(plan['payload'])
    except (TypeError,KeyError,ValueError) as exc: raise ValueError('Invalid comparison payload') from exc
    label=labels['regression_previous']; other='B' if label=='A' else 'A'
    if (not isinstance(payload,dict) or payload.get('versions')!={label:candidate,other:source['text']}
        or payload.get('targets')!=edit.get('targets')):
        raise ValueError('Regression request does not compare the frozen versions')
    values=routing.get('configuration',{}).get('policies',{}).get('values',{})
    verdict=evaluate_pinned_pair(source['text'],candidate,edit['targets'],edit['target_quotes'],label,output,
        target_source=source['text'],require_fix=True,policy=values)
    expected=copy.deepcopy(report)
    expected['comparisons'].append({'reference_revision_id':source['scene_revision_id'],'candidate_label':label,
        'reviewer':record['provider'],'model':record.get('actual_model') or record['model'],
        'review':output,'verdict':verdict})
    expected['reasons']=verdict['reasons']
    expected['status']={'FAIL':'REJECT','INCONCLUSIVE':'REVIEW','PASS':'PASS'}[verdict['status']]
    if expected['status']=='PASS' and baseline!=source.get('scene_revision_id'):
        expected['status']='PENDING'
    if expected!=record.get('regression'):
        raise ValueError('Regression verdict is inconsistent with its original reply')
    return expected


def verify_original_regression(plan,raw,editor,first,record,*,ancestry):
    """Recompute the original-baseline verdict from pinned text and prior PENDING."""
    from .lqe_regression import PairReview, evaluate_pinned_pair
    from .lqe_independent import model_name
    from .planning import different_models
    source=plan.get('source') if isinstance(plan,dict) else None
    routing=plan.get('routing') if isinstance(plan,dict) else None
    edit=editor.get('record') if isinstance(editor,dict) else None
    previous=first.get('record') if isinstance(first,dict) else None
    previous_report=previous.get('regression') if isinstance(previous,dict) else None
    nodes=ancestry.get('revisions') if isinstance(ancestry,dict) else None
    if (not isinstance(source,dict) or not isinstance(routing,dict) or not isinstance(edit,dict)
        or not isinstance(raw,dict) or not isinstance(record,dict) or not isinstance(previous,dict)
        or not isinstance(previous_report,dict) or not isinstance(nodes,list) or not nodes or not isinstance(nodes[-1],dict)
        or plan.get('role')!='regression_original' or raw.get('role')!='regression_original'
        or record.get('role')!='regression_original' or edit.get('role')!='editor'
        or previous.get('role')!='regression_previous' or previous.get('status')!='succeeded'
        or previous_report.get('status')!='PENDING'
        or ancestry.get('project_id')!=source.get('project_id') or ancestry.get('scene_id')!=source.get('scene_id')
        or ancestry.get('head_id')!=source.get('scene_revision_id')
        or ancestry.get('baseline_id')!=nodes[-1].get('id')
        or ancestry.get('baseline_id')==source.get('scene_revision_id')
        or not isinstance(ancestry.get('baseline_text'),str)
        or literature.digest(ancestry['baseline_text'])!=nodes[-1].get('sha256')
        or previous['regression'].get('baseline_revision_id')!=ancestry.get('baseline_id')
        or previous['regression'].get('previous_revision_id')!=source.get('scene_revision_id')
        or not matching_actual_model(plan,raw) or not different_models(edit,raw)
        or not model_name(edit.get('actual_model')) or not model_name(raw.get('actual_model'))
        or model_name(edit['actual_model'])==model_name(raw['actual_model'])):
        raise ValueError('Original regression is not linked to the pinned first comparison')
    labels=edit.get('labels'); candidate=edit.get('candidate')
    if (not isinstance(labels,dict) or labels.get('regression_original') not in {'A','B'}
        or not isinstance(candidate,str) or not isinstance(edit.get('targets'),list)
        or not isinstance(edit.get('target_quotes'),list)):
        raise ValueError('Original comparison target is incomplete')
    output=PairReview.model_validate_json(raw.get('raw_response','')).model_dump()
    if (output!=record.get('output') or record.get('status')!='succeeded'
        or record.get('revision_id')!=source.get('scene_revision_id')
        or record.get('stage_index')!=plan.get('stage_index')
        or record.get('source_manifest_hash')!=literature.manifest_hash(source)
        or any(record.get(k)!=raw.get(k) for k in ('provider','model','actual_model','transport'))):
        raise ValueError('Original comparison result does not match the saved receipt')
    try: payload=json.loads(plan['payload'])
    except (TypeError,KeyError,ValueError) as exc: raise ValueError('Invalid original comparison payload') from exc
    label=labels['regression_original']; other='B' if label=='A' else 'A'
    if (not isinstance(payload,dict) or payload.get('versions')!={label:candidate,other:ancestry['baseline_text']}
        or payload.get('targets')!=edit.get('targets') or previous not in plan.get('predecessor_snapshot',[])):
        raise ValueError('Original comparison request does not match pinned versions')
    values=routing.get('configuration',{}).get('policies',{}).get('values',{})
    verdict=evaluate_pinned_pair(ancestry['baseline_text'],candidate,edit['targets'],edit['target_quotes'],label,output,
        target_source=source['text'],require_fix=False,policy=values)
    expected=copy.deepcopy(previous['regression'])
    expected['comparisons'].append({'reference_revision_id':ancestry['baseline_id'],'candidate_label':label,
        'reviewer':record['provider'],'model':record.get('actual_model') or record['model'],
        'review':output,'verdict':verdict})
    expected['reasons']=verdict['reasons']
    expected['status']={'FAIL':'REJECT','INCONCLUSIVE':'REVIEW','PASS':'PASS'}[verdict['status']]
    if expected!=record.get('regression'):
        raise ValueError('Original comparison verdict differs from its reply')
    return expected


def capture_first_regression(db,run,fence,record):
    from . import lqe_edits
    plan=_checked_row(db,run.id,fence,'plan'); delivery=_checked_row(db,run.id,fence,'dispatch')
    response=_checked_row(db,run.id,fence,'receipt')
    next_round=(run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                and run.routing.get('provisional_base') is not None)
    _checked_origin(db,plan,delivery,provisional_scope=next_round)
    if (response.project_id!=run.project_id or response.data.get('plan_id')!=plan.id
        or response.data.get('plan_hash')!=plan.data_hash or response.data.get('dispatch_id')!=delivery.id
        or response.data.get('dispatch_hash')!=delivery.data_hash):
        raise ValueError('Regression receipt does not match plan')
    current=lqe_edits.editor_step(run)
    matches=[row for row in db.scalars(select(SceneStageEvidence).where(
        SceneStageEvidence.run_id==run.id,SceneStageEvidence.kind=='edit_candidate'))
        if row.project_id==run.project_id and isinstance(row.data,dict) and row.data.get('record')==current]
    if len(matches)!=1: raise ValueError('No unique immutable editor candidate')
    editor=matches[0]
    if editor.data_hash!=literature.manifest_hash(editor.data): raise ValueError('Editor candidate corrupted')
    editor_plan=_checked_row(db,run.id,editor.fence,'plan')
    editor_delivery=_checked_row(db,run.id,editor.fence,'dispatch')
    editor_receipt=_checked_row(db,run.id,editor.fence,'receipt')
    if next_round:
        from . import scene_editor_resume
        proven=scene_editor_resume.next_candidate(db,run,active_fence=fence,return_proof=True,
                                                  provisional_scope=True,allow_result=True)
        if not isinstance(proven,dict) or proven['editor'].get('fence')!=editor.fence:
            raise ValueError('Previous editor chain is not verified')
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
    else:
        _,intent=_checked_origin(db,editor_plan,editor_delivery)
    if (editor.data.get('plan_id')!=editor_plan.id or editor.data.get('plan_hash')!=editor_plan.data_hash
        or editor.data.get('receipt_id')!=editor_receipt.id or editor.data.get('receipt_hash')!=editor_receipt.data_hash
        or editor_receipt.data.get('plan_id')!=editor_plan.id
        or editor_receipt.data.get('dispatch_id')!=editor_delivery.id
        or editor_receipt.data.get('dispatch_hash')!=editor_delivery.data_hash
        or current not in plan.data.get('predecessor_snapshot',[])):
        raise ValueError('Editor provenance does not match regression input')
    ancestry=intent.intent.get('editor_ancestry')
    if next_round:
        if not isinstance(ancestry,dict): raise ValueError('Missing original editor ancestry')
        ancestry=copy.deepcopy(ancestry); ancestry['head_id']=run.source.get('scene_revision_id')
    verify_edit_candidate(editor_plan.data,editor_receipt.data.get('response'),current,ancestry=ancestry)
    verify_first_regression(plan.data,response.data.get('response'),editor.data,record,ancestry=intent.intent.get('editor_ancestry'))
    return _append(db,run.project_id,run.id,fence,'regression',{
        'method':'scene-regression-candidate-v1','status':'unverified_candidate',
        'plan_id':plan.id,'plan_hash':plan.data_hash,'receipt_id':response.id,'receipt_hash':response.data_hash,
        'editor_id':editor.id,'editor_hash':editor.data_hash,'editor_fence':editor.fence,
        'editor_data':copy.deepcopy(editor.data),'record':copy.deepcopy(record)})


def capture_original_regression(db,run,fence,record):
    """Store a baseline verdict together with its already verified first call."""
    from . import lqe_edits, specialist_source_guard
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage
    plan=_checked_row(db,run.id,fence,'plan'); delivery=_checked_row(db,run.id,fence,'dispatch')
    response=_checked_row(db,run.id,fence,'receipt')
    next_round=(run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                and run.routing.get('provisional_base') is not None)
    _,intent=_checked_origin(db,plan,delivery,provisional_scope=next_round)
    if (response.project_id!=run.project_id or response.data.get('plan_id')!=plan.id
        or response.data.get('plan_hash')!=plan.data_hash or response.data.get('dispatch_id')!=delivery.id
        or response.data.get('dispatch_hash')!=delivery.data_hash):
        raise ValueError('Original regression receipt does not match plan')
    editor_record=lqe_edits.editor_step(run)
    rows=db.scalars(select(SceneStageEvidence).where(SceneStageEvidence.run_id==run.id)).all()
    editors=[row for row in rows if row.kind=='edit_candidate' and isinstance(row.data,dict)
             and row.data.get('record')==editor_record]
    previous=[row for row in rows if row.kind=='regression' and isinstance(row.data,dict)
              and row.fence<fence and row.data.get('record',{}).get('role')=='regression_previous'
              and len(editors)==1 and row.data.get('editor_id')==editors[0].id]
    if (len(editors)!=1 or len(previous)!=1 or editors[0].project_id!=run.project_id
        or previous[0].project_id!=run.project_id or editors[0].fence>=previous[0].fence):
        raise ValueError('Missing unique prior editor or regression')
    editor=editors[0]; previous_row=previous[0]
    editor_entry={key:copy.deepcopy(getattr(editor,key)) for key in ('id','project_id','run_id','fence','kind','data','data_hash')}
    prior=[row for row in rows if row.fence==previous_row.fence]
    starts=[row for row in prior if row.kind=='start']
    if (len(starts)!=1 or starts[0].data.get('accepted_revision_id')!=plan.data.get('accepted_revision_id')
        or starts[0].data.get('predecessor_snapshot')!=plan.data.get('predecessor_snapshot',[])[:-1]
        or previous_row.data.get('record')!=plan.data.get('predecessor_snapshot',[])[-1]):
        raise ValueError('First regression is not the direct predecessor')
    revision=db.get(literature.Revision,run.source.get('scene_revision_id'))
    accepted_id=plan.data.get('accepted_revision_id')
    accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
    ancestry=intent.intent.get('editor_ancestry')
    if next_round:
        from . import scene_editor_resume
        proven=scene_editor_resume.next_original_candidate(db,run,active_fence=fence,return_proof=True,
                                                           provisional_scope=True,allow_result=True)
        if not isinstance(proven,dict) or proven['regression'].get('fence')!=previous_row.fence:
            raise ValueError('Previous regression chain is not verified')
        previous_bundle=proven['regression']
        if not isinstance(ancestry,dict): raise ValueError('Missing original editor ancestry')
        ancestry=copy.deepcopy(ancestry); ancestry['head_id']=run.source.get('scene_revision_id')
    else:
        previous_bundle=capture_stage(prior,capture_intent(db,intent,run,revision),revision,
                                      editor_entry=editor_entry,accepted_revision=accepted)
        history=specialist_source_guard.archive_snapshot(db,previous_bundle)
        if not history or history.get('status')!='completed':
            raise ValueError('First comparison source fence is not completed')
        previous_bundle['source_fence_history']=history
        specialist_source_guard.verify_archive(previous_bundle)
    verify_original_regression(plan.data,response.data.get('response'),editor.data,previous_row.data,record,ancestry=ancestry)
    return _append(db,run.project_id,run.id,fence,'regression',{
        'method':'scene-regression-original-candidate-v1','status':'unverified_candidate',
        'plan_id':plan.id,'plan_hash':plan.data_hash,'receipt_id':response.id,'receipt_hash':response.data_hash,
        'editor_id':editor.id,'editor_hash':editor.data_hash,'editor_fence':editor.fence,
        'editor_data':copy.deepcopy(editor.data),'previous_bundle':previous_bundle,'record':copy.deepcopy(record)})


def capture_edit_transition(db,run,fence,record,before_source,before_accepted,regression):
    before=db.get(literature.Revision,before_source.get('scene_revision_id'))
    after=db.get(literature.Revision,record.get('result_revision_id'))
    scene=db.get(literature.Scene,run.scene_id)
    head=_main_head(db,run.project_id,run.scene_id)
    editor=regression.data.get('editor_data',{}).get('record',{})
    plan=_checked_row(db,run.id,fence,'plan')
    if (regression.kind!='regression' or regression.project_id!=run.project_id
        or regression.run_id!=run.id or regression.fence!=fence or not isinstance(editor,dict)
        or regression.data.get('record',{}).get('regression',{}).get('status')!='PASS'
        or not before or not after or not scene or not head or before.scene_id!=run.scene_id
        or after.scene_id!=run.scene_id or after.parent_id!=before.id
        or before.sha256!=literature.digest(before.text) or after.sha256!=literature.digest(after.text)
        or after.text!=editor.get('candidate') or run.source.get('scene_revision_id')!=after.id
        or run.source.get('text')!=after.text or scene.accepted_revision_id!=before_accepted
        or plan.data.get('accepted_revision_id')!=before_accepted
        or scene.revision_id!=after.id or head.draft_revision_id!=after.id or head.accepted_revision_id!=before_accepted
        or before_source.get('branch_id') is not None
        or not verified_writer_fields(before_source,run.source,before,after,editor)
        or stable_writer_context(before_source)!=stable_writer_context(run.source)):
        raise ValueError('Edited draft transition does not match frozen regression')
    return _append(db,run.project_id,run.id,fence,'transition',{
        'method':'scene-editor-transition-candidate-v1','status':'unverified_candidate',
        'project_id':run.project_id,'scene_id':run.scene_id,'run_id':run.id,'fence':fence,
        'regression_id':regression.id,'regression_hash':regression.data_hash,
        'before_revision_id':before.id,'after_revision_id':after.id,'before_source':copy.deepcopy(before_source),
        'after_source':copy.deepcopy(run.source),'accepted_revision_id':before_accepted})
