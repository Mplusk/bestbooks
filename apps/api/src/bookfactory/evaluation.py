"""Frozen Russian/English corpus. Gold labels are never sent to either provider."""

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from pydantic import BaseModel

from .adapters import normalize_error
from .db import SessionLocal
from .jobs import strict_schema
from .providers import adapter, effective, get_binding
from .semantic import WorldEvent, project_state


def corpus_dir():
    return (
        Path(os.environ["BOOKFACTORY_EVAL_DIR"])
        if os.getenv("BOOKFACTORY_EVAL_DIR")
        else next(
            parent / "evals"
            for parent in Path(__file__).resolve().parents
            if (parent / "evals").is_dir()
        )
    )


ACTIVE_CORPUS_VERSION = 2
ACTIVE_MANIFEST = f"manifests/v{ACTIVE_CORPUS_VERSION}.json"


def load_cases(group):
    root = corpus_dir()
    filename = {
        "development": "development/semantic.json",
        "holdout": "holdout/semantic.json",
        "correct": "control/correct.json",
        "english": "control/english.json",
        "formal": "development/formal.json",
    }[group]
    data = (root / filename).read_bytes()
    manifest = json.loads((root / ACTIVE_MANIFEST).read_text(encoding="utf-8"))
    if hashlib.sha256(data).hexdigest() != manifest["sha256"][filename]:
        raise RuntimeError("Корпус не соответствует зафиксированной версии")
    cases = json.loads(data)
    acceptable = manifest.get("acceptable_categories")
    if isinstance(acceptable, dict):
        for case in cases:
            if isinstance(case, dict) and isinstance(case.get("id"), str):
                extras = acceptable.get(case["id"])
                if isinstance(extras, list) and extras:
                    case["acceptable_categories"] = [
                        c.strip().lower() for c in extras if isinstance(c, str) and c.strip()
                    ]
    return cases


def formal():
    results = []
    for case in load_cases("formal"):
        events = [
            WorldEvent(
                id=str(i),
                project_id="synthetic",
                entity_id="a",
                predicate=case["predicate"],
                at=at,
                layer="reality",
                value=value,
                source="fixture",
            )
            for i, (at, value) in enumerate(case["events"])
        ]
        state = project_state(events, case["at"], "reality", 0)
        actual = [item["value"] for item in state["items"]]
        results.append({"id": case["id"], "pass": actual == case["expected"]})
    return {
        "corpus_version": ACTIVE_CORPUS_VERSION,
        "type": "deterministic_projection",
        "passed": sum(r["pass"] for r in results),
        "total": len(results),
        "cases": results,
    }


class Evaluation(BaseModel):
    status: Literal["conflict", "correct", "inconclusive"]
    category: Literal[
        "state",
        "inventory",
        "knowledge",
        "time",
        "rule",
        "identity",
        "location",
        "thread",
        "resource",
        "style",
        "correct",
        "uncertain",
    ]
    evidence: str


def evaluate(group):
    cases = load_cases(group)
    with SessionLocal() as db:
        profile = effective(db)
        binding = profile["bindings"].get("continuity_reviewer")
        if not binding:
            return {
                "status": "SKIPPED_NOT_CONFIGURED",
                "group": group,
                "total": len(cases),
                "evaluated": 0,
            }
        c, m, family = get_binding(db, binding)
        api = adapter(c)
    results = []
    try:
        for case in cases:
            try:
                output = api.generate(
                    m.model,
                    family,
                    "Проверь исходную прозу по фактам мира. При конфликте дай его категорию и точную цитату. "
                    "Различай сон, воспоминание, ложь, убеждение и событие. Учитывай только предоставленные данные.",
                    json.dumps(
                        {"canon": case["canon"], "scene": case["scene"]}, ensure_ascii=False
                    ),
                    512,
                    strict_schema(Evaluation),
                )
                result = Evaluation.model_validate_json(output.text)
                status, category = result.status, result.category
                if status == "conflict" and (
                    not result.evidence or result.evidence not in case["scene"]
                ):
                    status = "inconclusive"
                results.append(
                    {
                        "id": case["id"],
                        "gold": case["label"],
                        **(
                            {"acceptable_categories": case["acceptable_categories"]}
                            if isinstance(case.get("acceptable_categories"), list)
                            else {}
                        ),
                        "predicted": category,
                        "status": status,
                        "actual_model": output.model,
                    }
                )
            except Exception as exc:
                results.append(
                    {
                        "id": case["id"],
                        "gold": case["label"],
                        "status": "inconclusive",
                        "error": normalize_error(exc),
                    }
                )
    finally:
        api.close()
    positive = sum(r["gold"] != "correct" for r in results)
    correct = len(results) - positive
    reported = sum(r["status"] == "conflict" for r in results)
    tp = sum(
        r["status"] == "conflict"
        and r["gold"] != "correct"
        and r["predicted"] in {r["gold"], *(r.get("acceptable_categories") or [])}
        for r in results
    )
    fp = sum(r["status"] == "conflict" and r["gold"] == "correct" for r in results)
    return {
        "status": "EVALUATED",
        "at": datetime.now(timezone.utc).isoformat(),
        "group": group,
        "corpus_version": ACTIVE_CORPUS_VERSION,
        "provider": c.provider,
        "model": m.model,
        "family": family,
        "routing_version": profile["version"],
        "precision": tp / reported if reported else None,
        "recall": tp / positive if positive else None,
        "false_positive_rate": fp / correct if correct else None,
        "inconclusive_rate": sum(r["status"] == "inconclusive" for r in results) / len(results),
        "cases": results,
    }
