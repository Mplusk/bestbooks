#!/usr/bin/env python3
"""One partition of pytest's testpaths: selected files or the complement."""
import sys
from pathlib import Path

GROUPS = {
    "writer-branch": (
        "tests/test_scene_resume.py",
        "tests/test_scene_resume_postgres.py",
        "tests/test_scene_branch_contract_postgres.py",
        "tests/test_branch_pipeline_api_postgres.py",
        "tests/test_branch_style_confirmation_postgres.py",
        "tests/test_branch_specialist_provenance_postgres.py",
    ),
    "editor": (
        "tests/test_real_initial_edit_cycle.py",
        "tests/test_editor_pipeline_boundaries.py",
        "tests/test_editor_ancestry_archive.py",
        "tests/test_editor_ancestry.py",
        "tests/test_editor_attempt_budget.py",
        "tests/test_editor_style.py",
        "tests/test_lqe_regression.py",
    ),
    "editor-postedit": ("tests/test_editor_postedit_gate_postgres.py",),
    "editor-second-cycle": ("tests/test_second_editor_cycle_postgres.py",),
    "editor-second-cycle-final": ("tests/test_second_editor_cycle_final_postgres.py",),
    "editor-second-resume": ("tests/test_second_editor_resume_postgres.py",),
    "editor-second-resume-final": ("tests/test_second_editor_resume_final_postgres.py",),
    "editor-second-resume-early": ("tests/test_second_editor_resume_early_postgres.py",),
    "editor-second-resume-rechecks": ("tests/test_second_editor_resume_rechecks_postgres.py",),
    "editor-early-archive": (
        "tests/test_early_second_archive_postgres.py",
        "tests/test_stage18_resume_archive_postgres.py",
    ),
    "editor-literary-retry": ("tests/test_literary_quote_retry_postgres.py",),
    "editor-archive": (
        "tests/test_second_style_archive_postgres.py",
        "tests/test_second_quality_archive_postgres.py",
        "tests/test_second_verifier_archive_postgres.py",
    ),
}


def arguments(group, root):
    files = [path for paths in GROUPS.values() for path in paths]
    if len(set(files)) != len(files):
        raise ValueError("A test file occurs in more than one group")
    for path in files:
        if not (root / path).is_file() or not path.startswith("tests/test_") or not path.endswith(".py"):
            raise ValueError(f"Invalid or missing test file: {path}")
    if group == "remaining":
        return [f"--ignore={path}" for path in files]
    return list(GROUPS[group])


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in (*GROUPS, "remaining"):
        raise SystemExit("Expected one known pytest partition")
    print("\n".join(arguments(sys.argv[1], Path(__file__).resolve().parents[1] / "apps/api")))
