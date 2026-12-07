"""Structural replay of confirmation evidence; never creates live authority.

The caller must source rows from an immutable, project-scoped journal and
recheck the live Run, profile and source under the database fence. A checksum
alone is not proof of provider delivery, and test transport cannot qualify.
"""
from . import literature, style_confirmation_contract as contract, style_confirmation_runner as runner
from .semantic_raw_receipt import MAX_RAW_RESPONSE_BYTES, verify_wire


def _row(value,kind):
    if (not isinstance(value,dict) or set(value)!={'kind','data','data_hash'} or value.get('kind')!=kind
        or not isinstance(value.get('data'),dict) or literature.manifest_hash(value['data'])!=value.get('data_hash')):
        raise ValueError('Missing or damaged confirmation evidence')
    return value['data']


def verify_raw(raw,plan):
    binding=plan['route']
    fields={'role','provider','model','actual_model','response_id','transport','raw_response',
            'source_hash','prompt_sha256','schema_sha256'}
    if (set(raw)!=fields or raw.get('role')!=runner.ROLE or raw.get('provider')!=binding.get('provider')
        or raw.get('model')!=binding.get('model') or raw.get('transport') not in {'test','provider'}
        or runner._name(raw.get('actual_model'))!=runner._name(binding.get('resolved_model'))
        or not isinstance(raw.get('raw_response'),str) or len(raw['raw_response'].encode('utf-8'))>MAX_RAW_RESPONSE_BYTES
        or any(raw.get(k)!=plan.get(k) for k in ('source_hash','prompt_sha256','schema_sha256'))):
        raise ValueError('Confirmation response does not match the plan')
    return True


def verify(snapshot,producer_steps,plan_row,dispatch_row,wire_row,raw_row,record):
    plan=_row(plan_row,'plan')
    binding=plan.get('route')
    if plan!=runner.plan_for(snapshot,binding,producer_steps,request_builder_sha256=plan.get('request_builder_sha256')):
        raise ValueError('Frozen confirmation plan changed')
    expected={'method':'style-confirmation-dispatch-v1','plan_hash':plan_row['data_hash'],
              'source_hash':plan['source_hash'],'prompt_sha256':plan['prompt_sha256'],
              'schema_sha256':plan['schema_sha256']}
    if _row(dispatch_row,'dispatch')!=expected:
        raise ValueError('Confirmation dispatch does not match the plan')
    wire=_row(wire_row,'wire')
    verify_wire(wire,wire_row['data_hash'],plan)
    if wire.get('request_builder_sha256')!=plan['request_builder_sha256'] or wire.get('within_limit') is not True:
        raise ValueError('Confirmation wire does not match the builder')
    raw=_row(raw_row,'raw')
    verify_raw(raw,plan)
    parsed=contract.Confirmation.model_validate_json(raw['raw_response']).model_dump()
    if (not isinstance(record,dict) or record.get('status')!='succeeded' or record.get('role')!=runner.ROLE
        or any(record.get(k)!=raw.get(k) for k in ('provider','model','actual_model','response_id','transport'))
        or any(record.get(k)!=plan.get(k) for k in ('source_hash','prompt_sha256','schema_sha256'))
        or record.get('output')!=parsed):
        raise ValueError('Parsed confirmation does not match the raw response')
    return {'assessment':contract.assess(snapshot,parsed),'transport':raw['transport'],
            'can_accept':False,'provenance':'unverified-journal'}
