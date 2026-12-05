"""Frozen v3 response validation from revision ac06c1e; no provider calls."""

import hashlib
import json
import re


def encoded(payload):
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def result_rejection_v3(task, result, binding):
    """Return a fixed diagnostic code, never provider text or manuscript data."""
    if not isinstance(result, dict) or not isinstance(result.get('output'), dict):
        return 'result_missing'
    payload, output = (task.snapshot['payload'], result['output'])
    actual = result.get('actual_model')
    expected_hash = hashlib.sha256(encoded(payload).encode()).hexdigest()
    if result.get('transport') != 'provider':
        return 'transport_unverified'
    if result.get('provider') != binding['provider'] or result.get('model') != binding['model']:
        return 'route_mismatch'
    if not isinstance(actual, str) or not actual.strip():
        return 'actual_model_missing'
    if actual.casefold().removeprefix('models/') != (binding.get('resolved_model') or binding['model']).casefold().removeprefix('models/'):
        return 'actual_model_mismatch'
    response_id = result.get('response_id')
    header_id = result.get('provider_request_id')
    header_verified = binding['provider'] == 'gigachat' and result.get('identifier_source') == 'response_header' and isinstance(header_id, str) and re.fullmatch('[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', header_id)
    if not (isinstance(response_id, str) and re.fullmatch('[A-Za-z0-9._:-]{1,128}', response_id)) and (not header_verified):
        return 'response_id_missing'
    if result.get('source_hash') != expected_hash:
        return 'source_hash_mismatch'
    if type(output.get('anchor_version')) is not int or any((output.get(k) != payload[k] for k in ('anchor_id', 'anchor_version', 'fingerprint'))) or output.get('quote') != payload['anchor_quote']:
        return 'anchor_mismatch'
    if not isinstance(output.get('status'), str) or output['status'] not in {'PASS', 'FAIL', 'INCONCLUSIVE'} or (not isinstance(output.get('reason'), str)) or (not output['reason'].strip()):
        return 'verdict_incomplete'
    quotes = output.get('supporting_quotes')
    if not (isinstance(quotes, list) and quotes and all((isinstance(q, str) and q and (q in payload['supporting_quotes']) and (payload['scene_text'].count(q) == 1) for q in quotes)) and (len(quotes) == len(set(quotes)))):
        return 'supporting_quotes_invalid'
    assessments = output.get('field_assessments')
    if not isinstance(assessments, list) or any((not isinstance(item, dict) for item in assessments)) or any((not isinstance(item.get('field'), str) for item in assessments)) or (sorted((item['field'] for item in assessments)) != sorted(payload['fields'])):
        return 'field_coverage_invalid'
    for item in assessments:
        quote, reason = (item.get('quote'), item.get('reason'))
        if not isinstance(item.get('status'), str) or item['status'] not in {'PASS', 'FAIL', 'INCONCLUSIVE'}:
            return 'field_status_invalid'
        if not isinstance(reason, str) or not reason.strip():
            return 'field_reason_missing'
        if not isinstance(quote, str) or not quote or quote not in payload['supporting_quotes']:
            return 'field_quote_not_input'
        if payload['scene_text'].count(quote) != 1:
            return 'field_quote_ambiguous'
        if output['status'] == 'PASS' and item['status'] != 'PASS':
            return 'field_verdict_conflict'
    return None
