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
    source = {"bindings": {"writer": {"model": "m", "provider": "openai", "resolved": "v"}}}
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
                "status": "succeeded",
            },
            {"role": "final_validate", "status": "PASS"},
        ],
    )
    assert q.qualifies_for_automatic_acceptance(None, run, "b")
    run.steps[0]["fallback_index"] = 0
    assert not q.qualifies_for_automatic_acceptance(None, run, "b")
    run.steps[0].pop("fallback_index")
    source["bindings"]["writer"]["resolved"] = "changed"
    assert not q.qualifies_for_automatic_acceptance(None, run, "b")
