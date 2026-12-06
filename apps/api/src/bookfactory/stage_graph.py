"""Read-only view of a run's recorded sequence, not a workflow executor."""

import re

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from .db import get_db
from .jobs import PIPELINES, PROMPTS, PAIRS, Run
from .lqe_specialists import ROLES as SPECIALIST_ROLES

router = APIRouter(tags=["stage graph"])
_ROLES = frozenset(PROMPTS) | frozenset(PAIRS) | frozenset(SPECIALIST_ROLES)
_IDENTIFIER = re.compile(r"^[a-zA-Z0-9._:/-]{1,120}$")
_PROVIDERS = frozenset({"openai", "deepseek", "gigachat", "ollama", "gemini"})
_ACTIVE = {"running", "pause_requested", "cancel_requested"}
_PAUSED = {"paused_user", "paused_provider", "paused_stale", "paused_review"}
_STEP_STATES = {"succeeded", "reused", "failed", "deferred", "invalid_quote", "model_version_changed", "checkpoint_invalid"}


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
        if state == "recorded" and last:
            transport = last.get("transport") if last.get("transport") in {"provider", "test"} else "unknown"
            provider = last.get("provider") if last.get("provider") in _PROVIDERS else None
            result = {"source": "reused" if last["status"] == "reused" else "recorded",
                      "origin_run_id": _safe(last.get("origin_run_id")) if last["status"] == "reused" else None,
                      "transport": transport, "provider": provider,
                      "actual_model": _safe(last.get("actual_model"))}
        stages.append({"index": index, "role": role if role in _ROLES else None,
                       "sequence_predecessor": index - 1 if index else None,
                       "state": state, "record_count": len(records), "result": result})
    return {"run_id": run.id, "run_status": run.status, "sequence_source": sequence_source,
            "current_index": run.stage if run.stage < len(sequence) else None,
            "stage_count": len(sequence), "stages": stages, "unindexed_record_count": unindexed,
            "limitations": ["Показан сохранённый порядок запуска, а не полный граф зависимостей.",
                            "Состояния и метаданные не подтверждают актуальность источников, качество результата или возможность возобновления.",
                            "Проверки, не привязанные к позиции этапа, в список не входят."]}


@router.get("/jobs/{run_id}/stage-graph")
def get_stage_graph(run_id: str, db: Session = Depends(get_db)):
    run = db.get(Run, run_id)
    if not run:
        raise HTTPException(404, "Запуск не найден")
    try:
        return describe(run)
    except ValueError as exc:
        raise HTTPException(409, "Сохранённая последовательность запуска повреждена") from exc
