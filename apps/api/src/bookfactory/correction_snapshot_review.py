"""Fail-closed verification of reviews of a frozen extraction candidate.

This verifies reviews only; it does not establish formal world-state effects
or authorise a canon commit. No production worker currently creates this run.
"""

import hashlib

from fastapi import HTTPException

from .literature import digest as revision_digest, distinct_scene_reviewers, manifest_hash, scene_step_identity
from .correction_snapshot import revision_matches


def verify(run, snapshot, revision, baseline_source_hash):
    def reject():
        raise HTTPException(409, "Нет независимой проверки точного снимка исправлений")

    if not isinstance(snapshot, dict):
        reject()
    unsigned = {k: v for k, v in snapshot.items() if k != "snapshot_hash"}
    digest = manifest_hash(unsigned)
    if (not revision_matches(snapshot, revision.text) or getattr(revision, "sha256", None) != revision_digest(revision.text)
        or snapshot.get("status") != "pending_review"
        or snapshot.get("snapshot_hash") != digest or snapshot.get("revision_id") != revision.id
        or snapshot.get("project_id") != run.project_id or snapshot.get("scene_id") != run.scene_id
        or not isinstance(snapshot.get("original_output"), dict)
        or snapshot.get("original_output_hash") != manifest_hash(snapshot["original_output"])
        or snapshot.get("source_manifest_hash") != baseline_source_hash
        or not isinstance(run.source, dict) or run.source.get("correction_snapshot") != snapshot
        or run.source.get("scene_revision_id") != revision.id
        or run.scene_id != revision.scene_id or run.kind != "correction_review"
        or run.status != "succeeded"):
        reject()
    expected = {}
    decisions, omissions = snapshot.get("decisions"), snapshot.get("omissions")
    if not isinstance(decisions, list) or not isinstance(omissions, list):
        reject()
    for decision in decisions:
        if not isinstance(decision, dict) or decision.get("revision_id") != revision.id:
            reject()
        evidence = decision.get("evidence_snapshot")
        quote = evidence.get("quote") if isinstance(evidence, dict) else None
        key = manifest_hash(decision)
        if not isinstance(quote, str) or not quote or revision.text.count(quote) != 1 or key in expected:
            reject()
        expected[key] = quote
        payload = decision.get("payload")
        if not isinstance(payload, dict):
            reject()
        atoms, corrections = payload.get("atoms", []), payload.get("corrections", [])
        if not isinstance(atoms, list) or not isinstance(corrections, list):
            reject()
        for item in atoms + corrections:
            if not isinstance(item, dict):
                reject()
            quote = item.get("quote")
            key = manifest_hash(item)
            if not isinstance(quote, str) or not quote or revision.text.count(quote) != 1 or key in expected:
                reject()
            expected[key] = quote
    for omission in omissions:
        if not isinstance(omission, dict):
            reject()
        quote, start, end = omission.get("quote"), omission.get("start_offset"), omission.get("end_offset")
        key = manifest_hash(omission)
        if (not isinstance(quote, str) or not quote or type(start) is not int or type(end) is not int
            or start < 0 or end <= start or revision.text[start:end] != quote or revision.text.count(quote) != 1
            or omission.get("quote_sha256") != hashlib.sha256(quote.encode()).hexdigest() or key in expected):
            reject()
        expected[key] = quote
    if not expected:
        reject()
    source_hash = manifest_hash(run.source)
    identities = []
    for role in ("snapshot_reviewer_a", "snapshot_reviewer_b"):
        candidates = [s for s in (run.steps or []) if isinstance(s, dict) and s.get("role") == role
                      and s.get("status") == "succeeded" and s.get("target_revision_id") == revision.id
                      and s.get("source_manifest_hash") == source_hash]
        if len(candidates) != 1:
            reject()
        step = candidates[0]
        identity = scene_step_identity(run, role, step)
        output = step.get("output")
        if not identity or not isinstance(output, dict) or output.get("snapshot_hash") != digest:
            reject()
        rows = output.get("items")
        if not isinstance(rows, list) or len(rows) != len(expected):
            reject()
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                reject()
            key = row.get("item_hash")
            if (key not in expected or key in seen or row.get("quote") != expected[key]
                or row.get("status") != "PASS" or not isinstance(row.get("reason"), str)
                or not row["reason"].strip()):
                reject()
            seen.add(key)
        identities.append(identity)
    if not distinct_scene_reviewers(*identities):
        reject()
    return digest


def require(db, project_id, scene_id, revision, report, review_run_id=None):
    from .jobs import Run, valid_reused_extraction

    coverage = report.coverage
    if not isinstance(coverage, dict):
        raise HTTPException(409, "Нет снимка исправлений")
    snapshot = coverage.get("extraction_snapshot_v1")
    if not isinstance(snapshot, dict):
        raise HTTPException(409, "Нет снимка исправлений")
    original = db.get(Run, snapshot.get("review_run_id"))
    if (not original or original.project_id != project_id or original.scene_id != scene_id
        or not isinstance(original.source, dict)
        or manifest_hash(original.source) != snapshot.get("source_manifest_hash")):
        raise HTTPException(409, "Не подтверждён исходный запуск извлечения")
    final = [step for step in (original.steps or []) if isinstance(step, dict)
             and step.get("role") == "final_validate" and isinstance(step.get("output"), dict)
             and step["output"].get("id") == report.id
             and step["output"].get("coverage") == coverage]
    extracted = [step for step in (original.steps or []) if isinstance(step, dict)
                 and step.get("role") == "extractor" and step.get("target_revision_id") == revision.id
                 and ((step.get("status") == "succeeded" and step.get("source_manifest_hash") == manifest_hash(original.source))
                      or (step.get("status") == "reused" and valid_reused_extraction(db, original, step)))]
    if len(final) != 1 or not extracted:
        raise HTTPException(409, "Не подтверждено исходное извлечение и его отчёт")
    step = extracted[-1]
    origin_id = step.get("origin_run_id") if step.get("status") == "reused" else original.id
    if (snapshot.get("origin_run_id") != origin_id or snapshot.get("original_output") != step.get("output")
        or snapshot.get("original_fact_ids") != step.get("extraction", {}).get("ids")):
        raise HTTPException(409, "Снимок не соответствует исходному извлечению")
    run = db.get(Run, review_run_id)
    if not run or run.project_id != project_id or run.scene_id != scene_id:
        raise HTTPException(409, "Нет независимой проверки снимка исправлений")
    return verify(run, snapshot, revision, coverage.get("source_manifest_hash"))
