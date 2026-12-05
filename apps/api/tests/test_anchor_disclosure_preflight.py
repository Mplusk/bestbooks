"""Preflight uses only synthetic metadata and never contacts a model provider."""

import copy

from sqlalchemy import select

from test_private_workspace import site  # noqa: F401
from test_anchor_disclosure_flow import prepared  # noqa: F401
from bookfactory import anchor_disclosure


def settings(monkeypatch, bindings, *, max_output=16000, shared_window=None):
    def frozen(_db, targets):
        result = copy.deepcopy(bindings)
        result[1]["output_limit"] = targets[1].get("output_limit")
        result[1]["catalog_output_limit"] = max_output
        result[1]["shared_window"] = shared_window
        return result
    monkeypatch.setattr(anchor_disclosure, "freeze_bindings", frozen)


def explicit_body(body):
    result = copy.deepcopy(body)
    result["reviewers"][1]["output_limit"] = 16000
    return result


def test_rejects_unavailable_output_limit_before_any_task_is_created(prepared, monkeypatch):
    client, factory, path, body, bindings = prepared
    settings(monkeypatch, bindings, max_output=8192)
    response = client.post(path, json=explicit_body(body), headers={"Idempotency-Key":"preflight"})
    assert response.status_code == 409 and "лимит ответа недоступен" in response.text
    assert response.json()["detail"]["code"] == "disclosure_preflight_not_started"
    with factory() as db:
        assert not db.scalars(select(anchor_disclosure.DisclosureTask)).all()


def test_rejects_impossible_shared_window_before_any_task_is_created(prepared, monkeypatch):
    client, factory, path, body, bindings = prepared
    settings(monkeypatch, bindings, shared_window=18100)
    response = client.post(path, json=explicit_body(body), headers={"Idempotency-Key":"preflight"})
    assert response.status_code == 409 and "Не удалось подтвердить" in response.text
    assert response.json()["detail"]["code"] == "disclosure_preflight_not_started"
    with factory() as db:
        assert not db.scalars(select(anchor_disclosure.DisclosureTask)).all()


def test_openai_second_reviewer_small_context_is_rejected_without_first_provider_call(prepared, monkeypatch):
    client, factory, path, body, bindings = prepared
    selected = copy.deepcopy(bindings)
    selected[0].update(provider="gigachat", input_limit=100000, output_limit=3000)
    selected[1].update(provider="openai", input_limit=512, output_limit=128)
    monkeypatch.setattr(anchor_disclosure, "freeze_bindings", lambda *_: copy.deepcopy(selected))
    response = client.post(path, json=body, headers={"Idempotency-Key":"openai-context"})
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "disclosure_preflight_not_started"
    with factory() as db:
        assert not db.scalars(select(anchor_disclosure.DisclosureTask)).all()


def test_pinned_limit_is_preserved_and_existing_idempotency_bypasses_new_preflight(prepared, monkeypatch):
    client, factory, path, body, bindings = prepared
    settings(monkeypatch, bindings)
    request, headers = explicit_body(body), {"Idempotency-Key":"preflight"}
    response = client.post(path, json=request, headers=headers)
    assert response.status_code == 202, response.text
    task_id = response.json()["id"]
    with factory() as db:
        task = db.get(anchor_disclosure.DisclosureTask, task_id)
        assert task.snapshot["bindings"][1]["output_limit"] == 16000
        frozen = copy.deepcopy(task.snapshot)
    monkeypatch.setattr(anchor_disclosure, "preflight_new_disclosure", lambda *_: (_ for _ in ()).throw(AssertionError("existing task rechecked")))
    assert client.post(path, json=request, headers=headers).json()["id"] == task_id
    with factory() as db:
        assert db.get(anchor_disclosure.DisclosureTask, task_id).snapshot == frozen
