"""Conservative token telemetry from stored provider responses.

No prices are inferred, and estimates of request size are not provider usage.
Reused artifacts are excluded so their original request is never billed twice.
"""


def _counter(value):
    return value if type(value) is int and 0 <= value <= 2**63 - 1 else None


def _first_counter(values):
    return next((number for value in values if (number := _counter(value)) is not None), None)


def _normalize_usage(usage):
    usage = usage if isinstance(usage, dict) else {}
    prompt_details = usage.get("prompt_tokens_details")
    input_details = usage.get("input_tokens_details")
    prompt_details = prompt_details if isinstance(prompt_details, dict) else {}
    input_details = input_details if isinstance(input_details, dict) else {}
    prompt = _first_counter((usage.get("prompt_tokens"), usage.get("input_tokens")))
    output = _first_counter((usage.get("completion_tokens"), usage.get("output_tokens")))
    cached = _first_counter((prompt_details.get("cached_tokens"), input_details.get("cached_tokens"),
                             usage.get("prompt_cache_hit_tokens")))
    if prompt is not None and cached is not None and cached > prompt:
        cached = None
    return {"input_tokens": prompt, "output_tokens": output, "cached_input_tokens": cached}


def summarize(steps):
    calls = []
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, dict) or step.get("status") == "reused":
            continue
        if not isinstance(step.get("provider"), str) or not step["provider"]:
            continue
        raw_transport = step.get("transport")
        transport = raw_transport if isinstance(raw_transport, str) and raw_transport in {"provider", "test"} else "unknown"
        attempts = step.get("attempts")
        # Some streaming adapters do not populate this log, and retries can
        # consume tokens without a usage response. This count is evidence of
        # recorded requests, not a complete count of all billable calls.
        recorded_attempts = len(attempts) if isinstance(attempts, list) and attempts else None
        calls.append({"role": step.get("role"), "status": step.get("status"),
                      "provider": step["provider"], "requested_model": step.get("model"),
                      "actual_model": step.get("actual_model"), "transport": transport,
                      "recorded_network_attempts": recorded_attempts,
                      **_normalize_usage(step.get("usage")), "cost_usd": None})
    groups = {}
    for transport in ("provider", "test", "unknown"):
        entries = [call for call in calls if call["transport"] == transport]
        totals = {}
        for field in ("input_tokens", "output_tokens", "cached_input_tokens"):
            known = [row[field] for row in entries if row[field] is not None]
            totals[field] = sum(known) if known else None
            totals[field + "_missing_calls"] = len(entries) - len(known)
        groups[transport] = {"calls": len(entries), **totals, "cost_usd": None}
    return {"calls": calls, "totals_by_transport": groups,
            "coverage": "reported_step_responses_only",
            "cost_status": "unavailable_no_verified_tariffs", "reused_steps_counted": False}
