"""Usage is synthetic test data; no external model is called."""

from bookfactory.usage_metrics import summarize


def test_usage_is_separated_by_provenance_and_reuse_is_not_double_counted():
    result = summarize([
        {"provider": "ollama", "model": "requested", "actual_model": "real-v1",
         "role": "writer", "status": "succeeded", "transport": "provider",
         "attempts": [{"operation": "chat_completions", "attempt": 1},
                      {"operation": "chat_completions", "attempt": 2}],
         "usage": {"prompt_tokens": 200, "completion_tokens": 20,
                   "prompt_tokens_details": {"cached_tokens": 120}}},
        {"provider": "deepseek", "model": "test-model", "role": "reviewer",
         "status": "succeeded", "transport": "test",
         "usage": {"input_tokens": 9, "output_tokens": 4, "prompt_cache_hit_tokens": 2}},
        {"provider": "ollama", "model": "requested", "status": "reused", "transport": "provider",
         "usage": {"prompt_tokens": 200, "completion_tokens": 20}},
        {"provider": "deepseek", "model": "unknown", "status": "failed"},
        {"role": "final_validate", "status": "PASS"},
    ])
    assert len(result["calls"]) == 3
    provider = result["totals_by_transport"]["provider"]
    assert (provider["input_tokens"], provider["output_tokens"], provider["cached_input_tokens"]) == (200, 20, 120)
    assert result["totals_by_transport"]["test"]["input_tokens"] == 9
    unknown = result["totals_by_transport"]["unknown"]
    assert unknown["input_tokens"] is None and unknown["input_tokens_missing_calls"] == 1
    assert result["calls"][0]["actual_model"] == "real-v1"
    assert result["calls"][0]["recorded_network_attempts"] == 2
    assert result["calls"][1]["recorded_network_attempts"] is None
    assert result["coverage"] == "reported_step_responses_only"
    assert result["cost_status"] == "unavailable_no_verified_tariffs"
    assert result["reused_steps_counted"] is False


def test_partial_or_malformed_provider_data_never_implies_free_usage():
    result = summarize([
        {"provider": "ollama", "status": "succeeded", "transport": "provider",
         "usage": {"prompt_tokens": True, "completion_tokens": -5, "prompt_cache_hit_tokens": 12}},
        {"provider": "ollama", "status": "succeeded", "transport": "provider",
         "usage": {"prompt_tokens": 3, "completion_tokens": 0, "prompt_cache_hit_tokens": 10}},
        {"provider": "ollama", "status": "failed", "transport": {"invalid": True}},
        None,
    ])
    totals = result["totals_by_transport"]["provider"]
    assert totals["input_tokens"] == 3 and totals["input_tokens_missing_calls"] == 1
    assert totals["output_tokens"] == 0 and totals["output_tokens_missing_calls"] == 1
    assert totals["cached_input_tokens"] == 12 and totals["cached_input_tokens_missing_calls"] == 1
    assert totals["cost_usd"] is None
    assert result["totals_by_transport"]["unknown"]["calls"] == 1
    assert summarize(None)["totals_by_transport"]["provider"]["input_tokens"] is None
