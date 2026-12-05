"""Isolated omission-source lineage tests; no provider calls are made."""
import copy
import hashlib
import json
from types import SimpleNamespace

import pytest

from bookfactory import issue_lineage


def revision(id, text, scene="s"):
    return SimpleNamespace(id=id, scene_id=scene, text=text,
                           sha256=hashlib.sha256(text.encode()).hexdigest())


def test_unchanged_quote_lineage_survives_serialization_and_detects_tampering():
    one = revision("r1", "Тим нашёл письмо.")
    two = revision("r2", "Вчера Тим нашёл письмо.")
    three = revision("r3", "А потом Тим нашёл письмо.")
    record = issue_lineage.open_omission("p", "s", one, 0, 16)
    record = issue_lineage.extend(record, "p", "s", {"r1": one}, two, 6, 22)
    record = issue_lineage.extend(record, "p", "s", {"r1": one, "r2": two}, three, 8, 24)
    restored = json.loads(json.dumps(record, ensure_ascii=False))
    assert issue_lineage.verify(restored, "p", "s", {"r1": one, "r2": two, "r3": three}) == record["id"]
    damaged = copy.deepcopy(restored)
    damaged["links"][0]["previous_hash"] = "0" * 64
    with pytest.raises(ValueError):
        issue_lineage.verify(damaged, "p", "s", {"r1": one, "r2": two, "r3": three})
    with pytest.raises(ValueError):
        issue_lineage.verify(restored, "other", "s", {"r1": one, "r2": two, "r3": three})


def test_ambiguous_changed_or_other_scene_sources_are_rejected():
    one = revision("r1", "Тим нашёл письмо.")
    record = issue_lineage.open_omission("p", "s", one, 0, 16)
    for bad in (revision("r2", "Тим поднял письмо."),
                revision("r2", "Тим нашёл письмо. Тим нашёл письмо."),
                revision("r2", "Тим нашёл письмо.", "other")):
        with pytest.raises(ValueError):
            issue_lineage.extend(record, "p", "s", {"r1": one}, bad, 0, 16)
