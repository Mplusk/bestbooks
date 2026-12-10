"""Independent second assessment of the exact LQE result and source."""
from . import literature, lqe_quality
from . import lqe_specialists as specialists
from .planning import different_models

BLIND_REVIEW_METHOD = "blind-source-only-v1"


def model_name(value):
    return value.strip().casefold().removeprefix("models/") if isinstance(value, str) else ""

def ollama_author(db, source):
    from sqlalchemy import select
    from .jobs import Run

    revision = db.get(literature.Revision, source["scene_revision_id"])
    visited = set()
    while (revision and revision.scene_id == source["scene_id"] and revision.provider == "ollama"
           and revision.source == "reviewed_edit" and revision.id not in visited):
        visited.add(revision.id)
        revision = db.get(literature.Revision, revision.parent_id) if revision.parent_id else None
    if not revision or revision.scene_id != source["scene_id"] or revision.provider != "ollama" or revision.source != "ai":
        return None
    runs = db.scalars(select(Run).where(
        Run.project_id == source["project_id"], Run.scene_id == source["scene_id"], Run.kind == "write",
    ))
    candidates = [author for run in runs for author in literature.revision_author_calls(run, revision.id)]
    if not candidates or any(not author or author.get("provider") != "ollama" for author in candidates):
        return None
    identities = {(model_name(author["model"]), model_name(author["actual_model"])) for author in candidates}
    if len(identities) == 1:
        requested, actual = identities.pop()
        return {"model": requested, "actual_model": actual}


def independent_source_author(source, reviewer, *, actual=True):
    provider = source.get("provider")
    if not provider or provider != reviewer.get("provider"):
        return True
    author = source.get("ollama_author")
    if provider != "ollama" or not author:
        return False
    actual_name = reviewer.get("actual_model" if actual else "resolved_model")
    authored = {model_name(author.get(key)).partition(":")[0] for key in ("model", "actual_model")}
    checked = {model_name(reviewer.get(key)).partition(":")[0]
               for key in ("model", "actual_model", "resolved_model")} - {""}
    return bool("" not in authored and model_name(actual_name) and checked and authored.isdisjoint(checked))


def earlier(run):
    relevant = {"quality", *specialists.ROLES}
    source_hash = literature.manifest_hash(run.source)
    # One cycle is the stages since the previous verifier. This keeps edit rounds separate.
    rows = []
    seen = set()
    steps = run.steps
    while steps and steps[-1].get("role") == "quality_verifier":
        steps = steps[:-1]
    for step in reversed(steps):
        if step.get("role") == "quality_verifier":
            break
        if step.get("role") in relevant:
            from . import branch_observations
            if branch_observations.valid(run.routing) and step.get('role') in specialists.ROLES:
                continue
            if step["role"] in seen:
                continue
            seen.add(step["role"])
            if (step.get("status") != "succeeded"
                    or step.get("target_revision_id") != run.source["scene_revision_id"]
                    or step.get("source_manifest_hash") != source_hash):
                raise ValueError("Литературные отчёты устарели или неполны")
            rows.append(step)
    rows.reverse()
    terminal = [s for s in rows if s.get("role") == "quality"]
    if len(terminal) != 1 or not terminal[0].get("quality"):
        raise ValueError("Нет исходной литературной оценки")
    return terminal[0], rows


def assess(run, checker, *, verified_author=None):
    if (run.routing.get("quality_verifier_method") != BLIND_REVIEW_METHOD
            or checker.get("independent_review_method") != BLIND_REVIEW_METHOD):
        raise ValueError("Литературная проверка проведена по устаревшей методике")
    primary, rows = earlier(run)
    creators = [s for s in run.steps if s.get("role") in {"writer", "editor"} and s.get("status") == "succeeded"]
    if not creators and verified_author is not None:
        if (not isinstance(verified_author,dict) or verified_author.get('role')!='writer'
            or verified_author.get('status')!='succeeded' or not verified_author.get('provider')
            or not model_name(verified_author.get('model')) or not model_name(verified_author.get('actual_model'))):
            raise ValueError('Не подтверждена модель автора')
        creators=[verified_author]
    if creators:
        author = creators[-1]
        if (not different_models(author, primary) or not model_name(author.get("actual_model"))
                or model_name(author.get("actual_model")) == model_name(primary.get("actual_model"))):
            raise ValueError("Литературный критик не отличается от модели автора")
    elif not independent_source_author(run.source, primary):
        raise ValueError("Не подтверждена независимость критика от источника текста")
    if not model_name(checker.get("actual_model")) or not all(
        different_models(s, checker) and model_name(s.get("actual_model"))
        and model_name(s.get("actual_model")) != model_name(checker.get("actual_model")) for s in rows
    ):
        raise ValueError("Независимость фактических моделей не подтверждена")
    bindings = run.routing.get("bindings", {})
    for step in [*rows, checker]:
        route = bindings.get(step["role"])
        if route is None:
            raise ValueError("Нет назначения модели литературной проверки")
        index = step.get("fallback_index")
        if index is not None and (type(index) is not int or index < 0 or index >= len(route.get("fallbacks") or [])):
            raise ValueError("Не подтверждено резервное назначение модели")
        selected = route if index is None else (route.get("fallbacks") or [])[index]
        if (not selected.get("provider") or not selected.get("model")
                or step.get("provider") != selected["provider"] or step.get("model") != selected["model"]):
            raise ValueError("Фактическое подключение не соответствует назначению")
        resolved = selected.get("resolved_model")
        if resolved and (not step.get("actual_model") or not step.get("provider")
                         or different_models({"provider": selected.get("provider"), "actual_model": resolved},
                                             {"provider": step.get("provider"), "actual_model": step.get("actual_model")})):
            raise ValueError("Фактическая версия модели не совпадает с проверенным назначением")
    policy = run.routing.get("configuration", {}).get("policies", {}).get("values", {})
    first = lqe_quality.assess(run.source["text"], primary["output"], policy)
    if primary.get("quality") != first:
        raise ValueError("Исходный отчёт не соответствует тексту")
    second = lqe_quality.assess(run.source["text"], checker["output"], policy)
    primary_coverage = {c["criterion"]: c["status"] for c in primary["output"]["coverage"]}
    checker_coverage = {c["criterion"]: c["status"] for c in checker["output"]["coverage"]}
    if primary_coverage != checker_coverage:
        ignore_minor = bool(isinstance(policy, dict) and policy.get("autopilot_ignore_minor_warnings"))
        disagreements = [
            key
            for key in set(primary_coverage) | set(checker_coverage)
            if primary_coverage.get(key) != checker_coverage.get(key)
        ]
        # In explicit autopilot mode, allow CHECKED vs NOT_APPLICABLE on dialogue
        # alone (e.g., silent/thought-only scenes) while still rejecting INCOMPLETE
        # or any disagreement on the remaining criteria.
        allowed_dialogue_only = (
            ignore_minor
            and disagreements == ["dialogue"]
            and {primary_coverage.get("dialogue"), checker_coverage.get("dialogue")}
            == {"CHECKED", "NOT_APPLICABLE"}
        )
        if not allowed_dialogue_only:
            raise ValueError("Литературные проверяющие расходятся в применимости критериев")
    return primary, first, second


def require_latest_for_acceptance(db, project_id, scene_id, revision_id, report_created_at, branch_id=None):
    """A later LQE job cannot be bypassed by selecting an older canon PASS."""
    from fastapi import HTTPException
    from sqlalchemy import select
    from types import SimpleNamespace
    from . import jobs, providers, settings
    from .lqe_publication import _step_current

    rows = db.scalars(select(jobs.Run).where(
        jobs.Run.project_id == project_id, jobs.Run.scene_id == scene_id,
        jobs.Run.kind.in_(("quality", "write")),
        jobs.Run.source["scene_revision_id"].as_string() == revision_id,
        jobs.Run.source["branch_id"].as_string().is_(None) if branch_id is None
        else jobs.Run.source["branch_id"].as_string() == branch_id,
    ).order_by(jobs.Run.created_at.desc(), jobs.Run.id.desc()).limit(2)).all()
    if not rows:
        return
    try:
        run = rows[0]
        if len(rows) > 1 and rows[0].created_at == rows[1].created_at:
            raise ValueError("Невозможно определить последнюю литературную проверку")
        current = jobs.scene_context(db, project_id, scene_id, branch_id)
        book_id = literature.scene(db, project_id, scene_id).book_id
        profile = providers.effective(db, project_id, book_id)
        if (run.status != "succeeded" or run.source != current
                or run.routing.get("configuration") != settings.snapshot(db)
                or run.routing.get("version") != profile.get("version")
                or run.routing.get("preset") != profile.get("preset")):
            raise ValueError("Последняя литературная проверка не завершена или устарела")
        index = next(i for i in range(len(run.steps) - 1, -1, -1) if run.steps[i].get("role") == "quality_verifier")
        check = run.steps[index]
        scoped = SimpleNamespace(steps=run.steps[:index + 1], source=run.source, routing=run.routing)
        primary, first, second = assess(scoped, check)
        contract = specialists.contract(profile["bindings"], jobs.strict_schema)
        normalized = jobs.normalized_terminal_quality(run.routing, profile['bindings'], primary)
        if not normalized and run.routing.get("specialists") != contract:
            raise ValueError("Изменились специалисты или их инструкции")
        if contract and not normalized:
            from . import branch_observations
            prior = specialists.previous(scoped)
            if (primary.get("reviewer_role") != specialists.terminal(profile["bindings"])
                    or [s["role"] for s in prior] != specialists.passes(profile["bindings"])
                    or primary.get("specialist_hashes") != [literature.manifest_hash(s) for s in prior]
                    or any(not _step_current(db, s, run.routing["bindings"][s["role"]], profile["bindings"].get(s["role"])) for s in prior)
                    or (primary["reviewer_output"] if branch_observations.valid(run.routing) else specialists.combine(current["text"], primary["reviewer_output"], prior, run.routing["configuration"]["policies"]["values"])) != primary["output"]):
                raise ValueError("Не подтверждены заключения специалистов")
        role = run.routing.get("quality_verifier_role")
        route = run.routing.get("bindings", {}).get("quality_verifier")
        initial_route = run.routing.get("bindings", {}).get("quality")
        initial_role = specialists.terminal(profile["bindings"])
        if (check.get("status") != "succeeded" or check.get("target_revision_id") != revision_id
                or check.get("source_manifest_hash") != literature.manifest_hash(current)
                or check.get("verified_quality_hash") != literature.manifest_hash(primary)
                or check.get("verification_quality") != second or first.get("blockers") or second.get("blockers")
                or not route or not role or not _step_current(db, check, route, profile["bindings"].get(role))
                or not initial_route or not _step_current(db, primary, initial_route, profile["bindings"].get(initial_role))):
            raise ValueError("Независимая литературная проверка не подтверждена")
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, StopIteration, HTTPException) as exc:
        raise HTTPException(409, "Сначала завершите актуальную независимую литературную проверку сцены") from exc
