"""Synthetic examples, without network calls."""

import os
os.environ.setdefault("DATABASE_URL","sqlite://")
import pytest
from hypothesis import given
from hypothesis import strategies as st

from bookfactory.lqe_edits import Patch, apply, distance
from bookfactory.lqe_metrics import KEYS
from bookfactory.lqe_quality import assess
from bookfactory.settings import Policy


@given(
    st.lists(st.integers(0, 5), max_size=35), st.lists(st.integers(0, 5), max_size=35)
)
def test_edit_count_matches_dynamic_program(a, b):
    row = list(range(len(b) + 1))
    for i, x in enumerate(a):
        prev, row = row, [i + 1]
        for j, y in enumerate(b):
            row.append(min(row[j] + 1, prev[j + 1] + 1, prev[j] + int(x != y)))
    assert distance(a, b) == row[-1]


def test_local_edits_preserve_refrain_and_reject_moving_lock():
    text = "Тук, тук. Тук, тук. День день начался."
    quote = "День день"
    edit = Patch(original=quote, replacement="День")
    assert (
        apply(text, [edit], [{"quote": quote}], [{"quote": "Тук, тук. Тук, тук."}])
        == "Тук, тук. Тук, тук. День начался."
    )
    for locks in [[{"quote": "день начался"}], [{"quote": "Тук"}]]:
        with pytest.raises(ValueError):
            apply(text, [edit], [{"quote": quote}], locks)
    with pytest.raises(ValueError):
        apply(text, [edit, edit], [{"quote": quote}], [])
    with pytest.raises(ValueError):
        apply(text, [edit], [], [])


def test_required_checks_and_thresholds():
    text = "Вода замёрзла."
    data = {
        "spelling": "CLEAR",
        "punctuation": "CLEAR",
        "contradictions": "CLEAR",
        "findings": [],
        "coverage": [
            {
                "criterion": k,
                "status": "CHECKED",
                "quote": text,
                "reason": "Синтетическая проверка",
            }
            for k in KEYS
        ],
    }
    assert not assess(text, data, {})["blockers"]
    for change in (
        {"spelling": "INCOMPLETE"},
        {"punctuation": "ISSUES"},
        {"coverage": data["coverage"][:-1]},
    ):
        with pytest.raises(ValueError):
            assess(text, {**data, **change}, {})
    with pytest.raises(ValueError):
        Policy(lqe_weights={k: 0 for k in KEYS})
    with pytest.raises(ValueError):
        Policy(lqe_thresholds={"plot": 100})
