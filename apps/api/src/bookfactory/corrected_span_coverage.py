"""Independent coverage proof for a future, explicitly corrected extraction.

This verifies a frozen contract only; it creates no jobs, facts or canon and
does not replace formal state/effect checks. Current candidate snapshots do not
yet contain ``effective_facts`` and therefore cannot pass this validator.
"""

import copy
import hashlib

from fastapi import HTTPException

from .fact_span_coverage import METHOD as SPAN_METHOD, assess, manifest
from .literature import distinct_scene_reviewers, manifest_hash, scene_step_identity
from .correction_snapshot import METHOD as SNAPSHOT_METHOD

METHOD = "independent-corrected-spans-v1"


def build_effective_snapshot(snapshot, revision, omission_proposals=None):
    """Append explicitly typed corrections and quote-bound omission proposals.

    This is still a pending candidate, not an accepted fact. Entity, temporal,
    and formal world-state checks remain separate. Existing raw entries are
    never removed, replaced, or modified.
    """
    def reject():
        raise ValueError("Нельзя безопасно построить исправленное извлечение")

    if not isinstance(snapshot, dict):
        reject()
    parent_hash = manifest_hash({k: v for k, v in snapshot.items() if k != "snapshot_hash"})
    raw_output, ids = snapshot.get("original_output"), snapshot.get("original_fact_ids")
    decisions, omissions = snapshot.get("decisions"), snapshot.get("omissions")
    if (snapshot.get("method") != SNAPSHOT_METHOD or snapshot.get("status") != "pending_review"
        or snapshot.get("snapshot_hash") != parent_hash or snapshot.get("revision_id") != revision.id
        or snapshot.get("scene_id") != revision.scene_id
        or snapshot.get("revision_sha256") != hashlib.sha256(revision.text.encode()).hexdigest()
        or not isinstance(raw_output, dict) or snapshot.get("original_output_hash") != manifest_hash(raw_output)
        or not isinstance(raw_output.get("facts"), list) or not isinstance(ids, list)
        or len(ids) != len(raw_output["facts"]) or any(not isinstance(i, str) or not i for i in ids)
        or len(set(ids)) != len(ids)
        or not isinstance(decisions, list) or not isinstance(omissions, list)):
        reject()
    omission_proposals = [] if omission_proposals is None else omission_proposals
    if not isinstance(omission_proposals, list) or (not decisions and not omission_proposals):
        reject()
    effective = copy.deepcopy(raw_output["facts"])
    if any(not isinstance(fact, dict) for fact in effective):
        reject()
    seen_decisions, seen_atoms = set(), set()
    for decision in decisions:
        if (not isinstance(decision, dict) or decision.get("kind") not in {"correct_assertion", "classify_event"}
            or decision.get("project_id") != snapshot.get("project_id")
            or decision.get("scene_id") != revision.scene_id or decision.get("revision_id") != revision.id
            or decision.get("run_id") != snapshot.get("origin_run_id")
            or decision.get("original_manifest_hash") != snapshot.get("origin_source_hash")
            or decision.get("original_output_hash") != snapshot.get("original_output_hash")
            or decision.get("fact_id") not in ids or not isinstance(decision.get("id"), str)
            or not decision["id"] or decision["id"] in seen_decisions):
            reject()
        seen_decisions.add(decision["id"])
        raw = effective[ids.index(decision["fact_id"])]
        captured = decision.get("evidence_snapshot")
        payload = decision.get("payload")
        if (not isinstance(captured, dict) or not isinstance(payload, dict)
            or any(raw.get(key) != captured.get(key) for key in (
                "subject", "predicate", "value", "quote", "modality", "holder", "basis_event_id"))
            or not isinstance(payload.get("corrections" if decision["kind"] == "correct_assertion" else "atoms"), list)
            or not payload["corrections" if decision["kind"] == "correct_assertion" else "atoms"]):
            reject()
        atom_key = "corrections" if decision["kind"] == "correct_assertion" else "atoms"
        for atom in payload[atom_key]:
            if not isinstance(atom, dict):
                reject()
            quote = atom.get("quote")
            if decision["kind"] == "classify_event":
                contract = atom.get("contract")
                if (not isinstance(contract, dict) or atom.get("consequences") != "known"
                    or contract.get("effects_complete") is not True or not isinstance(atom.get("timing"), dict)):
                    reject()
                predicate = {"holder_transition": "holder", "opened_transition": "opened"}.get(contract.get("kind"))
                subject, value = contract.get("target_entity_id"), contract.get("after")
            else:
                subject, predicate, value = (atom.get(k) for k in ("subject_entity_id", "predicate", "value"))
            if (not all(isinstance(v, str) and v.strip() for v in (quote, subject, predicate, value))
                or not isinstance(captured.get("quote"), str) or quote not in captured["quote"]
                or revision.text.count(quote) != 1):
                reject()
            atom_hash = manifest_hash(atom)
            if atom_hash in seen_atoms:
                reject()
            seen_atoms.add(atom_hash)
            start = revision.text.index(quote)
            effective.append({"subject_entity_id": subject, "predicate": predicate, "value": value,
                              "quote": quote, "start_offset": start, "end_offset": start + len(quote),
                              "quote_sha256": hashlib.sha256(quote.encode()).hexdigest(),
                              "provenance_decision_id": decision["id"], "provenance_atom_hash": atom_hash,
                              "provenance_atom": copy.deepcopy(atom)})
    omission_index = {manifest_hash(item): item for item in omissions if isinstance(item, dict)}
    if len(omission_index) != len(omissions):
        reject()
    seen_omissions = set()
    grouped_omissions = {}
    for proposal in omission_proposals:
        required = {"source_omission_hash", "subject_entity_id", "predicate", "value", "quote"}
        if (not isinstance(proposal, dict) or not required <= set(proposal)
            or set(proposal) - required - {"timing", "intention"}):
            reject()
        key = proposal.get("source_omission_hash")
        if not isinstance(key, str) or key not in omission_index or key in seen_omissions:
            reject()
        seen_omissions.add(key)
        omission = omission_index[key]
        quote, start, end = omission.get("quote"), omission.get("start_offset"), omission.get("end_offset")
        if (not all(isinstance(proposal.get(k), str) and proposal[k].strip()
                    for k in ("subject_entity_id", "predicate", "value", "quote"))
            or proposal["quote"] != quote or type(start) is not int or type(end) is not int
            or start < 0 or end <= start or revision.text[start:end] != quote or revision.text.count(quote) != 1
            or omission.get("quote_sha256") != hashlib.sha256(quote.encode()).hexdigest()):
            reject()
        if proposal["predicate"] == "intention":
            from .intentions import validate_text
            try:
                intention = validate_text(proposal.get("intention"), quote, revision.text)
                if intention["actor_entity_id"] != proposal["subject_entity_id"]:
                    reject()
            except HTTPException:
                reject()
        elif proposal.get("intention") is not None:
            reject()
        timing = proposal.get("timing")
        if timing is not None:
            if not isinstance(timing, dict):
                reject()
            time_quote, ts, te = timing.get("quote"), timing.get("start_offset"), timing.get("end_offset")
            try:
                tick = int(timing["at"])
                if (not isinstance(timing["at"], str) or str(tick) != timing["at"] or not -(2**63) <= tick <= 2**63 - 1
                    or not isinstance(timing.get("calendar_id"), str) or not timing["calendar_id"].strip()
                    or timing.get("layer") not in {"reality", "dream", "memory", "plan"}
                    or not isinstance(timing.get("justification"), str) or not timing["justification"].strip()
                    or not isinstance(time_quote, str) or not time_quote or type(ts) is not int or type(te) is not int
                    or ts < 0 or te <= ts or revision.text[ts:te] != time_quote or revision.text.count(time_quote) != 1
                    or timing.get("quote_sha256") != hashlib.sha256(time_quote.encode()).hexdigest()):
                    reject()
            except (KeyError, TypeError, ValueError, OverflowError):
                reject()
        # Two reviewers may independently report the same omission. Only the
        # semantic time defines identity; preserve every original time quote
        # and justification separately as supporting provenance.
        typed = {k: v for k, v in proposal.items() if k != "source_omission_hash"}
        semantic_time = ({k: timing[k] for k in ("at", "calendar_id", "layer")}
                         if timing is not None else None)
        identity = manifest_hash({"proposal": {**typed, "timing": semantic_time}, "start_offset": start,
                                  "end_offset": end, "quote_sha256": omission["quote_sha256"]})
        grouped_omissions.setdefault(identity, []).append((key, copy.deepcopy(proposal), start, end,
                                                            omission["quote_sha256"]))
    if seen_omissions != set(omission_index):
        reject()
    for group in grouped_omissions.values():
        group.sort(key=lambda item: item[0])
        _, primary, start, end, quote_hash = group[0]
        entry = {**primary, "start_offset": start, "end_offset": end, "quote_sha256": quote_hash}
        if len(group) > 1:
            entry["supporting_omission_hashes"] = [item[0] for item in group]
            entry["supporting_omission_proposals"] = [item[1] for item in group]
        effective.append(entry)
    result = copy.deepcopy(snapshot)
    result.pop("snapshot_hash")
    result["parent_snapshot_hash"] = parent_hash
    result["effective_omission_proposals"] = copy.deepcopy(omission_proposals)
    result["effective_facts"] = effective
    result["snapshot_hash"] = manifest_hash(result)
    return result


def verify(run, snapshot, revision):
    def reject():
        raise HTTPException(409, "Не подтверждена полнота исправленного извлечения")

    if not isinstance(snapshot, dict) or not isinstance(run.source, dict):
        reject()
    digest = manifest_hash({k: v for k, v in snapshot.items() if k != "snapshot_hash"})
    raw_output = snapshot.get("original_output")
    effective = snapshot.get("effective_facts")
    if (snapshot.get("method") != SNAPSHOT_METHOD or snapshot.get("status") != "pending_review"
        or snapshot.get("snapshot_hash") != digest or snapshot.get("project_id") != run.project_id
        or snapshot.get("scene_id") != run.scene_id or run.scene_id != revision.scene_id
        or snapshot.get("revision_id") != revision.id
        or snapshot.get("revision_sha256") != hashlib.sha256(revision.text.encode()).hexdigest()
        or run.source.get("correction_snapshot") != snapshot
        or run.source.get("scene_revision_id") != revision.id or run.source.get("text") != revision.text
        or run.source.get("project_id") != run.project_id or run.source.get("scene_id") != run.scene_id
        or run.source.get("corrected_span_method") != METHOD
        or run.kind != "correction_review" or run.status != "succeeded" or not isinstance(raw_output, dict)
        or snapshot.get("original_output_hash") != manifest_hash(raw_output)
        or not isinstance(raw_output.get("facts"), list) or not isinstance(effective, list)
        or not effective or any(not isinstance(item, dict) for item in effective)):
        reject()
    # Rebuild the signed derivative from its parent: reviewers must not be
    # asked to bless arbitrary facts that lack an exact source decision.
    parent = {k: copy.deepcopy(v) for k, v in snapshot.items()
              if k not in {"snapshot_hash", "parent_snapshot_hash", "effective_facts", "effective_omission_proposals"}}
    parent["snapshot_hash"] = snapshot.get("parent_snapshot_hash")
    try:
        if build_effective_snapshot(parent, revision, snapshot.get("effective_omission_proposals")) != snapshot:
            reject()
    except (ValueError, KeyError, TypeError):
        reject()
    # This first conservative contract only permits append; deleting original
    # entries requires a separately reviewed replacement semantics.
    original = raw_output["facts"]
    if any(not isinstance(item, dict) or item not in effective for item in original):
        reject()
    expected = {}
    for item in effective:
        quote, predicate = item.get("quote"), item.get("predicate")
        if (not isinstance(quote, str) or not quote or revision.text.count(quote) != 1
            or not isinstance(predicate, str) or not predicate.strip()):
            reject()
        key = manifest_hash(item)
        if key in expected:
            reject()
        expected[key] = quote
    source_hash = manifest_hash(run.source)
    selected, identities = {}, []
    span_manifest = manifest(revision.text)
    for role, mapped in (("snapshot_reviewer_a", "continuity_reviewer"),
                         ("snapshot_reviewer_b", "style_reviewer")):
        matching = [step for step in (run.steps or []) if isinstance(step, dict)
                    and step.get("role") == role and step.get("status") == "succeeded"
                    and step.get("target_revision_id") == revision.id
                    and step.get("source_manifest_hash") == source_hash]
        if len(matching) != 1:
            reject()
        step = matching[0]
        identity = scene_step_identity(run, role, step)
        output = step.get("output")
        if (not identity or identity.get("provider") not in {"openai", "deepseek", "gigachat", "ollama"}
            or not isinstance(output, dict)
            or output.get("snapshot_hash") != digest or output.get("effective_facts_hash") != manifest_hash(effective)):
            reject()
        rows = output.get("effective_fact_assessments")
        if not isinstance(rows, list) or len(rows) != len(expected):
            reject()
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                reject()
            key = row.get("item_hash")
            if (not isinstance(key, str) or key not in expected or key in seen
                or row.get("quote") != expected[key] or row.get("status") != "PASS"
                or not isinstance(row.get("reason"), str) or not row["reason"].strip()):
                reject()
            seen.add(key)
        if step.get("extraction_span_method") != SPAN_METHOD or step.get("extraction_span_manifest") != span_manifest:
            reject()
        selected[mapped] = step
        identities.append(identity)
    if not distinct_scene_reviewers(*identities):
        reject()
    try:
        incomplete, issues, summary = assess(revision.text, effective, selected, span_manifest)
    except (TypeError, ValueError, KeyError):
        reject()
    if incomplete or issues:
        reject()
    return {"method": METHOD, "snapshot_hash": digest,
            "effective_facts_hash": manifest_hash(effective), "span_coverage": summary}
