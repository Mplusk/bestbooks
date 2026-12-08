"""Versioned, scene-local evidence for independent extraction coverage.

This detects missing or unreviewed passages; it never creates facts, changes
canon, or asserts that a model can prove completeness.
"""

import hashlib
import json
import re

from .formal_predicates import FORMAL_PREDICATES

METHOD = "independent-scene-spans-v1"
MAX_SPAN_CHARS = 800
TARGET_SPAN_CHARS = 350
MAX_SPANS = 300

INSTRUCTION = (
    "Независимо проверь полноту извлечения по каждому элементу списка "
    "проверяемые_фрагменты. Используй весь текст сцены для контекста, "
    "но верни ровно одну extraction_span_assessments для каждого id. "
    "COVERED означает, что все важные события, состояния, знания, решения и "
    "причинные связи фрагмента присутствуют в извлечениях с подходящим типом; перечисли точные "
    "цитаты соответствующих извлечённых фактов в extracted_quotes. "
    "Записи scene_occurrence и unclassified не подтверждают сохранение значимого события. "
    "Предложение story_event можно включить в extracted_quotes для COVERED только если оно "
    "правильно и полно передаёт все значимые события фрагмента, с субъектом и точной цитатой; "
    "оно ещё не принято в канон и дополнительно проверяется независимо каждым рецензентом. "
    "Если важное событие названо бытовым действием или осталось unclassified, "
    "пометь MISSING и объясни точную ошибку и нужное исправление. "
    "NO_SIGNIFICANT_FACTS ставь только если фрагмент не содержит важных фактов; "
    "extracted_quotes и omissions тогда пустые. MISSING означает, что хотя бы "
    "один важный факт пропущен: перечисли его в omissions с непустыми quote, "
    "description и suggestion. quote каждого пропуска должна дословно и "
    "однозначно встречаться внутри указанного фрагмента. Если фрагмент содержит "
    "и учтённые, и пропущенные факты, используй MISSING, не скрывая пропуск. "
    "При неоднозначности или невозможности проверить ставь INCONCLUSIVE. "
    "Для каждого ответа укажи конкретную причину в reason. "
    "Не меняй исходное извлечение и не выдумывай факты или время."
)

REVIEW_ROUTING_GUIDANCE = (
    "\nВ findings записывай дефекты самой рукописи, включая противоречия текста канону. "
    "Если исправлять нужно только пропущенную или неверно классифицированную запись "
    "извлечения, пометь фрагмент MISSING и опиши исправление с дословной цитатой "
    "в его omissions. Такое исправление не требует менять прозу. "
    "Не дублируй ошибку извлечения в findings. Если в том же фрагменте есть "
    "самостоятельный дефект текста, сохрани его в findings с отдельным "
    "обоснованием и предложением правки."
)

_BOUNDARY = re.compile(r'''[.!?…]+[»”"')\]]*(?=\s|$)|[\r\n]+''')


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _manifest_hash(value):
    return _digest(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def spans(text):
    """Split into exact offsets, retaining every non-whitespace character."""
    if not isinstance(text, str):
        raise ValueError("Некорректный текст сцены")
    result = []

    def append(start, end):
        while start < end and text[start].isspace():
            start += 1
        while end > start and text[end - 1].isspace():
            end -= 1
        while start < end:
            limit = min(start + MAX_SPAN_CHARS, end)
            if limit < end:
                # Prefer a word boundary, but make progress on long unbroken text.
                split = max(text.rfind(" ", start + 1, limit), text.rfind("\t", start + 1, limit))
                if split > start:
                    limit = split
            while limit > start and text[limit - 1].isspace():
                limit -= 1
            if limit == start:
                limit = min(start + MAX_SPAN_CHARS, end)
            value = text[start:limit]
            previous = result[-1] if result else None
            gap = text[previous["end"]:start] if previous else ""
            if (previous and limit - previous["start"] <= TARGET_SPAN_CHARS
                and not re.search(r"\n\s*\n", gap)):
                previous["end"] = limit
                previous["text"] = text[previous["start"]:limit]
                previous["sha256"] = _digest(previous["text"])
            else:
                result.append({"id": f"S{len(result) + 1}", "start": start, "end": limit,
                               "sha256": _digest(value), "text": value})
            if len(result) > MAX_SPANS:
                raise ValueError("В сцене слишком много фрагментов для одной проверки")
            start = limit
            while start < end and text[start].isspace():
                start += 1

    start = 0
    for boundary in _BOUNDARY.finditer(text):
        append(start, boundary.end())
        start = boundary.end()
    append(start, len(text))
    return result


def manifest(text):
    return _manifest_hash({"method": METHOD, "spans": spans(text)})


def assess(text, extracted_facts, selected, expected_manifest, confirmed_story_events=()):
    """Return incomplete checks and quote-backed omissions from both reviewers.

    A covered span must cite an actual extracted quote within that span. A
    missing fact is evidence for review, never a new or accepted world fact.
    """
    chunks = spans(text)
    actual_manifest = _manifest_hash({"method": METHOD, "spans": chunks})
    incomplete, issues, summary = [], [], {}
    if not chunks or expected_manifest != actual_manifest:
        return ["extraction_span_manifest_invalid"], [], {}
    by_id = {chunk["id"]: chunk for chunk in chunks}
    extracted_quotes = {item.get("quote") for item in extracted_facts
                        if isinstance(item, dict) and isinstance(item.get("quote"), str)
                        and item.get("quote")}
    formal_quotes = {item["quote"] for item in extracted_facts
                     if isinstance(item, dict) and isinstance(item.get("quote"), str)
                     and item.get("quote") and isinstance(item.get("predicate"), str)
                     and item["predicate"].strip().casefold() not in {"scene_occurrence", "story_event", "unclassified"}
                     and (item.get("modality", "narrated_observation") != "narrated_observation"
                          or item["predicate"].strip().casefold() in FORMAL_PREDICATES)}
    # Callers may pass only citations whose two original model responses and
    # actor/revision binding they independently verified for this snapshot.
    formal_quotes.update(confirmed_story_events)

    def linked_to_chunk(quote, chunk, permitted):
        if not isinstance(quote, str) or not quote or quote not in permitted:
            return False
        start = text.find(quote)
        if start < 0 or text.find(quote, start + 1) >= 0:
            return False
        left, right = max(start, chunk["start"]), min(start + len(quote), chunk["end"])
        return left < right and bool(text[left:right].strip())
    for role in ("continuity_reviewer", "style_reviewer"):
        step = selected.get(role) or {}
        output = step.get("output") if isinstance(step, dict) else None
        rows = output.get("extraction_span_assessments") if isinstance(output, dict) else None
        key = role + "_extraction_span_coverage"
        if (step.get("extraction_span_method") != METHOD
            or step.get("extraction_span_manifest") != actual_manifest
            or not isinstance(rows, list)):
            incomplete.append(key)
            continue
        if len(rows) != len(chunks):
            incomplete.append(key)
        seen, statuses = set(), {}
        for row in rows:
            if not isinstance(row, dict):
                incomplete.append(key)
                continue
            sid = row.get("span_id")
            chunk = by_id.get(sid) if isinstance(sid, str) else None
            status, reason = row.get("status"), row.get("reason")
            links, omissions = row.get("extracted_quotes"), row.get("omissions")
            if not chunk:
                incomplete.append(key)
                continue
            if sid in seen:
                incomplete.append(key)
            seen.add(sid)
            # Preserve independently verifiable omissions even if the rest of
            # this row or the review is incomplete or internally inconsistent.
            if isinstance(omissions, list) and len(omissions) <= 100:
                for item in omissions:
                    if not isinstance(item, dict):
                        incomplete.append(key)
                        continue
                    quote, description, suggestion = (item.get(k) for k in ("quote", "description", "suggestion"))
                    if (not all(isinstance(v, str) and v.strip() and len(v) <= 4000
                                for v in (quote, description, suggestion))
                        or chunk["text"].count(quote) != 1):
                        incomplete.append(key)
                        continue
                    offset = chunk["start"] + chunk["text"].index(quote)
                    issues.append({"category": "EXTRACTION_OMISSION", "severity": "major",
                                   "description": description, "suggestion": suggestion,
                                   "quote": quote, "start_offset": offset, "end_offset": offset + len(quote),
                                   "quote_sha256": _digest(quote), "reviewer_role": role, "span_id": sid,
                                   "evidence_status": "verified_quote"})
            if (status not in {"COVERED", "NO_SIGNIFICANT_FACTS", "MISSING", "INCONCLUSIVE"}
                or not isinstance(reason, str) or not reason.strip() or len(reason) > 4000
                or not isinstance(links, list) or not isinstance(omissions, list)
                or len(links) > 100 or len(omissions) > 100):
                incomplete.append(key)
                continue
            statuses[sid] = status
            permitted = formal_quotes if status == "COVERED" else extracted_quotes
            if (any(not linked_to_chunk(q, chunk, permitted) for q in links)
                or len(set(links)) != len(links)
                or (status == "COVERED" and (not links or omissions))
                or (status == "NO_SIGNIFICANT_FACTS" and (links or omissions))
                or (status == "MISSING" and not omissions)
                or (status == "INCONCLUSIVE" and omissions)):
                incomplete.append(key)
            if status == "INCONCLUSIVE":
                incomplete.append(key)
        if seen != set(by_id):
            incomplete.append(key)
        summary[role] = statuses
    return sorted(set(incomplete)), issues, {"method": METHOD, "manifest": actual_manifest,
                                             "span_count": len(chunks), "reviewers": summary}
