from types import SimpleNamespace

import pytest

from bookfactory.literature import digest
from bookfactory.revision_impact import analyze


def revision(id, text, parent=None, scene="scene"):
    return SimpleNamespace(id=id, scene_id=scene, parent_id=parent, text=text, sha256=digest(text))


def test_identical_text_does_not_authorize_reuse():
    before = revision("a", "Тим нашёл письмо.")
    impact = analyze(before, revision("b", before.text, parent="a"))
    assert impact["text_identical"] and impact["change"] is None
    assert impact["semantic_impact"] == "not_checked" and impact["can_reuse_checks"] is False


@pytest.mark.parametrize("old,new", [("ёж", "е\u0308ж"), ("да\nнет", "да\r\nнет")])
def test_raw_quote_positions_can_change_when_normalized_hash_does_not(old, new):
    result = analyze(revision("a", old), revision("b", new, "a"))
    assert result["normalized_text_identical"] and not result["text_identical"]
    assert result["before_sha256"] == result["after_sha256"]
    assert result["before_raw_sha256"] != result["after_raw_sha256"]
    assert result["can_reuse_checks"] is False


def test_enclosing_range_accounts_for_separate_edits_without_claiming_semantic_equality():
    result = analyze(revision("a", "кот сидел дома"), revision("b", "кит сидел тама", "a"))
    change = result["change"]
    assert change["before_start"] == 1 and change["before_end"] == 12
    assert change["after_start"] == 1 and change["after_end"] == 12
    assert result["semantic_impact"] == "not_checked"


def test_empty_input_and_end_insert_are_safe():
    result = analyze(revision("a", ""), revision("b", "новое", "a"))
    assert result["change"]["before_start"] == result["change"]["before_end"] == 0
    assert result["change"]["after_end"] == 5
    assert result["change"]["enclosing_fraction_of_before"] == 5


def test_bad_provenance_is_rejected():
    before = revision("a", "текст")
    with pytest.raises(ValueError):
        analyze(before, revision("b", "новый", "other"))
    with pytest.raises(ValueError):
        analyze(before, revision("b", "новый", "a", "other"))
    with pytest.raises(ValueError):
        analyze(before, revision("a", "другой"))
    bad = revision("b", "текст", "a")
    bad.sha256 = "0" * 64
    with pytest.raises(ValueError):
        analyze(before, bad)
