"""Zero-token deterministic JSON repair, schema-aligned coercion, and verbatim quote snapping.

Applies proven Schema-Aligned Parsing (SAP / json-repair) techniques locally (<5ms, 0 LLM tokens)
so budget and non-strict models (DeepSeek json_object, Ollama Cloud, GigaChat) stop failing on
markdown fences, trailing commas, enum casing drift, null list fields, or quote newline drift —
while never fabricating quotes or weakening fail-closed validation.
"""

from __future__ import annotations

import json
import re
from typing import Any, Literal, Union, get_args, get_origin

from pydantic import BaseModel

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_TRAILING_COMMA_RE = re.compile(r",(\s*[}\]])")


def _extract_balanced_object(text: str) -> str:
    """Extract the first balanced top-level JSON object from prose-wrapped text."""
    start = text.find("{")
    if start < 0:
        return text
    depth = 0
    in_string = False
    escaped = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : idx + 1]
    return text[start:]


def _escape_raw_control_chars_in_strings(text: str) -> str:
    """Escape raw newlines/tabs/control chars inside JSON string literals."""
    out: list[str] = []
    in_string = False
    escaped = False
    for ch in text:
        if in_string:
            if escaped:
                out.append(ch)
                escaped = False
            elif ch == "\\":
                out.append(ch)
                escaped = True
            elif ch == '"':
                out.append(ch)
                in_string = False
            elif ch == "\n":
                out.append("\\n")
            elif ch == "\r":
                out.append("\\r")
            elif ch == "\t":
                out.append("\\t")
            elif ord(ch) < 0x20:
                out.append(f"\\u{ord(ch):04x}")
            else:
                out.append(ch)
        else:
            if ch == '"':
                in_string = True
            out.append(ch)
    return "".join(out)


def _strip_trailing_commas(text: str) -> str:
    """Remove trailing commas before '}' or ']' outside JSON string literals."""
    out: list[str] = []
    in_string = False
    escaped = False
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if ch == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _close_unclosed_delimiters(text: str) -> str:
    """Close truncated trailing brackets/braces/string if a response stopped right at the end."""
    stack: list[str] = []
    in_string = False
    escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == "{":
            stack.append("}")
        elif ch == "[":
            stack.append("]")
        elif ch in ("}", "]") and stack and stack[-1] == ch:
            stack.pop()
    if not in_string and not stack:
        return text
    repaired = text.rstrip()
    if in_string:
        if escaped:
            repaired = repaired[:-1]
        repaired += '"'
    repaired = _strip_trailing_commas(repaired).rstrip()
    if repaired.endswith(":"):
        repaired += "null"
    elif repaired.endswith(","):
        repaired = repaired[:-1]
    if stack:
        repaired += "".join(reversed(stack))
    return repaired


def repair_json_text(raw: str) -> str:
    """Best-effort deterministic JSON repair; returns already-valid JSON untouched."""
    if not isinstance(raw, str) or not raw.strip():
        return raw
    try:
        json.loads(raw)
        return raw
    except (ValueError, TypeError):
        pass

    candidate = raw.strip()
    if candidate.startswith("\ufeff"):
        candidate = candidate.lstrip("\ufeff").strip()

    fence_match = _FENCE_RE.search(candidate)
    if fence_match:
        candidate = fence_match.group(1).strip()

    candidate = _extract_balanced_object(candidate)
    candidate = _escape_raw_control_chars_in_strings(candidate)
    candidate = _strip_trailing_commas(candidate)

    try:
        json.loads(candidate)
        return candidate
    except (ValueError, TypeError):
        pass

    closed = _close_unclosed_delimiters(candidate)
    closed = _strip_trailing_commas(closed)
    try:
        json.loads(closed)
        return closed
    except (ValueError, TypeError):
        return candidate


def _unwrap_optional(annotation: Any) -> tuple[Any, bool]:
    origin = get_origin(annotation)
    if origin is Union or str(origin) == "types.UnionType":
        args = [a for a in get_args(annotation) if a is not type(None)]
        allows_none = len(args) < len(get_args(annotation))
        if len(args) == 1:
            return args[0], allows_none
    return annotation, False


def _coerce_value(value: Any, annotation: Any) -> Any:
    inner, allows_none = _unwrap_optional(annotation)
    if value is None:
        if not allows_none and get_origin(inner) is list:
            return []
        return None

    origin = get_origin(inner)
    if origin is Literal:
        allowed = get_args(inner)
        if value in allowed:
            return value
        if isinstance(value, str):
            stripped = value.strip()
            if stripped in allowed:
                return stripped
            folded = stripped.casefold()
            for opt in allowed:
                if isinstance(opt, str) and opt.casefold() == folded:
                    return opt
        return value

    if origin is list:
        elem_args = get_args(inner)
        elem_type = elem_args[0] if elem_args else Any
        if isinstance(value, list):
            return [_coerce_value(item, elem_type) for item in value]
        return value

    if isinstance(inner, type) and issubclass(inner, BaseModel):
        if isinstance(value, dict):
            return normalize_for_model(value, inner)
        return value

    if inner is str and isinstance(value, str):
        return value

    return value


def normalize_for_model(data: Any, cls: type[BaseModel]) -> Any:
    """Schema-aligned normalization before strict Pydantic validation.

    Fixes enum casing, coerces null->[] for non-optional lists, and drops harmless
    extraneous keys when the model forbids extra keys, without fabricating missing
    required fields.
    """
    if not isinstance(data, dict):
        return data
    fields = cls.model_fields
    forbid_extra = cls.model_config.get("extra") == "forbid"
    cleaned: dict[str, Any] = {}
    for key, val in data.items():
        if key in fields:
            cleaned[key] = _coerce_value(val, fields[key].annotation)
        elif not forbid_extra:
            cleaned[key] = val
    return cleaned


def parse_and_validate(raw: str, cls: type[BaseModel]) -> dict[str, Any]:
    """Validate raw JSON text against cls, applying zero-token repair only on failure."""
    try:
        return cls.model_validate_json(raw).model_dump()
    except Exception:
        repaired = repair_json_text(raw)
        loaded = json.loads(repaired)
        normalized = normalize_for_model(loaded, cls)
        return cls.model_validate(normalized).model_dump()


# --- Verbatim quote snapping (0 tokens, 100% fail-closed on ambiguity) ---

_QUOTE_CHARS = str.maketrans({
    "«": '"',
    "»": '"',
    "„": '"',
    "“": '"',
    "”": '"',
    "’": "'",
    "‘": "'",
    "—": "-",
    "–": "-",
    "−": "-",
    "ё": "е",
    "Ё": "Е",
})


def _normalize_with_map(text: str) -> tuple[str, list[int]]:
    """Normalize whitespace/typography while tracking each output char's original index."""
    chars: list[str] = []
    positions: list[int] = []
    prev_space = False
    for idx, ch in enumerate(text):
        if ch.isspace():
            if chars and not prev_space:
                chars.append(" ")
                positions.append(idx)
                prev_space = True
            continue
        prev_space = False
        chars.append(ch.translate(_QUOTE_CHARS).casefold())
        positions.append(idx)
    if chars and chars[-1] == " ":
        chars.pop()
        positions.pop()
    return "".join(chars), positions


def snap_verbatim_quote(quote: str, text: str) -> str:
    """Snap a minor whitespace/newline/typography-drifted quote to its unique verbatim slice.

    Returns the original quote unchanged if it already matches uniquely, or if normalized
    matching finds 0 or >1 occurrences (staying fail-closed on ambiguity).
    """
    if not isinstance(quote, str) or not quote.strip() or not isinstance(text, str) or not text:
        return quote
    if text.count(quote) == 1:
        return quote
    stripped = quote.strip()
    if stripped and text.count(stripped) == 1:
        return stripped
    # Strip outer decorative quotes if the model wrapped a quote in «...» or "..."
    for left, right in (('«', '»'), ('"', '"'), ('“', '”')):
        if len(stripped) >= 4 and stripped.startswith(left) and stripped.endswith(right):
            inner = stripped[1:-1].strip()
            if inner and text.count(inner) == 1:
                return inner

    norm_quote, _ = _normalize_with_map(stripped)
    if len(norm_quote) < 6:
        return quote
    norm_text, pos_map = _normalize_with_map(text)
    first = norm_text.find(norm_quote)
    if first < 0:
        return quote
    if norm_text.find(norm_quote, first + 1) >= 0:
        return quote  # Ambiguous: stay fail-closed.
    start_orig = pos_map[first]
    end_orig = pos_map[first + len(norm_quote) - 1] + 1
    snapped = text[start_orig:end_orig]
    if text.count(snapped) == 1:
        return snapped
    return quote


def snap_output_quotes(output: Any, text: str) -> Any:
    """Snap quote fields inside structured model outputs to exact unique slices of text."""
    if not isinstance(output, dict) or not isinstance(text, str) or not text:
        return output

    def _snap_list(items: Any, field: str = "quote") -> None:
        if not isinstance(items, list):
            return
        for item in items:
            if isinstance(item, dict) and isinstance(item.get(field), str) and item[field]:
                snapped = snap_verbatim_quote(item[field], text)
                if snapped != item[field]:
                    # Keep scene_occurrence value/quote parity intact.
                    if item.get("predicate") == "scene_occurrence" and item.get("value") == item[field]:
                        item["value"] = snapped
                    item[field] = snapped

    for list_key in (
        "findings",
        "facts",
        "coverage",
        "span_assessments",
        "state_assessments",
        "effective_fact_assessments",
    ):
        _snap_list(output.get(list_key), "quote")

    plan = output.get("plan_compliance")
    if isinstance(plan, dict) and isinstance(plan.get("quote"), str) and plan["quote"]:
        plan["quote"] = snap_verbatim_quote(plan["quote"], text)

    return output
