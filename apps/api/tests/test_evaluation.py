import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
import pytest
from bookfactory.evaluation import corpus_dir, formal, load_cases


def test_pinned_corpus_and_formal_cases():
    if not corpus_dir().exists():
        pytest.skip("Corpus is verified by the repository-level eval target")
    report = formal()
    assert report["passed"] == report["total"] == 40
    groups = [load_cases(g) for g in ("development", "holdout", "correct", "english")]
    assert [len(g) for g in groups] == [30, 30, 20, 20]
    ids = [c["id"] for group in groups for c in group]
    assert len(set(ids)) == len(ids)
    assert sum(c["label"] == "correct" for group in groups[:2] for c in group) >= 15
