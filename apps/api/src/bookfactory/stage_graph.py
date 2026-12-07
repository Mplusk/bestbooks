"""Public view of recorded results and the run's frozen execution plan."""

import re

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import get_db
from .jobs import PIPELINES, PROMPTS, PAIRS, Run
from .lqe_specialists import ROLES as SPECIALIST_ROLES

router = APIRouter(tags=["stage graph"])
_ROLES = frozenset(PROMPTS) | frozenset(PAIRS) | frozenset(SPECIALIST_ROLES) | {'scene_local_preflight'}
_IDENTIFIER = re.compile(r"^[a-zA-Z0-9._:/-]{1,120}$")
_PROVIDERS = frozenset({"openai", "deepseek", "gigachat", "ollama", "gemini"})
_ACTIVE = {"running", "pause_requested", "cancel_requested"}
_PAUSED = {"paused_user", "paused_provider", "paused_stale", "paused_review"}
_STEP_STATES = {"succeeded", "reused", "failed", "deferred", "provisional", "invalid_quote", "model_version_changed", "checkpoint_invalid"}
_PHASES = {
    'scene_local_preflight': 'deterministic',
    "writer": "draft", "extractor": "facts", "continuity_reviewer": "canon",
    "style_reviewer": "style", "quality": "style", "quality_verifier": "style",
    "editor": "edit", "regression_previous": "edit", "regression_original": "edit",
}
_PHASES.update(dict.fromkeys(SPECIALIST_ROLES, "style"))


def _safe(value):
    return value if isinstance(value, str) and _IDENTIFIER.fullmatch(value) else None


def describe(run):
    """Describe stored execution order without verifying evidence or claiming quality."""
    if not isinstance(run.routing, dict):
        raise ValueError("Invalid routing snapshot")
    routing = run.routing
    sequence = routing.get("sequence")
    sequence_source = "recorded"
    if sequence is None and "sequence" not in routing:
        sequence = PIPELINES.get(run.kind)
        sequence_source = "current_code_default"
    if (not isinstance(sequence, list) or len(sequence) > 200
        or any(not isinstance(role, str) or not role or len(role) > 120 for role in sequence)
        or type(run.stage) is not int or not 0 <= run.stage <= len(sequence)):
        raise ValueError("Invalid execution sequence")
    if not isinstance(run.steps, list):
        raise ValueError("Invalid step history")

    indexed = [[] for _ in sequence]
    unindexed = 0
    for step in run.steps:
        if not isinstance(step, dict):
            unindexed += 1
            continue
        index = step.get("stage_index")
        if type(index) is not int or not 0 <= index < len(sequence):
            unindexed += 1
            continue
        indexed[index].append(step)

    stages = []
    for index, role in enumerate(sequence):
        records = indexed[index]
        last = records[-1] if records else None
        valid = all(record.get("role") == role and record.get("status") in _STEP_STATES for record in records)
        if role not in _ROLES or not valid:
            state = "unknown"
        elif index < run.stage:
            state = "recorded" if last and last.get("status") in {"succeeded", "reused"} else "unknown"
        elif index > run.stage:
            state = "unknown" if records else "waiting"
        elif run.status == "unknown_remote_outcome" or run.error == "unknown_remote_outcome":
            state = "unknown_outcome"
        elif run.status in _ACTIVE:
            state = "running"
        elif run.status == "waiting_retry":
            state = "waiting_retry"
        elif run.status in _PAUSED:
            state = "paused"
        elif run.status == "queued":
            state = "queued"
        elif run.status in {"failed", "cancelled"}:
            state = "stopped"
        else:
            state = "unknown"

        result = None
        review_required = (state == 'paused' and run.status == 'paused_review' and last
                           and last.get('status') in {'succeeded', 'provisional'})
        if (state == "recorded" or review_required) and last:
            transport = last.get("transport") if last.get("transport") in {"provider", "test", "local"} else "unknown"
            provider = last.get("provider") if last.get("provider") in _PROVIDERS else None
            result = {"source": "reused" if last["status"] == "reused" else "recorded",
                      "origin_run_id": _safe(last.get("origin_run_id")) if last["status"] == "reused" else None,
                      "transport": transport, "provider": provider,
                      "actual_model": _safe(last.get("actual_model"))}
        stages.append({"index": index, "role": role if role in _ROLES else None,
                       "sequence_predecessor": index - 1 if index else None,
                       "state": state, "record_count": len(records), "result": result})
    # This is the observed sequential executor, not a declaration that all
    # potential branches were planned or that stored results are reusable.
    nodes = [{"id": f"stage:{s['index']}", "type": "stage", "index": s["index"],
              "phase": _PHASES.get(s["role"]), "state": s["state"],
              "result_recorded": bool(indexed[s["index"]] and indexed[s["index"]][-1].get("output") is not None)}
             for s in stages]
    edges = [{"from": f"stage:{i-1}", "to": f"stage:{i}", "kind": "execution_order"}
             for i in range(1, len(stages))]
    # Final validation is a local server step stored without a stage_index.
    # Attach it only to an actually preceding indexed record, not the current
    # end of a potentially extended dynamic sequence.
    previous_index = None
    for history_index, step in enumerate(run.steps):
        if not isinstance(step, dict):
            continue
        index = step.get("stage_index")
        if type(index) is int and 0 <= index < len(sequence) and step.get("role") == sequence[index]:
            previous_index = index
        if step.get("role") == "final_validate" and index is None:
            node_id = f"final:{history_index}"
            status = step.get("status") if step.get("status") in {"PASS", "FAIL", "INCONCLUSIVE"} else None
            nodes.append({"id": node_id, "type": "server_validation", "index": None,
                          "phase": "final", "state": "recorded" if status else "unknown",
                          "result_recorded": isinstance(step.get("output"), dict), "recorded_status": status})
            if previous_index is not None:
                edges.append({"from": f"stage:{previous_index}", "to": node_id, "kind": "recorded_after"})
    return {"run_id": run.id, "run_status": run.status, "sequence_source": sequence_source,
            "current_index": run.stage if run.stage < len(sequence) else None,
            "stage_count": len(sequence), "stages": stages, "unindexed_record_count": unindexed,
            "execution_graph": {"nodes": nodes, "edges": edges, "future_branches_known": False},
            "limitations": ["Показан сохранённый порядок запуска, а не полный граф зависимостей.",
                            "Состояния и метаданные не подтверждают актуальность источников, качество результата или возможность возобновления.",
                            "Проверки, не привязанные к позиции этапа, в список не входят."]}


def include_style_confirmation(db, run, graph, style_index):
    from . import literature, style_confirmation_journal

    task = style_confirmation_journal.StyleConfirmationTask
    evidence = style_confirmation_journal.StyleConfirmationEvidence
    rows = db.execute(select(task, evidence).outerjoin(evidence, (evidence.task_id == task.id)
        & (evidence.kind == 'result')).where(task.run_id == run.id, task.project_id == run.project_id,
        task.scene_id == run.scene_id).limit(2)).all()
    state, model_result = 'waiting', None
    if not rows and run.stage > style_index:
        state = 'unknown'
    elif len(rows) == 1:
        saved, result = rows[0]
        value = saved.input
        if (not isinstance(value, dict) or literature.manifest_hash(value) != saved.input_hash
            or value.get('run_id') != run.id or value.get('project_id') != run.project_id
            or value.get('scene_id') != run.scene_id or not isinstance(value.get('challenge'), dict)
            or value['challenge'].get('style_step_hash') != saved.style_step_hash):
            state = 'unknown'
        else:
            state = {'queued': 'queued', 'running': 'running', 'unknown_remote_outcome': 'unknown_outcome',
                     'failed': 'stopped'}.get(saved.status, 'unknown')
            if saved.status == 'succeeded' and result and isinstance(result.data, dict):
                record = result.data.get('record')
                if (literature.manifest_hash(result.data) == result.data_hash
                    and isinstance(record, dict) and record.get('role') == 'style_confirmation'
                    and record.get('status') == 'succeeded' and record.get('transport') in ('provider', 'test')):
                    assessment = result.data.get('assessment')
                    provider = _safe(record.get('provider'))
                    state = 'recorded'
                    model_result = {'provider': provider if provider in _PROVIDERS else None,
                                    'actual_model': _safe(record.get('actual_model')), 'transport': record['transport'],
                                    'assessment': assessment if assessment in ('CONSISTENT', 'CONFLICT', 'INCONCLUSIVE') else None}
    elif rows:
        state = 'unknown'
    style_id = f'stage:{style_index}'
    confirmation_id = f'style-confirmation:{style_index}'
    graph['nodes'].append({'id': confirmation_id, 'type': 'style_confirmation', 'index': style_index,
                           'phase': 'style', 'state': state, 'result_recorded': model_result is not None,
                           'model_result': model_result})
    for edge in graph['edges']:
        if edge['kind'] == 'execution_order' and edge['from'] == style_id:
            edge['from'] = confirmation_id
    graph['edges'].append({'from': style_id, 'to': confirmation_id, 'kind': 'execution_order'})


def include_frozen_plan(db, run, projection):
    from . import scene_execution_dag, scene_pipeline_intent

    row = db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
        scene_pipeline_intent.ScenePipelineIntent.run_id == run.id))
    if not row or not isinstance(row.intent, dict):
        return projection
    frozen = row.intent.get('execution_graph')
    if not isinstance(frozen, dict) or frozen.get('version') != scene_execution_dag.VERSION:
        return projection
    if not scene_pipeline_intent.valid(db, run, row):
        raise ValueError('Frozen execution plan is inconsistent')
    plan = scene_execution_dag.active_graph(frozen, run.kind, row.intent['initial_routing'], run.routing)
    graph = projection['execution_graph']
    graph['plan_version'] = plan['version']
    graph['edit_branch'] = plan['edit_branch']
    graph['future_branches_known'] = True
    for node, planned in zip(graph['nodes'], plan['nodes'], strict=False):
        node['transition'] = planned['transition']
    projection['limitations'] = ['Текущая доступность продолжения проверяется при запуске выбранного этапа.']
    initial_sequence = row.intent['initial_routing']['sequence']
    if row.intent.get('self_style_candidate_method') == 'style-self-candidate-v1' and 'style_reviewer' in initial_sequence:
        include_style_confirmation(db, run, graph, initial_sequence.index('style_reviewer'))
    last_stage = f"stage:{len(run.routing['sequence']) - 1}"
    gate_predecessors = {edge['to']: edge['from'] for edge in graph['edges'] if edge['kind'] == 'recorded_after'}
    for node in graph['nodes']:
        if node['id'] in gate_predecessors:
            node['from_previous_cycle'] = gate_predecessors[node['id']] != last_stage
    if run.routing['sequence'][-1] not in {'style_reviewer', 'quality_verifier'}:
        return projection  # The latest planned stage belongs to a pending edit.
    graph['terminal_transition'] = plan['terminal']['transition']
    if last_stage in gate_predecessors.values():
        return projection
    final_state = 'waiting'
    if run.stage == len(run.routing['sequence']):
        final_state = ('queued' if run.status == 'queued' else 'paused' if run.status in _PAUSED
                       else 'stopped' if run.status in {'cancelled', 'failed'} else 'unknown')
    graph['nodes'].append({'id': 'final:pending', 'type': 'server_validation', 'index': None,
                           'phase': 'final', 'state': final_state, 'result_recorded': False})
    graph['edges'].append({'from': last_stage,
                           'to': 'final:pending', 'kind': 'execution_order'})
    return projection


@router.get("/jobs/{run_id}/stage-graph")
def get_stage_graph(run_id: str, db: Session = Depends(get_db)):
    run = db.get(Run, run_id)
    if not run:
        raise HTTPException(404, "Запуск не найден")
    try:
        return include_frozen_plan(db, run, describe(run))
    except ValueError as exc:
        raise HTTPException(409, "Сохранённая последовательность запуска повреждена") from exc


@router.get("/jobs/{run_id}/shadow-dag")
def get_shadow_dag(run_id: str, db: Session = Depends(get_db)):
    """Owner-only via router registration; never schedules or reuses work."""
    from .shadow_dag import build
    run = db.get(Run, run_id)
    if not run:
        raise HTTPException(404, "Запуск не найден")
    try:
        return build(run, describe(run))
    except (ValueError,TypeError,KeyError,UnicodeEncodeError) as exc:
        raise HTTPException(409, "Недостаточно данных для отображения графа") from exc
