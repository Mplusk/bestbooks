"""Malformed provider output must not turn a review into a worker exception."""

import os
import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory.intention_audit_evidence import validate_intention_coverage


ROW = {"fact_id": "f", "revision_id": "r", "evidence_hash": "a" * 64,
       "quote": "Цитата", "value": "намерение", "actor_entity_id": "actor",
       "calendar_id": "story", "at": "10", "layer": "reality", "visibility": "actor_only"}


@pytest.mark.parametrize("bad", [None, [], {}, 0, True, "", "unknown"])
def test_invalid_fact_id_is_inconclusive_without_throwing(bad):
    problems, failed = validate_intention_coverage([ROW], [{"fact_id": bad}])
    assert problems and not failed


@pytest.mark.parametrize("name", ["fact_id", "revision_id", "evidence_hash", "quote", "value", "actor_entity_id", "calendar_id", "at"])
def test_missing_manifest_fields_fail_closed(name):
    problems, failed = validate_intention_coverage([{**ROW, name: ""}], [])
    assert problems == ["INTENTION_MANIFEST_INVALID"] and not failed
