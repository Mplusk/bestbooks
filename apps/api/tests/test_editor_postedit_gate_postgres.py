"""Protected review of the first edited revision on PostgreSQL."""
import pytest

from test_job_model_trace import trace_job  # noqa:F401
from test_private_workspace import site  # noqa:F401
from test_real_initial_edit_cycle import test_real_existing_scene_reaches_postedit_review as exercise_cycle
from test_scene_resume import v2_real_migrations  # noqa:F401


@pytest.mark.parametrize('target', [103, 104, 105, 106, 107, 108, 109, 110, 111, 112, 113, 114, 115, 116])
def test_editor_postedit_gate_postgres(trace_job, monkeypatch, tmp_path, target, request):
    exercise_cycle(trace_job, monkeypatch, tmp_path, target, request)
