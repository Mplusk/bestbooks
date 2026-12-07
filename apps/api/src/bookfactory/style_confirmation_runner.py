"""One independent style-adjudication delivery with mandatory durable callbacks.

This runner alone is not a worker or evidence store. The flag remains off;
its callers must persist every callback transactionally and never replay an
unknown delivery. No return value grants automatic acceptance.
"""
import copy
import hashlib
import json
import os
from . import jobs, literature, style_confirmation_contract as contract

ENABLED=os.getenv('BOOKFACTORY_STYLE_CONFIRMATION_ENABLED','false').strip().casefold()=='true'
ROLE='style_confirmation'
ALLOWED={'openai','deepseek','gigachat','ollama'}


def _name(value):
    return value.strip().casefold().removeprefix('models/').partition(':')[0] if isinstance(value,str) else ''


def _identity_names(row):
    return {_name(row.get(k)) for k in ('model','actual_model','resolved_model')} - {''}


def plan_for(snapshot, binding, producer_steps, *, request_builder_sha256=None):
    if (not isinstance(snapshot,dict) or snapshot.get('method') not in {contract.METHOD,contract.PROVISIONAL_METHOD}
        or not isinstance(binding,dict) or binding.get('provider') not in ALLOWED
        or not binding.get('model') or not binding.get('resolved_model') or not binding.get('family')
        or binding.get('fallbacks') or not isinstance(producer_steps,list) or not producer_steps):
        raise ValueError('Invalid style verification route or source')
    names=_identity_names(binding)
    reviews=[s for s in producer_steps if isinstance(s,dict) and s.get('role')=='style_reviewer']
    if (len(reviews)!=1 or literature.manifest_hash(reviews[0])!=snapshot.get('style_step_hash')
        or not any(isinstance(s,dict) and s.get('role') in {'writer','editor','extractor'} for s in producer_steps)):
        raise ValueError('Producer and exact style review are required')
    if not names or any(not isinstance(s,dict) or (s.get('status')!='succeeded' and not (
                        snapshot.get('method')==contract.PROVISIONAL_METHOD and s.get('role')=='style_reviewer'
                        and s.get('status')=='provisional'))
                        or s.get('role') not in {'writer','editor','extractor','style_reviewer'}
                        or not s.get('provider') or not _name(s.get('actual_model'))
                        or not _identity_names(s).isdisjoint(names) for s in producer_steps):
        raise ValueError('Verifier is not proven independent of every producer')
    payload=contract.request_payload(snapshot)
    schema=jobs.strict_schema(contract.Confirmation)
    sha=lambda s:hashlib.sha256(s.encode('utf-8')).hexdigest()
    if request_builder_sha256 is None:
        from .stage_checkpoints import review_request_contract_hash
        request_builder_sha256=review_request_contract_hash()
    if (not isinstance(request_builder_sha256,str) or len(request_builder_sha256)!=64
        or any(c not in '0123456789abcdef' for c in request_builder_sha256)):
        raise ValueError('Invalid request builder fingerprint')
    return {'method':'style-confirmation-plan-v1','source_manifest_hash':literature.manifest_hash(snapshot),
            'route':copy.deepcopy(binding),'producer_steps_hash':literature.manifest_hash(producer_steps),
            'source_hash':sha(payload),'prompt_sha256':sha(contract.PROMPT),
            'schema_sha256':sha(json.dumps(schema,sort_keys=True)),
            'request_builder_sha256':request_builder_sha256}


def run(snapshot,binding,connection,producer_steps,config,*,current,reserve,prepare,dispatch,capture_wire,capture_raw,finish):
    if not ENABLED:
        raise ValueError('Style confirmation is disabled')
    callbacks=(current,reserve,prepare,dispatch,capture_wire,capture_raw,finish)
    if not all(callable(cb) for cb in callbacks): raise ValueError('Durable callbacks are required')
    plan=plan_for(snapshot,binding,producer_steps)
    if getattr(connection,'provider',None)!=binding['provider'] or current(copy.deepcopy(plan)) is not True:
        raise ValueError('Style source or route is stale')
    if reserve(copy.deepcopy(plan)) is not True: raise ValueError('Delivery was not reserved')
    def checked(cb,*args):
        if cb(copy.deepcopy(plan),*args) is not True: raise ValueError('Durable confirmation evidence failed')
        return True
    def request(cb,payload,prompt,schema):
        sha=lambda s:hashlib.sha256(s.encode('utf-8')).hexdigest()
        if (sha(payload)!=plan['source_hash'] or sha(prompt)!=plan['prompt_sha256']
            or sha(json.dumps(schema,sort_keys=True))!=plan['schema_sha256']):
            raise ValueError('Prepared request differs from the frozen plan')
        return checked(cb,payload,prompt,schema)
    prepared=(lambda payload,prompt,schema:request(prepare,payload,prompt,schema),
              lambda payload,prompt,schema:request(dispatch,payload,prompt,schema))
    seen={'wire':None,'raw':None}
    def wire(value):
        from .semantic_raw_receipt import verify_wire
        if seen['wire'] is not None: raise ValueError('Repeated wire delivery')
        verify_wire(value,literature.manifest_hash(value),plan)
        if value.get('request_builder_sha256')!=plan['request_builder_sha256']:
            raise ValueError('Request builder changed')
        checked(capture_wire,value)
        seen['wire']=copy.deepcopy(value)
        if value.get('within_limit') is not True: raise ValueError('Request exceeds its input limit')
        return True
    def raw(value):
        if seen['wire'] is None or seen['raw'] is not None or not isinstance(value,dict):
            raise ValueError('Raw response has no unique durable delivery')
        if (value.get('role')!=ROLE or value.get('provider')!=binding['provider']
            or value.get('model')!=binding['model'] or value.get('transport') not in {'test','provider'}
            or _name(value.get('actual_model'))!=_name(binding['resolved_model'])
            or not isinstance(value.get('raw_response'),str)
            or any(value.get(k)!=plan[k] for k in ('source_hash','prompt_sha256','schema_sha256'))):
            raise ValueError('Raw response differs from the request')
        from .semantic_raw_receipt import MAX_RAW_RESPONSE_BYTES
        if len(value['raw_response'].encode('utf-8'))>MAX_RAW_RESPONSE_BYTES:
            raise ValueError('Raw response exceeds the limit')
        checked(capture_raw,value)
        seen['raw']=copy.deepcopy(value)
        return True
    token=jobs._review_request_prepared.set(prepared)
    try:
        try:
            with jobs.semantic_raw_response_scope(raw,wire):
                record=jobs.call(copy.deepcopy(binding),connection,ROLE,copy.deepcopy(snapshot),'',[],copy.deepcopy(config))
        except Exception as exc:
            if seen['wire'] is not None and seen['raw'] is None:
                from .adapters import ProviderError
                raise ProviderError('unknown_remote_outcome') from exc
            raise
    finally:
        jobs._review_request_prepared.reset(token)
    if current(copy.deepcopy(plan)) is not True: raise ValueError('Style source changed after delivery')
    if (not isinstance(record,dict) or record.get('role')!=ROLE or record.get('status')!='succeeded'
        or record.get('provider')!=binding['provider'] or record.get('model')!=binding['model']
        or _name(record.get('actual_model'))!=_name(binding['resolved_model'])
        or seen['wire'] is None or seen['raw'] is None
        or any(record.get(k)!=plan[k] for k in ('source_hash','prompt_sha256','schema_sha256'))
        or any(record.get(k)!=seen['raw'].get(k) for k in ('provider','model','actual_model','response_id','transport'))
        or record.get('output')!=contract.Confirmation.model_validate_json(seen['raw']['raw_response']).model_dump()):
        raise ValueError('Response identity or request does not match the frozen plan')
    assessment=contract.assess(snapshot,record.get('output'))
    if finish(copy.deepcopy(plan),copy.deepcopy(record),assessment) is not True:
        raise ValueError('Confirmation result was not preserved')
    return {'assessment':assessment,'transport':record.get('transport'),'can_accept':False}
