"""Inert historical evidence; never a source of executable checkpoint authority."""

from copy import deepcopy

from . import archive_evidence, literature


def build(run, plan, dispatch, checkpoint, validation):
    """Capture the exact persisted evidence for one review checkpoint.

    The caller must lock the project and run while assembling an archive.
    A hash proves internal consistency, not that an external provider signed it.
    """
    if not isinstance(run.steps, list):
        raise ValueError("Повреждена история запуска")
    commitment = checkpoint.commitment
    if not isinstance(commitment, dict):
        raise ValueError("Повреждена контрольная точка")
    indices = [i for i, record in enumerate(run.steps)
               if isinstance(record, dict) and literature.manifest_hash(record) == commitment.get("record_hash")]
    if len(indices) != 1:
        raise ValueError("Не найден точный результат этапа")
    i = indices[0]
    bundle = {"format": "review-stage-history-v1", "project_id": run.project_id,
              "run_id": run.id, "scene_id": run.scene_id, "kind": run.kind,
              "source": deepcopy(run.source), "routing": deepcopy(run.routing),
              "predecessors": deepcopy(run.steps[:i]), "record": deepcopy(run.steps[i]),
              "plan_id": plan.id, "plan": deepcopy(plan.plan), "plan_hash": plan.plan_hash,
              "dispatch_id": dispatch.id, "dispatch": deepcopy(dispatch.dispatch), "dispatch_hash": dispatch.dispatch_hash,
              "checkpoint_id": checkpoint.id, "checkpoint": deepcopy(commitment),
              "checkpoint_hash": checkpoint.commitment_hash,
              "validation": {"id": validation.id, "project_id": validation.project_id,
                             "scene_id": validation.scene_id, "revision_id": validation.revision_id,
                             "status": validation.status,
                             "coverage": deepcopy(validation.coverage), "issues": deepcopy(validation.issues)}}
    verify(bundle)
    return bundle


def verify(bundle, project_id=None, revision=None):
    expected = {"format", "project_id", "run_id", "scene_id", "kind", "source", "routing", "predecessors", "record", "plan_id", "plan", "plan_hash", "dispatch_id", "dispatch", "dispatch_hash", "checkpoint_id", "checkpoint", "checkpoint_hash", "validation"}
    if not isinstance(bundle, dict) or set(bundle) != expected or bundle.get("format") != "review-stage-history-v1":
        raise ValueError("Неизвестный формат истории этапа")
    archive_evidence.check_sensitive(bundle)
    p, c, r, v = bundle["plan"], bundle["checkpoint"], bundle["record"], bundle["validation"]
    if not all(isinstance(x, dict) for x in (p, c, r, v, bundle["source"], bundle["routing"])) or not isinstance(bundle["predecessors"], list):
        raise ValueError("Повреждены данные истории этапа")
    if (bundle["kind"] != "review" or (project_id is not None and bundle["project_id"] != project_id)
        or p.get("method") != "review-stage-plan-v1" or c.get("method") != "review-stage-checkpoint-v1"
        or p.get("project_id") != bundle["project_id"] or p.get("run_id") != bundle["run_id"]
        or p.get("scene_id") != bundle["scene_id"] or p.get("revision_id") != bundle["source"].get("scene_revision_id")
        or literature.manifest_hash(p) != bundle["plan_hash"] or c.get("plan_id") != bundle["plan_id"]
        or c.get("plan_hash") != bundle["plan_hash"] or literature.manifest_hash(c) != bundle["checkpoint_hash"]
        or c.get("dispatch_id") != bundle["dispatch_id"] or c.get("dispatch_hash") != bundle["dispatch_hash"]
        or literature.manifest_hash(bundle["dispatch"]) != bundle["dispatch_hash"]
        or bundle["dispatch"] != {"method": "review-stage-dispatch-v1", "plan_id": bundle["plan_id"], "plan_hash": bundle["plan_hash"],
                                   "request_hash": p.get("request_hash"), "prompt_hash": p.get("prompt_hash"), "schema_hash": p.get("schema_hash")}
        or p.get("source_manifest_hash") != literature.manifest_hash(bundle["source"])
        or p.get("routing_hash") != literature.manifest_hash(bundle["routing"])
        or p.get("predecessor_hashes") != [literature.manifest_hash(x) for x in bundle["predecessors"]]
        or p.get("source_snapshot") != bundle["source"] or p.get("routing_snapshot") != bundle["routing"]
        or p.get("predecessor_snapshot") != bundle["predecessors"]
        or p.get("role") not in {"continuity_reviewer", "style_reviewer"} or p.get("role") != r.get("role")
        or p.get("stage_index") != r.get("stage_index") or c.get("role") != r.get("role")
        or type(p.get("stage_index")) is not int or p["stage_index"] < 0
        or r.get("status") != "succeeded" or c.get("reusable") is not False
        or c.get("record_hash") != literature.manifest_hash(r) or c.get("output_hash") != literature.manifest_hash(r.get("output"))
        or p.get("request_hash") != r.get("source_hash") or p.get("prompt_hash") != r.get("prompt_sha256")
        or p.get("schema_hash") != r.get("schema_sha256") or c.get("transport") != r.get("transport")
        or c.get("validation_id") != v.get("id") or r.get("validation_id") != v.get("id")
        or v.get("project_id") != bundle["project_id"] or v.get("scene_id") != bundle["scene_id"]
        or v.get("revision_id") != p.get("revision_id") or v.get("status") != "INCONCLUSIVE"
        or not isinstance(v.get("coverage"), dict) or not isinstance(v.get("issues"), list)
        or v["coverage"].get("role") != r.get("role")
        or v["coverage"].get("branch_id") != bundle["source"].get("branch_id")):
        raise ValueError("История этапа не соответствует источнику и результату")
    primary = bundle["routing"].get("bindings", {}).get(r.get("role"), {})
    index = r.get("fallback_index")
    try:
        binding = primary if index is None else primary.get("fallbacks", [])[index]
    except (IndexError, TypeError):
        raise ValueError("Неверная связь с маршрутом") from None
    if (not isinstance(binding, dict) or p.get("binding_hash") != literature.manifest_hash(binding)
        or r.get("provider") != binding.get("provider") or r.get("model") != binding.get("model")
        or not isinstance(r.get("actual_model"), str) or not r.get("actual_model")
        or r.get("transport") not in {"provider", "test"}):
        raise ValueError("Маршрут этапа изменён")
    output = r.get("output")
    source_text = bundle["source"].get("text")
    if not isinstance(output, dict) or not isinstance(source_text, str) or not isinstance(output.get("findings", []), list):
        raise ValueError("Некорректный результат этапа")
    expected_issues = []
    for finding in output.get("findings", []):
        if not isinstance(finding, dict) or not isinstance(finding.get("quote", ""), str):
            raise ValueError("Некорректное замечание этапа")
        quote = finding.get("quote", "")
        expected_issues.append({**finding, "evidence_status": "verified_quote" if quote and quote in source_text else "INVALID_EVIDENCE"})
    expected_coverage = {"role": r["role"], "branch_id": bundle["source"].get("branch_id"),
                         "summary": str(output.get("summary", "")),
                         "reason": "Обязательные стадии и проверка evidence не завершены"}
    if v["issues"] != expected_issues or v["coverage"] != expected_coverage:
        raise ValueError("Сохранённый отчёт не соответствует ответу")
    if revision is not None and (revision.id != p.get("revision_id") or revision.scene_id != bundle["scene_id"]
                                 or revision.text != bundle["source"].get("text")
                                 or revision.sha256 != literature.digest(revision.text)):
        raise ValueError("Историческая ревизия изменена")
    return True


def build_attempt(run, plan, dispatch, checkpoint, validation):
    """Capture a completed or uncertain attempt as non-executable history."""
    p = plan.plan
    if (not isinstance(p, dict) or not isinstance(run.steps, list) or plan.run_id != run.id
        or plan.project_id != run.project_id or plan.fence != p.get("fence")
        or plan.stage_index != p.get("stage_index") or
        (dispatch is not None and (dispatch.project_id != run.project_id or dispatch.run_id != run.id
                                   or dispatch.fence != plan.fence or dispatch.plan_id != plan.id)) or
        (checkpoint is not None and (checkpoint.project_id != run.project_id or checkpoint.run_id != run.id
                                     or checkpoint.stage_index != plan.stage_index))):
        raise ValueError("Повреждён исходный план")
    matches = [step for step in run.steps if isinstance(step, dict)
               and step.get("attempt_fence") == plan.fence and step.get("stage_index") == plan.stage_index]
    if len(matches) > 1:
        raise ValueError("Неоднозначная история попытки")
    if checkpoint:
        if not validation or not dispatch:
            raise ValueError("Неполная контрольная точка")
        # Snapshot data belongs to the attempt, not the current mutable Run.
        from types import SimpleNamespace
        record = matches[0] if matches else None
        snapshot_run = SimpleNamespace(id=run.id, project_id=run.project_id, scene_id=run.scene_id, kind=run.kind,
                                       source=p.get("source_snapshot"), routing=p.get("routing_snapshot"),
                                       steps=[*p.get("predecessor_snapshot", []), record])
        completed = build(snapshot_run, plan, dispatch, checkpoint, validation)
    else:
        completed = None
    outcome = matches[0] if matches else None
    state = ("recorded" if completed else "unknown" if dispatch and (not outcome or outcome.get("error") == "unknown_remote_outcome")
             else "not_dispatched" if not dispatch and not outcome else "not_completed")
    bundle = {"format": "stage-attempt-history-v1", "project_id": run.project_id, "run_id": run.id,
              "scene_id": run.scene_id, "plan_id": plan.id, "plan": deepcopy(p), "plan_hash": plan.plan_hash,
              "dispatch_id": dispatch.id if dispatch else None,
              "dispatch": deepcopy(dispatch.dispatch) if dispatch else None,
              "dispatch_hash": dispatch.dispatch_hash if dispatch else None,
              "record": deepcopy(matches[0]) if matches else None,
              "record_hash": literature.manifest_hash(matches[0]) if matches else None,
              "state": state, "completed": completed}
    verify_attempt(bundle)
    return bundle


def verify_attempt(bundle, project_id=None, revision=None):
    fields = {"format", "project_id", "run_id", "scene_id", "plan_id", "plan", "plan_hash", "dispatch_id", "dispatch", "dispatch_hash", "record", "record_hash", "state", "completed"}
    if not isinstance(bundle, dict) or set(bundle) != fields or bundle.get("format") != "stage-attempt-history-v1":
        raise ValueError("Некорректная история попытки")
    archive_evidence.check_sensitive(bundle)
    p = bundle["plan"]
    if (not isinstance(p, dict) or p.get("method") != "review-stage-plan-v1"
        or literature.manifest_hash(p) != bundle["plan_hash"] or p.get("project_id") != bundle["project_id"]
        or (project_id is not None and bundle["project_id"] != project_id) or p.get("run_id") != bundle["run_id"]
        or p.get("scene_id") != bundle["scene_id"] or type(p.get("fence")) is not int
        or type(p.get("stage_index")) is not int or p["stage_index"] < 0
        or p.get("role") not in {"continuity_reviewer", "style_reviewer"}
        or not isinstance(p.get("source_snapshot"), dict) or not isinstance(p.get("routing_snapshot"), dict)
        or not isinstance(p.get("predecessor_snapshot"), list)
        or p["source_snapshot"].get("project_id") != bundle["project_id"]
        or p["source_snapshot"].get("scene_id") != bundle["scene_id"]
        or p["source_snapshot"].get("scene_revision_id") != p.get("revision_id")
        or p.get("source_manifest_hash") != literature.manifest_hash(p["source_snapshot"])
        or p.get("routing_hash") != literature.manifest_hash(p["routing_snapshot"])
        or p.get("predecessor_hashes") != [literature.manifest_hash(x) for x in p["predecessor_snapshot"]]):
        raise ValueError("Снимок попытки повреждён")
    sequence = p["routing_snapshot"].get("sequence")
    if not isinstance(sequence, list) or p["stage_index"] >= len(sequence) or sequence[p["stage_index"]] != p["role"]:
        raise ValueError("Этап не соответствует сохранённой последовательности")
    primary = p["routing_snapshot"].get("bindings", {}).get(p["role"])
    if not isinstance(primary, dict) or not isinstance(primary.get("fallbacks", []), list):
        raise ValueError("Нет назначения модели для этапа")
    bindings = [primary, *(primary.get("fallbacks") or [])]
    if not any(isinstance(item, dict) and literature.manifest_hash(item) == p.get("binding_hash") for item in bindings):
        raise ValueError("Нет исходного назначения модели")
    if revision is not None and (revision.id != p.get("revision_id") or revision.scene_id != bundle["scene_id"]
                                 or revision.text != p["source_snapshot"].get("text")
                                 or revision.sha256 != literature.digest(revision.text)):
        raise ValueError("Историческая ревизия изменена")
    d = bundle["dispatch"]
    if d is None:
        if bundle["dispatch_id"] is not None or bundle["dispatch_hash"] is not None:
            raise ValueError("Неполные данные отправки")
    elif (not isinstance(d, dict) or not isinstance(bundle["dispatch_id"], str)
          or literature.manifest_hash(d) != bundle["dispatch_hash"]
          or d != {"method": "review-stage-dispatch-v1", "plan_id": bundle["plan_id"], "plan_hash": bundle["plan_hash"],
                   "request_hash": p.get("request_hash"), "prompt_hash": p.get("prompt_hash"), "schema_hash": p.get("schema_hash")}):
        raise ValueError("Данные отправки повреждены")
    r = bundle["record"]
    if (r is None and bundle["record_hash"] is not None) or (r is not None and literature.manifest_hash(r) != bundle["record_hash"]):
        raise ValueError("Запись исхода попытки изменена")
    if r is not None and (not isinstance(r, dict) or r.get("attempt_fence") != p["fence"]
                          or r.get("stage_index") != p["stage_index"] or r.get("role") != p["role"]
                          or r.get("status") not in {"succeeded", "failed", "deferred", "invalid_quote", "model_version_changed", "checkpoint_invalid"}):
        raise ValueError("Результат не привязан к попытке")
    c = bundle["completed"]
    if c is not None:
        if d is None or r is None or not isinstance(c, dict) or c.get("plan_id") != bundle["plan_id"] or c.get("record") != r:
            raise ValueError("Контрольная точка не связана с попыткой")
        verify(c, project_id, revision)
    elif r is not None and r.get("status") in {"succeeded", "reused"}:
        raise ValueError("Успешный результат не имеет контрольной точки")
    state = ("recorded" if c else "unknown" if d and (not r or r.get("error") == "unknown_remote_outcome")
             else "not_dispatched" if not d and not r else "not_completed")
    if bundle["state"] != state:
        raise ValueError("Неверное состояние попытки")
    return True
