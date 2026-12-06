"""Conservative, local cues for a reviewer; not a semantic equivalence test."""

import re

METHOD = "semantic-signals-v1"
MAX_CHARACTERS = 200_000
MAX_EVIDENCE = 12

# These patterns deliberately report observations rather than conclusions.
# In Russian a missing particle, a character's perspective, or a complex verb
# can change meaning without matching any of these patterns.
PATTERNS = {
    "negation": r"\b(?:не|ни|нет|нельзя|никогда|никто|ничто|невозможно)\b",
    "intention": r"\b(?:решил\w*|решила\w*|собирал\w*|намерева\w*|планирова\w*|хотел\w*|подума\w*|задума\w*)\b",
    "knowledge": r"\b(?:зна(?:л|ла|ли|ет|ю|ешь)\w*|узна\w*|поня\w*|помн\w*|вспомн\w*|предполага\w*|думал\w*|казал\w*)\b",
    "time": r"\b(?:сегодня|вчера|завтра|утром|вечером|ночью|днём|сначала|потом|раньше|позже|вскоре|внезапно)\b",
    "number": r"\b\d+(?:[.,:]\d+)*\b|\b(?:один|одна|два|две|три|четыре|пять|шесть|семь|восемь|девять|десять)\b",
    "dialogue": r"[«»„“\"]|(?m:^\s*—)",
}
_compiled = {key: re.compile(value, re.IGNORECASE | re.UNICODE) for key, value in PATTERNS.items()}


def _find(pattern, text):
    found = []
    count = 0
    signatures = set()
    for match in pattern.finditer(text[:MAX_CHARACTERS]):
        count += 1
        signatures.add(match.group().casefold())
        if len(found) < MAX_EVIDENCE:
            found.append({"start": match.start(), "end": match.end(), "quote": match.group()})
    return count, signatures, found


def analyze(before, after):
    """Return bounded, exact quotations. Never certify unchanged meaning."""
    if not isinstance(before, str) or not isinstance(after, str):
        raise ValueError("Expected revision text")
    results = []
    for kind, pattern in _compiled.items():
        old_count, old_forms, old_quotes = _find(pattern, before)
        new_count, new_forms, new_quotes = _find(pattern, after)
        results.append({"kind": kind,
                        "observation": "changed" if (old_count, old_forms) != (new_count, new_forms) else "not_observed",
                        "before_count": old_count, "after_count": new_count,
                        "before_evidence": old_quotes, "after_evidence": new_quotes})
    return {"method": METHOD, "status": "needs_review", "signals": results,
            "complete_scan": len(before) <= MAX_CHARACTERS and len(after) <= MAX_CHARACTERS,
            "can_reuse_checks": False,
            "limitations": ["Это поиск языковых сигналов, а не проверка смысла или фактов.",
                            "Отсутствие сигнала не доказывает неизменность сюжета, намерений или знаний.",
                            "Проверки нельзя переносить на основании этих сигналов."]}
