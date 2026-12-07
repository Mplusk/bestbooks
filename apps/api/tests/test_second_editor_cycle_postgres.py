"""Second editor cycle with synthetic responses and PostgreSQL guards."""
import pytest

from test_job_model_trace import trace_job  # noqa:F401
from test_private_workspace import site  # noqa:F401
from test_real_initial_edit_cycle import test_real_existing_scene_reaches_postedit_review as exercise_cycle
from test_scene_resume import v2_real_migrations  # noqa:F401


@pytest.mark.parametrize('target', [117, 118, 119, 120, 121, 122, 123, 124, 125, 126, 127])
def test_second_editor_cycle_postgres(trace_job, monkeypatch, tmp_path, target, request):
    exercise_cycle(trace_job, monkeypatch, tmp_path, target, request)
