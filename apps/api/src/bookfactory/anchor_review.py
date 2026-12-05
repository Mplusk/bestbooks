"""Coverage of prior accepted anchors, never semantic matching or canon updates."""


def assess(anchors, selected, text, independent_review):
    if not anchors:
        return [], []
    incomplete, issues = [], []
    if independent_review != "PASS":
        incomplete.append("anchor_review_independence")
    if not isinstance(anchors, list) or any(not isinstance(item, dict) for item in anchors):
        return [*incomplete, "anchor_review_evidence"], issues
    expected_ids = [item.get("anchor_id") for item in anchors]
    if any(not isinstance(i, str) or not i for i in expected_ids) or len(set(expected_ids)) != len(expected_ids):
        return [*incomplete, "anchor_review_evidence"], issues
    for role in ("continuity_reviewer", "style_reviewer"):
        rows = selected.get(role, {}).get("output", {}).get("anchor_assessments", [])
        if (not isinstance(rows, list) or any(not isinstance(row, dict) or not isinstance(row.get("anchor_id"), str) for row in rows)
            or sorted(row["anchor_id"] for row in rows) != sorted(expected_ids)):
            incomplete.append(role + "_anchor_coverage")
            continue
        for item in anchors:
            row = next(row for row in rows if row.get("anchor_id") == item.get("anchor_id"))
            redacted = item.get("redacted_fields") or []
            if redacted:
                # The reviewer cannot assess meaning omitted from the prompt.
                # Explicit disclosure describes the limit, it does not lift it.
                incomplete.append(role + "_anchor_redacted")
            if (type(row.get("anchor_version")) is not int
                or any(row.get(key) != item.get(key) for key in ("anchor_version", "fingerprint", "quote"))
                or not isinstance(row.get("reason"), str) or not row["reason"].strip()
                or not item.get("quote") or text.count(item["quote"]) != 1):
                incomplete.append(role + "_anchor_evidence")
            elif row.get("status") == "FAIL":
                issues.append({"category": "ANCHOR_REVIEW", "severity": "major", "quote": item["quote"],
                               "description": row["reason"], "anchor_id": item["anchor_id"], "role": role})
            elif redacted and row.get("disclosure_scope") != "redacted":
                # PASS над скрытым смыслом недопустим: рецензент обязан явно
                # подтвердить, что оценивал только переданные доказательства.
                incomplete.append(role + "_anchor_evidence")
            elif not redacted and row.get("disclosure_scope") == "redacted":
                incomplete.append(role + "_anchor_evidence")
            elif row.get("status") != "PASS":
                incomplete.append(role + "_anchor_review")
    return incomplete, issues
