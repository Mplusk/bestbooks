"""Two independent advisory comparisons. Not wired to an HTTP endpoint or worker.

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
    # Keep exactly in step with jobs.call's PAIRS payload and instruction path.
    payload = json.dumps({k: v for k, v in source.items() if k != "accepted_scene_anchor_evidence"}, ensure_ascii=False)
    prompts = config.get("prompts", {})
    prompt = prompts.get("base_instruction", jobs.EDITORIAL_INSTRUCTION)
    prompt += prompts.get("base_templates", jobs.PROMPTS).get(ROLE, jobs.PROMPTS[ROLE])
    prompt += "\n" + prompts.get("values", {}).get("regression_reviewer", "")
    prompt += policy_instructions(ROLE, config)
    schema = config.get("output_schemas", {}).get("PairReview") or jobs.strict_schema(lqe_regression.PairReview)
    return {"source_hash": _sha(payload), "prompt_sha256": _sha(prompt),
            "schema_sha256": _sha(json.dumps(schema, sort_keys=True))}


def run(before, after, scope, context, reviewers, *, current, prepare, finish, config=None):
    """Evaluate exact revisions; use only with a transactional caller.

    `reviewers` consists of (frozen_binding, connection) pairs. All callbacks
    are mandatory and fail closed by raising or returning False. Callback data
    includes private source material and must not be logged or sent elsewhere.
    """
    from .semantic_diff_evidence import build_source

    if not all(callable(cb) for cb in (current, prepare, finish)):
        raise ValueError("Transactional callbacks required")
    source = build_source(scope["project_id"], scope["scene_id"], scope.get("branch_id"),
                          before, after, scope["head_revision_id"], context)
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
    pair_source = lqe_regression.blind_pair(before.text, after.text, [], copy.deepcopy(model_context), "B")
    request_hashes = _manifest(pair_source, config)
    snapshot_hash = literature.manifest_hash(source)
    evidence = []
    for index, (binding, connection) in enumerate(routes):
        if current(source) is not True:
            raise ValueError("Input is stale")
        plan = {"index": index, "source_manifest_hash": snapshot_hash, **request_hashes,
                "route": binding, "method": "semantic-pair-advisory-v1"}
        if prepare(copy.deepcopy(plan)) is not True:
            raise ValueError("Attempt not durably reserved")
        # Exceptions/unknown remote outcomes leave the reservation unfinished.
        record = jobs.call(binding, connection, ROLE, copy.deepcopy(pair_source), "", [], config)
        if current(source) is not True:
            raise ValueError("Input changed during call")
        if (not isinstance(record, dict) or any(record.get(k) != v for k, v in request_hashes.items())
            or record.get("role") != ROLE or record.get("provider") != binding["provider"]
            or record.get("model") != binding["model"]):
            raise ValueError("Request or route does not match reservation")
        identity = literature.scene_step_identity(SimpleNamespace(routing={"bindings": {ROLE: binding}}), ROLE, record)
        if not identity:
            raise ValueError("Model identity or transport unconfirmed")
        result = lqe_regression.evaluate_pair(before.text, after.text, [], "B", record.get("output"), require_fix=False)
        if result.get("status") == "INCONCLUSIVE":
            raise ValueError("Unverified quotations or incomplete comparison")
        item = {"plan": plan, "record": copy.deepcopy(record), "comparison": result}
        if finish(copy.deepcopy(item)) is not True:
            raise ValueError("Attempt result not persisted")
        evidence.append((identity, item))
    if not literature.distinct_scene_reviewers(evidence[0][0], evidence[1][0]):
        raise ValueError("Actual models are not independent")
    if current(source) is not True:
        raise ValueError("Input changed after comparison")
    return {"method": "semantic-pair-advisory-v1", "status": "needs_review", "source": source,
            "evidence": [item for _, item in evidence], "can_reuse_checks": False, "canonical": False}
