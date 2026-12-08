"""Two independent advisory comparisons used by the private task worker.

Integrators must implement the callbacks transactionally. In particular,
`prepare` must durably reserve a single delivery before returning; a crash or
unknown network outcome must not permit an automatic repeat. `current` must
compare database scope, revisions, head and all relevant source context.
No result produced here grants authority to reuse a check or modify canon.
"""

import copy
import hashlib
import json
from types import SimpleNamespace

from . import jobs, literature, lqe_regression
from .lqe_profiles import policy_instructions

ROLE = "regression_previous"
ALLOWED_PROVIDERS = frozenset({"openai", "deepseek", "gigachat", "ollama"})


def _sha(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _manifest(source, config):
    # Hash the internal prompt before provider adapter transformations. It is
    # not a hash of the network system message; the separate wire receipt
    # records the provider input after schema instructions are added.
    payload = json.dumps({k: v for k, v in source.items() if k != "accepted_scene_anchor_evidence"}, ensure_ascii=False)
    prompts = config.get("prompts", {})
    prompt = prompts.get("base_instruction", jobs.EDITORIAL_INSTRUCTION)
    prompt += prompts.get("base_templates", jobs.PROMPTS).get(ROLE, jobs.PROMPTS[ROLE])
    prompt += "\n" + prompts.get("values", {}).get("regression_reviewer", "")
    prompt += policy_instructions(ROLE, config)
    schema = config.get("output_schemas", {}).get("PairReview") or jobs.strict_schema(lqe_regression.PairReview)
    return {"source_hash": _sha(payload), "prompt_sha256": _sha(prompt),
            "schema_sha256": _sha(json.dumps(schema, sort_keys=True))}


class Stale(ValueError):
    """The frozen source or authorisation changed; received output stays inert."""


def evaluate_text_comparison(before, after, label, output):
    """Keep uncertainty only after the manual text review passed evidence validation."""
    assessment = lqe_regression.evaluate_pair(before, after, [], label, output, require_fix=False)
    if assessment.get("status") in {"PASS", "FAIL"}:
        return assessment
    # A rejected schema, an invalid quote, or duplicate dimensions return
    # reasons without the validated review and scores. Stop before reviewer two.
    if (assessment.get("status") != "INCONCLUSIVE" or assessment.get("candidate_label") != label
        or not all(isinstance(assessment.get(key), dict) for key in ("review", "reference_score", "candidate_score"))):
        raise ValueError("Unverified quotations or incomplete comparison")
    return assessment


def run(before, after, scope, context, reviewers, *, current, prepare, capture, finish, config=None, capture_raw=None, capture_wire=None, blind_label=None, source_guard_version=None):
    """Evaluate exact revisions; use only with a transactional caller.

    `reviewers` consists of (frozen_binding, connection) pairs. All callbacks
    are mandatory and fail closed by raising or returning False. Callback data
    includes private source material and must not be logged or sent elsewhere.
    """
    from .semantic_diff_evidence import build_source

    if not all(callable(cb) for cb in (current, prepare, capture, finish)):
        raise ValueError("Transactional callbacks required")
    source = build_source(scope["project_id"], scope["scene_id"], scope.get("branch_id"),
                          before, after, scope["head_revision_id"], context)
    if blind_label is not None:
        if blind_label not in {'A','B'}:
            raise ValueError('Invalid blind orientation')
        source['blind_label']=blind_label
    if source_guard_version is not None:
        if source_guard_version != 'semantic-source-guard-v1':
            raise ValueError('Unknown semantic source guard')
        source['source_guard_version']=source_guard_version
    candidate_label=blind_label or 'B'
    if not isinstance(reviewers, (list, tuple)) or len(reviewers) != 2:
        raise ValueError("Two reviewers required")
    config = copy.deepcopy(config or {})
    routes = []
    for pair in reviewers:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueError("Invalid reviewer")
        binding, connection = pair
        if (not isinstance(binding, dict) or binding.get("provider") not in ALLOWED_PROVIDERS
            or getattr(connection, "provider", None) != binding.get("provider")
            or not binding.get("model") or not binding.get("family") or binding.get("fallbacks")):
            raise ValueError("Invalid or forbidden reviewer route")
        routes.append((copy.deepcopy(binding), connection))
    from .lqe_independent import model_name
    route_names = [{model_name(route.get(k)) for k in ("model", "resolved_model")} - {""} for route, _ in routes]
    if jobs.known_identity_overlap(routes[0][0], routes[1][0]) or route_names[0] & route_names[1]:
        raise ValueError("Reviewer routes must be independent")
    # Do not silently disclose unrelated context to providers. The caller must
    # explicitly add the approved, neutral subset to the frozen source.
    model_context = context.get("semantic_model_context", {})
    if not isinstance(model_context, dict):
        raise ValueError("Invalid approved model context")
    # A and B have neutral labels; later output still refers to these pinned texts.
    pair_source = lqe_regression.blind_pair(before.text, after.text, [], copy.deepcopy(model_context), candidate_label)
    request_hashes = _manifest(pair_source, config)
    snapshot_hash = literature.manifest_hash(source)
    evidence = []
    for index, (binding, connection) in enumerate(routes):
        if current(source) is not True:
            raise Stale("Input is stale")
        plan = {"index": index, "source_manifest_hash": snapshot_hash, **request_hashes,
                "route": binding, "method": "semantic-pair-advisory-v1"}
        if prepare(copy.deepcopy(plan)) is not True:
            raise ValueError("Attempt not durably reserved")
        # Exceptions/unknown remote outcomes leave the reservation unfinished.
        # The real adapter persists its unparsed response before schema parsing.
        # Synthetic tests which replace jobs.call may omit this optional hook.
        callback = (lambda raw: capture_raw(copy.deepcopy(plan), raw)) if capture_raw is not None else None
        wire_callback = (lambda wire: capture_wire(copy.deepcopy(plan), wire)) if capture_wire is not None else None
        with jobs.semantic_raw_response_scope(callback, wire_callback):
            record = jobs.call(binding, connection, ROLE, copy.deepcopy(pair_source), "", [], config)
        # Preserve the returned bytes before deciding whether the source is
        # still current. This record remains untrusted and cannot grant reuse.
        if not isinstance(record,dict) or capture(copy.deepcopy(plan),copy.deepcopy(record)) is not True:
            raise ValueError("Received response could not be preserved")
        if current(source) is not True:
            raise Stale("Input changed during call")
        if (not isinstance(record, dict) or any(record.get(k) != v for k, v in request_hashes.items())
            or record.get("role") != ROLE or record.get("provider") != binding["provider"]
            or record.get("model") != binding["model"]):
            raise ValueError("Request or route does not match reservation")
        identity = literature.scene_step_identity(SimpleNamespace(routing={"bindings": {ROLE: binding}}), ROLE, record)
        expected_model = model_name(binding.get("resolved_model") or binding.get("model"))
        if not identity or not expected_model or model_name(record.get("actual_model")) != expected_model:
            raise ValueError("Model identity or transport unconfirmed")
        result = evaluate_text_comparison(before.text, after.text, candidate_label, record.get("output"))
        item = {"plan": plan, "record": copy.deepcopy(record), "comparison": result}
        if finish(copy.deepcopy(item)) is not True:
            raise ValueError("Attempt result not persisted")
        evidence.append((identity, item))
    if not literature.distinct_scene_reviewers(evidence[0][0], evidence[1][0]):
        raise ValueError("Actual models are not independent")
    if current(source) is not True:
        raise Stale("Input changed after comparison")
    return {"method": "semantic-pair-advisory-v1", "status": "needs_review", "source": source,
            "evidence": [item for _, item in evidence], "can_reuse_checks": False, "canonical": False}


def _fact_manifest(request):
    """The exact jobs.call payload, prompt and schema for one fact-review call."""
    from .semantic_fact_review import INSTRUCTION, ReviewOutput
    schema=jobs.strict_schema(ReviewOutput)
    payload=json.dumps(request,ensure_ascii=False)
    return {'source_hash':_sha(payload),'prompt_sha256':_sha(INSTRUCTION),
            'schema_sha256':_sha(json.dumps(schema,sort_keys=True))}


def _fact_agreement(source,evidence):
    from .semantic_fact_review import NO_DIFF_METHOD, combine, invalidation_plan
    result=combine(source,evidence[0]['comparison'],evidence[1]['comparison'])
    if all(item.get('record',{}).get('transport')=='provider' for item in evidence):
        # Only the transactional caller may use this result: it requires and
        # verifies durable wire and raw receipts before finishing each call.
        for row in result['items']:
            if row['agreement']=='both_supported_unverified':
                # The candidate is a claim of *no detected difference*, not a
                # confirmed change. Do not mark the old checks reusable.
                row['agreement']=('no_difference_supported_by_two_models'
                                  if source.get('method')==NO_DIFF_METHOD else 'supported_by_two_models')
        result['invalidation_plan']=invalidation_plan(source,result)
    return result


def run_fact_reviews(snapshot,reviewers,*,current,prepare,capture,finish,config=None,capture_raw=None,capture_wire=None):
    """Two calls over frozen reviewed facts, without authorizing reuse or canon."""
    from . import semantic_fact_review
    from .lqe_independent import model_name
    if not all(callable(cb) for cb in (current,prepare,capture,finish,capture_raw,capture_wire)):
        raise ValueError('Durable evidence callbacks required')
    if not isinstance(snapshot,dict) or not isinstance(snapshot.get('fact_review_source'),dict):
        raise ValueError('Missing frozen reviewed facts')
    fact_source=copy.deepcopy(snapshot['fact_review_source'])
    if (fact_source.get('before_revision_id')!=snapshot.get('before_revision_id')
        or fact_source.get('after_revision_id')!=snapshot.get('after_revision_id')
        or fact_source.get('before_text')!=snapshot.get('before_text')
        or fact_source.get('after_text')!=snapshot.get('after_text')):
        raise ValueError('Reviewed facts do not match frozen revisions')
    if not isinstance(reviewers,(tuple,list)) or len(reviewers)!=2: raise ValueError('Two reviewers required')
    routes=[]
    for binding,connection in reviewers:
        if (not isinstance(binding,dict) or binding.get('provider') not in ALLOWED_PROVIDERS
            or getattr(connection,'provider',None)!=binding.get('provider') or not binding.get('model')
            or not binding.get('family') or binding.get('fallbacks')):
            raise ValueError('Invalid reviewer')
        routes.append((copy.deepcopy(binding),connection))
    names=[{model_name(route.get(k)) for k in ('model','resolved_model')}-{''} for route,_ in routes]
    if jobs.known_identity_overlap(routes[0][0],routes[1][0]) or names[0]&names[1]:
        raise ValueError('Reviewer routes must be independent')
    configuration=copy.deepcopy(config or {})
    configuration['semantic_fact_review_method']=semantic_fact_review.METHOD
    evidence=[]; previous=None
    for index,(binding,connection) in enumerate(routes):
        if current(snapshot) is not True: raise Stale('Input is stale')
        request={'source':fact_source,'source_hash':literature.manifest_hash(fact_source),
                 'prior_assessment':previous,
                 'reviewed_output_hash':literature.manifest_hash(previous) if previous is not None else None}
        hashes=_fact_manifest(request)
        plan={'index':index,'source_manifest_hash':literature.manifest_hash(snapshot),**hashes,
              'route':binding,'method':'semantic-fact-advisory-v1'}
        if prepare(copy.deepcopy(plan)) is not True: raise ValueError('Attempt not durably reserved')
        with jobs.semantic_raw_response_scope(lambda raw:capture_raw(copy.deepcopy(plan),raw),
                                               lambda wire:capture_wire(copy.deepcopy(plan),wire)):
            record=jobs.call(binding,connection,ROLE,copy.deepcopy(request),'',[],configuration)
        if not isinstance(record,dict) or capture(copy.deepcopy(plan),copy.deepcopy(record)) is not True:
            raise ValueError('Response could not be preserved')
        if current(snapshot) is not True: raise Stale('Input changed during call')
        if (any(record.get(k)!=v for k,v in hashes.items()) or record.get('role')!=ROLE
            or record.get('provider')!=binding['provider'] or record.get('model')!=binding['model']):
            raise ValueError('Request or route does not match reservation')
        identity=literature.scene_step_identity(SimpleNamespace(routing={'bindings':{ROLE:binding}}),ROLE,record)
        expected_model=model_name(binding.get('resolved_model') or binding.get('model'))
        if not identity or not expected_model or model_name(record.get('actual_model'))!=expected_model:
            raise ValueError('Model identity or transport unconfirmed')
        output=semantic_fact_review.validate_output(fact_source,record.get('output'),previous)
        item={'plan':plan,'record':copy.deepcopy(record),'comparison':output}
        if finish(copy.deepcopy(item)) is not True: raise ValueError('Assessment not persisted')
        evidence.append((identity,item)); previous=output
    if not literature.distinct_scene_reviewers(evidence[0][0],evidence[1][0]):
        raise ValueError('Actual models are not independent')
    if current(snapshot) is not True: raise Stale('Input changed after comparison')
    combined=_fact_agreement(fact_source,[item for _,item in evidence])
    return {'method':'semantic-fact-advisory-v1','status':'needs_review','source':copy.deepcopy(snapshot),
            'evidence':[item for _,item in evidence],'assessment':combined,'can_reuse_checks':False,'canonical':False}
