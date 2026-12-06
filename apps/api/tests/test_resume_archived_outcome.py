"""Exercise archive races on the local test database with a synthetic call."""
import pytest

from test_private_workspace import site  # noqa:F401
from test_review_reuse_postgres import test_worker_reuse_project_archived_during_synthetic_call as exercise_archived_call
from test_postedit_pipeline_postgres import test_late_postedit_response_is_only_history as exercise_late_response
from test_job_model_trace import trace_job  # noqa:F401


@pytest.mark.parametrize(('unknown', 'cancel'), [(False, False), (True, False), (True, True)])
def test_archived_call_preserves_provider_outcome(site, monkeypatch, unknown, cancel):
    _, _, factory = site
    exercise_archived_call(factory, monkeypatch, unknown, cancel)


@pytest.mark.parametrize(('change','target'), [('accepted_head','extractor'), ('fact','continuity_reviewer')])
def test_active_call_preserves_unknown_evidence(trace_job, monkeypatch, change, target):
    # Reuse the same synthetic barriers locally; PG runs the original test.
    exercise_late_response(trace_job, monkeypatch, change, target, True)
