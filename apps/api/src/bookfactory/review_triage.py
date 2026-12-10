"""Conservative, non-destructive grouping of a scene review's evidence."""

import json
from collections import Counter

METHOD = "triage-v1"

# These are safety categories, regardless of a model's chosen severity.
HARD_CATEGORIES = {
    "FORMAL_CANON", "FORMAL_RULE", "CANON", "CONTINUITY", "CONTRADICTION",
    "CHRONOLOGY", "TIMELINE", "MISSING_COVERAGE", "EXTRACTION_OMISSION",
    "STORY_EVENT", "OCCURRENCE_SCOPE", "ANCHOR_REVIEW", "PROTECTED_SPAN",
    "DECISION_ATOM_REVIEW", "DECISION_REVIEW", "FUTURE_IMPACT",
}
HARD_MARKERS = ("CANON", "CONTRADICT", "CONTINUITY", "CHRONOLOG", "TIMELINE", "TEMPORAL",
                "WORLD_STATE", "FACTUAL", "КАНОН", "ПРОТИВОРЕЧ", "ХРОНОЛОГ", "ВРЕМЕНН", "СОСТОЯНИЕ МИРА")
SOFT_STYLE_CATEGORIES = {
    "STYLE", "STYLISTIC", "STYLISTICS", "RHYTHM", "REPETITION",
    "CLARITY", "WORDING", "TONE", "PACING", "PUNCTUATION", "VOCABULARY", "CLICHES", "DIALOGUE",
    "СТИЛЬ", "СТИЛИСТИКА", "РИТМ", "ПОВТОР", "ПОВТОРЫ",
    "ЛЕКСИКА", "ТОН", "ТЕМП", "ПУНКТУАЦИЯ", "ЯСНОСТЬ", "КЛИШЕ", "ДИАЛОГ", "ФОРМУЛИРОВКА",
}


def build(issues, incomplete, blocked_facts, text):
    """Group immutable findings; never treat missing evidence as a warning."""
    hard, soft = [], []
    for issue in issues:
        item = {**issue, "source": "issue"}
        severity = str(issue.get("severity", "")).casefold()
        category = str(issue.get("category", "")).strip().upper()
        # Model categories are free text. A canonical/chronological conflict
        # described in the explanation must not be hidden by a generic label.
        explanation = " ".join(str(issue.get(key) or "") for key in ("message", "description", "suggestion")).upper()
        quote = issue.get("quote")
        start = text.find(quote) if isinstance(quote, str) and quote.strip() else -1
        invalid_quote = quote is not None and (start < 0 or text.find(quote, start + 1) >= 0)
        if invalid_quote:
            item["triage_reason"] = "invalid_quote"
        elif category in HARD_CATEGORIES or any(marker in category or marker in explanation for marker in HARD_MARKERS):
            item["triage_reason"] = "safety_category"
        elif severity not in {"minor", "info"}:
            item["triage_reason"] = "severity"
        elif not quote:
            item["triage_reason"] = "missing_quote"
        elif issue.get("reviewer_role") != "style_reviewer" or category not in SOFT_STYLE_CATEGORIES:
            item["triage_reason"] = "unverified_warning_type"
        else:
            soft.append(item)
            continue
        hard.append(item)
    hard.extend({"source": "missing_check", "code": code} for code in sorted(set(incomplete)))
    hard.extend({**fact, "source": "blocked_fact"} for fact in blocked_facts)
    return {"version": METHOD, "hard_blockers": hard, "soft_warnings": soft}


def status(stale, triage):
    """Never pass an unresolved hard blocker, even without a parallel not_run code."""
    if stale:
        return "STALE"
    if any(item.get("source") == "issue" for item in triage["hard_blockers"]):
        return "FAIL"
    if triage["hard_blockers"]:
        return "INCONCLUSIVE"
    return "PASS"


def verified_warnings(coverage, issues, text):
    """Rebuild the digest before acceptance; old reports without triage remain unchanged."""
    triage = coverage.get("triage")
    if triage is None:
        return []
    missing, blocked = coverage.get("not_run"), coverage.get("blocked_facts")
    if (not isinstance(triage, dict) or triage.get("version") != METHOD
        or not isinstance(issues, list) or not isinstance(missing, list) or not isinstance(blocked, list)):
        raise ValueError("Invalid triage evidence")
    expected = build(issues, missing, blocked, text)
    if triage != expected or expected["hard_blockers"]:
        raise ValueError("Unresolved or changed triage evidence")
    return expected["soft_warnings"]


def reviewer_issues_match(issues, selected, text):
    """Tie warning labels to the exact output of the selected reviewer stages."""
    if not isinstance(issues, list) or not isinstance(text, str):
        return False
    expected = []
    for role in ("continuity_reviewer", "style_reviewer"):
        step = selected.get(role)
        output = step.get("output") if isinstance(step, dict) else None
        findings = output.get("findings") if isinstance(output, dict) else None
        if not isinstance(findings, list) or any(not isinstance(f, dict) for f in findings):
            return False
        for finding in findings:
            quote = finding.get("quote", "")
            position = text.find(quote) if isinstance(quote, str) and quote else -1
            valid = position >= 0 and text.find(quote, position + 1) < 0
            expected.append({**finding, "evidence_status": "verified_quote" if valid else "INVALID_EVIDENCE",
                             "reviewer_role": role})
    actual = [issue for issue in issues if isinstance(issue, dict) and "reviewer_role" in issue]
    try:
        canonical = lambda obj: json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        return Counter(map(canonical, expected)) == Counter(map(canonical, actual))
    except (TypeError, ValueError):
        return False
