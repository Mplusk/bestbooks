"""Worker, HTTP history and portable archive using only synthetic model transport."""
import copy
import io
import json
import zipfile

import pytest
from sqlalchemy import select

from bookfactory import jobs, scene_quote_retry, scene_stage_evidence as proof
from bookfactory.archive_full import Archive, validate_archive
from test_job_model_trace import trace_job  # noqa: F401
from test_private_workspace import P, site  # noqa: F401
from test_real_initial_edit_cycle import test_real_existing_scene_reaches_postedit_review as exercise_cycle
from test_restore_original_ids import client_for, post_archive
from test_scene_resume import v2_real_migrations  # noqa: F401


def archived_attempts(payload):
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        document = json.loads(archive.read("project.json"))
    return {
        bundle["id"]: bundle
        for item in document["history"]
        if (bundle := item["data"].get("archived_scene_stage_evidence"))
        and any(entry["kind"] in {"quote_reject", "quote_retry"} for entry in bundle["entries"])
    }


def test_quote_retries_keep_both_attempts_and_continue_full_second_cycle(trace_job, monkeypatch, tmp_path, request):
    client, factory, project, _, _, _ = trace_job
    request.node.bookfactory_quote_retry = []
    original_execute = jobs.execute.run

    def require_evidence(operation):
        def checked(*args, **kwargs):
            try:
                return operation(*args, **kwargs)
            except ValueError as exc:
                pytest.fail(f"Synthetic worker failed at {operation.__name__}: {exc}")
        return checked

    for name in ("record_rejection", "prior_rejection", "mark_retry", "verify_retry_request"):
        monkeypatch.setattr(scene_quote_retry, name, require_evidence(getattr(scene_quote_retry, name)))

    def execute_with_retry(run_id):
        original_execute(run_id)
        with factory() as db:
            run = db.get(jobs.Run, run_id)
            retry = run.status == "queued" and db.scalar(
                select(proof.SceneStageEvidence.id).where(
                    proof.SceneStageEvidence.run_id == run_id,
                    proof.SceneStageEvidence.fence == run.fence,
                    proof.SceneStageEvidence.kind == "quote_reject",
                )
            )
            if retry:
                assert len(run.steps) == run.stage
        if retry:
            original_execute(run_id)

    monkeypatch.setattr(jobs.execute, "run", execute_with_retry)
    exercise_cycle(trace_job, monkeypatch, tmp_path, 127, request)
    assert request.node.bookfactory_quote_retry == [
        ("reviewer2", False), ("reviewer2", True), ("reviewer", False), ("reviewer", True),
    ]
    with factory() as db:
        run = db.scalar(select(jobs.Run).where(jobs.Run.project_id == project, jobs.Run.kind == "write"))
        assert run.status == "succeeded"
        assert [step["status"] for step in run.steps if step["role"] == "quality"] == ["succeeded"] * 3
        run_id = run.id
    detail = client.get(P + f"/jobs/{run_id}")
    assert detail.status_code == 200
    for stage in (4, 23):
        records = [step for step in detail.json()["steps"] if step.get("stage_index") == stage]
        assert [step["status"] for step in records] == ["invalid_quote", "succeeded"]
        assert {step["transport"] for step in records} == {"test"}

    archive = client.get(P + f"/projects/{project}/archive-export?include_evidence=true")
    assert archive.status_code == 200, archive.text
    attempts = archived_attempts(archive.content)
    assert len(attempts) == 4
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        document = json.loads(zipped.read("project.json"))
    for kind in ("quote_reject", "quote_retry"):
        damaged = copy.deepcopy(document)
        bundle = next(item["data"]["archived_scene_stage_evidence"]
                      for item in damaged["history"]
                      if item["data"].get("archived_scene_stage_evidence")
                      and any(e["kind"] == kind for e in item["data"]["archived_scene_stage_evidence"]["entries"]))
        bundle["entries"] = [entry for entry in bundle["entries"] if entry["kind"] != kind]
        with pytest.raises(ValueError):
            validate_archive(Archive.model_validate(damaged), allow_original_canon=True)
    restored, engine = client_for(tmp_path / "literary-quote-retry.db")
    try:
        imported = post_archive(restored, archive.content)
        assert imported.status_code == 201, imported.text
        repeated = restored.get(P + f"/projects/{project}/archive-export?include_evidence=true")
        assert repeated.status_code == 200, repeated.text
        assert archived_attempts(repeated.content) == attempts
    finally:
        restored.close()
        engine.dispose()
