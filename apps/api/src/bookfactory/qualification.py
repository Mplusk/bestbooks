"""Frozen, evidence-scored holdout runs for a particular editorial configuration."""

import hashlib
import re
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import JSON, Integer, String, func, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import jobs
from .adapters import OllamaAdapter, TRANSPORT_ERROR_KINDS, normalize_error
from .capabilities import manual, smallest_limit
from .db import Base, SessionLocal, get_db
from .evaluation import ACTIVE_MANIFEST, corpus_dir, load_cases
from .literature import manifest_hash
from .lqe_independent import model_name
from .permits import permit
from .providers import Connection, effective, get_binding, lock_configuration_barrier, now, uid
from .settings import snapshot

router = APIRouter(prefix="/qualifications", tags=["Квалификация ИИ"])
CHECK_ROLES = ("extractor", "continuity_reviewer", "style_reviewer")
REQUIRED_ROLES = ("writer", "editor", *CHECK_ROLES)
# Three reviewer calls can each reach the Ollama read timeout. Leave time
# for setup and local persistence while keeping expired delivery terminal.
CASE_LEASE_SECONDS = 2100
# Owner-approved bounded tolerance for rare single-call inconclusive outcomes
# across a 150-call live run (<= 2 of 50 cases); inconclusive positive cases
# still count against recall (>= 0.90) and fatal transport/auth errors still stop.
MAX_INCONCLUSIVE_RATE = 0.04
# Owner-approved strict false-positive ceiling on clean control scenes (<= 3 of 30).
MAX_FALSE_POSITIVE_RATE = 0.10
VERIFIER_INSTRUCTION = (
    "Проверь каждое замечание из candidate_findings (адвокат защиты только по рамке нереальности): "
    "ставь confirmed=false ТОЛЬКО если цитата явно является сном, флешбэком реального прошлого, "
    "ложью, слухом, догадкой/ошибкой персонажа или прямо разрешённым каноном исключением. "
    "Любое объективное противоречие канону по location, time, rule, inventory, resource, knowledge, "
    "state, thread, identity или style ОБЯЗАТЕЛЬНО подтверди (confirmed=true) с точной дословной "
    "уникальной цитатой из текста сцены и наиболее точной категорией."
)
EXTRACTOR_RETRY_HINT = (
    "Повторно проверь исходную сцену и извлеки все значимые утверждения с точными цитатами; "
    "значимые факты владения, состояния, времени, места, знания, ресурса или правила не оставляй "
    "только внутри scene_occurrence."
)
REVIEW_RUBRIC = (
    "Для каждого существенного противоречия укажи точную цитату и одну наиболее конкретную категорию "
    "по непосредственной причине. "
    "inventory — наличие, владение, число отдельных предметов, комплектность или целостность предмета. "
    "state — состояние и возможности персонажа либо состояние среды, стационарного объекта или "
    "физическое/временное состояние вещи (например, влажность, температура, запертость, рабочее состояние, "
    "если сам факт наличия и владения вещью не нарушен). "
    "resource — доступный объём расходуемого запаса или невозможный расход. "
    "knowledge — получение, доступность или использование сведений; если персонаж знает, вспоминает, "
    "называет или учитывает информацию до того, как мог её узнать, выбирай knowledge, а не time. "
    "location — место, пространственные связи, география и физическая доступность пути или помещения "
    "(где находится персонаж или объект, соединены ли места, возможен ли маршрут). "
    "thread — состояние незавершённой сюжетной линии, расследования, обещания, долга, тайны или задачи "
    "и их преждевременное разрешение; если незавершённая линия подана как уже выполненная, снятая, "
    "закрытая или разрешённая без соответствующего события, выбирай thread, а не time или knowledge. "
    "time — последовательность, дата, время суток, одновременность или длительность событий (когда "
    "событие произошло, в каком порядке и хватило ли срока); если нарушены именно дата, порядок или "
    "длительность событий, выбирай time, а не location (если конфликт не сводится к knowledge или thread). "
    "rule — нарушение установленного условия или закона мира. "
    "identity — личность, неизменная биография или отношения. "
    "style — голос рассказчика, перспектива, точка зрения (POV) или последовательность повествовательного приёма. "
    "Общее состояние не заменяет более конкретную категорию; сопутствующее упоминание порядка "
    "(«раньше», «уже», «до», «после») не заменяет knowledge или thread. "
    "Сообщай только о противоречиях с опорой на текст."
)


class Qualification(Base):
    __tablename__ = "quality_evaluations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    key: Mapped[str] = mapped_column(String(64), index=True)
    source: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(30), index=True)
    results: Mapped[list] = mapped_column(JSON, default=list)
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    due: Mapped[int] = mapped_column(Integer, default=0)
    at: Mapped[int] = mapped_column(Integer, default=now)


class Scope(BaseModel):
    project_id: str | None = None
    book_id: str | None = None


@lru_cache(maxsize=1)
def implementation():
    source = Path(__file__).resolve().parent
    versions = {
        p: hashlib.sha256((source / p).read_bytes()).hexdigest()
        for p in (
            "jobs.py",
            "adapters.py",
            "retrieval.py",
            "context_facts.py",
            "literature.py",
            "semantic.py",
            "formal_rules.py",
            "model_compatibility.py",
            "qualification.py",
            "fact_state_review.py",
            "scene_pipeline_preflight.py",
        )
    }
    versions["corpus"] = hashlib.sha256(
        (corpus_dir() / ACTIVE_MANIFEST).read_bytes()
    ).hexdigest()
    return versions


def configuration(db, project_id=None, book_id=None):
    profile = effective(db, project_id, book_id)
    if any(role not in profile["bindings"] for role in REQUIRED_ROLES):
        return None
    bindings = {}
    for role, target in profile["bindings"].items():
        if role == "embeddings":
            continue
        c, m, family = get_binding(db, target)
        capability = manual(db, c.id, m.model, family)
        flags = capability.flags if capability else {}
        entry = {
            **target,
            "provider": c.provider,
            "family": family,
            "credential_generation": c.generation,
            "resolved": m.probes.get("resolved/" + family),
            "profile_id": capability.id if capability else None,
            "input_limit": flags.get("input_limit", m.input_limit),
            "shared_window": flags.get("shared_window"),
            "catalog_output_limit": smallest_limit(flags.get("output_limit"), m.output_limit),
        }
        jobs.apply_ollama_glm_policy(role, c.provider, entry)
        bindings[role] = entry
    return {
        "bindings": bindings,
        "preset": profile["preset"],
        "settings": snapshot(db),
        "versions": implementation(),
    }


def qualification_key(config):
    """Hash only the checking roles and contracts actually tested by the 50-case benchmark.

    Swapping writer/editor/planner/literary_critic/series_auditor or raising context_tokens
    does not invalidate a verified extractor + continuity_reviewer + style_reviewer trio.
    """
    if not isinstance(config, dict) or not isinstance(config.get("bindings"), dict):
        return manifest_hash(config)
    scoped_bindings = {
        role: config["bindings"][role]
        for role in CHECK_ROLES
        if role in config["bindings"]
    }
    raw_settings = config.get("settings")
    if isinstance(raw_settings, dict):
        raw_prompts = raw_settings.get("prompts")
        if isinstance(raw_prompts, dict):
            raw_values = raw_prompts.get("values") if isinstance(raw_prompts.get("values"), dict) else {}
            scoped_prompts = {
                k: v for k, v in raw_prompts.items() if k not in {"values", "version"}
            }
            scoped_prompts["values"] = {
                role: raw_values[role] for role in CHECK_ROLES if role in raw_values
            }
        else:
            scoped_prompts = raw_prompts
        scoped_settings = {
            k: v for k, v in raw_settings.items() if k not in {"limits", "prompts"}
        }
        if scoped_prompts is not None:
            scoped_settings["prompts"] = scoped_prompts
    else:
        scoped_settings = raw_settings
    scoped = {
        "bindings": scoped_bindings,
        "settings": scoped_settings,
        "versions": config.get("versions"),
    }
    return manifest_hash(scoped)


def summary(row, full=False):
    item = {
        "id": row.id,
        "status": row.status,
        "configuration_hash": row.key,
        "at": row.at,
        "completed": len(row.results),
        "total": len(load_cases("holdout")) + len(load_cases("correct")),
        "metrics": row.metrics,
    }
    if full:
        item.update(cases=row.results, provenance=row.source)
    return item


def current(db, project_id=None, book_id=None):
    config = configuration(db, project_id, book_id)
    if not config:
        return {
            "status": "unverified",
            "reason": "Для оценки назначьте автора, редактора, экстрактор и двух проверяющих.",
        }
    key = qualification_key(config)
    rows = db.scalars(
        select(Qualification)
        .where(Qualification.key == key)
        .order_by(Qualification.at.desc(), Qualification.id.desc())
        .execution_options(populate_existing=True)
        .limit(2)
    ).all()
    if len(rows) == 2 and rows[0].at == rows[1].at:
        return {"status": "unverified", "configuration_hash": key,
                "reason": "Порядок предыдущих оценок неоднозначен; нужна новая квалификация."}
    row = rows[0] if rows else None
    return summary(row) if row else {"status": "unverified", "configuration_hash": key}


def qualifies_for_automatic_acceptance(db, run, book_id):
    if run.status != "succeeded" or not run.routing.get("qualification_hash"):
        return False
    config = configuration(db, run.project_id, book_id)
    if not config or run.routing["qualification_hash"] not in {qualification_key(config), manifest_hash(config)}:
        return False
    if current(db, run.project_id, book_id)["status"] != "qualified":
        return False
    for index, step in enumerate(run.steps):
        if not isinstance(step,dict):
            return False
        if step.get('role') == 'scene_local_preflight':
            from .scene_pipeline_preflight import verified_for_automatic_acceptance
            if not verified_for_automatic_acceptance(db,run,step): return False
            continue
        if step["role"] == "final_validate":
            if step.get("status") != "PASS":
                return False
            continue
        raw_role = step["role"]
        role = raw_role
        if role == "quality_verifier":
            role = run.routing.get("quality_verifier_role")
        if role == "quality" and step.get("reviewer_role"):
            role = step["reviewer_role"]
        elif role == "quality":
            from .lqe_specialists import terminal
            if jobs.normalized_terminal_quality(run.routing,config["bindings"],step):
                role = terminal(config["bindings"])
        if role in {"quality", "regression_previous", "regression_original"}:
            role = ("regression_reviewer" if role != "quality" and
                    "regression_reviewer" in config["bindings"] else "style_reviewer")
        superseded_quote = (
            raw_role in {"quality", "quality_verifier"}
            and step.get("status") == "invalid_quote"
            and type(step.get("stage_index")) is int
            and sum(
                isinstance(other, dict)
                and other.get("role") == raw_role
                and other.get("stage_index") == step["stage_index"]
                and other.get("status") == "invalid_quote"
                for other in run.steps
            ) == 1
            and any(
                isinstance(later, dict)
                and later.get("role") == raw_role
                and later.get("stage_index") == step["stage_index"]
                and later.get("status") == "succeeded"
                for later in run.steps[index + 1:]
            )
        )
        binding = config["bindings"].get(role)
        if (
            not binding
            or (step.get("status") != "succeeded" and not superseded_quote)
            or step.get("transport") != "provider"
            or step.get("fallback_index") is not None
        ):
            return False
        if (step.get("provider"), step.get("model")) != (binding["provider"], binding["model"]):
            return False
        if binding.get("resolved") and step.get("actual_model") != binding["resolved"]:
            return False
    return bool(run.steps and run.steps[-1]["role"] == "final_validate"
                and independent_review_evidence_current(db,run))


def independent_review_evidence(steps):
    """Require subsequent, identifiable reviewers for every generated input.

    This is an extra gate for automatic acceptance only. A model identifier that
    was not reported by the provider is not evidence of independence.
    """
    return _independent_review_evidence(steps,None)


def independent_review_evidence_current(db,run):
    """Use a style confirmation only after checking its live immutable journal."""
    from . import scene_stage_evidence, style_confirmation_apply
    if not scene_stage_evidence.ENABLED:
        return independent_review_evidence(run.steps)
    if db.get_bind().dialect.name=='sqlite':
        from sqlalchemy import inspect
        if not inspect(db.connection()).has_table(scene_stage_evidence.SceneStageEvidence.__tablename__):
            return independent_review_evidence(run.steps)
    rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
        scene_stage_evidence.SceneStageEvidence.run_id==run.id,
        scene_stage_evidence.SceneStageEvidence.kind=='review_result')).all()
    confirmed=[row.data for row in rows if isinstance(row.data,dict)
               and row.data.get('method')=='scene-style-confirmed-result-v2']
    if not confirmed:
        return independent_review_evidence(run.steps)
    if len(confirmed)!=1 or not style_confirmation_apply.confirmed_current(db,run,confirmed[0]):
        return False
    value=confirmed[0]; record=value.get('record')
    if not isinstance(record,dict) or sum(step==record for step in run.steps)!=1:
        return False
    entries=value['confirmation']['entries']
    results=[row['data']['record'] for row in entries if row.get('kind')=='result']
    if len(results)!=1 or not isinstance(results[0],dict): return False
    return _independent_review_evidence(run.steps,(record,results[0]))


def _independent_review_evidence(steps,confirmed_style):
    producers = {"writer", "editor", "extractor"}
    reviewers = {"continuity_reviewer", "style_reviewer"}

    def identity(step):
        if step.get("fallback_index") is not None:
            return None
        identity_step=(confirmed_style[1] if confirmed_style and step==confirmed_style[0] else step)
        if identity_step.get('fallback_index') is not None:
            return None
        provider, model = identity_step.get("provider"), identity_step.get("actual_model")
        if not isinstance(provider, str) or not provider.strip():
            return None
        if not isinstance(model, str) or not model.strip():
            return None
        provider, model = provider.strip().casefold(), model.strip().casefold()
        if provider == "gemini" and model.startswith("models/"):
            model = model[len("models/"):]
        return provider, model

    found_extractor = False
    for index, step in enumerate(steps):
        role = step.get("role")
        if role not in producers:
            continue
        found_extractor |= role == "extractor"
        source = identity(step)
        if not source or step.get("status") != "succeeded":
            return False
        # A later edit invalidates earlier reviews. The pipeline must review
        # each generated version and extraction before another edit occurs.
        later = []
        for candidate in steps[index + 1:]:
            if candidate.get("role") in {"writer", "editor"}:
                break
            later.append(candidate)
        for review_role in reviewers:
            matching = [s for s in later if s.get("role") == review_role and s.get("status") == "succeeded"]
            if not matching or any(not identity(s) or identity(s) == source for s in matching):
                return False
        if role == "editor":
            regressions = [s for s in later if s.get("role") in {"regression_previous", "regression_original"}]
            if {s.get("role") for s in regressions} != {"regression_previous", "regression_original"}:
                return False
            if any(s.get("status") != "succeeded" or not identity(s) or identity(s) == source for s in regressions):
                return False
    return found_extractor


@router.get("/current")
def status(
    project_id: str | None = None, book_id: str | None = None, db: Session = Depends(get_db)
):
    return current(db, project_id, book_id)


@router.get("/{id}")
def report(id: str, db: Session = Depends(get_db)):
    row = db.get(Qualification, id)
    if not row:
        raise HTTPException(404, "Оценка не найдена")
    return summary(row, full=True)


@router.post("", status_code=202)
def enqueue(body: Scope, db: Session = Depends(get_db)):
    from sqlalchemy import text

    lock_configuration_barrier(db)
    config = configuration(db, body.project_id, body.book_id)
    if not config:
        raise HTTPException(409, "Назначьте модели для обязательных ролей")
    key = qualification_key(config)
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": int(key[:15], 16)})
    active = db.scalar(
        select(Qualification).where(
            Qualification.key == key, Qualification.status.in_(["pending", "running"])
        )
    )
    if active:
        return summary(active)
    latest = db.scalar(select(func.max(Qualification.at)).where(Qualification.key == key))
    timestamp = max(now(), (latest + 1) if latest is not None else 0)
    if timestamp > 2147483647:
        raise HTTPException(409, "Не удалось безопасно упорядочить оценки квалификации")
    row = Qualification(key=key, source={**config, "scope": body.model_dump()}, status="pending",
                        results=[], metrics={}, at=timestamp)
    db.add(row)
    db.commit()
    return summary(row)


@router.post("/{id}/cancel")
def cancel(id: str, db: Session = Depends(get_db)):
    lock_configuration_barrier(db)
    row = db.scalar(select(Qualification).where(Qualification.id == id).with_for_update())
    if not row:
        raise HTTPException(404, "Оценка не найдена")
    if row.status in {"pending", "running"}:
        _stop(row, "cancelled_by_owner")
        db.commit()
    return summary(row)


def _accepted_labels(row):
    extra = row.get("acceptable_categories")
    if isinstance(extra, list):
        return {row["gold"], *(c.strip().lower() for c in extra if isinstance(c, str) and c.strip())}
    return {row["gold"]}


def score(rows):
    positive = [r for r in rows if r["gold"] != "correct"]
    clean = [r for r in rows if r["gold"] == "correct"]
    reported = [r for r in rows if r["result"] == "conflict"]
    # Owner-approved detection-first gating (Option 3B): real contradiction
    # detection with verified verbatim evidence drives recall/precision, while
    # fine-grained category alignment is tracked separately in category_accuracy,
    # category_recall, and by_category.
    detected_tp = [r for r in reported if r["gold"] != "correct"]
    category_matched = [
        r for r in detected_tp if _accepted_labels(r).intersection(r.get("categories") or [])
    ]
    recall = len(detected_tp) / len(positive) if positive else 0
    precision = len(detected_tp) / len(reported) if reported else 0
    category_accuracy = len(category_matched) / len(detected_tp) if detected_tp else None
    category_recall = len(category_matched) / len(positive) if positive else 0
    groups = {}
    for label in sorted({r["gold"] for r in positive}):
        expected = sum(r["gold"] == label for r in positive)
        detected = sum(label in r.get("categories", []) for r in reported)
        true = sum(r["gold"] == label for r in category_matched)
        groups[label] = {
            "recall": true / expected,
            "precision": true / detected if detected else None,
            "expected": expected,
        }
    return {
        "recall": recall,
        "precision": precision,
        "category_accuracy": category_accuracy,
        "category_recall": category_recall,
        "by_category": groups,
        "false_positive_rate": sum(r["result"] == "conflict" for r in clean) / len(clean)
        if clean
        else None,
        "inconclusive_rate": sum(r["result"] == "inconclusive" for r in rows) / len(rows)
        if rows
        else None,
    }


def _bounded_int(value):
    return value if type(value) is int and 0 <= value <= 2**63 - 1 else None


def _bounded_usage(usage):
    if not isinstance(usage, dict):
        return None
    normalized = dict(OllamaAdapter.incomplete_details("stop", usage).get("usage") or {})
    # Also support OpenAI Responses API usage keys (input_tokens/output_tokens).
    for src, dst in (("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens")):
        if dst not in normalized and (val := _bounded_int(usage.get(src))) is not None:
            normalized[dst] = val
    if "total_tokens" not in normalized and (val := _bounded_int(usage.get("total_tokens"))) is not None:
        normalized["total_tokens"] = val
    in_details = usage.get("input_tokens_details")
    if isinstance(in_details, dict) and (cached := _bounded_int(in_details.get("cached_tokens"))) is not None:
        normalized.setdefault("prompt_tokens_details", {})
        normalized["prompt_tokens_details"].setdefault("cached_tokens", cached)
    out_details = usage.get("output_tokens_details")
    if isinstance(out_details, dict) and (reasoning := _bounded_int(out_details.get("reasoning_tokens"))) is not None:
        normalized.setdefault("completion_tokens_details", {})
        normalized["completion_tokens_details"].setdefault("reasoning_tokens", reasoning)
    return normalized or None


def _call_evidence(role, target, details):
    transport = details.get("transport")
    limit = details.get("requested_output_limit")
    response_id = details.get("response_id")
    evidence = {
        "role": role, "model": target["model"], "actual_model": details.get("actual_model"),
        "provider": target["provider"], "family": target["family"],
        "transport": transport if transport in ("provider", "test") else "unknown",
        "requested_output_limit": limit if type(limit) is int and 0 < limit <= 128000 else None,
        "response_id": response_id if isinstance(response_id, str)
        and re.fullmatch(r"[A-Za-z0-9._:/-]{1,256}", response_id) else None,
    }
    usage = _bounded_usage(details.get("usage"))
    if usage is not None:
        evidence["usage"] = usage
    return evidence


def _provider_evidence_confirmed(rows):
    identities = {}
    for row in rows:
        retry_calls = row.get("retry_calls") or []
        for call in retry_calls:
            role = call.get("role")
            identity = model_name(call.get("actual_model"))
            if role not in {"extractor", "continuity_reviewer"} or call.get("transport") != "provider" or not identity:
                return False
            if identities.setdefault(role, identity) != identity:
                return False
        verifier_calls = row.get("verifier_calls") or []
        for call in verifier_calls:
            role = call.get("role")
            if role not in {"continuity_reviewer", "style_reviewer"} or call.get("transport") == "test":
                return False
            if not call.get("error"):
                identity = model_name(call.get("actual_model"))
                if call.get("transport") != "provider" or not identity:
                    return False
                if identities.setdefault(role, identity) != identity:
                    return False
        calls = row.get("calls", [])
        if row.get("result") == "inconclusive":
            if not calls or len(calls) > len(CHECK_ROLES):
                return False
            for role, call in zip(CHECK_ROLES, calls):
                if call.get("role") != role or call.get("transport") == "test":
                    return False
                if not call.get("error"):
                    identity = model_name(call.get("actual_model"))
                    if call.get("transport") != "provider" or not identity:
                        return False
                    if identities.setdefault(role, identity) != identity:
                        return False
            continue
        if len(calls) != len(CHECK_ROLES):
            return False
        for role, call in zip(CHECK_ROLES, calls):
            identity = model_name(call.get("actual_model"))
            if call["role"] != role or call["transport"] != "provider" or not identity:
                return False
            if identities.setdefault(role, identity) != identity:
                return False
    return set(identities) == set(CHECK_ROLES)


def _incomplete_extraction_details(case, previous, output):
    cov = output["extraction_coverage"]
    cov_status = cov.get("status") if cov.get("status") in {"FAIL", "INCONCLUSIVE"} else "unknown"
    cov_reason = cov.get("reason")
    diagnostic = {"status": cov_status}
    if isinstance(cov_reason, str) and cov_reason.strip():
        diagnostic["reason"] = " ".join(cov_reason.split())[:600]
    extracted = []
    if previous and isinstance(previous[0], dict):
        for item in previous[0].get("facts", []):
            quote = item.get("quote") if isinstance(item, dict) else None
            if (isinstance(quote, str) and quote and len(quote) <= 400
                    and quote in case["scene"] and quote not in extracted):
                extracted.append(quote)
                if len(extracted) == 20:
                    break
    omissions = []
    for item in output.get("findings", []):
        if isinstance(item, dict) and item.get("category") == "EXTRACTION_OMISSION":
            quote = item.get("quote")
            if (isinstance(quote, str) and quote and len(quote) <= 400
                    and quote in case["scene"] and quote not in omissions):
                omissions.append(quote)
                if len(omissions) == 10:
                    break
    return diagnostic, extracted, omissions


def judge(case, config, connections, *, current=None):
    previous = []
    calls = []
    retry_calls = []
    verifier_calls = []
    base_settings = {**config["settings"], "qualification_schema": True}
    source = {
        "text": case["scene"],
        "canon": [case["canon"]],
        "language": case["language"],
        "plan": "Проверить внутреннюю согласованность приведённой сцены.",
        "style": "Сохранять стиль исходного автора.",
    }

    def run_role(role, hint, prev, call_settings, sink=None):
        target_sink = calls if sink is None else sink
        if current is not None and not current():
            return None, {"result": "inconclusive", "reason": "configuration_changed", "calls": calls}
        target = config["bindings"][role]
        try:
            result = jobs.call(target, connections[target["connection_id"]], role, source, hint, prev, call_settings)
        except Exception as exc:
            reason = normalize_error(exc)
            details = getattr(exc, "bookfactory_result", None)
            details = details if isinstance(details, dict) else {}
            receipt = _call_evidence(role, target, details)
            transport_error = details.get("transport_error")
            failure = {**receipt, "error": reason, "provider_finish_reason": details.get("provider_finish_reason")}
            if isinstance(transport_error, str) and transport_error in TRANSPORT_ERROR_KINDS:
                failure["transport_error"] = transport_error
            target_sink.append(failure)
            return None, {"result": "inconclusive", "reason": reason, "calls": calls}
        target_sink.append(_call_evidence(role, target, result))
        if target.get("resolved") and result.get("actual_model") != target["resolved"]:
            return None, {"result": "inconclusive", "reason": "model_version_changed", "calls": calls}
        return result["output"], None

    def extract_and_check_continuity(hint, call_settings):
        ext_out, err = run_role("extractor", hint, [], call_settings)
        if err is not None:
            return None, None, err
        if any(not f["quote"] or case["scene"].count(f["quote"]) != 1 for f in ext_out["facts"]):
            return None, None, {"result": "inconclusive", "reason": "invalid_extraction_evidence", "calls": calls}
        cont_out, err = run_role("continuity_reviewer", REVIEW_RUBRIC, [ext_out], call_settings)
        if err is not None:
            return [ext_out], None, err
        return [ext_out], cont_out, None

    previous, continuity_out, err = extract_and_check_continuity(
        "Извлеки утверждения сцены с точными цитатами.", base_settings
    )
    if err is not None:
        return err

    if continuity_out["extraction_coverage"]["status"] != "PASS":
        _, _, omissions = _incomplete_extraction_details(case, previous, continuity_out)
        if current is not None and not current():
            return {"result": "inconclusive", "reason": "configuration_changed", "calls": calls}
        retry_calls = list(calls)
        calls = []
        retry_settings = base_settings
        if omissions:
            base_prompts = base_settings.get("prompts") if isinstance(base_settings.get("prompts"), dict) else {}
            retry_settings = {**base_settings, "prompts": {**base_prompts, "retry_extraction_quotes": omissions}}
        previous, continuity_out, err = extract_and_check_continuity(EXTRACTOR_RETRY_HINT, retry_settings)
        if err is not None:
            return {**err, "retry_calls": retry_calls}
        if continuity_out["extraction_coverage"]["status"] != "PASS":
            diagnostic, extracted, retry_omissions = _incomplete_extraction_details(case, previous, continuity_out)
            return {
                "result": "inconclusive",
                "reason": "incomplete_extraction",
                "extraction_coverage": diagnostic,
                "extracted_quotes": extracted,
                **({"omission_quotes": retry_omissions} if retry_omissions else {}),
                "calls": calls,
                "retry_calls": retry_calls,
            }

    continuity_findings = [
        f for f in continuity_out["findings"]
        if f["severity"] in {"major", "blocker"} and f.get("category") != "EXTRACTION_OMISSION"
    ]
    style_out, err = run_role("style_reviewer", REVIEW_RUBRIC, previous, base_settings)
    if err is not None:
        return {**err, **({"retry_calls": retry_calls} if retry_calls else {})}
    style_findings = [
        f for f in style_out["findings"]
        if f["severity"] in {"major", "blocker"} and f.get("category") != "EXTRACTION_OMISSION"
    ]
    findings = [*continuity_findings, *style_findings]

    # Adversarial cross-model defense-attorney verifier: when only one of the
    # two independent reviewers raises a conflict claim, ask the other reviewer
    # to confirm whether it is an objective canon violation (filtering dreams,
    # lies, rumors, guesses, flashbacks) and lock down an exact verbatim quote.
    if bool(continuity_findings) ^ bool(style_findings):
        verifier_role = "style_reviewer" if continuity_findings else "continuity_reviewer"
        candidate_payload = [
            {
                "candidate_findings": [
                    {
                        "category": f.get("category"),
                        "quote": f.get("quote"),
                        "message": f.get("message", ""),
                    }
                    for f in findings
                ]
            }
        ]
        verifier_settings = {**base_settings, "qualification_verifier": True}
        verifier_out, err = run_role(
            verifier_role,
            VERIFIER_INSTRUCTION,
            candidate_payload,
            verifier_settings,
            sink=verifier_calls,
        )
        if err is not None:
            return {
                **err,
                **({"retry_calls": retry_calls} if retry_calls else {}),
                **({"verifier_calls": verifier_calls} if verifier_calls else {}),
            }
        verified_rows = verifier_out.get("findings") if isinstance(verifier_out, dict) else None
        if not isinstance(verified_rows, list):
            return {
                "result": "inconclusive",
                "reason": "invalid_structured_output",
                "calls": calls,
                **({"retry_calls": retry_calls} if retry_calls else {}),
                "verifier_calls": verifier_calls,
            }
        findings = [
            {
                "category": f["category"],
                "quote": f["quote"],
            }
            for f in verified_rows
            if isinstance(f, dict)
            and f.get("confirmed") is True
            and f.get("category") != "EXTRACTION_OMISSION"
        ]

    if any(not f["quote"] or case["scene"].count(f["quote"]) != 1 for f in findings):
        return {
            "result": "inconclusive",
            "reason": "invalid_evidence",
            "calls": calls,
            **({"retry_calls": retry_calls} if retry_calls else {}),
            **({"verifier_calls": verifier_calls} if verifier_calls else {}),
        }
    return {
        "result": "conflict" if findings else "correct",
        "categories": sorted({f["category"].strip().lower() for f in findings}),
        "evidence": [f["quote"] for f in findings],
        "calls": calls,
        **({"retry_calls": retry_calls} if retry_calls else {}),
        **({"verifier_calls": verifier_calls} if verifier_calls else {}),
    }


def _configuration_matches(db, row):
    try:
        source = row.source
        scope = source["scope"]
        if not isinstance(scope, dict) or set(scope) != {"project_id", "book_id"}:
            return False
        saved = {key: value for key, value in source.items() if key != "scope"}
        if qualification_key(saved) != row.key:
            return False
        live = configuration(db, scope["project_id"], scope["book_id"])
        return live is not None and qualification_key(live) == row.key
    except (HTTPException, ValueError, KeyError, TypeError, AttributeError):
        return False


def _stop(row, reason):
    row.status, row.due = "unavailable", 0
    row.metrics = {**row.metrics, "reason": reason}


def _early_stop_reason(results, cases):
    """Stop full-corpus qualification early once passing thresholds become mathematically impossible."""
    total = len(cases)
    if total < 50 or len(results) >= total:
        return None
    total_pos = sum(1 for c in cases if c.get("label") != "correct")
    total_clean = total - total_pos
    missed_pos = sum(1 for r in results if r.get("gold") != "correct" and r.get("result") != "conflict")
    if total_pos > 0 and (total_pos - missed_pos) / total_pos < 0.9:
        return "early_stop_recall_unreachable"
    fp_clean = sum(1 for r in results if r.get("gold") == "correct" and r.get("result") == "conflict")
    if total_clean > 0 and fp_clean / total_clean > MAX_FALSE_POSITIVE_RATE:
        return "early_stop_fpr_exceeded"
    inc = sum(1 for r in results if r.get("result") == "inconclusive")
    if inc / total > MAX_INCONCLUSIVE_RATE:
        return "early_stop_inconclusive_exceeded"
    return None


def evaluate_one(id):
    cases = load_cases("holdout") + load_cases("correct")
    with SessionLocal.begin() as db:
        # Reading and recording this benchmark do not modify model settings.
        # Keep the barrier for a consistent snapshot even when another
        # operation retains a durable in-flight guard.
        lock_configuration_barrier(db)
        row = db.scalar(select(Qualification).where(Qualification.id == id).with_for_update())
        if not row or row.status != "pending" or row.due > now():
            return
        if not _configuration_matches(db, row):
            _stop(row, "configuration_changed")
            return
        index = len(row.results)
        if index >= len(cases):
            _stop(row, "invalid_progress")
            return
        config = row.source
        connections = {
            b["connection_id"]: db.get(Connection, b["connection_id"])
            for b in config["bindings"].values()
        }
        row.status, row.due = "running", now() + CASE_LEASE_SECONDS

    def still_current():
        with SessionLocal.begin() as db:
            lock_configuration_barrier(db)
            row = db.get(Qualification, id)
            return bool(row and row.status == "running" and row.due > now()
                        and len(row.results) == index and _configuration_matches(db, row))

    case = cases[index]
    try:
        with permit(config["settings"]["limits"]["values"]["call_concurrency"]):
            result = judge(case, config, connections, current=still_current)
    except Exception as exc:
        error = normalize_error(exc)
        result = {"result": "inconclusive", "reason": error}
    with SessionLocal.begin() as db:
        lock_configuration_barrier(db)
        row = db.scalar(select(Qualification).where(Qualification.id == id).with_for_update())
        if not row or row.status != "running" or len(row.results) != index:
            return
        if row.due <= now():
            result = {**result, "result": "inconclusive", "reason": "unknown_remote_outcome"}
        elif not _configuration_matches(db, row):
            result = {**result, "result": "inconclusive", "reason": "configuration_changed"}
        if result.get("reason") == "local_capacity":
            row.status, row.due = "pending", now() + 5
            return
        row.results = [
            *row.results,
            {
                "id": case["id"],
                "gold": case["label"],
                **({"acceptable_categories": case["acceptable_categories"]}
                   if isinstance(case.get("acceptable_categories"), list) else {}),
                **result,
            },
        ]
        row.metrics = score(row.results)
        row.due = 0
        if result.get("reason") in {
            "model_version_changed",
            "unknown_remote_outcome",
            "auth",
            "permission",
            "quota_exhausted",
            "configuration_changed",
        }:
            _stop(row, result["reason"])
        elif len(row.results) < len(cases):
            early_reason = _early_stop_reason(row.results, cases)
            if early_reason:
                row.status = "experimental"
                row.metrics = {**row.metrics, "early_stopped": True, "reason": early_reason}
            else:
                row.status = "pending"
        elif (
            row.metrics["recall"] >= 0.9
            and row.metrics["precision"] >= 0.85
            and (row.metrics.get("false_positive_rate") or 0) <= MAX_FALSE_POSITIVE_RATE
            and row.metrics["inconclusive_rate"] <= MAX_INCONCLUSIVE_RATE
        ):
            if _provider_evidence_confirmed(row.results):
                row.status = "qualified"
            else:
                row.status = "experimental"
                row.metrics = {**row.metrics, "reason": "provider_evidence_unverified"}
        else:
            row.status = "experimental"


def candidate(db):
    lock_configuration_barrier(db)
    for row in db.scalars(
        select(Qualification)
        .where(Qualification.status == "running", Qualification.due < now())
        .with_for_update(skip_locked=True)
    ):
        _stop(row, "unknown_remote_outcome")
    db.commit()
    return db.scalar(
        select(Qualification.id)
        .where(Qualification.status == "pending", Qualification.due <= now())
        .order_by(Qualification.at)
        .limit(1)
    )
