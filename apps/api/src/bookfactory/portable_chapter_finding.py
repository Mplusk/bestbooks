"""Read-only portable chapter-finding reviews; never restore executable tasks."""

from . import archive_evidence, chapter_finding_adjudication as review, independent_audits
from .literature import manifest_hash


def verify(bundle, project_id, chapters, revisions):
    keys = {"id", "project_id", "audit_id", "chapter_id", "side", "status", "snapshot",
            "snapshot_sha256", "result", "error", "created_at", "chapter_manifest",
            "primary_report", "verification_report", "primary_binding", "verification_binding",
            "primary_status", "verification_status", "prompt", "schema"}
    if not isinstance(bundle, dict) or set(bundle) != keys:
        raise ValueError("Повреждён архив проверки замечаний")
    archive_evidence.check_sensitive(bundle)
    if (bundle["project_id"] != project_id or bundle["chapter_id"] not in chapters
        or bundle["side"] not in {"primary", "verification"}
        or bundle["status"] not in {"queued", "running", "paused_stale", "unknown_remote_outcome", "INCONCLUSIVE", "succeeded"}
        or bundle["primary_status"] not in {"PASS", "FAIL"}
        or bundle["verification_status"] not in {"PASS", "FAIL"}):
        raise ValueError("Не подтверждён источник проверки замечаний")
    snapshot, chapter = bundle["snapshot"], bundle["chapter_manifest"]
    if not isinstance(snapshot, dict) or manifest_hash(snapshot) != bundle["snapshot_sha256"]:
        raise ValueError("Изменился снимок проверки замечаний")
    validator_version = snapshot.get("validator_version", review.VALIDATOR_V1)
    if validator_version not in {review.VALIDATOR_V1, review.VALIDATOR_VERSION}:
        raise ValueError("Неизвестная версия проверки замечаний")
    if (chapter.get("project_id") != project_id or chapter.get("chapter_id") != bundle["chapter_id"]
        or chapter.get("binding") != bundle["primary_binding"]
        or snapshot.get("prompt_sha256") != manifest_hash(bundle["prompt"])
        or snapshot.get("schema_sha256") != manifest_hash(bundle["schema"])):
        raise ValueError("Неверный снимок главы или инструкции")
    if not isinstance(chapter.get("scenes"), list) or not chapter["scenes"]:
        raise ValueError("В снимке главы отсутствуют сцены")
    for scene in chapter["scenes"]:
        rev = revisions.get(scene.get("revision_id"))
        if (not rev or rev.scene_id != scene.get("scene_id") or rev.text != scene.get("source", {}).get("text")
            or rev.sha256 != scene.get("sha256")):
            raise ValueError("Ревизия замечания не совпадает с архивом")
    primary, secondary = bundle["primary_report"], bundle["verification_report"]
    if (not independent_audits.different(primary, secondary)
        or not independent_audits.matches_pinned(primary, secondary, bundle["verification_binding"])
        or secondary.get("independent_review_method") != independent_audits.BLIND_AUDIT_METHOD):
        raise ValueError("Нет независимых исходных оценок")
    from . import lqe_chapters
    for existing, binding, status in ((primary, bundle["primary_binding"], bundle["primary_status"]),
                                      (secondary, bundle["verification_binding"], bundle["verification_status"])):
        if not isinstance(existing, dict) or "segments" in existing:
            raise ValueError("Неподдерживаемый исходный отчёт")
        output = existing["output"]
        if (binding.get("quote_protocol") == "chapter-passage-ids-v1"
            and output.get("_passage_method") != "chapter-passage-ids-v1"):
            raise ValueError("Отсутствуют исходные ссылки на цитаты")
        reconstructed = lqe_chapters.assess(chapter, output)
        stored = {k: v for k, v in existing.items()
                  if k not in ("independent_review_method", "first_invalid", "retry_instruction")}
        expected_status = "FAIL" if reconstructed["quality"]["blockers"] else "PASS"
        if reconstructed != stored or status != expected_status:
            raise ValueError("Исходный отчёт главы изменён")
    author, other = (primary, secondary) if bundle["side"] == "primary" else (secondary, primary)
    binding = bundle["verification_binding"] if bundle["side"] == "primary" else bundle["primary_binding"]
    authors, reviewers = independent_audits.actual_models(author), independent_audits.actual_models(other)
    if (snapshot.get("binding") != binding or authors != {snapshot.get("author_model")}
        or reviewers != {snapshot.get("reviewer_model")}
        or snapshot.get("request") != review.manifest(chapter, author)):
        raise ValueError("Доказательство не связано с исходным замечанием")
    result, status = bundle["result"], bundle["status"]
    if result is not None:
        if (not isinstance(result, dict) or set(result) not in (
                {"method", "snapshot_sha256", "actual_model", "response_id", "transport", "output"},
                {"method", "snapshot_sha256", "actual_model", "response_id", "transport", "output", "validation_error"})
            or result.get("method") != review.METHOD
            or result.get("snapshot_sha256") != bundle["snapshot_sha256"]
            or result.get("transport") not in {"provider", "test"}):
            raise ValueError("Повреждён результат проверки замечаний")
        if "validation_error" in result:
            if (status != "INCONCLUSIVE"
                or result["validation_error"] not in review.VALIDATION_ERRORS | {"Неверная структура ответа"}
                or result["validation_error"] != bundle["error"]
                or review.safe_identifier(result["actual_model"]) != result["actual_model"]
                or review.safe_identifier(result["response_id"]) != result["response_id"]
                or review.safe_unverified_output(result["output"]) != result["output"]):
                raise ValueError("Повреждён непроверенный результат")
            return bundle
        checked = review.validate(snapshot["request"], result.get("output"),
            author_model=snapshot["author_model"], requested_model=binding["model"],
            actual_model=result.get("actual_model"), resolved_model=snapshot["reviewer_model"],
            validator_version=validator_version)
        if checked != result.get("output"):
            raise ValueError("Повреждён ответ проверки замечаний")
        expected = "INCONCLUSIVE" if any(d["verdict"] == "INCONCLUSIVE" for d in checked["decisions"] + checked["check_assessments"]) else "succeeded"
        if status != expected:
            raise ValueError("Статус проверки замечаний не соответствует ответу")
    elif status in {"succeeded"}:
        raise ValueError("Не найден ответ проверки замечаний")
    return bundle


def capture(task, audit, revisions, chapters):
    bundle = {"id": task.id, "project_id": task.project_id, "audit_id": task.audit_id,
              "chapter_id": audit.chapter_id, "side": task.side, "status": task.status,
              "snapshot": task.snapshot, "snapshot_sha256": task.snapshot_sha256,
              "result": task.result, "error": task.error, "created_at": task.created_at,
              "chapter_manifest": audit.manifest, "primary_report": audit.primary_report,
              "verification_report": audit.verification_report, "primary_binding": audit.binding,
              "verification_binding": audit.verification_binding, "primary_status": audit.primary_status,
              "verification_status": audit.verification_status, "prompt": task.snapshot.get("prompt"),
              "schema": task.snapshot.get("schema")}
    if (audit.id != task.audit_id or audit.project_id != task.project_id
        or audit.audit_phase != "complete" or audit.report != audit.primary_report):
        raise ValueError("Отчёт другой главы")
    return verify(bundle, task.project_id, chapters, revisions)
