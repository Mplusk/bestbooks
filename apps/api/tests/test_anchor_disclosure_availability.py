"""Owner UI availability is advisory; POST repeats checks under the lock."""

import copy
import pytest

from test_anchor_disclosure_flow import prepared  # noqa: F401
from test_anchor_disclosure_continuation import failed_second, invoke
from test_private_workspace import site  # noqa: F401
from bookfactory import anchor_disclosure, anchor_disclosure_continuation as continuation


def test_available_in_task_and_scoped_history_then_not_after_continuation(prepared, monkeypatch):
    client, factory, path, _, _ = prepared
    task_id, _ = failed_second(prepared, monkeypatch)
    detail = client.get(path + "/" + task_id).json()
    assert detail["continuation_allowed"] is True
    assert detail["snapshot_hash"] and detail["source_canon_head_id"]
    assert next(item for item in client.get(path).json()["tasks"] if item["id"] == task_id)["continuation_allowed"]
    child = invoke(factory, continuation.ContinueRequest(output_limit=16000, operator="owner"), task_id)
    assert client.get(path + "/" + task_id).json()["continuation_allowed"] is False
    assert client.get(path + "/" + child["id"]).json()["continuation_allowed"] is False


@pytest.mark.parametrize("mutation", ["unknown", "stale", "first", "lease", "ineligible"])
def test_availability_fails_closed_for_unsafe_states(prepared, monkeypatch, mutation):
    client, factory, path, _, _ = prepared
    task_id, _ = failed_second(prepared, monkeypatch)
    with factory.begin() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        if mutation == "unknown":
            task.status = "unknown_remote_outcome"
        elif mutation == "stale":
            task.snapshot_hash = "0" * 64
        elif mutation == "first":
            altered = copy.deepcopy(task.first_result)
            altered["transport"] = "test"
            task.first_result = altered
        elif mutation == "lease":
            task.lease = 1
        else:
            task.error = "Проверка модели не завершена: incomplete;finish=content_filter"
    assert client.get(path + "/" + task_id).json()["continuation_allowed"] is False


def test_terminal_error_is_bound_to_child_lineage(prepared, monkeypatch):
    _, factory, _, _, _ = prepared
    task_id, _ = failed_second(prepared, monkeypatch)
    child = invoke(factory, continuation.ContinueRequest(output_limit=16000, operator="owner"), task_id)
    with factory.begin() as db:
        source = db.get(anchor_disclosure.DisclosureTask, task_id)
        source.error += ";finish=unknown"  # Still eligible, but not the recorded response.
    with factory() as db:
        assert not continuation.lineage_valid(db, db.get(anchor_disclosure.DisclosureTask, child["id"]))
