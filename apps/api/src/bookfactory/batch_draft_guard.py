"""Pin a completed draft's inputs and evidence for a future batch protocol.

The experimental worker is disabled by default. Callers must lock the
corresponding rows, verify provider and reviewer provenance independently, and
re-check the pin before and after each network operation. A matching hash
proves equality, not truth or authorship.
"""

import hashlib
import json

from .literature import digest, manifest_hash


def validate_independent_source(db, run):
    """Lock and verify the clean branch and canonical input for one call.

    Missing/locked rows fail closed. Keep this transaction open until the
    caller finishes the associated preflight or writes the result. Earlier
    drafts are deliberately excluded; this does not prove chapter coherence.
    """
    from sqlalchemy import select
    from .branches import Branch, BranchHead
    from .literature import Fact, Project

    def reject():
        raise ValueError("Контекст пакетного черновика не подтверждён")

    source = run.source if isinstance(run.source, dict) else {}
    branch_id = source.get("branch_id")
    if not isinstance(branch_id, str) or not branch_id or not isinstance(run.routing, dict):
        reject()
    project = db.scalar(select(Project).where(Project.id == run.project_id)
                        .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if not project or project.status != "active" or project.restored_unverified:
        reject()
    branch = db.scalar(select(Branch).where(Branch.id == branch_id, Branch.project_id == run.project_id)
                       .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if not branch or branch.is_main or branch.archived or not branch.parent_id:
        reject()
    parent = db.scalar(select(Branch).where(Branch.id == branch.parent_id, Branch.project_id == run.project_id)
                       .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if not parent or not parent.is_main or parent.archived or parent.canon_head_id != branch.canon_head_id:
        reject()

    def heads_for(bid):
        # A skipped lock must never look like an absent head.
        ids = set(db.scalars(select(BranchHead.scene_id).where(BranchHead.branch_id == bid)))
        heads = list(db.scalars(select(BranchHead).where(BranchHead.branch_id == bid)
                                .with_for_update(skip_locked=True).execution_options(populate_existing=True)))
        if ids != {head.scene_id for head in heads}:
            reject()
        return {head.scene_id: head for head in heads}

    main_heads, local_heads = heads_for(parent.id), heads_for(branch.id)
    baseline = {sid: {"draft_revision_id": h.draft_revision_id, "accepted_revision_id": h.accepted_revision_id}
                for sid, h in main_heads.items()}
    if (branch.parent_snapshot != baseline or set(main_heads) != set(local_heads)
        or any(local_heads[sid].accepted_revision_id != head.accepted_revision_id
               for sid, head in main_heads.items())):
        reject()
    context = run.routing.get("writer_context")
    if (not isinstance(context, dict) or context.get("method") != "writer-context-v1"
        or context.get("previous_scene") is not None or context.get("prior_scene_summaries") != []
        or context.get("approved_voice_examples")):
        reject()
    canon = source.get("canon")
    if not isinstance(canon, list):
        reject()
    accepted_revisions = {head.accepted_revision_id for head in main_heads.values() if head.accepted_revision_id}
    carried_ids = None
    for item in canon:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            reject()
        fact = db.scalar(select(Fact).where(Fact.id == item["id"], Fact.project_id == run.project_id)
                         .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if (not fact or fact.status != "accepted" or fact.source_revision_id != item.get("source_revision_id")
            or any(getattr(fact, field) != item.get(field) for field in ("subject", "predicate", "value"))):
            reject()
        if fact.source_revision_id is not None and fact.source_revision_id not in accepted_revisions:
            if carried_ids is None:
                # The project, main branch and all branch heads are locked above.
                # Reuse the same verified lineage as the context builder; a
                # matching ID or text alone is never sufficient.
                from fastapi import HTTPException
                from .canon_fact_link import visible_carry_facts
                try:
                    carried_ids = {row.id for row in visible_carry_facts(db, run.project_id, branch, accepted_revisions)}
                except (HTTPException, ValueError, KeyError, TypeError, AttributeError):
                    reject()
            if fact.id not in carried_ids:
                reject()


def _hash(value):
    try:
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("Повреждён снимок черновика") from exc
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def validate_routes(run, db=None):
    """Reject nonqualified or Google paths before any paid call."""
    from .planning import different_models

    routing = run.routing if isinstance(run.routing, dict) else {}
    sequence, bindings = routing.get("sequence"), routing.get("bindings")
    if not isinstance(sequence, list) or not sequence or sequence[0] != "writer" or not isinstance(bindings, dict):
        raise ValueError("Маршрут пакета не подтверждён")
    pipeline = routing.get('scene_pipeline') is not None
    if pipeline:
        from . import scene_pipeline_intent, style_provisional, lqe_specialists, scene_branch_specialist_provenance
        passes=lqe_specialists.passes(bindings)
        if (db is None or routing.get('scene_pipeline') != scene_pipeline_intent.METHOD
            or sequence != ['writer', 'scene_local_preflight', 'extractor', 'continuity_reviewer',
                            'style_reviewer', *passes, 'quality', 'quality_verifier']
            or (bool(passes) != bool(routing.get('specialists')))
            or (passes and not scene_branch_specialist_provenance.route_supported(db,run))
            or not scene_pipeline_intent.valid(db, run) or not style_provisional.eligible(db, run)):
            raise ValueError('Не подтверждён защищённый маршрут пакетного конвейера')
        role, critic = style_provisional.verifier_route(routing)
        from . import branch_observations
        if role != 'literary_critic' or (not branch_observations.valid(routing) and bindings.get('quality') != critic):
            raise ValueError('Не назначен независимый литературный критик')
    for role in sequence:
        if pipeline and role == 'scene_local_preflight':
            continue
        binding = bindings.get(role)
        if (not isinstance(binding, dict) or binding.get("provider") not in {"openai", "deepseek", "gigachat", "ollama"}
            or not isinstance(binding.get("model"), str) or not binding["model"] or binding.get("fallbacks")):
            raise ValueError("Маршрут пакета не подтверждён")
    writers = [bindings.get(role) for role in ("writer", "continuity_reviewer", "style_reviewer")]
    if any(not isinstance(item, dict) for item in writers):
        raise ValueError("Независимые проверяющие не назначены")
    names = [(item.get("resolved_model") or item["model"]).casefold().removeprefix("models/") for item in writers]
    identities = [{"provider": item["provider"], "actual_model": item.get("resolved_model") or item["model"]}
                  for item in writers]
    pairs = ((0, 1), (1, 2)) if pipeline else ((0, 1), (0, 2), (1, 2))
    if any(names[a] == names[b] or not different_models(identities[a], identities[b]) for a, b in pairs):
        raise ValueError("Независимые проверяющие не назначены")


def _literary_warnings(run, text):
    """Rebuild both independent literary assessments without losing findings.

    A low score penalty is not proof that a plot/character observation is safe.
    Only explicitly stylistic findings with exact citations can be deferred.
    """
    from types import SimpleNamespace
    from . import lqe_independent
    from .review_triage import HARD_MARKERS

    positions = [i for i, step in enumerate(run.steps)
                 if isinstance(step, dict) and step.get("role") == "quality_verifier"]
    if len(positions) != 1:
        raise ValueError("Литературные оценки не подтверждены")
    index = positions[0]
    checker = run.steps[index]
    if (any(not isinstance(step, dict) or step.get("role") != "final_validate"
            for step in run.steps[index + 1:])
        or checker.get("status") != "succeeded"
        or checker.get("target_revision_id") != run.source.get("scene_revision_id")
        or checker.get("source_manifest_hash") != manifest_hash(run.source)):
        raise ValueError("Литературная проверка относится к другой версии")
    scoped = SimpleNamespace(steps=run.steps[:index + 1], source=run.source, routing=run.routing)
    primary, first, second = lqe_independent.assess(scoped, checker)
    if (checker.get("verified_quality_hash") != manifest_hash(primary)
        or checker.get("verification_quality") != second or first.get("blockers") or second.get("blockers")):
        raise ValueError("Независимые литературные оценки не подтверждены")
    warnings = []
    for role, quality in (("quality", first), ("quality_verifier", second)):
        for finding in quality["evidence"]:
            quote = finding["quote"]
            explanation = finding["explanation"]
            recommendation = finding["recommendation"]
            if (finding["criterion"] not in {"style", "vocabulary", "cliches"}
                or finding["severity"] not in {"INFO", "LOW", "MEDIUM"}
                or not quote or text.find(quote) < 0 or text.find(quote) != text.rfind(quote)
                or any(marker in (explanation + " " + recommendation).upper() for marker in HARD_MARKERS)):
                raise ValueError("Литературное замечание требует отдельного рассмотрения")
            warnings.append({"severity": finding["severity"].lower(), "category": finding["criterion"],
                             "quote": quote, "message": explanation, "suggestion": recommendation,
                             "reviewer_role": role})
    return warnings


def capture(project_id, branch_id, scene_id, head, revision, run, report, current_source, *, method="batch-draft-pin-v1"):
    """Return a bounded fingerprint; never mutate objects or accept a scene.

    Database rows and all upstream state used to construct current_source must
    remain locked for the whole surrounding transaction. Independent model
    checks are intentionally separate and cannot be inferred from this pin.
    """
    def bad():
        raise ValueError("Черновик или его доказательства изменились")

    ids = (project_id, branch_id, scene_id, getattr(run, "id", None),
           getattr(revision, "id", None), getattr(report, "id", None))
    if any(not isinstance(value, str) or not value or len(value) > 128 for value in ids):
        bad()
    if (getattr(head, "branch_id", None) != branch_id or getattr(head, "scene_id", None) != scene_id
        or getattr(head, "draft_revision_id", None) != revision.id
        or getattr(head, "accepted_revision_id", None) == revision.id
        or getattr(revision, "scene_id", None) != scene_id
        or not isinstance(getattr(revision, "text", None), str)
        or revision.sha256 != digest(revision.text)):
        bad()
    if (getattr(run, "project_id", None) != project_id or getattr(run, "scene_id", None) != scene_id
        or getattr(run, "status", None) != "succeeded" or getattr(run, "error", None) is not None
        or not isinstance(getattr(run, "source", None), dict)
        or not isinstance(getattr(run, "routing", None), dict)
        or not isinstance(getattr(run, "steps", None), list)
        or run.source.get("branch_id") != branch_id or run.source.get("scene_revision_id") != revision.id
        or run.source != current_source):
        bad()
    checks = [step for step in run.steps if isinstance(step, dict) and step.get("role") == "final_validate"]
    if (len(checks) != 1 or checks[0].get("status") != "PASS"
        or not isinstance(checks[0].get("output"), dict) or checks[0]["output"].get("id") != report.id):
        bad()
    coverage = getattr(report, "coverage", None)
    issues = getattr(report, "issues", None)
    if (getattr(report, "project_id", None) != project_id or getattr(report, "scene_id", None) != scene_id
        or getattr(report, "revision_id", None) != revision.id or getattr(report, "status", None) != "PASS"
        or not isinstance(coverage, dict) or not isinstance(issues, list)
        or coverage.get("kind") != "final_validation" or coverage.get("not_run") != []
        or coverage.get("branch_id") != branch_id
        or coverage.get("source_manifest_hash") != manifest_hash(current_source)
        or checks[0]["output"].get("status") != "PASS"
        or checks[0]["output"].get("scene_id") != scene_id
        or checks[0]["output"].get("revision_id") != revision.id
        or checks[0]["output"].get("coverage") != coverage
        or checks[0]["output"].get("issues") != issues
        or any(not isinstance(issue, dict) or issue.get("severity") in {"major", "blocker"} for issue in issues)):
        bad()
    # Only warnings reconstructed from triage-v1 may let a draft advance.
    # Their exact source report remains pinned; no canonical fact is changed.
    from .review_triage import verified_warnings
    if issues and not coverage.get("triage"):
        bad()
    warnings = verified_warnings(coverage, issues, revision.text)
    safe_warnings = [{key: warning.get(key) for key in ("severity", "category", "quote", "message", "suggestion")}
                     for warning in warnings]
    if method == "batch-draft-pin-v2":
        safe_warnings.extend(_literary_warnings(run, revision.text))
    elif method != "batch-draft-pin-v1":
        bad()
    return {"method": method, "project_id": project_id, "branch_id": branch_id,
            "scene_id": scene_id, "run_id": run.id, "revision_id": revision.id, "report_id": report.id,
            "accepted_revision_id": head.accepted_revision_id, "revision_sha256": revision.sha256,
            "raw_text_sha256": hashlib.sha256(revision.text.encode("utf-8")).hexdigest(),
            "source_sha256": _hash(current_source), "routing_sha256": _hash(run.routing),
            "steps_sha256": _hash(run.steps), "report_sha256": _hash({"coverage": coverage, "issues": issues}),
            "soft_warnings": safe_warnings}


def unchanged(expected, *args):
    """Reject corrupt, obsolete or extra pin data without exposing a manuscript."""
    if not isinstance(expected, dict):
        return False
    try:
        return expected == capture(*args, method=expected.get("method"))
    except (ValueError, AttributeError, TypeError, KeyError, IndexError):
        return False


def warning_snapshot(db, campaign):
    """Rebuild the historical warning queue from its pinned source records.

    This read-only view does not prove that the current canon/context is still
    fresh. A missing, changed or cross-project reference hides the whole queue.
    """
    from . import jobs, literature
    from .branches import BranchHead
    snapshot = campaign.config_snapshot
    pins = snapshot.get('batch_pins') if isinstance(snapshot, dict) else None
    if (not isinstance(pins, list) or type(campaign.cursor) is not int or campaign.cursor != len(pins)
        or not isinstance(campaign.scene_ids, list) or len(pins) > len(campaign.scene_ids)):
        return [], False
    warnings = []
    for index, pin in enumerate(pins):
        if (not isinstance(pin, dict) or pin.get('scene_id') != campaign.scene_ids[index]
            or any(not isinstance(pin.get(k), str) or not pin[k] for k in ('scene_id','run_id','revision_id','report_id'))):
            return [], False
        run = db.get(jobs.Run, pin['run_id'])
        revision = db.get(literature.Revision, pin['revision_id'])
        report = db.get(literature.Validation, pin['report_id'])
        head = db.get(BranchHead, (campaign.branch_id, pin['scene_id'])) if campaign.branch_id else None
        if (not run or not revision or not report or not head or not isinstance(run.source, dict)
            or not unchanged(pin, campaign.project_id, campaign.branch_id, pin['scene_id'],
                             head, revision, run, report, run.source)):
            return [], False
        for warning in pin['soft_warnings']:
            warnings.append({'scene_id':pin['scene_id'],'revision_id':pin['revision_id'],
                             'run_id':pin['run_id'],'report_id':pin['report_id'],**warning})
    return warnings, True


def validate_completed_stages(run):
    """Reject a resumed cursor that skips or duplicates successful stages.

    This verifies the structural prefix and each saved model identity. It is
    not a portable immutable checkpoint and does not authorize disclosure.
    """
    from . import literature
    routing = run.routing if isinstance(run.routing,dict) else {}
    sequence = routing.get('sequence')
    if (not isinstance(sequence,list) or not sequence or sequence[0] != 'writer'
        or any(not isinstance(role,str) or not role for role in sequence)
        or type(run.stage) is not int or run.stage < 0 or run.stage >= len(sequence)
        or not isinstance(run.steps,list) or any(not isinstance(step,dict) for step in run.steps)):
        raise ValueError('Не подтверждена последовательность этапов')
    completed = [step for step in run.steps if step.get('role') in sequence
                 and step.get('status') in ('succeeded','reused')]
    # Older saved runs may lack stage_index, including after a later upgrade.
    # Reconstruct only a complete, chronological prefix; every index that is
    # actually present must agree with its unique position in that prefix.
    if len(completed) != run.stage:
        raise ValueError('Нарушена история выполненных этапов')
    for index,step in enumerate(completed):
        if ('stage_index' in step and (type(step['stage_index']) is not int or step['stage_index'] != index)):
            raise ValueError('Нарушена история выполненных этапов')
        if step.get('role') != sequence[index]: raise ValueError('Нарушена история выполненных этапов')
        role = sequence[index]
        if role == 'scene_local_preflight':
            from .scene_pipeline_preflight import build
            # Local checks have no model identity; reconstruct their full
            # evidence from the immutable stage source instead of accepting
            # a fabricated provider response.
            source = step.get('source_snapshot')
            if source != run.source or step != build(source, run.project_id, run.scene_id, index):
                raise ValueError('Не подтверждён локальный этап')
            continue
        if role == 'quality_verifier': role = routing.get('quality_verifier_role')
        if role == 'quality' and step.get('reviewer_role'): role = step['reviewer_role']
        if role in {'regression_previous','regression_original'}:
            bindings = routing.get('bindings',{})
            role = 'regression_reviewer' if isinstance(bindings,dict) and 'regression_reviewer' in bindings else 'style_reviewer'
        if not isinstance(role,str) or not literature.scene_step_identity(run,role,step):
            raise ValueError('Не подтверждена модель выполненного этапа')


def validate_campaign_pins(db, run):
    """Re-read every frozen prior draft while holding nonblocking row locks."""
    from sqlalchemy import select
    from . import jobs, literature
    from .branches import BranchHead
    from .campaigns import Campaign, BATCH_DRAFT_AVAILABLE

    def reject():
        raise ValueError("Доказательства пакетного черновика изменились или заняты")

    if not BATCH_DRAFT_AVAILABLE:
        reject()
    marker = run.routing.get("batch_draft") if isinstance(run.routing, dict) else None
    if not isinstance(run.source, dict) or not isinstance(marker, dict) or set(marker) != {"campaign_id", "cursor", "pins", "initial_revision_id"}:
        reject()
    cursor, pins = marker["cursor"], marker["pins"]
    if (type(cursor) is not int or cursor < 0 or not isinstance(pins, list) or len(pins) != cursor
        or not isinstance(marker["campaign_id"], str) or not isinstance(marker["initial_revision_id"], str)):
        reject()
    campaign = db.scalar(select(Campaign).where(Campaign.id == marker["campaign_id"])
                         .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if (not campaign or campaign.project_id != run.project_id or campaign.job_id != run.id
        or campaign.branch_id != run.source.get("branch_id") or campaign.cursor != cursor
        or not isinstance(campaign.config_snapshot, dict)
        or campaign.config_snapshot.get("campaign_workflow_mode") != "batch_draft"
        or campaign.config_snapshot.get("batch_pins") != pins
        or not isinstance(campaign.scene_ids, list) or cursor >= len(campaign.scene_ids)
        or campaign.scene_ids[cursor] != run.scene_id):
        reject()
    validate_independent_source(db, run)
    initial = db.get(literature.Revision, marker["initial_revision_id"])
    current_head = db.scalar(select(BranchHead).where(BranchHead.branch_id == campaign.branch_id,
                            BranchHead.scene_id == run.scene_id)
                         .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    sequence = run.routing.get("sequence")
    if (not initial or initial.scene_id != run.scene_id or not isinstance(initial.text, str) or initial.text.strip()
        or initial.sha256 != literature.digest(initial.text) or not current_head
        or current_head.accepted_revision_id == initial.id
        or not isinstance(sequence, list) or not sequence or sequence[0] != "writer"):
        reject()
    if run.stage == 0 and (run.source.get("scene_revision_id") != initial.id
                           or current_head.draft_revision_id != initial.id):
        reject()
    for index, pin in enumerate(pins):
        if not isinstance(pin, dict) or pin.get("scene_id") != campaign.scene_ids[index]:
            reject()
        prior = db.scalar(select(jobs.Run).where(jobs.Run.id == pin.get("run_id"))
                          .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        head = db.scalar(select(BranchHead).where(BranchHead.branch_id == campaign.branch_id,
                            BranchHead.scene_id == pin.get("scene_id"))
                         .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        revision = db.get(literature.Revision, pin.get("revision_id"))
        report = db.scalar(select(literature.Validation).where(literature.Validation.id == pin.get("report_id"))
                           .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if not prior or not head or not revision or not report:
            reject()
        source = jobs.current_run_source(db, prior)
        if not unchanged(pin, run.project_id, campaign.branch_id, pin["scene_id"], head, revision, prior, report, source):
            reject()


def completed_draft_pin(db, campaign, run):
    """Produce a pin only after independent, real-transport checks pass."""
    from sqlalchemy import select
    from . import jobs, literature, lqe_independent
    from .branches import BranchHead
    from .campaigns import provider_steps_verified, uncertain_campaign_run
    from .qualification import independent_review_evidence_current, qualifies_for_automatic_acceptance
    from .campaigns import chapter

    def reject():
        raise ValueError("Независимая проверка черновика не подтверждена")

    if (uncertain_campaign_run(run) or not provider_steps_verified(run,db)
        or not independent_review_evidence_current(db,run)
        or not qualifies_for_automatic_acceptance(db, run, chapter(db, campaign.project_id, campaign.chapter_id).book_id)):
        reject()
    validate_campaign_pins(db, run)
    steps = [step for step in run.steps if isinstance(step, dict) and step.get("role") == "final_validate"]
    if len(steps) != 1 or not isinstance(steps[0].get("output"), dict):
        reject()
    report = db.scalar(select(literature.Validation).where(literature.Validation.id == steps[0]["output"].get("id"))
                       .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    head = db.scalar(select(BranchHead).where(BranchHead.branch_id == campaign.branch_id,
                        BranchHead.scene_id == run.scene_id)
                     .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    revision = db.get(literature.Revision, head.draft_revision_id) if head else None
    if not head or not revision or not report:
        reject()
    literature.require_current_scene_review_method(db, campaign.project_id, run.scene_id, report)
    from .review_triage import verified_warnings
    if report.issues and not report.coverage.get("triage"):
        reject()
    verified_warnings(report.coverage, report.issues, revision.text)
    checkers = [step for step in run.steps if isinstance(step, dict) and step.get("role") == "quality_verifier"]
    if len(checkers) != 1:
        reject()
    # The worker assesses the literary verifier while it is the last stage.
    # Later final_validate is appended, so replay only the exact prefix up to
    # that verifier; never rewrite the persisted run history.
    verifier_index = run.steps.index(checkers[0])
    if any(not isinstance(step, dict) or step.get("role") != "final_validate"
           for step in run.steps[verifier_index + 1:]):
        reject()
    from types import SimpleNamespace
    reviewed = SimpleNamespace(steps=run.steps[:verifier_index + 1], source=run.source, routing=run.routing)
    _, _, quality = lqe_independent.assess(reviewed, checkers[0])
    if quality.get("blockers") or checkers[0].get("verification_quality") != quality:
        reject()
    return capture(campaign.project_id, campaign.branch_id, run.scene_id, head, revision, run, report,
                   jobs.current_run_source(db, run), method="batch-draft-pin-v2")
