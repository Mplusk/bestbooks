"""Read-only provenance of source reviewer findings for scene triage."""

import copy
from types import SimpleNamespace

from . import archive_evidence, literature


def verify_findings(issues, steps, text):
    from .review_triage import reviewer_issues_match
    if not reviewer_issues_match(issues, steps, text):
        raise ValueError("Роль замечания не подтверждена исходным ответом")


def capture(report, run):
    selected = {}
    for role in ("continuity_reviewer", "style_reviewer"):
        candidates = [s for s in run.steps if isinstance(s, dict) and s.get("role") == role
                      and s.get("status") == "succeeded" and s.get("target_revision_id") == report.revision_id
                      and s.get("source_manifest_hash") == report.coverage.get("source_manifest_hash")]
        if not candidates:
            raise ValueError("Нет исходного ответа проверяющего")
        selected[role] = copy.deepcopy(candidates[-1])
    return {"report_id": report.id, "run_id": run.id, "project_id": report.project_id,
            "scene_id": report.scene_id, "revision_id": report.revision_id,
            "source": copy.deepcopy(run.source), "routing": copy.deepcopy(run.routing), "steps": selected}


def verify(bundle, report, revision):
    keys = {"report_id", "run_id", "project_id", "scene_id", "revision_id", "source", "routing", "steps"}
    if not isinstance(bundle, dict) or set(bundle) != keys:
        raise ValueError("Повреждена история разбора замечаний")
    archive_evidence.check_sensitive(bundle)
    if (bundle["report_id"] != report.id or bundle["scene_id"] != report.scene_id
        or bundle["revision_id"] != report.revision_id or bundle["source"].get("scene_revision_id") != report.revision_id
        or bundle["source"].get("project_id") != bundle["project_id"] or bundle["source"].get("scene_id") != report.scene_id
        or bundle["source"].get("text") != revision.text
        or literature.manifest_hash(bundle["source"]) != report.coverage.get("source_manifest_hash")
        or bundle["routing"].get("triage_method") != "triage-v1"):
        raise ValueError("Разбор замечаний не связан с исходной ревизией")
    selected = bundle["steps"]
    if not isinstance(selected, dict) or set(selected) != {"continuity_reviewer", "style_reviewer"}:
        raise ValueError("Нет обоих исходных проверяющих")
    for role, step in selected.items():
        if (not isinstance(step, dict) or step.get("role") != role or step.get("status") != "succeeded"
            or step.get("target_revision_id") != report.revision_id
            or step.get("source_manifest_hash") != report.coverage.get("source_manifest_hash")):
            raise ValueError("Замечание не связано с проверенной ревизией")
    reviewer_identities = [literature.scene_step_identity(SimpleNamespace(routing=bundle["routing"]), role, selected[role])
                           for role in ("continuity_reviewer", "style_reviewer")]
    if not all(reviewer_identities) or not literature.distinct_scene_reviewers(*reviewer_identities):
        raise ValueError("Не подтверждены две разные модели")
    verify_findings(report.issues, selected, revision.text)
