"""Verify quote retries as read-only linked attempts, never as approvals."""

from . import lqe_quality


def _entry(bundle, kind):
    rows = [e for e in bundle.get("entries", []) if isinstance(e, dict) and e.get("kind") == kind]
    if len(rows) != 1 or not isinstance(rows[0].get("data"), dict):
        raise ValueError("Не найдена запись попытки проверки цитаты")
    return rows[0]


def verify_chains(bundles):
    """Require each retry to point at one matching rejection, keeping both fences.

    A rejected attempt may be the last attempt of a paused run; a retry may not
    exist without its original proof, nor may the same rejection be reused.
    """
    if not isinstance(bundles, list):
        raise ValueError("Некорректная история повторной проверки")
    rejects, retries = {}, []
    for bundle in bundles:
        if not isinstance(bundle, dict) or not isinstance(bundle.get("entries"), list):
            raise ValueError("Некорректная история попытки")
        for row in bundle["entries"]:
            if not isinstance(row, dict):
                raise ValueError("Некорректная запись попытки")
            if row.get("kind") == "quote_reject":
                if row.get("id") in rejects:
                    raise ValueError("Повторное доказательство отклонения")
                rejects[row.get("id")] = (bundle, row)
            elif row.get("kind") == "quote_retry":
                retries.append((bundle, row))
    used = set()
    for current, retry in retries:
        value = retry.get("data")
        if not isinstance(value, dict) or value.get("reject_id") not in rejects:
            raise ValueError("Не найдена исходная отклонённая попытка")
        previous, reject = rejects[value["reject_id"]]
        if reject["id"] in used:
            raise ValueError("Повторное использование отклонённого ответа")
        used.add(reject["id"])
        before, after = _entry(previous, "start"), _entry(current, "start")
        first_plan = _entry(previous, "plan")["data"]
        retry_plans = [e for e in current["entries"] if e.get("kind") == "plan"]
        if len(retry_plans) > 1:
            raise ValueError("Повторная попытка содержит несколько планов")
        retry_plan = retry_plans[0]["data"] if retry_plans else None
        if (previous.get("project_id") != current.get("project_id")
            or previous.get("run_id") != current.get("run_id")
            or type(previous.get("fence")) is not int or type(current.get("fence")) is not int
            or current["fence"] != previous["fence"] + 1
            or value.get("reject_fence") != previous["fence"]
            or value.get("reject_hash") != reject.get("data_hash")
            or value.get("start_id") != after.get("id") or value.get("start_hash") != after.get("data_hash")
            or any(before["data"].get(k) != after["data"].get(k) for k in (
                "scene_id", "stage_index", "role", "source", "routing", "binding",
                "accepted_revision_id", "predecessor_snapshot", "intent_id", "intent_hash", "body_hash"))
            or after["data"].get("role") not in {"quality", "quality_verifier"}
            or (retry_plan is not None and (first_plan.get("payload") != retry_plan.get("payload")
                or first_plan.get("schema") != retry_plan.get("schema")
                or first_plan.get("request_builder_sha256") != retry_plan.get("request_builder_sha256")
                or not isinstance(first_plan.get("prompt"), str)
                or retry_plan.get("prompt") != first_plan["prompt"] + "\n" + lqe_quality.QUOTE_RETRY))):
            raise ValueError("Повторная проверка не связана с отклонённой попыткой")
    for reject_id, (original, reject) in rejects.items():
        start = _entry(original, "start")["data"]
        if type(start.get("stage_index")) is not int:
            raise ValueError("Некорректный номер отклонённого этапа")
        later = [b for b in bundles if b.get("run_id") == original.get("run_id")
                 and type(b.get("fence")) is int and b["fence"] > original["fence"]
                 and any(isinstance(e, dict) and e.get("kind") == "start"
                         and isinstance(e.get("data"), dict)
                         and e["data"].get("stage_index") == start.get("stage_index")
                         and e["data"].get("role") == start.get("role") for e in b.get("entries", []))]
        if len(later) > 1 or (later and reject_id not in used):
            raise ValueError("Повторная попытка не имеет полного доказательства")
        if reject_id not in used and any(
            b.get("run_id") == original.get("run_id") and type(b.get("fence")) is int
            and b["fence"] > original["fence"]
            and type(_entry(b, "start")["data"].get("stage_index")) is int
            and _entry(b, "start")["data"]["stage_index"] > start.get("stage_index")
            for b in bundles
        ):
            raise ValueError("После отклонённой цитаты отсутствует успешная проверка")
    # Historical, unmarked retries are inert evidence only.  An old pilot may
    # have stopped after two receipts before sidecars existed; never promote
    # such a chain into proof of a later result or downstream stage.
    legacy = {}
    for bundle in bundles:
        start = _entry(bundle, "start")["data"]
        role, index = start.get("role"), start.get("stage_index")
        routing, source = start.get("routing"), start.get("source")
        if (role not in {"quality", "quality_verifier"} or type(index) is not int
            or not isinstance(routing, dict) or routing.get("scene_branch_pipeline")
            or routing.get("specialists") or not isinstance(source, dict) or source.get("branch_id")):
            continue
        legacy.setdefault((bundle.get("run_id"), index, role), []).append(bundle)
    for (run_id, index, _), attempts in legacy.items():
        if len(attempts) < 2 or any(any(e.get("kind") in {"quote_reject", "quote_retry"}
                                        for e in b["entries"]) for b in attempts):
            continue
        if (len(attempts) != 2
            or any(not all(any(e.get("kind") == kind for e in b["entries"])
                           for kind in ("start", "plan", "dispatch", "receipt")) for b in attempts)
            or any(any(e.get("kind") in {"quality_result", "final_result"} for e in b["entries"])
                   for b in attempts)
            or any(b.get("run_id") == run_id and type(_entry(b, "start")["data"].get("stage_index")) is int
                   and _entry(b, "start")["data"]["stage_index"] > index for b in bundles)):
            raise ValueError("Старая история попыток не подтверждает успешную проверку")
    return True
