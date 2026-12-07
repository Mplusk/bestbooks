"""Explicit source-fragment selection without fuzzy matching."""
import copy
import hashlib
import re

MAX_CHARS = 12000
MAX_FRAGMENTS = 500
METHOD = "sentence-id-v1"


def fragments(text):
    if not isinstance(text, str) or len(text) > MAX_CHARS:
        return []
    result = []
    # Sentence or dialogue-line boundaries. Keep punctuation and whitespace
    # internal to a fragment exactly as in the source.
    for match in re.finditer(r"[^\n.!?…]+(?:[.!?…]+[»”\"']*|(?=\n|$))", text):
        value = match.group().strip()
        if value:
            result.append({"id": f"s{len(result) + 1}", "text": value})
    return result if len(result) <= MAX_FRAGMENTS else []


def resolve(text, original):
    """Resolve only an explicitly selected ID; leave all other quotes untouched."""
    if not isinstance(original, dict) or not isinstance(original.get("facts"), list):
        raise ValueError("Invalid extraction")
    lookup = {item["id"]: item["text"] for item in fragments(text)}
    effective = copy.deepcopy(original)
    for fact in effective["facts"]:
        if not isinstance(fact, dict):
            raise ValueError("Invalid fact")
        selected = fact.pop("source_quote_id", None)
        if selected is None:
            continue
        if not isinstance(selected, str) or selected not in lookup:
            raise ValueError("Invalid source quote selector")
        quote = lookup[selected]
        if not quote or text.count(quote) != 1:
            raise ValueError("Ambiguous source quote selector")
        # A scene_occurrence's value is defined as the same literal citation.
        # Never change an independently provided value.
        if fact.get("predicate") == "scene_occurrence" and fact.get("value") == fact.get("quote"):
            fact["value"] = quote
        fact["quote"] = quote
    return effective


def verify(text, step):
    """Old outputs remain valid; selected outputs require raw source evidence."""
    if step.get("quote_selection_method") is None:
        return "provider_output" not in step and step.get("extractor_input_version") != 2
    if step.get("quote_selection_method") != METHOD or step.get("extractor_input_version") != 2:
        return False
    try:
        return resolve(text, step["provider_output"]) == step["output"]
    except (ValueError, KeyError, TypeError):
        return False


def verify_input(run, step):
    """Bind selected fragment IDs to the exact payload sent on that run."""
    if step.get("extractor_input_version") != 2:
        return step.get("quote_selection_method") is None
    try:
        from .jobs import extractor_payload, extractor_quote_selection, extractor_retry_quotes
        configuration = run.routing.get("configuration", {})
        if not extractor_quote_selection(configuration):
            return False
        payload = extractor_payload(run.source, run.instructions, extractor_retry_quotes(configuration),
                                    quote_selection=True, basis_method=configuration.get('extraction_basis_method'))
        return step.get("source_hash") == hashlib.sha256(payload.encode()).hexdigest()
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
