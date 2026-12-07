"""Review-stage commitments used by the guarded continuity reuse path.

Records alone never authorise publication or bypass current-source checks.
"""
import os
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import JSON, ForeignKey, Integer, String, UniqueConstraint, event, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base, get_db
from . import literature

router = APIRouter(tags=["stage checkpoints"])
# An explicit opt-in enables the narrow review checkpoint protocol in both the
# API and the worker. Deployments must keep it off until their PostgreSQL and
# provider checks pass; imported archive histories never enable reuse.
REVIEW_CHECKPOINTS_AVAILABLE = os.getenv('BOOKFACTORY_REVIEW_REUSE_ENABLED', 'false').strip().casefold() == 'true'


def review_content_key(plan):
    """Stable stage-input key; run ID and attempt fence are deliberately excluded.

    Matching this key is necessary, not sufficient: callers must also verify
    origin, immutable checkpoint, predecessor and materialised effects.
    """
    fields = ('project_id', 'scene_id', 'revision_id', 'stage_index', 'role',
              'source_manifest_hash', 'routing_hash', 'binding_hash', 'request_hash',
              'prompt_hash', 'schema_hash', 'predecessor_hashes', 'request_builder_sha256')
    if not isinstance(plan, dict) or plan.get('method') != 'review-stage-plan-v1' or any(k not in plan for k in fields):
        raise ValueError('Неполный план этапа')
    return literature.manifest_hash({'method':'review-content-key-v1', **{k:plan[k] for k in fields}})


class StageCheckpoint(Base):
    __tablename__ = "stage_checkpoints"
    __table_args__ = (UniqueConstraint("run_id", "stage_index", name="uq_stage_checkpoint_run_index"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=literature.uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("editorial_runs.id"), index=True)
    stage_index: Mapped[int] = mapped_column(Integer)
    commitment: Mapped[dict] = mapped_column(JSON)
    commitment_hash: Mapped[str] = mapped_column(String(64))


class StageAttemptPlan(Base):
    __tablename__ = "stage_attempt_plans"
    __table_args__ = (UniqueConstraint("run_id", "fence", name="uq_stage_attempt_plan_run_fence"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=literature.uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("editorial_runs.id"), index=True)
    fence: Mapped[int] = mapped_column(Integer)
    stage_index: Mapped[int] = mapped_column(Integer)
    plan: Mapped[dict] = mapped_column(JSON)
    plan_hash: Mapped[str] = mapped_column(String(64))


class StageAttemptDispatch(Base):
    __tablename__ = "stage_attempt_dispatches"
    __table_args__ = (UniqueConstraint("run_id", "fence", name="uq_stage_attempt_dispatch_run_fence"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=literature.uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("editorial_runs.id"), index=True)
    fence: Mapped[int] = mapped_column(Integer)
    plan_id: Mapped[str] = mapped_column(ForeignKey("stage_attempt_plans.id"))
    dispatch: Mapped[dict] = mapped_column(JSON)
    dispatch_hash: Mapped[str] = mapped_column(String(64))


class StageReuseDecision(Base):
    __tablename__ = "stage_reuse_decisions"
    __table_args__ = (UniqueConstraint("run_id", "stage_index", name="uq_stage_reuse_run_index"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=literature.uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("editorial_runs.id"), index=True)
    stage_index: Mapped[int] = mapped_column(Integer)
    decision: Mapped[dict] = mapped_column(JSON)
    decision_hash: Mapped[str] = mapped_column(String(64))


class StageReuseIntent(Base):
    __tablename__ = "stage_reuse_intents"
    __table_args__ = (UniqueConstraint("run_id", name="uq_stage_reuse_intent_run"),
                      UniqueConstraint("project_id", "origin_run_id", "plan_id", "stage_index", name="uq_stage_reuse_intent_origin"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=literature.uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("editorial_runs.id"), index=True)
    origin_run_id: Mapped[str] = mapped_column(ForeignKey("editorial_runs.id"))
    plan_id: Mapped[str] = mapped_column(ForeignKey("stage_attempt_plans.id"))
    stage_index: Mapped[int] = mapped_column(Integer)
    intent: Mapped[dict] = mapped_column(JSON)
    intent_hash: Mapped[str] = mapped_column(String(64))


class StageReuseChainIntent(Base):
    """Immutable authority for an additional stage of one review reuse run."""
    __tablename__ = 'stage_reuse_chain_intents'
    __table_args__ = (UniqueConstraint('run_id', 'stage_index', name='uq_stage_reuse_chain_run_index'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=literature.uid)
    project_id: Mapped[str] = mapped_column(ForeignKey('literature_projects.id'), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey('editorial_runs.id'), index=True)
    parent_intent_id: Mapped[str] = mapped_column(ForeignKey('stage_reuse_intents.id'))
    plan_id: Mapped[str] = mapped_column(ForeignKey('stage_attempt_plans.id'))
    stage_index: Mapped[int] = mapped_column(Integer)
    intent: Mapped[dict] = mapped_column(JSON)
    intent_hash: Mapped[str] = mapped_column(String(64))


@event.listens_for(StageCheckpoint, "before_update")
@event.listens_for(StageCheckpoint, "before_delete")
@event.listens_for(StageAttemptPlan, "before_update")
@event.listens_for(StageAttemptPlan, "before_delete")
@event.listens_for(StageAttemptDispatch, "before_update")
@event.listens_for(StageAttemptDispatch, "before_delete")
@event.listens_for(StageReuseDecision, "before_update")
@event.listens_for(StageReuseDecision, "before_delete")
@event.listens_for(StageReuseIntent, "before_update")
@event.listens_for(StageReuseIntent, "before_delete")
@event.listens_for(StageReuseChainIntent, "before_update")
@event.listens_for(StageReuseChainIntent, "before_delete")
def _immutable(*_args):
    raise ValueError("Stage checkpoint is immutable")


def review_request_contract_hash():
    """Pin local request-building code and schema runtime for conservative reuse."""
    import hashlib
    import platform
    from pathlib import Path
    import pydantic
    import pydantic_core
    try:
        root = Path(__file__).parent
        files = sorted(root.rglob("*.py"), key=lambda x: x.relative_to(root).as_posix())
        if not files:
            raise ValueError("Missing request builder sources")
        digest = hashlib.sha256()
        digest.update((platform.python_version() + "|" + pydantic.__version__ + "|" + pydantic_core.__version__).encode())
        for path in files:
            name, content = path.relative_to(root).as_posix().encode(), path.read_bytes()
            digest.update(len(name).to_bytes(4, "big") + name + len(content).to_bytes(8, "big") + content)
        return digest.hexdigest()
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError("Review request builder cannot be fingerprinted") from exc


def prepare_review_attempt(run_id, fence, role, binding, payload, prompt, schema):
    """Record exact request hashes before network, under the worker's fence."""
    from .db import SessionLocal
    from .jobs import Run, current_run_source
    import hashlib
    import json
    from copy import deepcopy
    from .archive_evidence import check_sensitive

    with SessionLocal.begin() as db:
        project_id = db.scalar(select(Run.project_id).where(Run.id == run_id))
        if not project_id:
            raise ValueError("Review run unavailable")
        # Never wait while holding either lock: other paths can hold Run first.
        project = db.scalar(select(literature.Project).where(literature.Project.id == project_id)
                            .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if not project or project.status != "active":
            raise ValueError("Project unavailable or locked")
        run = db.scalar(select(Run).where(Run.id == run_id).with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if (not run or run.project_id != project_id or run.fence != fence or run.status != "running" or run.kind != "review"
            or run.routing.get("sequence", [])[run.stage] != role or current_run_source(db, run) != run.source):
            raise ValueError("Review source or worker fence changed before network")
        plan = {"method": "review-stage-plan-v1", "project_id": run.project_id, "run_id": run.id,
                "scene_id": run.scene_id, "revision_id": run.source.get("scene_revision_id"),
                "stage_index": run.stage, "fence": fence, "role": role,
                "source_manifest_hash": literature.manifest_hash(run.source),
                "routing_hash": literature.manifest_hash(run.routing), "binding_hash": literature.manifest_hash(binding),
                "request_hash": hashlib.sha256(payload.encode()).hexdigest(),
                "prompt_hash": hashlib.sha256(prompt.encode()).hexdigest(),
                "schema_hash": hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest() if schema else None,
                "predecessor_hashes": [literature.manifest_hash(s) for s in run.steps],
                "request_builder_sha256": review_request_contract_hash(),
                "source_snapshot": deepcopy(run.source), "routing_snapshot": deepcopy(run.routing),
                "predecessor_snapshot": deepcopy(run.steps)}
        # A proof must never be silently redacted after its hash is recorded.
        check_sensitive(plan)
        db.add(StageAttemptPlan(project_id=run.project_id, run_id=run.id, fence=fence,
                                stage_index=run.stage, plan=plan, plan_hash=literature.manifest_hash(plan)))
        db.flush()


def confirm_review_dispatch(run_id, fence, payload, prompt, schema):
    """Record the final generation request separately before it is sent."""
    from .db import SessionLocal
    from .jobs import Run, current_run_source
    import hashlib
    import json

    with SessionLocal.begin() as db:
        project_id = db.scalar(select(Run.project_id).where(Run.id == run_id))
        if not project_id:
            raise ValueError("Review run unavailable")
        project = db.scalar(select(literature.Project).where(literature.Project.id == project_id)
                            .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if not project or project.status != "active":
            raise ValueError("Project unavailable or locked")
        run = db.scalar(select(Run).where(Run.id == run_id).with_for_update(skip_locked=True).execution_options(populate_existing=True))
        plan = db.scalar(select(StageAttemptPlan).where(StageAttemptPlan.run_id == run_id, StageAttemptPlan.fence == fence))
        if not run or run.fence != fence or run.status != "running" or current_run_source(db, run) != run.source or not plan:
            raise ValueError("Review context changed before generation")
        hashes = {"request_hash": hashlib.sha256(payload.encode()).hexdigest(),
                  "prompt_hash": hashlib.sha256(prompt.encode()).hexdigest(),
                  "schema_hash": hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest() if schema else None}
        if (not isinstance(plan.plan, dict) or literature.manifest_hash(plan.plan) != plan.plan_hash
            or plan.project_id != project_id or plan.stage_index != run.stage
            or plan.plan.get("source_manifest_hash") != literature.manifest_hash(run.source)
            or plan.plan.get("routing_hash") != literature.manifest_hash(run.routing)
            or plan.plan.get("request_builder_sha256") != review_request_contract_hash()
            or any(plan.plan.get(key) != value for key, value in hashes.items())):
            raise ValueError("Generation payload differs from the prepared review request")
        value = {"method": "review-stage-dispatch-v1", "plan_id": plan.id, "plan_hash": plan.plan_hash, **hashes}
        db.add(StageAttemptDispatch(project_id=project_id, run_id=run_id, fence=fence, plan_id=plan.id,
                                    dispatch=value, dispatch_hash=literature.manifest_hash(value)))
        db.flush()


def finish_review_attempt(db, run, fence, record):
    """Persist a non-reusable checkpoint with validation in the caller's transaction."""
    plan_row = db.scalar(select(StageAttemptPlan).where(StageAttemptPlan.run_id == run.id, StageAttemptPlan.fence == fence))
    if plan_row is None:
        # Legacy or synthetic substituted `call` has no prepared-request event.
        return False
    plan = plan_row.plan
    dispatch = db.scalar(select(StageAttemptDispatch).where(StageAttemptDispatch.run_id == run.id, StageAttemptDispatch.fence == fence))
    validation = db.get(literature.Validation, record.get("validation_id")) if record.get("validation_id") else None
    primary = run.routing.get("bindings", {}).get(record.get("role"), {})
    fallback = record.get("fallback_index")
    try:
        binding = primary if fallback is None else primary.get("fallbacks", [])[fallback]
    except (IndexError, TypeError):
        binding = None
    if (not isinstance(plan, dict) or plan_row.plan_hash != literature.manifest_hash(plan)
        or not dispatch or dispatch.plan_id != plan_row.id or dispatch.project_id != run.project_id
        or not isinstance(dispatch.dispatch, dict) or literature.manifest_hash(dispatch.dispatch) != dispatch.dispatch_hash
        or dispatch.dispatch != {"method": "review-stage-dispatch-v1", "plan_id": plan_row.id, "plan_hash": plan_row.plan_hash,
                                 "request_hash": plan.get("request_hash"), "prompt_hash": plan.get("prompt_hash"), "schema_hash": plan.get("schema_hash")}
        or plan_row.stage_index != run.stage or plan.get("stage_index") != run.stage
        or plan.get("run_id") != run.id or plan.get("project_id") != run.project_id
        or plan.get("scene_id") != run.scene_id or plan.get("fence") != fence
        or plan.get("revision_id") != run.source.get("scene_revision_id")
        or plan.get("source_manifest_hash") != literature.manifest_hash(run.source)
        or plan.get("routing_hash") != literature.manifest_hash(run.routing)
        or not binding or plan.get("binding_hash") != literature.manifest_hash(binding)
        or record.get("provider") != binding.get("provider") or record.get("model") != binding.get("model")
        or not isinstance(record.get("actual_model"), str) or not record.get("actual_model")
        or record.get("transport") not in {"provider", "test"}
        or plan.get("predecessor_hashes") != [literature.manifest_hash(step) for step in run.steps[:-1]]
        or plan.get("role") != record.get("role") or record.get("status") != "succeeded"
        or plan.get("request_hash") != record.get("source_hash") or plan.get("prompt_hash") != record.get("prompt_sha256")
        or plan.get("schema_hash") != record.get("schema_sha256")
        or not validation or validation.project_id != run.project_id or validation.scene_id != run.scene_id
        or validation.revision_id != run.source.get("scene_revision_id")
        or not isinstance(validation.coverage, dict) or validation.coverage.get("role") != record.get("role")
        or validation.coverage.get("branch_id") != run.source.get("branch_id") or "output" not in record):
        raise ValueError("Review checkpoint does not match prepared request")
    value = {"method": "review-stage-checkpoint-v1", "plan_id": plan_row.id, "plan_hash": plan_row.plan_hash,
             "dispatch_id": dispatch.id, "dispatch_hash": dispatch.dispatch_hash,
             "role": record["role"], "output_hash": literature.manifest_hash(record["output"]),
             "record_hash": literature.manifest_hash(record), "validation_id": record["validation_id"],
             "transport": record.get("transport"), "reusable": False}
    db.add(StageCheckpoint(project_id=run.project_id, run_id=run.id, stage_index=run.stage,
                           commitment=value, commitment_hash=literature.manifest_hash(value)))
    db.flush()
    return True



@router.get("/jobs/{run_id}/stage-checkpoints")
def list_checkpoints(run_id: str, db: Session = Depends(get_db)):
    from .jobs import Run
    from . import review_reuse, review_reuse_chain
    run = db.get(Run, run_id)
    if not run:
        raise HTTPException(404, "Запуск не найден")
    rows = db.scalars(select(StageCheckpoint).where(
        StageCheckpoint.project_id == run.project_id, StageCheckpoint.run_id == run_id
    ).order_by(StageCheckpoint.stage_index)).all()
    entries = []
    for row in rows:
        value = row.commitment
        if not isinstance(value, dict) or literature.manifest_hash(value) != row.commitment_hash:
            raise HTTPException(409, "Сохранённая история этапов повреждена")
        plan = db.get(StageAttemptPlan, value.get("plan_id")) if isinstance(value.get("plan_id"), str) else None
        dispatch = db.get(StageAttemptDispatch, value.get("dispatch_id")) if isinstance(value.get("dispatch_id"), str) else None
        validation = db.get(literature.Validation, value.get("validation_id")) if isinstance(value.get("validation_id"), str) else None
        steps = run.steps if isinstance(run.steps, list) else []
        records = [step for step in steps if isinstance(step, dict) and step.get("stage_index") == row.stage_index
                   and step.get("status") == "succeeded" and literature.manifest_hash(step) == value.get("record_hash")]
        if (value.get("method") != "review-stage-checkpoint-v1" or not plan or plan.run_id != run.id
            or plan.project_id != run.project_id or plan.stage_index != row.stage_index
            or not isinstance(plan.plan, dict) or literature.manifest_hash(plan.plan) != plan.plan_hash
            or value.get("plan_hash") != plan.plan_hash or not dispatch or dispatch.plan_id != plan.id
            or dispatch.run_id != run.id or dispatch.project_id != run.project_id or dispatch.fence != plan.fence
            or not isinstance(dispatch.dispatch, dict) or literature.manifest_hash(dispatch.dispatch) != dispatch.dispatch_hash
            or value.get("dispatch_hash") != dispatch.dispatch_hash
            or dispatch.dispatch != {"method": "review-stage-dispatch-v1", "plan_id": plan.id, "plan_hash": plan.plan_hash,
                                    "request_hash": plan.plan.get("request_hash"), "prompt_hash": plan.plan.get("prompt_hash"),
                                    "schema_hash": plan.plan.get("schema_hash")}
            or not validation or validation.project_id != run.project_id
            or validation.scene_id != run.scene_id or validation.revision_id != plan.plan.get("revision_id")
            or len(records) != 1 or literature.manifest_hash(records[0].get("output")) != value.get("output_hash")):
            raise HTTPException(409, "Сохранённая история этапов повреждена")
        try:
            content_key = review_content_key(plan.plan)
        except (ValueError,TypeError) as exc:
            raise HTTPException(409, "Сохранённая история этапов повреждена") from exc
        supported_role = ((row.stage_index == 1 and value.get('role') == 'continuity_reviewer')
                          or (review_reuse_chain.ENABLED and row.stage_index == 2 and value.get('role') == 'style_reviewer'))
        supported = (REVIEW_CHECKPOINTS_AVAILABLE and review_reuse.REVIEW_REUSE_ENABLED and supported_role
                     and run.kind == 'review'
                     and run.status == 'succeeded' and run.error is None
                     and isinstance(run.source, dict) and not run.source.get('branch_id'))
        if supported:
            try:
                from .portable_stage_checkpoint import build
                build(run, plan, dispatch, row, validation)
                if not review_reuse.origin_identity(run, value.get('role'), records[0]):
                    supported = False
                if supported and row.stage_index == 2:
                    previous = db.scalar(select(StageCheckpoint).where(StageCheckpoint.project_id == run.project_id,
                        StageCheckpoint.run_id == run.id,StageCheckpoint.stage_index == 1))
                    prior_plan = db.get(StageAttemptPlan,previous.commitment.get('plan_id')) if previous and isinstance(previous.commitment,dict) else None
                    prior_dispatch = db.get(StageAttemptDispatch,previous.commitment.get('dispatch_id')) if prior_plan else None
                    prior_validation = db.get(literature.Validation,previous.commitment.get('validation_id')) if prior_plan else None
                    if (not prior_plan or not prior_dispatch or not prior_validation or len(steps) < 2
                        or plan.plan.get('predecessor_snapshot') != steps[:2]
                        or previous.commitment.get('record_hash') != literature.manifest_hash(steps[1])
                        or not review_reuse.origin_identity(run,'continuity_reviewer',steps[1])):
                        supported = False
                    else:
                        build(run,prior_plan,prior_dispatch,previous,prior_validation)
            except (ValueError,TypeError,KeyError,AttributeError):
                supported = False
        if not REVIEW_CHECKPOINTS_AVAILABLE or not review_reuse.REVIEW_REUSE_ENABLED:
            reason = 'Повторное использование контрольных точек выключено'
        elif not supported:
            reason = 'Для этого этапа или состояния исходной задачи повторное использование недоступно'
        else:
            reason = 'Возможен запрос на повторное использование; источник, модель и зависимости будут проверены перед запуском'
        from .scene_checkpoint_key import review_input_hash
        entries.append({"stage_index": row.stage_index, "role": value.get("role"),
                        "hash": row.commitment_hash, "content_key": content_key,
                        "input_hash": review_input_hash(plan.plan),
                        "transport": value.get("transport"), "reusable": None if supported else False,
                        "resume_candidate": supported, "reuse_requires_preflight": supported, "reuse_reason": reason})
    return {"method": "review-stage-checkpoint-v1", "run_id": run.id, "checkpoints": entries,
            "resume_enabled": bool(REVIEW_CHECKPOINTS_AVAILABLE and review_reuse.REVIEW_REUSE_ENABLED),
            "style_resume_enabled": bool(REVIEW_CHECKPOINTS_AVAILABLE and review_reuse.REVIEW_REUSE_ENABLED and review_reuse_chain.ENABLED),
            "limitations": ["Доступность зависит от включённых режимов; совпадение контекста и восстановление отчёта проверяются при запуске."]}


class SceneInputItem(BaseModel):
    stage_index: int
    role: str
    input_hash: str
    reusable: Literal[False]


class SceneInputIndex(BaseModel):
    method: Literal['scene-input-index-v1']
    run_id: str
    inputs: list[SceneInputItem]
    limitations: list[str]


class ReviewInputMatch(BaseModel):
    run_id: str
    stage_index: int
    role: str


class ReviewInputMatches(BaseModel):
    method: Literal['review-input-matches-v1']
    run_id: str
    stage_index: int
    input_hash: str
    matches: list[ReviewInputMatch]
    truncated: bool
    limitations: list[str]


def _local_input(db, run, intent, point):
    from . import portable_scene_final_checkpoint, scene_final_checkpoint, scene_pipeline_preflight

    record = point.record
    index = point.stage_index
    if isinstance(record,dict) and record.get('method') == scene_pipeline_preflight.RESUME_ENVELOPE:
        candidate=record.get('record')
        if (not isinstance(candidate,dict) or not scene_pipeline_preflight.valid_resume_envelope(record,candidate)
            or not scene_pipeline_preflight.checkpoint_matches(db,run,candidate)):
            raise ValueError('Связь локального продолжения повреждена')
        record=candidate
    if (not isinstance(record, dict) or not isinstance(record.get('revision_id'), str)
        or point.project_id != run.project_id or point.run_id != run.id):
        raise ValueError('Локальный результат не связан с задачей')
    revision = db.get(literature.Revision, record.get('revision_id'))
    if record.get('role') == scene_pipeline_preflight.ROLE:
        if (record.get('stage_index') != index or not scene_pipeline_preflight.checkpoint_matches(db,run,record)
            or sum(step == record for step in run.steps) != 1
            or not scene_pipeline_preflight.verify(record, record.get('source_snapshot'),
                                                   run.project_id, run.scene_id, index, revision)):
            raise ValueError('Локальная контрольная точка повреждена')
        return scene_pipeline_preflight.ROLE, record['input_hash']
    if record.get('method') != scene_final_checkpoint.METHOD:
        raise ValueError('Локальный этап не распознан')
    report = record.get('result')
    if not isinstance(report, dict) or not isinstance(report.get('id'), str):
        raise ValueError('Не найден итоговый отчёт')
    validation = db.get(literature.Validation, report['id'])
    portable_scene_final_checkpoint.capture(point, run, intent, revision, validation)
    prior = []
    for step in run.steps:
        if step.get('role') == 'final_validate' and step.get('output') == report:
            break
        prior.append(literature.manifest_hash(step))
    return 'final_validate', literature.manifest_hash({
        'method': 'scene-final-input-v1', 'project_id': run.project_id, 'scene_id': run.scene_id,
        'source_hash': record['source_hash'], 'stage_index': index,
        'routing': {**intent.intent['initial_routing'], 'sequence': run.routing['sequence'][:index]},
        'predecessor_hashes': prior,
    })


@router.get('/jobs/{run_id}/scene-checkpoint-inputs',response_model=SceneInputIndex)
def scene_checkpoint_inputs(run_id: str, db: Session = Depends(get_db)):
    """List verifiable attempt inputs; this read-only index cannot authorize reuse."""
    from .jobs import Run
    from . import scene_stage_evidence as evidence, scene_pipeline_intent
    from .scene_pipeline_preflight import SceneLocalCheckpoint
    from .scene_checkpoint_key import scene_input_hash
    run=db.get(Run,run_id)
    if not run: raise HTTPException(404,'Задание не найдено')
    literature.project(db,run.project_id)
    intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
        scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
    plans=db.scalars(select(evidence.SceneStageEvidence).where(
        evidence.SceneStageEvidence.project_id==run.project_id,
        evidence.SceneStageEvidence.run_id==run.id,evidence.SceneStageEvidence.kind=='plan')
        .order_by(evidence.SceneStageEvidence.fence).limit(201)).all()
    local = db.scalars(select(SceneLocalCheckpoint).where(SceneLocalCheckpoint.run_id == run.id)
                       .order_by(SceneLocalCheckpoint.stage_index).limit(201)).all()
    if len(plans) > 200 or len(local) > 200:
        raise HTTPException(409,'Слишком много попыток для просмотра')
    if (plans or local) and (not intent or not scene_pipeline_intent.valid(db,run,intent)):
        raise HTTPException(409,'История исходной ветки повреждена')
    result=[]
    for row in plans:
        dispatch=db.scalar(select(evidence.SceneStageEvidence).where(
            evidence.SceneStageEvidence.run_id==run.id,evidence.SceneStageEvidence.fence==row.fence,
            evidence.SceneStageEvidence.kind=='dispatch'))
        if dispatch is None: continue
        try:
            evidence._checked_row(db,run.id,row.fence,'plan')
            evidence._checked_row(db,run.id,row.fence,'dispatch')
            _,checked_intent=evidence._checked_origin(db,row,dispatch)
            if not intent or checked_intent.id!=intent.id: raise ValueError('Неверное намерение')
            digest=scene_input_hash(row.data,intent.intent)
        except (ValueError,TypeError,KeyError,AttributeError) as exc:
            raise HTTPException(409,'История входа этапа повреждена') from exc
        result.append({'stage_index':row.data['stage_index'],'role':row.data['role'],
                       'input_hash':digest,'reusable':False})
    for point in local:
        try:
            role, digest = _local_input(db, run, intent, point)
        except (ValueError,TypeError,KeyError,AttributeError) as exc:
            raise HTTPException(409,'История локального этапа повреждена') from exc
        result.append({'stage_index': point.stage_index, 'role': role, 'input_hash': digest, 'reusable': False})
    result.sort(key=lambda entry: entry['stage_index'])
    return {'method':'scene-input-index-v1','run_id':run.id,'inputs':result,
            'limitations':['Отпечаток не является подтверждением результата или разрешением повторного использования.']}


@router.get('/jobs/{run_id}/review-input-matches/{stage_index}',response_model=ReviewInputMatches)
def review_input_matches(run_id: str, stage_index: int, db: Session = Depends(get_db)):
    """Find same-input, already guarded review checkpoints within one scene."""
    from .jobs import Run
    target=db.get(Run,run_id)
    if not target: raise HTTPException(404,'Задание не найдено')
    literature.project(db,target.project_id)
    if target.kind!='review' or stage_index not in (1,2):
        raise HTTPException(409,'Поиск доступен только для этапов защищённой проверки')
    observed=list_checkpoints(run_id,db)
    keys=[row['input_hash'] for row in observed['checkpoints'] if row['stage_index']==stage_index]
    if len(keys)!=1: raise HTTPException(409,'Не подтверждён вход искомого этапа')
    ids=db.scalars(select(StageCheckpoint.run_id).join(Run,Run.id==StageCheckpoint.run_id).where(
        StageCheckpoint.project_id==target.project_id,StageCheckpoint.stage_index==stage_index,
        Run.project_id==target.project_id,Run.scene_id==target.scene_id,Run.id!=target.id,
        Run.kind=='review',Run.status=='succeeded').order_by(StageCheckpoint.id).limit(101)).all()
    matches=[]
    for candidate_id in ids[:100]:
        try: candidate=list_checkpoints(candidate_id,db)
        except HTTPException: continue
        for row in candidate['checkpoints']:
            if (row['stage_index']==stage_index and row['input_hash']==keys[0]
                and row['resume_candidate'] and _searchable_transport(row['transport'])):
                matches.append({'run_id':candidate_id,'stage_index':stage_index,'role':row['role']})
    return {'method':'review-input-matches-v1','run_id':target.id,'stage_index':stage_index,
            'input_hash':keys[0],'matches':matches,'truncated':len(ids)>100,
            'limitations':['Поиск предварительный; перед запуском сервер заново проверит источник, маршрут и доказательства.']}


def _searchable_transport(transport):
    return transport=='provider'
