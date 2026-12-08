from types import SimpleNamespace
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
    case = {"scene": "Свет погас.", "label": "inventory", "canon": "Есть фонарь.", "language": "ru"}

    def provider(binding, c, role, source, instructions, previous, configuration):
        assert "label" not in source and "evidence" not in source
        if role == "extractor":
            output = {"facts": []}
        else:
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
