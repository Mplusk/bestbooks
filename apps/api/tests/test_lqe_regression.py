"""Synthetic comparisons only. No model calls or production manuscripts."""

import os

import pytest

from bookfactory.lqe_metrics import DEFAULT_WEIGHTS
from bookfactory.lqe_regression import DIMENSIONS, PairReview, blind_pair, evaluate_pair, evaluate_pinned_pair


def defect(text, criterion="narrative", severity="LOW"):
    return {
        "criterion": criterion,
        "severity": severity,
        "quote": text,
        "explanation": "Дублируется слово.",
        "recommendation": "Уберите лишнее слово.",
    }


def passing_review(payload, candidate_label):
    versions = payload["versions"]
    other = "B" if candidate_label == "A" else "A"
    evidence = {
        "quote_a": versions["A"],
        "quote_b": versions["B"],
        "explanation": "Устранена опечатка, сохранена интонация.",
    }
    result = dict(
        preferred=candidate_label,
        rationale="Устранена опечатка.",
        dimensions=[
            dict(dimension=k, stronger="equal", **evidence) for k in DIMENSIONS
        ],
        targets=[
            dict(index=i, **{candidate_label: "absent", other: "present"}, **evidence)
            for i in range(len(payload["targets"]))
        ],
        **{
            k: {"checked": list(DEFAULT_WEIGHTS), "findings": [], "not_applicable": []}
            for k in versions
        },
    )
    result[other]["findings"].append(defect(versions[other]))
    return result


OLD = "Тук-тук! Снег снег стучал в окно."
NEW = "Тук-тук! Снег стучал в окно."
TARGETS = ["Проверить удвоение существительного."]


def review():
    return passing_review(blind_pair(OLD, NEW, TARGETS, {}, "B"), "B")


def verdict(data, **options):
    return evaluate_pair(OLD, NEW, TARGETS, "B", data, **options)


def test_pinned_verdict_checks_original_finding_overlap_without_weakening_original_comparison():
    data=review()
    data['targets'][0]['quote_a']='Снег снег'
    result=evaluate_pinned_pair(OLD,NEW,TARGETS,['Снег снег'],'B',data,
                                target_source=OLD,require_fix=True,policy={})
    assert result['status']=='PASS'
    missing=evaluate_pinned_pair(OLD,NEW,TARGETS,['Тук-тук'],'B',data,
                                 target_source=OLD,require_fix=True,policy={})
    assert missing['status']=='INCONCLUSIVE'
    assert 'не подтверждает' in missing['reasons'][0]
    baseline=evaluate_pinned_pair(OLD,NEW,TARGETS,['Тук-тук'],'B',data,
                                  target_source=OLD,require_fix=False,policy={})
    assert baseline['status']=='PASS'


@pytest.mark.parametrize("label", ["A", "B"])
def test_blind_orientation_and_evidence(label):
    payload = blind_pair(OLD, NEW, TARGETS, {"voice": "ритмичная проза"}, label)
    assert set(payload) == {"versions", "targets", "context"}
    assert list(payload["versions"]) == ["A", "B"]
    assert payload["versions"][label] == NEW
    result = evaluate_pair(OLD, NEW, TARGETS, label, passing_review(payload, label))
    assert result["status"] == "PASS"
    assert result["reference_score"]["evidence"][0]["end"] == len(OLD)
    assert result["candidate_score"]["scores"]["narrative"] == 100


@pytest.mark.parametrize("dimension", DIMENSIONS)
def test_score_gain_cannot_offset_lost_strength_even_against_original(dimension):
    data = review()
    row = next(d for d in data["dimensions"] if d["dimension"] == dimension)
    row["stronger"] = "A"
    for local in (True, False):
        result = verdict(data, require_fix=local)
        assert result["candidate_score"]["total"] > result["reference_score"]["total"]
        assert result["status"] == "FAIL"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["dimensions"].pop(),
        lambda d: d["dimensions"].append(d["dimensions"][0]),
        lambda d: d["dimensions"][0].update(stronger="uncertain"),
        lambda d: d["dimensions"][0].update(quote_b="выдумано"),
        lambda d: d["targets"][0].update(quote_a="снег".upper()),
        lambda d: d["targets"][0].update(index=True),
        lambda d: d["targets"][0].update(quote_a="Тук", quote_b="Тук"),
        lambda d: d["targets"][0].update(quote_a="стучал", quote_b="Тук"),
        lambda d: d["targets"][0].update(A="absent"),
        lambda d: d["targets"][0].update(B="uncertain"),
        lambda d: d["targets"].clear(),
        lambda d: d.update(preferred="tie"),
        lambda d: d.update(rationale=" "),
        lambda d: d["A"]["findings"].clear(),
        lambda d: d["A"]["findings"][0].update(quote="у"),
        lambda d: d["B"]["checked"].pop(),
        lambda d: d["B"].update(total=100),
    ],
)
def test_incomplete_or_fabricated_data_never_approves(mutate):
    data = review()
    mutate(data)
    assert verdict(data)["status"] == "INCONCLUSIVE"


def test_bad_quote_identifies_side_and_dimension_without_echoing_private_text():
    data = review()
    row = data["dimensions"][0]
    row["quote_b"] = "private fabricated quotation"
    result = verdict(data)
    assert result["status"] == "INCONCLUSIVE"
    assert "Вариант B" in result["reasons"][0]
    assert row["dimension"] in result["reasons"][0]
    assert row["quote_b"] not in str(result)


def test_target_evidence_must_intersect_finding():
    data = review()
    data["targets"][0].update(quote_a="Снег снег")
    data["A"]["findings"][0].update(quote="окно.")
    assert verdict(data)["status"] == "INCONCLUSIVE"


def test_new_issue_and_unresolved_target():
    data = review()
    data["targets"][0]["B"] = "present"
    data["B"]["findings"].append(defect(NEW))
    assert verdict(data)["status"] == "FAIL"
    data = review()
    data["B"]["findings"].append(defect(NEW, "vocabulary", "HIGH"))
    assert verdict(data)["status"] == "FAIL"


@pytest.mark.parametrize("candidate", ["A", "B"])
def test_missing_finding_for_present_is_ambiguous_without_reversing_labels(candidate):
    payload = blind_pair(OLD, NEW, TARGETS, {}, candidate)
    review = passing_review(payload, candidate)
    original = "B" if candidate == "A" else "A"
    review["targets"][0][original] = "absent"
    review["targets"][0][candidate] = "present"
    review["preferred"] = candidate
    result = evaluate_pair(OLD, NEW, TARGETS, candidate, review)
    assert result["status"] == "INCONCLUSIVE"
    assert candidate in result["reasons"][0] and "цель №1" in result["reasons"][0]
    assert NEW not in result["reasons"][0]
    # A supported defect remains a failure, even if the preferred text is the candidate.
    review[candidate]["findings"].append(defect(NEW))
    assert evaluate_pair(OLD, NEW, TARGETS, candidate, review)["status"] == "FAIL"


@pytest.mark.parametrize(
    "criterion", ["plot", "characters", "audience", "style", "emotion", "originality"]
)
def test_protected_scores_never_trade_off(criterion):
    data = review()
    data["B"]["findings"].append(defect(NEW, criterion))
    assert verdict(data, uncertainty=100)["status"] == "FAIL"


def test_uncertainty_and_explicit_exclusions():
    data = review()
    for label in "AB":
        data[label]["checked"].remove("dialogue")
        data[label]["not_applicable"] = [
            {"criterion": "dialogue", "reason": "Нет реплик."}
        ]
    data["B"]["findings"].append(defect(NEW, "vocabulary", "MEDIUM"))
    assert verdict(data, uncertainty=0)["status"] == "FAIL"
    assert verdict(data)["status"] == "PASS"
    assert verdict(data, uncertainty=float("nan"))["status"] == "INCONCLUSIVE"
    data["B"]["checked"].append("dialogue")
    data["B"]["not_applicable"].clear()
    assert verdict(data)["status"] == "INCONCLUSIVE"


def test_prior_original_need_not_have_local_error():
    data = review()
    data["preferred"] = "tie"
    data["targets"][0]["A"] = "absent"
    data["A"]["findings"].clear()
    assert verdict(data, require_fix=False)["status"] == "PASS"
    assert verdict(data)["status"] == "INCONCLUSIVE"


def test_closed_schema_for_structured_adapters():
    os.environ.setdefault("DATABASE_URL", "sqlite://")
    from bookfactory.jobs import strict_schema

    schema = strict_schema(PairReview)
    for obj in [schema, *schema["$defs"].values()]:
        assert obj["additionalProperties"] is False
        assert set(obj["required"]) == set(obj["properties"])
    PairReview.model_validate(review())
