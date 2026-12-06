"""Bind a scene's frozen POV to the validation used by its canon commit."""

import copy
from sqlalchemy import select

from .literature import manifest_hash


def verify(proof, commit, project_id, scene_id, revision_id, text, frame, report=None):
    keys = {"run_id", "run_kind", "source", "final_step"}
    if not isinstance(proof, dict) or set(proof) != keys:
        raise ValueError("Нет доказательства исторической точки зрения")
    if (not isinstance(proof["run_id"], str) or not proof["run_id"]
        or proof["run_kind"] not in {"write", "review"}):
        raise ValueError("Нет исходного запуска проверки сцены")
    source, step = proof["source"], proof["final_step"]
    output = step.get("output") if isinstance(step, dict) else None
    coverage = output.get("coverage") if isinstance(output, dict) else None
    if (not isinstance(source, dict) or not isinstance(coverage, dict)
        or not isinstance(source.get("world"), dict) or source["world"].get("frame") != frame
        or source.get("project_id") != project_id or source.get("scene_id") != scene_id
        or source.get("scene_revision_id") != revision_id or source.get("text") != text
        or source.get("branch_id") is not None
        or step.get("role") != "final_validate" or step.get("status") != "PASS"
        or output.get("id") != commit["validation_id"] or output.get("status") != "PASS"
        or output.get("scene_id") != scene_id or output.get("revision_id") != revision_id
        or not isinstance(output.get("issues"), list)
        or coverage.get("kind") != "final_validation" or coverage.get("branch_id") is not None
        or coverage.get("not_run") != [] or coverage.get("base_canon_head_id") != commit["parent_id"]
        or coverage.get("source_manifest_hash") != manifest_hash(source)):
        raise ValueError("Точка зрения не подтверждена исходной проверкой канона")
    if report is not None:
        public_coverage = {key: value for key, value in report.coverage.items()
                           if key != "archived_story_event_bundle"}
        if (report.id != commit["validation_id"] or report.scene_id != scene_id
            or report.revision_id != revision_id or report.status != "PASS"
            or output["issues"] != report.issues or coverage != public_coverage):
            raise ValueError("Проверка точки зрения не совпадает с принятым отчётом")
    return True


def capture(db, commit, revision, frame):
    from .jobs import Run
    from .literature import Validation

    report = db.get(Validation, commit.validation_id)
    if not report or report.project_id != commit.project_id:
        raise ValueError("Нет исходного принятого отчёта")
    candidates = [(run, step) for run in db.scalars(select(Run).where(
        Run.project_id == commit.project_id, Run.scene_id == commit.scene_id)).all()
        for step in (run.steps or []) if isinstance(step, dict)
        and step.get("role") == "final_validate" and isinstance(step.get("output"), dict)
        and step["output"].get("id") == report.id]
    if len(candidates) != 1:
        raise ValueError("Исходный запуск проверки точки зрения отсутствует или неоднозначен")
    run, step = candidates[0]
    proof = {"run_id": run.id, "run_kind": run.kind, "source": copy.deepcopy(run.source),
             "final_step": copy.deepcopy(step)}
    commit_info = {"validation_id": commit.validation_id, "parent_id": commit.parent_id}
    verify(proof, commit_info, commit.project_id, commit.scene_id, commit.revision_id,
           revision.text, frame, report)
    return proof
