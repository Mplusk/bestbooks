"""Frozen *unapproved* evidence for later review of extraction corrections.

This is not a corrected canon, and does not prove that the proposed entries
are true.  Never use this snapshot to authorise acceptance by itself.
"""

import copy
import hashlib

from .literature import digest, manifest_hash

METHOD = "extraction-candidate-v1"
NORMALIZED_METHOD = "extraction-candidate-v2"


def revision_matches(snapshot, text):
    """Keep v1's exact legacy check; v2 pins both normalized and raw text."""
    if not isinstance(snapshot, dict) or not isinstance(text, str):
        return False
    raw_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
    if snapshot.get("method") == METHOD:
        return ("revision_raw_sha256" not in snapshot and raw_hash == digest(text)
                and snapshot.get("revision_sha256") == raw_hash)
    if snapshot.get("method") == NORMALIZED_METHOD:
        return (raw_hash != digest(text) and snapshot.get("revision_sha256") == digest(text)
                and snapshot.get("revision_raw_sha256") == raw_hash)
    return False


def build(project_id, scene_id, review_run_id, revision, source_manifest_hash, extractor, decisions, omissions):
    output = extractor.get("output")
    evidence = extractor.get("extraction")
    if not isinstance(output, dict) or not isinstance(evidence, dict):
        raise ValueError("Missing original extraction")
    facts, ids = output.get("facts"), evidence.get("ids")
    if (not isinstance(facts, list) or not isinstance(ids, list) or len(facts) != len(ids)
        or any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids)
        or evidence.get("rejected")):
        raise ValueError("Invalid original extraction")
    origin_run_id = extractor.get("origin_run_id") if extractor.get("status") == "reused" else review_run_id
    origin_source_hash = extractor.get("source_manifest_hash")
    if (not all(isinstance(v, str) and v for v in (project_id, scene_id, review_run_id, origin_run_id))
        or getattr(revision, "scene_id", None) != scene_id or extractor.get("target_revision_id") != revision.id
        or not isinstance(origin_source_hash, str) or len(origin_source_hash) != 64
        or not isinstance(source_manifest_hash, str) or len(source_manifest_hash) != 64
        or revision.sha256 != digest(revision.text)):
        raise ValueError("Invalid revision or source")
    if not isinstance(decisions, list) or not isinstance(omissions, list):
        raise ValueError("Invalid candidate evidence")
    decision_ids = set()
    for decision in decisions:
        if (not isinstance(decision, dict) or decision.get("project_id") != project_id
            or decision.get("scene_id") != scene_id or decision.get("revision_id") != revision.id
            or decision.get("run_id") != origin_run_id
            or not isinstance(decision.get("id"), str) or decision["id"] in decision_ids):
            raise ValueError("Invalid decision scope")
        if (decision.get("fact_id") not in ids or decision.get("original_manifest_hash") != origin_source_hash
            or decision.get("original_output_hash") != manifest_hash(output)):
            raise ValueError("Decision is not tied to this extraction")
        raw = facts[ids.index(decision["fact_id"])]
        captured = decision.get("evidence_snapshot")
        if not isinstance(raw, dict) or not isinstance(captured, dict) or any(
            raw.get(key) != captured.get(key) for key in (
                "subject", "predicate", "value", "quote", "modality", "holder", "basis_event_id")):
            raise ValueError("Decision evidence differs from original extraction")
        decision_ids.add(decision["id"])
    missing = []
    for issue in omissions:
        if issue.get("category") != "EXTRACTION_OMISSION":
            continue
        quote, start, end = issue.get("quote"), issue.get("start_offset"), issue.get("end_offset")
        if (not isinstance(quote, str) or not quote or type(start) is not int or type(end) is not int
            or start < 0 or end <= start or revision.text[start:end] != quote
            or revision.text.count(quote) != 1
            or issue.get("quote_sha256") != hashlib.sha256(quote.encode("utf-8")).hexdigest()
            or issue.get("reviewer_role") not in {"continuity_reviewer", "style_reviewer"}):
            raise ValueError("Invalid omitted passage")
        missing.append(copy.deepcopy(issue))
    snapshot = {
        "method": METHOD, "status": "pending_review", "project_id": project_id, "scene_id": scene_id,
        "review_run_id": review_run_id, "origin_run_id": origin_run_id, "revision_id": revision.id,
        "revision_sha256": revision.sha256, "source_manifest_hash": source_manifest_hash,
        "origin_source_hash": origin_source_hash,
        "original_output": copy.deepcopy(output), "original_output_hash": manifest_hash(output),
        "original_fact_ids": list(ids), "decisions": copy.deepcopy(decisions), "omissions": missing,
    }
    raw_hash = hashlib.sha256(revision.text.encode("utf-8")).hexdigest()
    if raw_hash != revision.sha256:
        snapshot["method"] = NORMALIZED_METHOD
        snapshot["revision_raw_sha256"] = raw_hash
    snapshot["snapshot_hash"] = manifest_hash(snapshot)
    return snapshot
