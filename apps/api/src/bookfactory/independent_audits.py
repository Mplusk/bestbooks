"""Pin and validate the second, independent assessment of an audit snapshot."""
from fastapi import HTTPException
from . import providers

ROLES = ("continuity_reviewer", "style_reviewer", "series_auditor", "regression_reviewer")
BLIND_AUDIT_METHOD = "blind-source-only-v1"

def canonical(model):
    if not isinstance(model, str):
        return ""
    return model.strip().lower().removeprefix("models/")

def choose(db, project_id, book_id, primary):
    profile = providers.effective(db, project_id, book_id)
    _, first_model, first_family = providers.get_binding(db, primary)
    first_resolved = canonical(getattr(first_model, "probes", {}).get("resolved/" + first_family))
    for role in ROLES:
        selected = profile["bindings"].get(role)
        if not selected or canonical(selected.get("model")) == canonical(primary.get("model")):
            continue
        try:
            conn, model, family = providers.get_binding(db, selected)
            providers.require_operation(conn, model, family, role)
        except HTTPException:
            continue
        resolved = canonical(getattr(model, "probes", {}).get("resolved/" + family))
        if ((first_resolved and resolved and first_resolved == resolved) or
            (first_resolved and first_resolved == canonical(selected.get("model"))) or
            (resolved and resolved == canonical(primary.get("model")))):
            continue
        binding = {**selected, "role": role, "provider": conn.provider, "family": family,
                "credential_generation": conn.generation, "input_limit": model.input_limit,
                "catalog_output_limit": model.output_limit, "routing_version": profile["version"],
                "resolved_model": resolved or None, "primary_resolved_model": first_resolved or None,
                "independent_review_method": BLIND_AUDIT_METHOD}
        from .capabilities import freeze_manual_limits
        return freeze_manual_limits(db, binding, family)
    raise HTTPException(409, "Для независимой проверки назначьте и проверьте вторую модель в настройках ИИ")

def current(db, project_id, book_id, binding, primary=None):
    if not isinstance(binding, dict) or binding.get("independent_review_method") != BLIND_AUDIT_METHOD:
        return False
    try:
        profile = providers.effective(db, project_id, book_id)
        selected = profile["bindings"].get(binding["role"])
        if not selected or profile["version"] != binding["routing_version"]:
            return False
        if any(selected.get(k) != binding.get(k) for k in ("connection_id", "model")):
            return False
        conn, model, family = providers.get_binding(db, binding)
        providers.require_operation(conn, model, family, binding["role"])
        from .capabilities import manual
        cap = manual(db, binding["connection_id"], binding["model"], family)
        if binding.get("capability_revision") != (cap.id if cap else None):
            return False
        resolved = canonical(getattr(model, "probes", {}).get("resolved/" + family)) or None
        if primary:
            _, first, first_family = providers.get_binding(db, primary)
            primary_cap = (manual(db, primary["connection_id"], primary["model"], first_family)
                           if primary.get("connection_id") and primary.get("model") else None)
            if primary.get("capability_revision") != (primary_cap.id if primary_cap else None):
                return False
            first_resolved = canonical(getattr(first, "probes", {}).get("resolved/" + first_family)) or None
            if first_resolved != binding.get("primary_resolved_model"):
                return False
        return (conn.provider == binding["provider"] and conn.generation == binding["credential_generation"] and
                family == binding["family"] and resolved == binding.get("resolved_model"))
    except (HTTPException, KeyError, TypeError):
        return False

def actual_models(report):
    if not isinstance(report, dict):
        return set()
    calls = report.get("calls")
    if isinstance(calls, list):
        if not calls or not all(isinstance(c, dict) and canonical(c.get("model")) for c in calls):
            return set()
        return {canonical(c["model"]) for c in calls}
    if "segments" in report:
        segments = report.get("segments")
        synthesis = report.get("synthesis")
        if not isinstance(segments, list) or not isinstance(synthesis, dict):
            return set()
        outputs = [*(x.get("output") for x in segments if isinstance(x, dict)), synthesis.get("output")]
        if len(outputs) != len(segments) + 1 or not all(isinstance(x, dict) and canonical(x.get("_actual_model")) for x in outputs):
            return set()
        return {canonical(x["_actual_model"]) for x in outputs}
    output = report.get("output")
    if isinstance(output, dict):
        return {canonical(output.get("_actual_model"))}
    return {canonical(report.get("actual_model"))}

def different(first, second):
    a, b = actual_models(first), actual_models(second)
    return bool(len(a) == len(b) == 1 and "" not in a and "" not in b and a.isdisjoint(b))

def matches_pinned(first, second, binding):
    if not isinstance(binding, dict):
        return False
    primary = canonical(binding.get("primary_resolved_model"))
    verifier = canonical(binding.get("resolved_model"))
    return ((not primary or actual_models(first) == {primary}) and
            (not verifier or actual_models(second) == {verifier}))

def preserve_primary(item):
    """Keep the first assessment visible after a failed or interrupted second phase."""
    if item.audit_phase == "verification" and item.primary_report is not None:
        item.verification_report = item.report
        item.verification_status = item.status
        item.report = item.primary_report

def finish_phase(db, item, book_id):
    """Advance only a validated PASS; failed or incomplete evidence never becomes PASS."""
    if item.audit_phase == "primary" and item.status in ("PASS", "FAIL", "INCONCLUSIVE") and item.report:
        if not current(db, item.project_id, book_id, item.verification_binding, item.binding):
            item.status, item.error = "INCONCLUSIVE", "Настройки независимого аудитора изменились"
        else:
            item.primary_status = item.status
            item.primary_error = item.error
            item.primary_report, item.report = item.report, None
            item.audit_phase, item.status, item.due, item.lease = "verification", "queued", 0, 0
    elif item.audit_phase == "verification" and item.status not in ("queued", "running"):
        second = item.report
        second_status = item.status
        item.verification_status = second_status
        if second_status in ("PASS", "FAIL", "INCONCLUSIVE") and current(db, item.project_id, book_id, item.verification_binding, item.binding) and different(item.primary_report, second) and matches_pinned(item.primary_report, second, item.verification_binding):
            item.verification_report = {**second, "independent_review_method": BLIND_AUDIT_METHOD}
            item.audit_phase = "complete"
            item.status = ("FAIL" if "FAIL" in (item.primary_status, second_status) else
                           "PASS" if item.primary_status == second_status == "PASS" else "INCONCLUSIVE")
            item.error = item.error or item.primary_error
        else:
            if item.status == "PASS":
                item.status = "INCONCLUSIVE"
            item.error = item.error or "Независимая проверка не подтверждена"
            item.verification_report = second
        item.report = item.primary_report

def verified(db, item, book_id):
    def clean(report):
        return (isinstance(report, dict) and report.get("manifest_sha256") == item.manifest_sha256 and
                not report.get("problems") and not report.get("quality", {}).get("blockers"))
    return bool(isinstance(item.verification_binding, dict)
                and item.verification_binding.get("independent_review_method") == BLIND_AUDIT_METHOD
                and isinstance(item.verification_report, dict)
                and item.verification_report.get("independent_review_method") == BLIND_AUDIT_METHOD
                and item.audit_phase == "complete" and item.status == "PASS" and
                item.primary_status == "PASS" and item.verification_status == "PASS" and
                item.report and item.primary_report == item.report and item.verification_report and
                clean(item.primary_report) and clean(item.verification_report) and
                current(db, item.project_id, book_id, item.verification_binding, item.binding) and
                different(item.primary_report, item.verification_report) and
                matches_pinned(item.primary_report, item.verification_report, item.verification_binding))
