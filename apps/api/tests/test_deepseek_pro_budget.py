"""DeepSeek budget tests use synthetic responses and never contact providers."""
import json
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import capabilities, jobs
from bookfactory.audit_worker import review_book
from bookfactory.adapters import Result
from test_lqe_chapters import client, setup  # noqa: F401


PRO = {"provider": "deepseek", "model": "deepseek-v4-pro", "family": "chatCompletions"}


@pytest.mark.parametrize("binding,structured,version,expected", [
    (PRO, True, 0, 32000),
    ({**PRO, "output_limit": 4096}, True, 0, 4096),
    ({**PRO, "catalog_output_limit": 8192}, True, 0, 8192),
    ({**PRO, "output_limit": 32000, "catalog_output_limit": 12000}, True, 1, 12000),
    (PRO, True, 1, 8000),
    (PRO, False, 0, 8000),
    ({**PRO, "model": "deepseek-flash"}, True, 0, 8000),
    ({**PRO, "provider": "openai"}, True, 0, 8000),
])
def test_budget_respects_role_provider_and_saved_limits(binding, structured, version, expected):
    assert capabilities.generation_limits(binding, 64000, 8000, unknown_output=8000,
                                          structured=structured, limits_version=version)[1] == expected


def test_shared_context_reserves_all_thinking_and_answer_tokens():
    cap, output = capabilities.generation_limits(
        {**PRO, "shared_window": 64000, "input_limit": 64000},
        64000, 8000, structured=True,
    )
    assert output == 32000
    assert cap == 64000 - 32000 - 2048


def test_scene_structured_call_uses_pro_budget(monkeypatch):
    observed = []
    class Transport:
        def count_tokens(self, *_): return 100
        def generate(self, model, family, instruction, payload, limit, schema, stream=False):
            observed.append((model, limit, stream))
            return Result('{"facts":[]}', model, "fixture")
        def close(self): pass
    monkeypatch.setattr(jobs, "adapter", lambda _: Transport())
    jobs.call(PRO, SimpleNamespace(provider="deepseek"), "extractor", {"text": "Кот спал."}, "", [], {})
    assert observed == [("deepseek-v4-pro", 32000, False)]


def test_literary_chapter_budget_on_primary_and_other_model(client, monkeypatch):  # noqa: F811
    from bookfactory import chapter_audits, providers

    observed = []
    _, path, *_ = setup(client, monkeypatch, observed=observed)
    profile = {"preset": "custom", "version": 1, "bindings": {
        "style_reviewer": {"model": "deepseek-v4-pro", "connection_id": "c"},
        "continuity_reviewer": {"model": "another", "connection_id": "c"},
    }}
    monkeypatch.setattr(providers, "effective", lambda *_: profile)
    model = SimpleNamespace(input_limit=64000, output_limit=None)
    pair = (SimpleNamespace(generation=1, provider="deepseek"), model, "chatCompletions")
    monkeypatch.setattr(providers, "get_binding", lambda *_: pair)
    monkeypatch.setattr(chapter_audits, "get_binding", lambda *_: pair)
    rid = client.post(path).json()["id"]
    chapter_audits.audit_chapter.run(rid)
    chapter_audits.audit_chapter.run(rid)
    assert client.get(path).json()["reports"][0]["status"] == "PASS"
    assert observed == [32000, 8000]


@pytest.mark.parametrize("binding,catalog_output,count,expected", [
    (PRO, None, 100, 32000),
    ({**PRO, "audit_limits": {"version": 2, "context_tokens": 128000, "review_output": 128000}},
     None, 75000, 128000),
    ({**PRO, "audit_limits": {"version": 2, "context_tokens": 128000, "review_output": 128000}},
     24000, 75000, 24000),
])
def test_book_audit_uses_frozen_budget_and_preserves_input(binding, catalog_output, count, expected):
    seen = []
    class Transport:
        def count_tokens(self, *_): return count
        def generate(self, model, family, instruction, payload, limit, schema):
            seen.append((limit, json.loads(payload)))
            data = {"summary": "ok", "findings": [],
                    "chapter_coverage": {"status": "PASS", "reason": "ok"},
                    "series_coverage": {"status": "PASS", "reason": "ok"},
                    "anchor_coverage": [], "intention_coverage": []}
            return Result(json.dumps(data), model, "fixture")
    manifest = {"book_id": "b", "scenes": [
        {"scene_id": "s", "revision_id": "r", "text": "Кот спал.", "source": {}}],
        "previous_releases": [], "assertion_time_anchors": []}
    out = review_book(Transport(), binding, manifest, 150000, catalog_output)
    assert out["method"] == "complete_text"
    assert seen[0][0] == out["calls"][0]["requested_output_limit"] == expected
    assert seen[0][1]["книги"][0][1][0]["text"] == "Кот спал."


def test_book_audit_snapshots_same_limits_for_both_models(client, monkeypatch):  # noqa: F811
    from bookfactory import book_audits, providers, settings
    from test_literature import make_scene

    for module in (book_audits, settings):
        client.app.include_router(module.router, prefix="/api/v1")
    project, book, scene = make_scene(client)
    manifest = {"book_id": book["id"], "scenes": [scene], "previous_releases": []}
    monkeypatch.setattr(book_audits, "build_book_manifest", lambda *_: manifest)
    profile = {"version": 1, "preset": "custom", "bindings": {
        "series_auditor": {"connection_id": "c", "model": "primary"},
        "continuity_reviewer": {"connection_id": "c", "model": PRO["model"]},
    }}
    pair = (SimpleNamespace(generation=1, provider="deepseek"),
            SimpleNamespace(input_limit=150000, output_limit=None, probes={}), "chatCompletions")
    for module in (book_audits, providers):
        monkeypatch.setattr(module, "get_binding", lambda *_: pair)
        monkeypatch.setattr(module, "effective", lambda *_: profile)
    monkeypatch.setattr(providers, "require_operation", lambda *_: None)
    path = f"/api/v1/projects/{project['id']}/books/{book['id']}/audits"
    values = {"context_tokens": 128000, "review_output": 128000}
    settings_path = "/api/v1/settings/technical-limits"
    saved = client.put(settings_path, json=values)
    assert saved.status_code == 200
    expected = {**values, "version": saved.json()["version"]}
    started = client.post(path)
    assert started.status_code == 202
    assert started.json()["binding"]["audit_limits"] == expected
    assert started.json()["verification_binding"]["audit_limits"] == expected

    changed = client.put(settings_path, json={"context_tokens": 32000, "review_output": 16000})
    assert changed.status_code == 200
    with client.factory.begin() as db:
        work = book_audits.claim_book_audit(db, started.json()["id"])
        assert work["binding"]["audit_limits"] == expected
    new_audit = client.post(path)
    assert new_audit.status_code == 202
    assert new_audit.json()["binding"]["audit_limits"] == {
        "version": changed.json()["version"], "context_tokens": 32000, "review_output": 16000,
    }
    assert new_audit.json()["verification_binding"]["audit_limits"] == new_audit.json()["binding"]["audit_limits"]


def test_independent_auditor_pins_manual_cap_and_keeps_old_no_cap_current(monkeypatch):
    from bookfactory import independent_audits, providers

    profile = {"version": 1, "bindings": {"continuity_reviewer": {
        "connection_id": "c", "model": "deepseek-v4-pro",
    }}}
    monkeypatch.setattr(providers, "effective", lambda *_: profile)
    monkeypatch.setattr(providers, "get_binding", lambda *_: (
        SimpleNamespace(generation=1, provider="deepseek"),
        SimpleNamespace(input_limit=64000, output_limit=20000, probes={}),
        "chatCompletions"))
    monkeypatch.setattr(providers, "require_operation", lambda *_: None)
    setting = [None]
    monkeypatch.setattr(capabilities, "manual", lambda _db, conn, *_: setting[0] if conn == "c" else None)
    primary = {"connection_id": "other", "model": "different"}
    old = independent_audits.choose(None, "p", "b", primary)
    assert "capability_revision" not in old
    assert independent_audits.current(None, "p", "b", old, primary)
    setting[0] = SimpleNamespace(id=42, flags={"output_limit": 12000, "shared_window": 30000})
    assert not independent_audits.current(None, "p", "b", old, primary)
    pinned = independent_audits.choose(None, "p", "b", primary)
    assert pinned["catalog_output_limit"] == 12000 and pinned["capability_revision"] == 42
    assert independent_audits.current(None, "p", "b", pinned, primary)
    cap, output = capabilities.generation_limits(pinned, 64000, 8000, structured=True)
    assert (cap, output) == (30000 - 12000 - 2048, 12000)
    setting[0] = SimpleNamespace(id=43, flags={"output_limit": 60000})
    capped = independent_audits.choose(None, "p", "b", primary)
    assert capped["catalog_output_limit"] == 20000
    assert capabilities.generation_limits(capped, 64000, 8000, structured=True)[1] == 20000
