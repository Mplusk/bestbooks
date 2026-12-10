"""Validate untrusted response receipts without authorising their contents."""

import re
import json
from . import literature, lqe_regression

MAX_RAW_RESPONSE_BYTES = 1024 * 1024


def input_budget(binding, cap, output_limit, context_limit, wire_system, wire_payload, schema):
    """Estimate provider input after adaptation; not an exact token count."""
    schema_text=json.dumps(schema or {},ensure_ascii=False,sort_keys=True)
    # ChatCompletions adapters embed the schema directly into wire_system via
    # schema_instruction(schema); avoid double-counting those bytes.
    schema_embedded=bool(schema) and (
        json.dumps(schema,ensure_ascii=False) in wire_system
        or schema_text in wire_system
    )
    schema_bytes=0 if schema_embedded else len(schema_text.encode('utf-8'))
    bound=(len(wire_system.encode('utf-8'))+len(wire_payload.encode('utf-8'))
           +schema_bytes+4096)
    # generation_limits already reserves output for an explicit shared window.
    # An input limit may be separate; unknown shared-window semantics must be
    # recorded as a limitation, not guessed from the independent input cap.
    effective=cap
    return {'input_bound_bytes':bound,'reserved_output_tokens':output_limit,
            'effective_input_cap':effective,'within_limit':effective>0 and bound<=effective*0.9,
            'shared_window_state':'known' if binding.get('shared_window') else 'unknown'}


def requires_receipt(record):
    """Real provider responses always need a durable raw receipt."""
    return isinstance(record,dict) and record.get('transport') == 'provider'


def verify_wire(wire, checksum, plan):
    fields={'method','adapter','provider','requested_model','family','system_sha256','payload_sha256','schema_sha256','options_sha256',
            'internal_prompt_sha256','request_builder_sha256','input_bound_bytes',
            'reserved_output_tokens','effective_input_cap','within_limit','shared_window_state'}
    if (not isinstance(wire,dict) or set(wire)!=fields or not isinstance(plan,dict)
        or wire.get('method')!='semantic-provider-input-v1' or literature.manifest_hash(wire)!=checksum):
        raise ValueError('Повреждён снимок запроса')
    expected_adapter={'ollama':'chat_completions','deepseek':'chat_completions',
                      'gigachat':'gigachat','openai':'openai_responses'}
    route=plan.get('route')
    if (not isinstance(route,dict) or wire['adapter']!=expected_adapter.get(route.get('provider'))
        or wire['provider']!=route.get('provider') or wire['requested_model']!=route.get('model')
        or wire['family']!=route.get('family')
        or wire['payload_sha256']!=plan.get('source_hash') or wire['schema_sha256']!=plan.get('schema_sha256')
        or wire['internal_prompt_sha256']!=plan.get('prompt_sha256')):
        raise ValueError('Снимок запроса не соответствует назначению')
    for key in ('system_sha256','payload_sha256','internal_prompt_sha256','request_builder_sha256','options_sha256'):
        if not isinstance(wire.get(key),str) or not re.fullmatch('[0-9a-f]{64}',wire[key]):
            raise ValueError('Повреждён отпечаток запроса')
    if wire['schema_sha256'] is not None and (not isinstance(wire['schema_sha256'],str)
                                               or not re.fullmatch('[0-9a-f]{64}',wire['schema_sha256'])):
        raise ValueError('Повреждён отпечаток схемы')
    if (type(wire['input_bound_bytes']) is not int or wire['input_bound_bytes']<0
        or type(wire['reserved_output_tokens']) is not int or wire['reserved_output_tokens']<0
        or type(wire['effective_input_cap']) is not int or type(wire['within_limit']) is not bool
        or wire['shared_window_state'] not in {'known','unknown'}
        or (wire['shared_window_state']=='known')!=bool(route.get('shared_window'))
        or wire['within_limit']!=(wire['effective_input_cap']>0 and wire['input_bound_bytes']<=wire['effective_input_cap']*0.9)):
        raise ValueError('Повреждена оценка контекста')


def verify(raw, checksum, plan, record=None):
    fields = {'role','provider','model','actual_model','response_id','transport','raw_response',
              'source_hash','prompt_sha256','schema_sha256'}
    if (not isinstance(raw,dict) or set(raw)!=fields or not isinstance(plan,dict)
        or literature.manifest_hash(raw)!=checksum or not isinstance(raw['raw_response'],str)
        or raw['role']!='regression_previous' or raw['transport'] not in {'provider','test'}):
        raise ValueError('Повреждён исходный ответ')
    try:
        if len(raw['raw_response'].encode('utf-8')) > MAX_RAW_RESPONSE_BYTES:
            raise ValueError('Ответ превышает допустимый размер')
    except UnicodeError as exc:
        raise ValueError('Ответ имеет недопустимую кодировку') from exc
    route=plan.get('route')
    if (not isinstance(route,dict) or raw['provider']!=route.get('provider') or raw['model']!=route.get('model')
        or any(raw.get(k)!=plan.get(k) for k in ('source_hash','prompt_sha256','schema_sha256'))):
        raise ValueError('Ответ не соответствует исходному запросу')
    if record is not None:
        try:
            if plan.get('method')=='semantic-fact-advisory-v1':
                from .semantic_fact_review import ReviewOutput
                parsed=ReviewOutput.model_validate_json(raw['raw_response']).model_dump()
            else:
                parsed=lqe_regression.PairReview.model_validate_json(raw['raw_response']).model_dump()
        except (ValueError,TypeError) as exc:
            raise ValueError('Ответ нельзя разобрать') from exc
        if (not isinstance(record,dict) or record.get('output')!=parsed
            or any(record.get(k)!=raw.get(k) for k in ('role','provider','model','actual_model','response_id','transport'))):
            raise ValueError('Результат не соответствует исходному ответу')
