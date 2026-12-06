"""Read-only replay of a previous-scene disclosure and dependent writer calls."""

import copy
import hashlib
import json
from types import SimpleNamespace

from . import archive_evidence, literature, scene_disclosure

COMMIT_FIELDS = ("id", "branch_id", "parent_id", "scene_id", "revision_id", "validation_id", "snapshot", "fact_ids")


def verify(bundle, data):
    keys = {"id", "project_id", "target_scene_id", "status", "phase", "snapshot", "snapshot_hash",
            "first_result", "second_result", "error", "created_at", "writers"}
    if not isinstance(bundle, dict) or set(bundle) != keys:
        raise ValueError("Повреждена история раскрытия сцены")
    archive_evidence.check_sensitive(bundle)
    snapshot = bundle["snapshot"]
    if (not isinstance(snapshot, dict) or literature.manifest_hash(snapshot) != bundle["snapshot_hash"]
        or bundle["project_id"] != data.source_project_id
        or snapshot.get("project_id") != bundle["project_id"]
        or snapshot.get("target_scene_id") != bundle["target_scene_id"]):
        raise ValueError("Не подтверждён снимок раскрытия")
    scene_disclosure.verify_snapshot(snapshot)
    scenes = {x.id: x for x in data.scenes}
    revisions = {x.id: x for x in data.revisions}
    commits = {x.id: x for x in data.canon_commits}
    reports = {x.id: x for x in data.validations}
    branches = {x.id: x for x in data.branches}
    target, previous = scenes.get(snapshot["target_scene_id"]), scenes.get(snapshot["previous_scene_id"])
    prev_rev, target_rev = revisions.get(snapshot["previous_revision_id"]), revisions.get(snapshot["target_revision_id"])
    if (not target or not previous or target.book_id != previous.book_id or snapshot.get("book_id") != target.book_id
        or any(row.get("scene_id") not in scenes or scenes[row["scene_id"]].book_id != target.book_id
               for row in snapshot.get("scene_order_snapshot", []))
        or not prev_rev or prev_rev.scene_id != previous.id or prev_rev.text != snapshot["previous_text"]
        or prev_rev.sha256 != snapshot["previous_sha256"] or literature.digest(prev_rev.text) != prev_rev.sha256
        or not target_rev or target_rev.scene_id != target.id
        or snapshot["target_source"].get("text") != target_rev.text
        or literature.digest(target_rev.text) != target_rev.sha256):
        raise ValueError("Ревизии раскрытия отсутствуют или изменены")
    branch = branches.get(snapshot["main_branch_id"])
    if not branch or not branch.is_main:
        raise ValueError("Исходная ветка раскрытия не подтверждена")
    for label, key in (("source_commit", "source_commit_id"), ("head_commit", "canon_head_id")):
        record = commits.get(snapshot[key])
        if not record:
            raise ValueError("Нет снимка канона раскрытия")
        frozen = {"project_id": bundle["project_id"], **{name: getattr(record, name) for name in COMMIT_FIELDS}}
        if frozen != snapshot[label]:
            raise ValueError("Изменён снимок канона раскрытия")
    cursor, visited, found = snapshot["canon_head_id"], set(), False
    while cursor and cursor not in visited:
        visited.add(cursor)
        commit = commits.get(cursor)
        if (not commit or commit.branch_id != branch.id or not isinstance(commit.snapshot, dict)
            or commit.snapshot.get(previous.id, {}).get("accepted_revision_id") != prev_rev.id):
            raise ValueError("Повреждена цепочка канона раскрытия")
        if commit.scene_id == previous.id:
            report = reports.get(commit.validation_id)
            if (commit.revision_id != prev_rev.id or not report or report.scene_id != previous.id
                or report.revision_id != prev_rev.id or report.status != "PASS"):
                raise ValueError("Предыдущая сцена не подтверждена")
        if cursor == snapshot["source_commit_id"]:
            found = True
            break
        cursor = commit.parent_id
    if not found:
        raise ValueError("История принятия предыдущей сцены не найдена")
    from .historical_scene_frame import verify as verify_historical_frame
    report = reports.get(snapshot["source_commit"]["validation_id"])
    if not report:
        raise ValueError("Нет исходного отчёта предыдущей сцены")
    provenance = snapshot["previous_frame_provenance"]
    verify_historical_frame(provenance, snapshot["source_commit"], bundle["project_id"], previous.id,
                            prev_rev.id, prev_rev.text, snapshot["previous_frame"], report)
    parents = [h.data for h in data.history if h.kind == "run" and h.data.get("origin_ref") == provenance["run_id"]]
    if (len(parents) != 1 or parents[0].get("scene_id") != previous.id
        or parents[0].get("operation") != provenance["run_kind"]):
        raise ValueError("Исторический запуск точки зрения отсутствует")
    status = bundle["status"]
    allowed = {"queued", "running", "paused_stale", "paused_review", "paused_provider", "failed",
               "unknown_remote_outcome", "cancelled", "INCONCLUSIVE", "succeeded"}
    if status not in allowed:
        raise ValueError("Неизвестный статус раскрытия")
    if status == "succeeded":
        scene_disclosure.verify_portable(snapshot, bundle["first_result"], bundle["second_result"])
    if not isinstance(bundle["writers"], list):
        raise ValueError("Повреждён список использований раскрытия")
    seen = set()
    for trace in bundle["writers"]:
        if (not isinstance(trace, dict) or set(trace) != {"id", "project_id", "scene_id", "kind", "status",
            "instructions", "binding", "writer_context", "writer_context_sha256", "steps"}
            or trace["id"] in seen or trace["project_id"] != bundle["project_id"]
            or trace["scene_id"] != target.id or trace["kind"] != "write"
            or not isinstance(trace["steps"], list) or not isinstance(trace["instructions"], str)):
            raise ValueError("Повреждена связь с задачей автора")
        seen.add(trace["id"])
        context = trace["writer_context"]
        prior = context.get("previous_scene") if isinstance(context, dict) else None
        if (not isinstance(prior, dict) or literature.manifest_hash(context) != trace["writer_context_sha256"]
            or prior.get("disclosure_proof") != {"id": bundle["id"], "snapshot_hash": bundle["snapshot_hash"]}
            or prior.get("scene_id") != previous.id or prior.get("revision_id") != prev_rev.id
            or prior.get("sha256") != prev_rev.sha256 or prior.get("text") != prev_rev.text):
            raise ValueError("Задача автора связана с другим раскрытием")
        for step in trace["steps"]:
            if not isinstance(step, dict) or step.get("role") != "writer":
                raise ValueError("Повреждён этап автора")
            if step.get("status") != "succeeded":
                continue
            included = step.get("writer_context_included")
            if type(included) is not bool or step.get("writer_context_sha256") != trace["writer_context_sha256"]:
                raise ValueError("Нет подтверждения передачи контекста")
            if step.get("transport") not in {"provider", "test"}:
                raise ValueError("Нет происхождения вызова автора")
            if (step.get("transport") == "provider"
                and not literature.scene_step_identity(SimpleNamespace(routing={"bindings": {"writer": trace["binding"]}}), "writer", step)):
                raise ValueError("Не подтверждён маршрут вызова автора")
            if included and status != "succeeded":
                raise ValueError("Автор использовал неподтверждённое раскрытие")
            source = snapshot["target_source"]
            excluded = {"extractor_entity_hints", "style_scene_word_count", "voice_reference", "accepted_scene_anchor_evidence"}
            model_source = {k: v for k, v in source.items() if k not in excluded}
            if included:
                model_source["writer_context"] = context
            payload = json.dumps({"источники": model_source, "указания_автора": trace["instructions"],
                                  "извлечения": None}, ensure_ascii=False, separators=(",", ":"))
            if step.get("source_hash") != hashlib.sha256(payload.encode()).hexdigest():
                raise ValueError("Вход автора не совпадает с раскрытием")
            for result_id in (step.get("result_revision_id"), step.get("variant_revision_id")):
                if result_id:
                    revision = revisions.get(result_id)
                    if not revision or revision.scene_id != target.id or revision.text != step.get("output"):
                        raise ValueError("Результат автора не соответствует ревизии")
    return bundle


def capture(task, writers):
    """Freeze inert proof and its writer traces; no jobs are restored."""
    traces = []
    for run in writers:
        routing = run.routing if isinstance(run.routing, dict) else {}
        context = routing.get("writer_context")
        prior = context.get("previous_scene") if isinstance(context, dict) else None
        proof = prior.get("disclosure_proof") if isinstance(prior, dict) else None
        if not isinstance(proof, dict) or proof.get("id") != task.id:
            continue
        traces.append({"id": run.id, "project_id": run.project_id, "scene_id": run.scene_id,
                       "kind": run.kind, "status": run.status, "instructions": run.instructions,
                       "binding": copy.deepcopy(routing.get("bindings", {}).get("writer")),
                       "writer_context": copy.deepcopy(context),
                       "writer_context_sha256": routing.get("writer_context_sha256"),
                       "steps": copy.deepcopy([step for step in run.steps if isinstance(step, dict) and step.get("role") == "writer"])})
    return {"id": task.id, "project_id": task.project_id, "target_scene_id": task.target_scene_id,
            "status": task.status, "phase": task.phase, "snapshot": copy.deepcopy(task.snapshot),
            "snapshot_hash": task.snapshot_hash, "first_result": copy.deepcopy(task.first_result),
            "second_result": copy.deepcopy(task.second_result), "error": task.error,
            "created_at": task.created_at, "writers": traces}
