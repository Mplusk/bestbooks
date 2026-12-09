import hashlib
import json
import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
import pytest
from bookfactory.evaluation import ACTIVE_CORPUS_VERSION, ACTIVE_MANIFEST, corpus_dir, formal, load_cases


def test_pinned_corpus_and_formal_cases():
    if not corpus_dir().exists():
        pytest.skip("Corpus is verified by the repository-level eval target")
    report = formal()
    assert report["corpus_version"] == ACTIVE_CORPUS_VERSION == 2
    assert report["passed"] == report["total"] == 40
    groups = [load_cases(g) for g in ("development", "holdout", "correct", "english")]
    assert [len(g) for g in groups] == [30, 30, 20, 20]
    ids = [c["id"] for group in groups for c in group]
    assert len(set(ids)) == len(ids)
    assert sum(c["label"] == "correct" for group in groups[:2] for c in group) >= 15

    # v1 manifest remains immutable and still matches all frozen corpus files.
    root = corpus_dir()
    v1 = json.loads((root / "manifests/v1.json").read_text(encoding="utf-8"))
    v2 = json.loads((root / ACTIVE_MANIFEST).read_text(encoding="utf-8"))
    assert v1["sha256"] == v2["sha256"]
    for rel, expected in v1["sha256"].items():
        assert hashlib.sha256((root / rel).read_bytes()).hexdigest() == expected

    # v2 attaches §13.7 ambiguity metadata only to designated dual-axis cases.
    holdout_by_id = {c["id"]: c for c in groups[1]}
    assert holdout_by_id["H-03"]["acceptable_categories"] == ["time"]
    assert holdout_by_id["H-10"]["acceptable_categories"] == ["time"]
    assert holdout_by_id["H-19"]["acceptable_categories"] == ["inventory"]
    assert "acceptable_categories" not in holdout_by_id["H-01"]
    assert "acceptable_categories" not in holdout_by_id["H-12"]

