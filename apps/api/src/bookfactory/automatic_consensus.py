"""Fail-closed gate for the automatic promotion of consensus story events.

This gate runs inside chapter acceptance after its project and branch locks.
It does not issue model calls, create facts or change accepted canon.
"""

import os
from fastapi import HTTPException
from sqlalchemy import select

from . import literature, portable_story_event
from .lqe_independent import model_name

_ALLOWED = {"openai", "deepseek", "gigachat", "ollama"}
# Disabled by default. Opt-in is process-wide and must be applied to every
# relevant worker; only PostgreSQL provides the required transactional locks.
AUTO_CONSENSUS_PROMOTION_AVAILABLE = os.environ.get('BOOKFACTORY_ENABLE_AUTO_CONSENSUS', '').strip().casefold() in {'1', 'true'}
# Historical archives preserve immutable AutoFactStateOrigin rows (migration 0066
# + verify_archived replay). Keep opt-in off by default in unit tests and enable
# explicitly in production via BOOKFACTORY_ENABLE_AUTO_FACT_STATE=true.
AUTO_FACT_STATE_AVAILABLE = os.environ.get('BOOKFACTORY_ENABLE_AUTO_FACT_STATE', '').strip().casefold() in {'1', 'true'}


def enabled(db):
    if not AUTO_CONSENSUS_PROMOTION_AVAILABLE:
        return False
    try:
        return db.get_bind().dialect.name == 'postgresql'
    except (AttributeError, TypeError):
        return False


def _stop(reason):
    raise HTTPException(409, "Автопринятие остановлено: " + reason)


def require_audit_routes(audit):
    for binding in (audit.binding, audit.verification_binding):
        if not isinstance(binding, dict) or binding.get("provider") not in _ALLOWED:
            _stop("маршрут аудитора не разрешён")
        fallbacks = binding.get("fallbacks", [])
        if not isinstance(fallbacks, list) or any(
            not isinstance(item, dict) or item.get("provider") not in _ALLOWED for item in fallbacks
        ):
            _stop("резервный маршрут аудитора не разрешён")


def _provider_call(routing, step, role):
    """Only a real, exactly identified call to the frozen non-Google route."""
    from .chapter_audit_ledger import provider_transport
    if not isinstance(step, dict) or step.get("role") != role or step.get("status") != "succeeded":
        _stop("нет полного ответа модели для роли " + role)
    binding = routing.get("bindings", {}).get(role)
    if not isinstance(binding, dict):
        _stop("не сохранён маршрут модели для роли " + role)
    index = step.get("fallback_index")
    if index is not None:
        choices = binding.get("fallbacks")
        if type(index) is not int or not isinstance(choices, list) or not 0 <= index < len(choices):
            _stop("не подтверждён резервный маршрут модели")
        binding = choices[index]
    if not isinstance(binding, dict):
        _stop("не подтверждён маршрут модели")
    expected = model_name(binding.get("resolved_model") or binding.get("model"))
    if (not provider_transport(step.get("transport")) or binding.get("provider") not in _ALLOWED
        or step.get("provider") != binding.get("provider") or step.get("model") != binding.get("model")
        or not expected or model_name(step.get("actual_model")) != expected):
        _stop("фактическая модель или её транспорт не подтверждены для роли " + role)


def _audit_provenance(audit, db):
    from .chapter_audit_ledger import provider_transport
    for binding, report in ((audit.binding, audit.primary_report),
                            (audit.verification_binding, audit.verification_report)):
        expected = model_name(binding.get("resolved_model") or binding.get("resolved") or binding.get("model"))
        if (not isinstance(report, dict) or not provider_transport(report.get("transport"))
            or report.get("provider") != binding.get("provider")
            or report.get("actual_provider") != binding.get("provider")
            or report.get("model") != binding.get("model")
            or report.get("requested_model") != binding.get("model")
            or report.get("binding_sha256") != literature.manifest_hash(binding)
            or report.get("source_manifest_sha256") != audit.manifest_sha256
            or not expected or model_name(report.get("actual_model")) != expected):
            _stop("не подтверждены транспорт и фактические модели обоих аудиторов главы")
    from .chapter_audit_ledger import verify_live
    try:
        verify_live(db, audit)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise HTTPException(409, "Автопринятие остановлено: журнал аудиторов не подтверждён") from exc


def _check_bundle(bundle, report, revision, facts, project_id, branch_id):
    source, routing, steps = bundle.get("source"), bundle.get("routing"), bundle.get("steps")
    if (not isinstance(source, dict) or not isinstance(routing, dict) or not isinstance(steps, list)
        or source.get("project_id") != project_id or source.get("scene_id") != report.scene_id
        or source.get("scene_revision_id") != revision.id or source.get("branch_id") != branch_id
        or source.get("text") != revision.text):
        _stop("исходный текст, версия или ветка события не совпадают")
    for role in ("extractor", "continuity_reviewer", "style_reviewer"):
        matches = [s for s in steps if isinstance(s, dict) and s.get("role") == role]
        if len(matches) != 1:
            _stop("нет единственного ответа модели для роли " + role)
        _provider_call(routing, matches[0], role)
    for author in bundle.get("authors", []):
        if not isinstance(author, dict) or not isinstance(author.get("routing"), dict):
            _stop("не подтверждена модель автора")
        for step in author.get("steps", []):
            if isinstance(step, dict) and step.get("role") in ("writer", "editor") and step.get("status") == "succeeded":
                _provider_call(author["routing"], step, step["role"])
    markers = report.coverage.get("story_events")
    if (not isinstance(markers, list) or len(markers) != len(facts)
        or any(not isinstance(m, dict) for m in markers)
        or {m.get("fact_id") for m in markers} != {f.id for f in facts}
        or len({m.get("fact_id") for m in markers}) != len(markers)):
        _stop("не все факты независимо подтверждены как события")
    finals = [s for s in steps if isinstance(s, dict) and s.get("role") == "final_validate"]
    output = finals[0].get("output", {}) if len(finals) == 1 else {}
    if (len(finals) != 1 or finals[0].get("status") != "PASS" or not isinstance(output, dict)
        or output.get("status") != "PASS" or output.get("scene_id") != report.scene_id
        or output.get("revision_id") != revision.id or output.get("issues") != report.issues
        or output.get("coverage") != report.coverage):
        _stop("итоговый отчёт не совпадает с исходной проверкой")


def require_consensus(db, project_id, branch_id, audit, scene_ids, revisions, reports,
                      facts_by_scene, previous_by_scene, dedup_key):
    """Validate all scenes before mutating any canon rows or branch heads."""
    if not enabled(db):
        _stop("автоматическое применение выключено или база не поддерживает защитные блокировки")
    require_audit_routes(audit)
    _audit_provenance(audit, db)
    accepted = db.scalars(select(literature.Fact).where(
        literature.Fact.project_id == project_id, literature.Fact.status == "accepted"
    )).all()
    known = {dedup_key(f) for f in accepted}
    for sid in scene_ids:
        report, facts = reports[sid], facts_by_scene[sid]
        scene = db.get(literature.Scene, sid)
        if (previous_by_scene[sid] or not scene or scene.project_id != project_id
            or any(f.source_revision_id == scene.accepted_revision_id for f in accepted
                   if scene.accepted_revision_id)):
            _stop("в сцене уже есть принятые факты; их перенос требует отдельного рассмотрения")
        revision = db.get(literature.Revision, revisions[sid])
        if not revision or revision.scene_id != sid:
            _stop("версия сцены не подтверждена")
        try:
            from .jobs import Run
            from .fact_span_coverage import METHOD as SPAN_METHOD
            runs = db.scalars(select(Run).where(Run.project_id == project_id, Run.scene_id == sid)).all()
            matching = [run for run in runs if isinstance(run.steps, list) and any(
                isinstance(s, dict) and s.get("role") == "final_validate"
                and isinstance(s.get("output"), dict) and s["output"].get("id") == report.id
                for s in run.steps)]
            if len(matching) != 1 or matching[0].status != "succeeded":
                _stop("нет завершённого исходного запуска проверки")
            run = matching[0]
            from .campaigns import uncertain_campaign_run
            if uncertain_campaign_run(run):
                _stop("исход одной из попыток не подтверждён")
            from .qualification import qualifies_for_automatic_acceptance
            if not qualifies_for_automatic_acceptance(db, run, scene.book_id):
                _stop("квалификация текущего запуска или настройки изменились")
            if (not isinstance(run.routing, dict) or run.routing.get("extraction_span_method") != SPAN_METHOD
                or not isinstance(report.coverage.get("extraction_span_coverage"), dict)):
                _stop("полнота извлечения не подтверждена")
            if run.routing.get("triage_method") != "triage-v1" or not isinstance(report.coverage.get("triage"), dict):
                _stop("происхождение замечаний проверяющих не подтверждено")
            if any(isinstance(s, dict) and s.get("provider") in {"google", "gemini"} for s in run.steps):
                _stop("история проверки содержит вызов Google")
            for role in ("extractor", "continuity_reviewer", "style_reviewer"):
                steps = [s for s in run.steps if isinstance(s, dict) and s.get("role") == role]
                if len(steps) != 1:
                    _stop("нет единственного ответа модели для роли " + role)
                _provider_call(run.routing, steps[0], role)
            from .review_triage import verified_warnings
            policy_values = (
                (run.routing.get("configuration") or {}).get("policies", {}).get("values", {})
                if isinstance(run.routing, dict)
                else {}
            )
            ignore_minor = bool(isinstance(policy_values, dict) and policy_values.get("autopilot_ignore_minor_warnings"))
            has_blocking = any(
                isinstance(i, dict) and i.get("severity") in {"major", "blocker"}
                for i in (report.issues or [])
            )
            if (has_blocking or (not ignore_minor and (report.issues or verified_warnings(report.coverage, report.issues, revision.text)))):
                _stop("предупреждения сцены требуют рассмотрения")
            from .fact_state_review import STATE_PREDICATES
            if any(f.predicate.strip().casefold() not in STATE_PREDICATES | {'story_event'}
                   or f.modality != "narrated_observation" or f.holder is not None
                   or f.basis_event_id is not None for f in facts):
                _stop("намерения, знания и другие типы фактов требуют отдельного рассмотрения")
            keys = [dedup_key(f) for f in facts]
            if len(set(keys)) != len(keys) or any(key in known for key in keys):
                _stop("совпадающие или ранее принятые факты требуют отдельного рассмотрения")
            known.update(keys)
            if not facts:
                continue
            story_facts=[f for f in facts if f.predicate.strip().casefold()=='story_event']
            state_facts=[f for f in facts if f.predicate.strip().casefold() in STATE_PREDICATES]
            if state_facts and not AUTO_FACT_STATE_AVAILABLE:
                _stop('автопринятие состояний отключено до проверки переносимости происхождения')
            # Imported evidence is historical and cannot authorise new writes.
            if report.coverage.get('archived_story_event_bundle') or report.coverage.get('archived_fact_state_bundle'):
                _stop('архивное доказательство требует новой проверки')
            if story_facts:
                bundle = portable_story_event.capture(db, report, revision.text)
                if (bundle.get("report_id") != report.id
                    or bundle.get("run_id") != report.coverage.get("story_event_run_id")):
                    _stop("исходный запуск не связан с отчётом")
                _check_bundle(bundle, report, revision, story_facts, project_id, branch_id)
            if state_facts:
                from .portable_fact_state import capture as capture_states
                markers=report.coverage.get('fact_states')
                if (not isinstance(markers,list) or len(markers)!=len(state_facts)
                    or any(not isinstance(m,dict) for m in markers)
                    or {m.get('fact_id') for m in markers}!={f.id for f in state_facts}):
                    _stop('не все состояния независимо подтверждены')
                bundle=capture_states(db,report,revision.text)
                # Previously accepted model facts are canon too, even when
                # there is no corresponding WorldEvent. A new state for the
                # same entity/relation requires explicit temporal review.
                from .semantic import entity_name_key
                entities=(bundle.get('world_snapshot') or {}).get('entities') or []
                for fact in state_facts:
                    marker=next(m for m in markers if m.get('fact_id')==fact.id)
                    matches=[e for e in entities if isinstance(e,dict) and e.get('id')==marker.get('subject_entity_id')]
                    if len(matches)!=1: _stop('не найдена исходная сущность состояния')
                    entity=matches[0]; names={entity_name_key(n) for n in [entity.get('name'),*(entity.get('aliases') or [])] if isinstance(n,str)}
                    predicate=fact.predicate.strip().casefold()
                    related={'holder','lost'} if predicate in {'holder','lost'} else {predicate}
                    if any(entity_name_key(old.subject) in names and old.predicate.strip().casefold() in related
                           for old in accepted):
                        _stop('ранее принятое состояние той же сущности требует проверки времени')
                state_source=bundle.get('source') or {}
                finals=[step for step in bundle.get('steps',[]) if isinstance(step,dict)
                        and step.get('role')=='final_validate']
                final=finals[0] if len(finals)==1 else {}
                output=final.get('output') if isinstance(final.get('output'),dict) else {}
                if (bundle.get('run_id')!=run.id or bundle.get('report_id')!=report.id
                    or state_source.get('project_id')!=project_id or state_source.get('scene_id')!=sid
                    or state_source.get('branch_id')!=branch_id or state_source.get('scene_revision_id')!=revision.id
                    or state_source.get('text')!=revision.text or final.get('status')!='PASS'
                    or output.get('status')!='PASS' or output.get('coverage')!=report.coverage
                    or output.get('issues')!=report.issues):
                    _stop('исходная проверка состояний не подтверждена')
        except HTTPException:
            raise
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            raise HTTPException(409, "Автопринятие остановлено: переносимые доказательства фактов не подтверждены") from exc
