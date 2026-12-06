"""Exercise archive races on the local test database with a synthetic call."""
import pytest

from test_private_workspace import site  # noqa:F401
from test_review_reuse_postgres import test_worker_reuse_project_archived_during_synthetic_call as exercise_archived_call


@pytest.mark.parametrize(('unknown', 'cancel'), [(False, False), (True, False), (True, True)])
def test_archived_call_preserves_provider_outcome(site, monkeypatch, unknown, cancel):
    _, _, factory = site
    exercise_archived_call(factory, monkeypatch, unknown, cancel)
