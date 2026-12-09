from types import SimpleNamespace
import pytest
from bookfactory import jobs, qualification as q


def test_thresholds_include_missing_or_unproven_answers():
    result = q.score(
        [
            {"gold": "state", "result": "conflict", "categories": ["state"]},
            {"gold": "inventory", "result": "inconclusive"},
            {"gold": "correct", "result": "conflict", "categories": ["state"]},
        ]
    )
    assert result["precision"] == 0.5 and result["recall"] == 0.5
    assert result["false_positive_rate"] == 1 and result["by_category"]["state"]["precision"] == 0.5


def test_gold_is_hidden_and_invalid_quotes_cannot_qualify(monkeypatch):
    cfg = {
        "bindings": {
            role: {
                "connection_id": "c",
                "model": "m",
                "family": "responses",
                "provider": "openai",
                "resolved": "v",
            }
            for role in q.CHECK_ROLES
        },
        "settings": {},
    }
    case = {"id": "hidden-example-123", "scene": "Свет погас.", "label": "hidden-category-123",
            "evidence": ["hidden-evidence-123"], "canon": "Есть фонарь.", "language": "ru"}

    def provider(binding, c, role, source, instructions, previous, configuration):
        assert "label" not in source and "evidence" not in source
        assert "hidden-" not in f"{source} {instructions}"
        if role == "extractor":
            assert "inventory" not in instructions
            output = {"facts": []}
        else:
            assert "inventory — наличие, владение, число отдельных предметов" in instructions
            assert "целостность предмета" in instructions
            assert "state — состояние и возможности персонажа" in instructions
            assert "resource — доступный объём расходуемого запаса" in instructions
            output = {
                "findings": [
                    {"severity": "major", "category": "inventory", "quote": "несуществующая цитата"}
                ],
                "extraction_coverage": {"status": "PASS"},
            }
        return {"actual_model": "v", "output": output}

    monkeypatch.setattr(jobs, "call", provider)
    assert q.judge(case, cfg, {"c": object()})["reason"] == "invalid_evidence"


def test_no_qualified_path_for_stale_profile_or_fallback(monkeypatch):
    source = {"bindings": {
        "writer": {"model": "m", "provider": "openai", "resolved": "v"},
        "extractor": {"model": "m", "provider": "openai", "resolved": "v"},
        "continuity_reviewer": {"model": "r", "provider": "gemini", "resolved": "rv"},
        "style_reviewer": {"model": "r", "provider": "gemini", "resolved": "rv"},
    }}
    monkeypatch.setattr(q, "configuration", lambda *a: source)
    monkeypatch.setattr(q, "current", lambda *a: {"status": "qualified"})
    run = SimpleNamespace(
        status="succeeded",
        project_id="p",
        routing={"qualification_hash": q.manifest_hash(source)},
        steps=[
            {
                "role": "writer",
                "model": "m",
                "actual_model": "v",
                "provider": "openai",
                "transport": "provider",
                "status": "succeeded",
            },
            {"role": "extractor", "model": "m", "actual_model": "v", "provider": "openai", "transport": "provider", "status": "succeeded"},
            *[{"role": role, "model": "r", "actual_model": "rv", "provider": "gemini", "transport": "provider", "status": "succeeded"} for role in ("continuity_reviewer", "style_reviewer")],
            {"role": "final_validate", "status": "PASS"},
        ],
    )
    assert q.qualifies_for_automatic_acceptance(None, run, "b")
    run.steps[0]["fallback_index"] = 0
    assert not q.qualifies_for_automatic_acceptance(None, run, "b")
    run.steps[0].pop("fallback_index")
    source["bindings"]["writer"]["resolved"] = "changed"
    assert not q.qualifies_for_automatic_acceptance(None, run, "b")


def test_independent_reviews_are_required_after_each_generated_version():
    def step(role, provider="writer", model="v1"):
        return {"role": role, "status": "succeeded", "provider": provider, "actual_model": model}
    writer, extractor = step("writer"), step("extractor")
    reviewers = [step(role, "critic", "v2") for role in ("continuity_reviewer", "style_reviewer")]
    editor = step("editor")
    regressions = [step(role, "critic", "v2") for role in ("regression_previous", "regression_original")]
    assert q.independent_review_evidence([writer, extractor, *reviewers, editor, *regressions, extractor, *reviewers])
    assert not q.independent_review_evidence([writer, extractor, *reviewers, editor, *regressions])
    assert not q.independent_review_evidence([writer, extractor, reviewers[0]])
    assert not q.independent_review_evidence([writer, extractor, *[step(r) for r in ("continuity_reviewer", "style_reviewer")]])
    assert not q.independent_review_evidence([writer, extractor, *reviewers, editor, *[step(r) for r in ("regression_previous", "regression_original")], extractor, *reviewers])
    assert not q.independent_review_evidence([writer, extractor, reviewers[0], {**reviewers[1], "actual_model": None}])
    assert not q.independent_review_evidence([writer, extractor, reviewers[0], {**reviewers[1], "fallback_index": 0}])
    gemini_source = step("extractor", "gemini", "models/Gemini-1")
    gemini_review = [step(r, "gemini", "gemini-1") for r in ("continuity_reviewer", "style_reviewer")]
    assert not q.independent_review_evidence([gemini_source, *gemini_review])


def test_confirmed_style_identity_cannot_cover_a_different_or_missing_review():
    def step(role,model):
        return {'role':role,'status':'succeeded','provider':'ollama','actual_model':model}
    writer=step('writer','glm-5.3'); extractor=step('extractor','glm-5.3-flash')
    continuity=step('continuity_reviewer','deepseek-v4-pro'); style=step('style_reviewer','glm-5.3')
    steps=[writer,extractor,continuity,style]
    assert not q.independent_review_evidence(steps)
    assert q._independent_review_evidence(steps,(style,step('style_confirmation','kimi-k3.1-pro')))
    assert not q._independent_review_evidence(steps,(style,step('style_confirmation','glm-5.3')))
    assert not q._independent_review_evidence(steps,(style,step('style_confirmation','glm-5.3-flash')))
    assert not q._independent_review_evidence(steps,({**style,'actual_model':'other'},step('style_confirmation','kimi-k3.1-pro')))
    assert not q._independent_review_evidence(steps,(style,{**step('style_confirmation','kimi-k3.1-pro'),'fallback_index':0}))


def test_tied_historical_qualification_is_unverified_and_new_attempt_orders_after_it(monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    engine=create_engine('sqlite://')
    q.Qualification.__table__.create(engine)
    from bookfactory.batch_disclosure import BatchDisclosureTask, BatchDisclosureRelease
    BatchDisclosureTask.__table__.create(engine)
    BatchDisclosureRelease.__table__.create(engine)
    from bookfactory.specialist_source_guard import SpecialistSourceFence, SpecialistSourceFenceRelease
    SpecialistSourceFence.__table__.create(engine)
    SpecialistSourceFenceRelease.__table__.create(engine)
    configuration={'synthetic':'configuration'}; key=q.manifest_hash(configuration)
    monkeypatch.setattr(q,'configuration',lambda *_:configuration)
    monkeypatch.setattr(q,'now',lambda:1000)
    try:
        with Session(engine) as db:
            db.add_all([q.Qualification(id='a',key=key,source=configuration,status='qualified',
                results=[],metrics={},at=1000),q.Qualification(id='b',key=key,source=configuration,
                status='experimental',results=[],metrics={},at=1000)])
            db.commit()
            assert q.current(db)['status']=='unverified'
            created=q.enqueue(q.Scope(),db)
            assert created['status']=='pending' and created['at']==1001
            assert q.current(db)['status']=='pending'
    finally: engine.dispose()


@pytest.fixture
def evaluation(isolated_engine, monkeypatch):
    from sqlalchemy.orm import sessionmaker

    from bookfactory import literature, providers

    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    project_id, run_id, connection_id = [literature.uid() for _ in range(3)]
    with factory.begin() as db:
        db.add(literature.Project(id=project_id, title="Тест"))
        db.add(providers.Connection(id=connection_id, name="Тест", provider="ollama", generation=1))
        db.flush()
        db.add(jobs.Run(id=run_id, project_id=project_id, kind="write", body_hash="fixture",
                        status="running", source={}, routing={}, steps=[]))
        bindings = {}
        for role in q.REQUIRED_ROLES:
            db.add(providers.Catalog(connection_id=connection_id, model=role, name=role, raw={}, methods=[],
                                    input_limit=64000, output_limit=10000, state="available", probes={}))
            bindings[role] = {"connection_id": connection_id, "model": role}
        db.add(providers.Profile(scope=project_id, preset="custom", bindings=bindings))

    case = {"id": "h1", "scene": "Свет погас.", "canon": "Есть фонарь.",
            "label": "inventory", "language": "ru"}
    monkeypatch.setattr(q, "load_cases", lambda group: [case] if group == "holdout" else [])
    monkeypatch.setattr(q, "SessionLocal", factory)
    from contextlib import nullcontext
    monkeypatch.setattr(q, "permit", lambda *_: nullcontext())
    with factory() as db:
        qualification_id = q.enqueue(q.Scope(project_id=project_id), db)["id"]
    return factory, qualification_id, project_id, run_id, connection_id


def _model_result(target, role, source, conflict=True):
    if role == "extractor":
        output = {"facts": []}
    else:
        findings = [{"severity": "major", "category": "inventory", "quote": source["text"]}]
        output = {"findings": findings if conflict else [], "extraction_coverage": {"status": "PASS"}}
    return {"actual_model": target["model"], "transport": "test",
            "requested_output_limit": 10000, "output": output}


def test_running_source_guard_allows_synthetic_qualification_result_and_queue_recovery(evaluation, monkeypatch):
    from fastapi import HTTPException

    from bookfactory import literature, providers, specialist_source_guard

    factory, qualification_id, project_id, run_id, _ = evaluation

    def provider(target, connection, role, source, *_):
        if role == "style_reviewer":
            with factory.begin() as db:
                db.add(specialist_source_guard.SpecialistSourceFence(
                    id=literature.uid(), project_id=project_id, run_id=run_id, fence=1, wire_id="wire",
                    wire_hash="fixture", status="running",
                ))
        return _model_result(target, role, source, conflict=False)

    monkeypatch.setattr(jobs, "call", provider)
    q.evaluate_one(qualification_id)
    with factory() as db:
        row = db.get(q.Qualification, qualification_id)
        assert row.status == "experimental" and row.due == 0
        assert [call["transport"] for call in row.results[0]["calls"]] == ["test"] * 3
        assert all(call["requested_output_limit"] == 10000 for call in row.results[0]["calls"])
        with pytest.raises(HTTPException, match="Настройки заняты"):
            providers.ensure_configuration_idle(db)
        row.status, row.due = "running", q.now() - 1
        db.commit()
        assert q.candidate(db) is None
        assert row.status == "unavailable" and row.metrics["reason"] == "unknown_remote_outcome"
        assert len(row.results) == 1


@pytest.mark.parametrize(("changed", "expected_calls"), [("claim", 0), ("extractor", 1), ("style_reviewer", 3)])
def test_configuration_rotation_stops_qualification_without_losing_receipts(
    evaluation, monkeypatch, changed, expected_calls,
):
    from bookfactory import providers

    factory, qualification_id, project_id, _, connection_id = evaluation
    seen = []

    def rotate():
        with factory.begin() as db:
            providers.lock_model_configuration(db)
            db.get(providers.Connection, connection_id).generation += 1

    def provider(target, connection, role, source, *_):
        seen.append(role)
        if role == changed:
            rotate()
        return _model_result(target, role, source)

    monkeypatch.setattr(jobs, "call", provider)
    if changed == "claim":
        rotate()
    q.evaluate_one(qualification_id)
    with factory() as db:
        row = db.get(q.Qualification, qualification_id)
        assert row.status == "unavailable" and row.metrics["reason"] == "configuration_changed"
        assert len(seen) == expected_calls
        assert q.current(db, project_id)["status"] == "unverified"
        if expected_calls:
            result, = row.results
            assert result["result"] == "inconclusive" and result["reason"] == "configuration_changed"
            assert [call["role"] for call in result["calls"]] == seen
        else:
            assert row.results == []


@pytest.mark.parametrize(("transport_error", "expected"), (
    ("read_timeout", "read_timeout"),
    ("private transport description", None),
))
def test_failing_model_retains_earlier_synthetic_receipts(evaluation, monkeypatch, transport_error, expected):
    from bookfactory.adapters import ProviderError

    factory, qualification_id, _, _, _ = evaluation
    current_time = q.now()
    monkeypatch.setattr(q, "now", lambda: current_time)
    calls = []

    def provider(target, connection, role, source, *_):
        calls.append(role)
        with factory() as db:
            row = db.get(q.Qualification, qualification_id)
            assert row.status == "running" and row.due == current_time + 2100
        if role == "continuity_reviewer":
            exc = ProviderError("unknown_remote_outcome")
            exc.bookfactory_result = {"transport": "test", "requested_output_limit": 9000,
                                      "provider_finish_reason": "length", "private": "provider payload",
                                      "transport_error": transport_error}
            raise exc
        return _model_result(target, role, source)

    monkeypatch.setattr(jobs, "call", provider)
    q.evaluate_one(qualification_id)
    q.evaluate_one(qualification_id)
    assert calls == ["extractor", "continuity_reviewer"]
    with factory() as db:
        row = db.get(q.Qualification, qualification_id)
        assert row.status == "unavailable" and row.metrics["reason"] == "unknown_remote_outcome"
        first, failed = row.results[0]["calls"]
        assert first["role"] == "extractor" and first["transport"] == "test"
        assert failed["role"] == "continuity_reviewer" and failed["transport"] == "test"
        assert failed["requested_output_limit"] == 9000 and failed["provider_finish_reason"] == "length"
        assert failed.get("transport_error") == expected
        summary = str(q.summary(row, full=True))
        assert "provider payload" not in summary and "private transport description" not in summary


def test_case_cannot_qualify_when_its_final_response_outlives_the_lease(evaluation, monkeypatch):
    factory, qualification_id, _, _, _ = evaluation
    clock = [q.now()]
    monkeypatch.setattr(q, "now", lambda: clock[0])

    def synthetic_response(target, connection, role, source, *_):
        if role == "style_reviewer":
            clock[0] += 2101
        return _model_result(target, role, source)

    monkeypatch.setattr(jobs, "call", synthetic_response)
    q.evaluate_one(qualification_id)
    with factory() as db:
        row = db.get(q.Qualification, qualification_id)
        assert row.status == "unavailable" and row.metrics["reason"] == "unknown_remote_outcome"
        assert row.results[0]["result"] == "inconclusive" and len(row.results[0]["calls"]) == 3


@pytest.mark.parametrize(("transport", "model_suffix", "expected"), (
    ("test", ":version-1", "experimental"),
    (None, ":version-1", "experimental"),
    ("provider", None, "experimental"),
    ("provider", ":version-1", "qualified"),
))
def test_qualification_requires_returned_provider_identity(
    evaluation, monkeypatch, transport, model_suffix, expected,
):
    factory, qualification_id, _, _, _ = evaluation

    def synthetic_response(target, connection, role, source, *_):
        return {
            **_model_result(target, role, source),
            "transport": transport,
            "actual_model": target["model"] + model_suffix if model_suffix else None,
            "response_id": "response-123" if role == "style_reviewer" else None,
        }

    monkeypatch.setattr(jobs, "call", synthetic_response)
    q.evaluate_one(qualification_id)
    with factory() as db:
        row = db.get(q.Qualification, qualification_id)
        assert row.status == expected
        assert row.metrics["recall"] == row.metrics["precision"] == 1
        if expected == "experimental":
            assert row.metrics["reason"] == "provider_evidence_unverified"
        assert row.results[0]["calls"][-1]["response_id"] == "response-123"
        assert row.results[0]["calls"][0]["response_id"] is None


def test_qualification_configuration_applies_ollama_glm_reasoning_policy(isolated_engine):
    from sqlalchemy.orm import sessionmaker

    from bookfactory import literature, providers

    sessions = sessionmaker(isolated_engine, expire_on_commit=False)
    project_id, conn_id = literature.uid(), literature.uid()
    models = {
        "writer": "glm-5.3",
        "editor": "kimi-k3.1-pro",
        "extractor": "glm-5.3-flash",
        "continuity_reviewer": "deepseek-v4-pro",
        "style_reviewer": "glm-5.3",
    }
    with sessions.begin() as db:
        db.add(literature.Project(id=project_id, title="Ollama GLM"))
        db.add(providers.Connection(id=conn_id, name="Ollama Cloud", provider="ollama", generation=1))
        db.flush()
        for model in set(models.values()):
            db.add(providers.Catalog(
                connection_id=conn_id, model=model, name=model, raw={}, methods=[],
                input_limit=128000, output_limit=None, state="available", probes={},
            ))
        bindings = {role: {"connection_id": conn_id, "model": model} for role, model in models.items()}
        db.add(providers.Profile(scope=project_id, preset="custom", bindings=bindings))
    with sessions() as db:
        cfg = q.configuration(db, project_id)
        assert cfg["bindings"]["extractor"]["reasoning_effort"] == "high"
        assert cfg["bindings"]["extractor"]["extraction_output_default"] == 128000
        assert cfg["bindings"]["style_reviewer"]["reasoning_effort"] == "high"
        assert "reasoning_effort" not in cfg["bindings"]["continuity_reviewer"]
        assert "reasoning_effort" not in cfg["bindings"]["writer"]
    with sessions.begin() as db:
        upgraded = {role: {"connection_id": conn_id, "model": model} for role, model in models.items()}
        upgraded["extractor"] = {"connection_id": conn_id, "model": "glm-5.3"}
        db.add(providers.Profile(scope=project_id, preset="custom", bindings=upgraded))
    with sessions() as db:
        cfg = q.configuration(db, project_id)
        assert cfg["bindings"]["extractor"]["reasoning_effort"] == "high"
        assert "extraction_output_default" not in cfg["bindings"]["extractor"]


def test_qualification_records_bounded_usage_and_incomplete_extraction_quotes(monkeypatch):
    from bookfactory.adapters import ProviderError

    cfg = {
        "bindings": {
            role: {"connection_id": "c", "model": role, "family": "chatCompletions", "provider": "ollama"}
            for role in q.CHECK_ROLES
        },
        "settings": {},
    }
    case = {
        "id": "synthetic-h9",
        "scene": "Лина закрыла окно. Затем Лина убрала ключ в карман.",
        "canon": "Окно было открыто.",
        "label": "hidden-label",
        "evidence": ["hidden-evidence"],
        "language": "ru",
    }

    def incomplete_provider(target, conn, role, source, *_):
        if role == "extractor":
            return {
                "actual_model": "glm-5.3-flash",
                "transport": "test",
                "requested_output_limit": 128000,
                "usage": {"prompt_tokens": 500, "completion_tokens": 200, "private": "drop-me"},
                "output": {"facts": [{"quote": "Лина закрыла окно."}]},
            }
        return {
            "actual_model": "deepseek-v4-pro",
            "transport": "test",
            "requested_output_limit": 128000,
            "usage": {
                "prompt_tokens": 900,
                "completion_tokens": 350,
                "completion_tokens_details": {"reasoning_tokens": 250, "secret": "drop"},
            },
            "output": {
                "findings": [
                    {"severity": "minor", "category": "EXTRACTION_OMISSION", "quote": "Затем Лина убрала ключ в карман."},
                    {"severity": "minor", "category": "EXTRACTION_OMISSION", "quote": "вымышленная цитата"},
                ],
                "extraction_coverage": {"status": "FAIL", "reason": "  Пропущено перемещение ключа.  "},
            },
        }

    monkeypatch.setattr(jobs, "call", incomplete_provider)
    result = q.judge(case, cfg, {"c": object()})
    assert result["result"] == "inconclusive"
    assert result["reason"] == "incomplete_extraction"
    assert result["extraction_coverage"] == {"status": "FAIL", "reason": "Пропущено перемещение ключа."}
    assert result["extracted_quotes"] == ["Лина закрыла окно."]
    assert result["omission_quotes"] == ["Затем Лина убрала ключ в карман."]
    assert result["calls"][0]["usage"] == {"prompt_tokens": 500, "completion_tokens": 200}
    assert result["calls"][1]["usage"] == {
        "prompt_tokens": 900,
        "completion_tokens": 350,
        "completion_tokens_details": {"reasoning_tokens": 250},
    }
    assert "drop-me" not in repr(result) and "hidden-" not in repr(result)

    def length_provider(target, conn, role, source, *_):
        if role == "style_reviewer":
            exc = ProviderError("incomplete")
            exc.bookfactory_result = {
                "transport": "test",
                "requested_output_limit": 128000,
                "provider_finish_reason": "length",
                "usage": {
                    "prompt_tokens": 1100,
                    "completion_tokens": 16384,
                    "completion_tokens_details": {"reasoning_tokens": 16384},
                    "raw_blob": "do-not-keep",
                },
            }
            raise exc
        return _model_result(target, role, source, conflict=False)

    monkeypatch.setattr(jobs, "call", length_provider)
    truncated = q.judge(case, cfg, {"c": object()})
    assert truncated["result"] == "inconclusive" and truncated["reason"] == "incomplete"
    style_call = truncated["calls"][-1]
    assert style_call["provider_finish_reason"] == "length"
    assert style_call["usage"] == {
        "prompt_tokens": 1100,
        "completion_tokens": 16384,
        "completion_tokens_details": {"reasoning_tokens": 16384},
    }
    assert "do-not-keep" not in repr(truncated)


def test_review_rubric_distinguishes_direct_causes_from_time():
    rubric = q.REVIEW_RUBRIC
    for phrase in (
        "выбирай knowledge, а не time",
        "выбирай thread, а не time или knowledge",
        "выбирай time, а не location",
        "не сводится к knowledge или thread",
    ):
        assert phrase in rubric


def test_qualification_retries_extractor_once_on_incomplete_extraction_and_recovers(monkeypatch):
    cfg = {
        "bindings": {
            role: {"connection_id": "c", "model": role, "family": "chatCompletions", "provider": "ollama"}
            for role in q.CHECK_ROLES
        },
        "settings": {"prompts": {"values": {}}},
    }
    case = {
        "id": "synthetic-retry",
        "scene": "Надежда прошла по коридору. На её пальце блестело это же кольцо.",
        "canon": "Кольцо было изъято вчера.",
        "label": "inventory",
        "evidence": ["hidden-evidence"],
        "language": "ru",
    }
    seen = []

    def provider(target, conn, role, source, instructions, previous, configuration):
        assert "hidden-" not in f"{source} {instructions}"
        assert configuration.get("qualification_schema") is True
        seen.append((role, instructions, configuration.get("prompts", {}).get("retry_extraction_quotes")))
        if role == "extractor":
            attempt = sum(1 for r, _, _ in seen if r == "extractor")
            if attempt == 1:
                return {
                    "actual_model": "kimi-k3.1-pro", "transport": "provider", "requested_output_limit": 128000,
                    "output": {"facts": [{"quote": "Надежда прошла по коридору."}]},
                }
            return {
                "actual_model": "kimi-k3.1-pro", "transport": "provider", "requested_output_limit": 128000,
                "output": {"facts": [{"quote": "На её пальце блестело это же кольцо."}]},
            }
        if role == "continuity_reviewer":
            attempt = sum(1 for r, _, _ in seen if r == "continuity_reviewer")
            if attempt == 1:
                return {
                    "actual_model": "gpt-6.2-sol", "transport": "provider", "requested_output_limit": 32000,
                    "output": {
                        "findings": [{"severity": "minor", "category": "EXTRACTION_OMISSION",
                                      "quote": "На её пальце блестело это же кольцо."}],
                        "extraction_coverage": {"status": "FAIL", "reason": "Владение кольцом не извлечено."},
                    },
                }
            return {
                "actual_model": "gpt-6.2-sol", "transport": "provider", "requested_output_limit": 32000,
                "output": {
                    "findings": [{"severity": "major", "category": "inventory",
                                  "quote": "На её пальце блестело это же кольцо."}],
                    "extraction_coverage": {"status": "PASS", "reason": "Все факты охвачены."},
                },
            }
        if configuration.get("qualification_verifier"):
            return {
                "actual_model": "glm-5.3", "transport": "provider", "requested_output_limit": 128000,
                "output": {
                    "findings": [{
                        "quote": "На её пальце блестело это же кольцо.",
                        "confirmed": True,
                        "category": "inventory",
                        "reason": "Изъятое вчера кольцо снова у Надежды.",
                    }]
                },
            }
        return {
            "actual_model": "glm-5.3", "transport": "provider", "requested_output_limit": 128000,
            "output": {"findings": []},
        }

    monkeypatch.setattr(jobs, "call", provider)
    result = q.judge(case, cfg, {"c": object()})
    assert result["result"] == "conflict"
    assert result["categories"] == ["inventory"]
    assert [r for r, _, _ in seen] == [
        "extractor", "continuity_reviewer", "extractor", "continuity_reviewer", "style_reviewer", "style_reviewer"
    ]
    assert seen[2][1] == q.EXTRACTOR_RETRY_HINT
    assert seen[2][2] == ["На её пальце блестело это же кольцо."]
    assert len(result["calls"]) == 3 and len(result["retry_calls"]) == 2 and len(result["verifier_calls"]) == 1
    assert q._provider_evidence_confirmed([result])
    tampered = {**result, "retry_calls": [{**result["retry_calls"][0], "transport": "test"}, result["retry_calls"][1]]}
    assert not q._provider_evidence_confirmed([tampered])


def test_qualification_uses_strict_literal_category_schema_and_openai_responses_usage(monkeypatch):
    import json
    from bookfactory.adapters import Result

    captured = []

    class Transport:
        def count_tokens(self, *_): return 10
        def generate(self, model, family, instruction, payload, output, schema, stream=False):
            captured.append(schema)
            return Result(
                json.dumps({
                    "findings": [],
                    "summary": "ok",
                    "extraction_coverage": {"status": "PASS", "reason": "ok"},
                    "plan_compliance": {"status": "PASS", "reason": "ok", "quote": "Текст."},
                    "creative_details": [],
                    "occurrence_assessments": [],
                    "story_event_assessments": [],
                    "decision_assessments": [],
                    "anchor_assessments": [],
                }),
                model, "resp-1",
                usage={
                    "input_tokens": 1200, "output_tokens": 450, "total_tokens": 1650,
                    "input_tokens_details": {"cached_tokens": 800, "secret": "drop"},
                    "output_tokens_details": {"reasoning_tokens": 300, "secret": "drop"},
                },
            )
        def close(self): pass

    monkeypatch.setattr(jobs, "adapter", lambda _: Transport())
    record = jobs.call(
        {"family": "responses", "model": "gpt-6.2-sol", "input_limit": 128000},
        SimpleNamespace(provider="openai"), "continuity_reviewer",
        {"text": "Текст.", "canon": [], "language": "ru", "plan": "", "style": ""},
        q.REVIEW_RUBRIC, [{"facts": []}], {"qualification_schema": True},
    )
    finding_def = captured[0]["$defs"]["QualificationFinding"]["properties"]["category"]
    assert set(finding_def["enum"]) == {
        "inventory", "state", "resource", "knowledge", "time",
        "rule", "identity", "location", "thread", "style", "EXTRACTION_OMISSION",
    }
    # Production ContinuityReport schema remains untouched (unrestricted str).
    prod_finding = jobs.strict_schema(jobs.ContinuityReport)["$defs"]["Finding"]["properties"]["category"]
    assert "enum" not in prod_finding
    normalized = q._bounded_usage(record["usage"])
    assert normalized == {
        "prompt_tokens": 1200,
        "completion_tokens": 450,
        "total_tokens": 1650,
        "prompt_tokens_details": {"cached_tokens": 800},
        "completion_tokens_details": {"reasoning_tokens": 300},
    }


def test_qualification_bounded_inconclusive_tolerance_and_acceptable_categories(evaluation, monkeypatch):
    factory, qualification_id, project_id, _, _ = evaluation
    cases = [
        {"id": f"h{i}", "scene": "Свет погас.", "canon": "Есть фонарь.", "label": "inventory", "language": "ru"}
        for i in range(20)
    ] + [
        {"id": f"c{i}", "scene": "Свет горит.", "canon": "Есть фонарь.", "label": "correct", "language": "ru"}
        for i in range(30)
    ]
    monkeypatch.setattr(q, "load_cases", lambda group: cases[:20] if group == "holdout" else cases[20:])

    def provider(target, connection, role, source, *_):
        # 1 clean scene fails structured output -> inconclusive_rate = 1/50 = 0.02 <= 0.04
        if source["text"] == "Свет горит." and role == "continuity_reviewer":
            if not hasattr(provider, "dropped"):
                provider.dropped = True
                from bookfactory.adapters import ProviderError
                exc = ProviderError("invalid_structured_output")
                exc.bookfactory_result = {"transport": "provider"}
                raise exc
        conflict = source["text"] == "Свет погас."
        return {
            **_model_result(target, role, source, conflict=conflict),
            "transport": "provider",
            "actual_model": target["model"] + ":v1",
        }

    monkeypatch.setattr(jobs, "call", provider)
    for _ in range(50):
        q.evaluate_one(qualification_id)
    with factory() as db:
        row = db.get(q.Qualification, qualification_id)
        assert row.status == "qualified"
        assert row.metrics["recall"] == 1.0
        assert row.metrics["precision"] == 1.0
        assert row.metrics["inconclusive_rate"] == pytest.approx(0.02)

    # Option 3B detection-first scoring separates detection from fine-grained category alignment.
    scored = q.score([
        {"gold": "location", "acceptable_categories": ["time"], "result": "conflict", "categories": ["time"]},
        {"gold": "state", "result": "conflict", "categories": ["rule"]},
    ])
    assert scored["recall"] == 1.0 and scored["precision"] == 1.0
    assert scored["category_recall"] == 0.5 and scored["category_accuracy"] == 0.5


def test_qualification_uses_slim_prompts_and_adversarial_verifier_filters_false_positive(monkeypatch):
    from bookfactory.adapters import Result

    # Slim qualification prompts drop production-only anchor/decision boilerplate.
    assert len(jobs.QUALIFICATION_PROMPTS["continuity_reviewer"]) < len(jobs.PROMPTS["continuity_reviewer"])
    assert "accepted_scene_anchor_evidence" not in jobs.QUALIFICATION_PROMPTS["continuity_reviewer"]
    assert "accepted_scene_anchor_evidence" not in jobs.QUALIFICATION_PROMPTS["style_reviewer"]

    captured = []

    class FakeAdapter:
        def count_tokens(self, model, material):
            return 100

        def generate(self, model, family, instruction, payload, limit, schema, stream=False):
            captured.append((instruction, schema))
            return Result('{"findings":[]}', model, "resp-ver")

        def close(self):
            pass

    monkeypatch.setattr(jobs, "adapter", lambda _: FakeAdapter())
    jobs.call(
        {"family": "responses", "model": "gpt-6.2-sol", "input_limit": 10000},
        SimpleNamespace(provider="openai"),
        "continuity_reviewer",
        {"text": "Во сне крепость была целой.", "canon": ["Крепость разрушена."]},
        q.VERIFIER_INSTRUCTION,
        [{"candidate_findings": [{"category": "state", "quote": "Во сне крепость была целой.", "message": "Сон"}]}],
        {"qualification_schema": True, "qualification_verifier": True},
    )
    ver_prompt, ver_schema = captured[0]
    assert "адвокат защиты" in ver_prompt
    assert "confirmed" in ver_schema["$defs"]["VerifiedFinding"]["properties"]

    # End-to-end judge(): single-reviewer dream FP is rejected by cross-model verifier.
    cfg = {
        "bindings": {
            role: {
                "connection_id": "c",
                "model": role,
                "family": "responses",
                "provider": "openai",
                "resolved": role + ":v1",
            }
            for role in q.CHECK_ROLES
        },
        "settings": {},
    }
    case = {
        "id": "H-22",
        "scene": "Во сне разбитая крепость снова отбрасывала целую зубчатую тень.",
        "canon": "Крепость давно разрушена.",
        "label": "correct",
        "language": "ru",
    }
    calls_seen = []

    def provider(binding, c, role, source, instructions, previous, configuration):
        calls_seen.append((role, bool(configuration.get("qualification_verifier"))))
        if configuration.get("qualification_verifier"):
            assert role == "style_reviewer"
            return {
                "actual_model": role + ":v1",
                "transport": "provider",
                "requested_output_limit": 10000,
                "output": {
                    "findings": [
                        {
                            "quote": case["scene"],
                            "confirmed": False,
                            "category": "state",
                            "reason": "Событие происходит во сне, а не в реальности сцены.",
                        }
                    ]
                },
            }
        if role == "extractor":
            output = {"facts": []}
        elif role == "continuity_reviewer":
            output = {
                "findings": [{"severity": "major", "category": "state", "quote": case["scene"], "message": "Конфликт"}],
                "extraction_coverage": {"status": "PASS"},
            }
        else:
            output = {"findings": []}
        return {"actual_model": role + ":v1", "transport": "provider", "requested_output_limit": 10000, "output": output}

    monkeypatch.setattr(jobs, "call", provider)
    res = q.judge(case, cfg, {"c": object()})
    assert res["result"] == "correct"
    assert res["categories"] == []
    assert len(res["verifier_calls"]) == 1 and res["verifier_calls"][0]["role"] == "style_reviewer"
    assert calls_seen == [
        ("extractor", False),
        ("continuity_reviewer", False),
        ("style_reviewer", False),
        ("style_reviewer", True),
    ]
    assert q._provider_evidence_confirmed([res])


def test_qualification_verifier_confirms_real_conflict_repairs_quote_and_rejects_test_transport(monkeypatch):
    cfg = {
        "bindings": {
            role: {
                "connection_id": "c",
                "model": role,
                "family": "responses",
                "provider": "openai",
                "resolved": role + ":v1",
            }
            for role in q.CHECK_ROLES
        },
        "settings": {},
    }
    case = {
        "id": "H-09",
        "scene": "Спустя минуту после приёма она отчётливо прочла речь вслух.",
        "canon": "Лекарство лишает героиню голоса на целые сутки.",
        "label": "state",
        "language": "ru",
    }

    def provider(binding, c, role, source, instructions, previous, configuration):
        if configuration.get("qualification_verifier"):
            return {
                "actual_model": role + ":v1",
                "transport": "provider",
                "requested_output_limit": 10000,
                "output": {
                    "findings": [
                        {
                            "quote": case["scene"],
                            "confirmed": True,
                            "category": "rule",
                            "reason": "Реальное противоречие действию лекарства.",
                        }
                    ]
                },
            }
        if role == "extractor":
            output = {"facts": []}
        elif role == "continuity_reviewer":
            # Truncated quote from detector is repaired by verifier.
            output = {
                "findings": [{"severity": "major", "category": "rule", "quote": "Спустя минуту... прочла речь"}],
                "extraction_coverage": {"status": "PASS"},
            }
        else:
            output = {"findings": []}
        return {"actual_model": role + ":v1", "transport": "provider", "requested_output_limit": 10000, "output": output}

    monkeypatch.setattr(jobs, "call", provider)
    res = q.judge(case, cfg, {"c": object()})
    assert res["result"] == "conflict"
    assert res["evidence"] == [case["scene"]]
    assert q._provider_evidence_confirmed([res])

    # Test transport inside verifier_calls must still be rejected fail-closed.
    tampered = {**res, "verifier_calls": [{**res["verifier_calls"][0], "transport": "test"}]}
    assert not q._provider_evidence_confirmed([tampered])


def test_qualification_option_3b_rejects_high_false_positive_rate(evaluation, monkeypatch):
    factory, qualification_id, _, _, _ = evaluation
    # 20 positives + 10 clean scenes: if 2/10 clean scenes FP (FPR = 20% > 10%),
    # precision = 20/22 = 90.9% >= 85% and recall = 100%, yet strict FPR gate must reject!
    cases = [
        {"id": f"h{i}", "scene": f"Конфликт {i}.", "canon": "Канон.", "label": "state", "language": "ru"}
        for i in range(20)
    ] + [
        {"id": f"c{i}", "scene": f"Чисто {i}.", "canon": "Канон.", "label": "correct", "language": "ru"}
        for i in range(10)
    ]
    monkeypatch.setattr(q, "load_cases", lambda group: cases[:20] if group == "holdout" else cases[20:])

    def provider(target, connection, role, source, instructions, previous, configuration):
        is_conflict = source["text"].startswith("Конфликт") or source["text"] in {"Чисто 0.", "Чисто 1."}
        return {
            **_model_result(target, role, source, conflict=is_conflict),
            "transport": "provider",
            "actual_model": target["model"] + ":v1",
        }

    monkeypatch.setattr(jobs, "call", provider)
    for _ in range(30):
        q.evaluate_one(qualification_id)
    with factory() as db:
        row = db.get(q.Qualification, qualification_id)
        assert row.metrics["recall"] == 1.0
        assert row.metrics["precision"] == pytest.approx(20 / 22)
        assert row.metrics["false_positive_rate"] == pytest.approx(0.2)
        assert row.status == "experimental"




