"""Synthetic retry-chain checks; no provider requests or production data."""
import copy
import os

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import lqe_quality
from bookfactory.portable_quote_retry import verify_chains


def pair():
    source = {"scene_id": "s", "branch_id": None, "text": "Тим"}
    start = {"scene_id": "s", "stage_index": 4, "role": "quality", "source": source,
             "routing": {}, "binding": {"model": "critic"}, "accepted_revision_id": None,
             "predecessor_snapshot": [], "intent_id": "i", "intent_hash": "h", "body_hash": "b"}
    first = {"project_id": "p", "run_id": "r", "fence": 10, "entries": [
        {"id": "s1", "kind": "start", "data": copy.deepcopy(start), "data_hash": "h1"},
        {"id": "p1", "kind": "plan", "data": {"payload": "{}", "schema": {},
          "request_builder_sha256": "z", "prompt": "prompt"}, "data_hash": "hp1"},
        {"id": "rejected", "kind": "quote_reject", "data": {}, "data_hash": "rejecthash"}]}
    second = {"project_id": "p", "run_id": "r", "fence": 11, "entries": [
        {"id": "s2", "kind": "start", "data": copy.deepcopy(start), "data_hash": "h2"},
        {"id": "retry", "kind": "quote_retry", "data": {"reject_id": "rejected", "reject_hash": "rejecthash",
          "reject_fence": 10, "start_id": "s2", "start_hash": "h2"}},
        {"id": "p2", "kind": "plan", "data": {"payload": "{}", "schema": {},
          "request_builder_sha256": "z", "prompt": "prompt\n" + lqe_quality.QUOTE_RETRY}}]}
    return first, second


def test_valid_pair_and_unfinished_retry_are_accepted():
    first, second = pair()
    assert verify_chains([first, second])
    second["entries"].pop()
    assert verify_chains([first, second])


@pytest.mark.parametrize("mutation", ["orphan", "marker", "fence", "source", "prompt", "payload", "third"])
def test_broken_retry_chain_is_rejected(mutation):
    first, second = pair()
    bundles = [first, second]
    if mutation == "orphan": bundles = [second]
    elif mutation == "marker": second["entries"].pop(1)
    elif mutation == "fence": second["fence"] = 12
    elif mutation == "source": second["entries"][0]["data"]["source"]["text"] = "Другой"
    elif mutation == "prompt": second["entries"][2]["data"]["prompt"] = "prompt"
    elif mutation == "payload": second["entries"][2]["data"]["payload"] = '{"x":1}'
    elif mutation == "third":
        third = copy.deepcopy(second); third["fence"] = 12; bundles.append(third)
    with pytest.raises(ValueError): verify_chains(bundles)


def test_legacy_pair_is_inert_and_cannot_drive_successor():
    first, second = pair()
    first["entries"].pop(); second["entries"].pop(1)
    for bundle in (first, second):
        bundle["entries"].extend([{"id": "dispatch", "kind": "dispatch", "data": {}},
                                  {"id": "receipt", "kind": "receipt", "data": {}}])
    assert verify_chains([first, second])
    second["entries"].append({"id": "quality", "kind": "quality_result", "data": {}})
    with pytest.raises(ValueError): verify_chains([first, second])


def test_terminal_rejection_cannot_have_later_stage():
    first, second = pair()
    second["entries"] = [second["entries"][0]]
    second["entries"][0]["data"]["stage_index"] = 5
    with pytest.raises(ValueError): verify_chains([first, second])


def test_two_invalid_attempts_can_only_remain_terminal():
    first, second = pair()
    second['entries'].append({'id': 'rejected-again', 'kind': 'quote_reject', 'data': {}, 'data_hash': 'h3'})
    assert verify_chains([first, second])
    next_stage = copy.deepcopy(second)
    next_stage['fence'] = 12
    next_stage['entries'] = [next_stage['entries'][0]]
    next_stage['entries'][0]['data']['stage_index'] = 5
    with pytest.raises(ValueError): verify_chains([first, second, next_stage])
