"""Validate read-only evidence before accepting archived decision provenance.

This module deliberately does not recreate executable model runs or approve facts.
"""

import hashlib
import json

from .literature import digest, manifest_hash


def validate_provenance(source, output, evidence, *, source_hash, output_hash, text):
    """Reject corrupt original inputs and non-unique or inconsistent quotations."""
    if (
        not isinstance(source, dict)
        or not isinstance(output, dict)
        or not isinstance(evidence, dict)
    ):
        raise ValueError("Invalid archived provenance")
    if manifest_hash(source) != source_hash or manifest_hash(output) != output_hash:
        raise ValueError("Archived provenance hash mismatch")
    if source.get("text") != text:
        raise ValueError("Archived source does not match revision")
    quote = evidence.get("quote")
    start, end = evidence.get("start_offset"), evidence.get("end_offset")
    if (
        not isinstance(quote, str)
        or not quote
        or not isinstance(start, int)
        or isinstance(start, bool)
        or not isinstance(end, int)
        or isinstance(end, bool)
        or start < 0
        or end <= start
        or text[start:end] != quote
        or text.count(quote) != 1
        or digest(quote) != evidence.get("quote_sha256")
    ):
        raise ValueError("Invalid archived quotation")
    fields = (
        "subject",
        "predicate",
        "value",
        "quote",
        "modality",
        "holder",
        "basis_event_id",
    )
    facts = output.get("facts")
    if (
        not isinstance(facts, list)
        or sum(
            isinstance(item, dict)
            and all(item.get(k) == evidence.get(k) for k in fields)
            for item in facts
        )
        != 1
    ):
        raise ValueError("Archived fact is absent or ambiguous")


def validate_decision_provenance(provenance, *, text):
    """Validate the immutable original run/decision association, without trusting IDs.

    IDs in this payload are historical and must never be treated as local IDs.
    The caller must separately validate and remap project-scoped references.
    """
    if not isinstance(provenance, dict):
        raise ValueError("Invalid archived decision provenance")
    decision = provenance.get("decision")
    run = provenance.get("run")
    step = provenance.get("step")
    if not all(isinstance(item, dict) for item in (decision, run, step)):
        raise ValueError("Missing historical decision or extraction")
    if not isinstance(run.get("source"), dict) or not isinstance(
        step.get("output"), dict
    ):
        raise ValueError("Invalid historical source or output")
    if not isinstance(decision.get("context_snapshot"), dict):
        raise ValueError("Invalid historical context")
    if (
        run.get("id") != decision.get("run_id")
        or run.get("project_id") != decision.get("project_id")
        or run.get("kind") != "review"
        or run.get("scene_id") != decision.get("scene_id")
        or run.get("source", {}).get("scene_revision_id") != decision.get("revision_id")
        or step.get("role") != "extractor"
        or step.get("status") != "succeeded"
        or step.get("target_revision_id") != decision.get("revision_id")
        or step.get("source_manifest_hash") != decision.get("original_manifest_hash")
        or manifest_hash(decision.get("context_snapshot"))
        != decision.get("context_hash")
    ):
        raise ValueError("Archived decision scope or context mismatch")
    extraction = step.get("extraction")
    if not isinstance(extraction, dict) or extraction.get("rejected"):
        raise ValueError("Incomplete historical extraction")
    ids, facts = extraction.get("ids"), step.get("output", {}).get("facts")
    if (
        not isinstance(ids, list)
        or not isinstance(facts, list)
        or any(not isinstance(item, str) for item in ids)
        or len(ids) != len(facts)
        or len(set(ids)) != len(ids)
        or ids.count(decision.get("fact_id")) != 1
    ):
        raise ValueError("Ambiguous historical extraction evidence")
    evidence = decision.get("evidence_snapshot")
    validate_provenance(
        run.get("source"),
        step.get("output"),
        evidence,
        source_hash=decision.get("original_manifest_hash"),
        output_hash=decision.get("original_output_hash"),
        text=text,
    )
    fields_for_fingerprint = [
        decision.get("revision_id"),
        *[
            evidence.get(k)
            for k in (
                "subject",
                "predicate",
                "value",
                "modality",
                "holder",
                "basis_event_id",
                "quote_sha256",
                "start_offset",
                "end_offset",
            )
        ],
    ]
    fingerprint = hashlib.sha256(
        json.dumps(
            fields_for_fingerprint, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()
    if fingerprint != decision.get("evidence_fingerprint"):
        raise ValueError("Historical evidence fingerprint mismatch")
    selected = facts[ids.index(decision["fact_id"])]
    fields = (
        "subject",
        "predicate",
        "value",
        "quote",
        "modality",
        "holder",
        "basis_event_id",
    )
    if not isinstance(selected, dict) or any(
        selected.get(k) != evidence.get(k) for k in fields
    ):
        raise ValueError("Historical fact ID does not match evidence")


def validate_decision_links(
    decisions, commits, reports, facts, entities, events, corrections
):
    """Historical decisions stay inert. Reject broken chains and lost acceptance evidence."""
    try:
        _check_links(decisions, commits, reports, facts, entities, events, corrections)
    except (AttributeError, KeyError, TypeError, IndexError) as exc:
        raise ValueError("Incomplete archived decision links") from exc


def _check_links(decisions, commits, reports, facts, entities, events, corrections):
    originals = {}
    for item in decisions.values():
        row = item.provenance["decision"]
        if row["id"] in originals:
            raise ValueError("Duplicate historical decision")
        if row["kind"] == "resolve_entity" and row["active"]:
            binding = item.provenance["local_identity"]
            entity = entities[binding["entity_id"]]
            if binding != {
                "original": row["payload"]["entity_id"],
                "entity_id": entity.id,
                "name": entity.name,
                "kind": entity.kind,
            }:
                raise ValueError("Invalid local identity reference")
        originals[row["id"]] = row
    slots = set()
    for row in originals.values():
        scope = (
            "project_id",
            "scene_id",
            "revision_id",
            "run_id",
            "fact_id",
            "kind",
            "slot",
        )
        slot = tuple(row[k] for k in scope) + (row["version"],)
        prior = originals.get(row["supersedes_id"])
        if (
            slot in slots
            or type(row["version"]) is not int
            or row["version"] < 1
            or (row["version"] == 1 and row["supersedes_id"] is not None)
            or (
                row["version"] > 1
                and (
                    not prior
                    or prior["version"] != row["version"] - 1
                    or any(prior[k] != row[k] for k in scope)
                )
            )
        ):
            raise ValueError("Broken historical decision chain")
        slots.add(slot)

    for report in reports.values():
        coverage = report.coverage
        for key in coverage.get("approved_decision_ids", []):
            item = decisions[key]
            if (item.scene_id, item.revision_id) != (
                report.scene_id,
                report.revision_id,
            ):
                raise ValueError("Decision outside validation scope")
        for row in (coverage.get("source_manifest") or {}).get(
            "extraction_decisions", []
        ):
            item = decisions[row["id"]]
            if (item.scene_id, item.revision_id, item.fact_id) != (
                report.scene_id,
                report.revision_id,
                row["fact_id"],
            ):
                raise ValueError("Missing decision source")

    from collections import Counter, defaultdict

    linked_atoms = defaultdict(Counter)
    for item in [*events, *corrections]:
        linked_atoms[item.commit_id][item.decision_id] += 1
    for commit in commits.values():
        report = reports[commit.validation_id]
        c = report.coverage
        _check_occurrences(commit, c, facts, entities)
        expected_atoms = {}
        for key in c.get("approved_decision_ids", []):
            d = decisions[key].provenance["decision"]
            field = {"classify_event": "atoms", "correct_assertion": "corrections"}.get(
                d["kind"]
            )
            if field:
                expected_atoms[key] = len(d["payload"][field])
        if dict(linked_atoms[commit.id]) != expected_atoms:
            raise ValueError("Missing or duplicate accepted decision atoms")
        source = c.get("source_manifest") or {}
        scoped = any(
            row.get("kind") == "resolve_entity"
            for row in source.get("extraction_decisions", [])
        )
        if not (
            scoped
            or c.get("identity_links")
            or any(
                decisions[k].provenance["decision"]["kind"] == "resolve_entity"
                for k in c.get("approved_decision_ids", [])
            )
        ):
            continue
        original = c.get("archived_identity_manifest", source)
        if (
            report.status != "PASS"
            or c["kind"] != "final_validation"
            or c["not_run"] != []
            or (report.scene_id, report.revision_id)
            != (commit.scene_id, commit.revision_id)
            or not c["identity_links"]
            or manifest_hash(original) != c["source_manifest_hash"]
        ):
            raise ValueError("Invalid historical identity validation")
        used, linked, replaced = [], set(), set()
        for link in c["identity_links"]:
            old, new = facts[link["original_fact_id"]], facts[link["fact_id"]]
            if (
                not link["decision_ids"]
                or old.id == new.id
                or old.id in replaced
                or new.id in linked
                or old.source_revision_id != commit.revision_id
                or new.source_revision_id != commit.revision_id
                or new.id not in commit.fact_ids
                or new.id not in c["canon_fact_ids"]
                or old.source_type != "model_extraction"
                or new.source_type != "model_extraction"
                or new.status not in {"accepted", "superseded"}
                or old.modality != "narrated_observation"
                or any(
                    getattr(old, k) != getattr(new, k)
                    for k in (
                        "predicate",
                        "value",
                        "quote",
                        "modality",
                        "basis_event_id",
                        "start_offset",
                        "end_offset",
                        "quote_sha256",
                    )
                )
            ):
                raise ValueError("Invalid accepted identity fact")
            replaced.add(old.id)
            linked.add(new.id)
            expected = {"subject": old.subject, "holder": old.holder}
            targets = set()
            for key in link["decision_ids"]:
                used.append(key)
                item = decisions[key]
                d = item.provenance["decision"]
                target = d["payload"]["target"]
                local = _single(source["extraction_decisions"], "id", key)
                entity = entities[local["payload"]["entity_id"]]
                if item.provenance["local_identity"]["entity_id"] != entity.id:
                    raise ValueError("Mismatched identity reference")
                hint = _single(original["identity_hints"], "decision_id", d["id"])
                if (
                    item.fact_id != old.id
                    or d["kind"] != "resolve_entity"
                    or not d["active"]
                    or target in targets
                    or not expected[target]
                    or entity.kind == "secret"
                    or (target == "holder" and entity.kind != "character")
                    or _single(original["extraction_decisions"], "id", d["id"])
                    != {k: v for k, v in d.items() if k != "context_snapshot"}
                    or hint
                    != {
                        "decision_id": d["id"],
                        "target": target,
                        "quote": old.quote,
                        "name": entity.name,
                    }
                    or _single(source["identity_hints"], "decision_id", key)
                    != dict(hint, decision_id=key)
                    or _single(c["decision_proposals"], "decision_id", key)
                    != {
                        "decision_id": key,
                        "original_fact_id": old.id,
                        "kind": "resolve_entity",
                        "target": target,
                        "entity_id": entity.id,
                        "quote": old.quote,
                        "start_offset": old.start_offset,
                        "time_status": "unresolved",
                    }
                ):
                    raise ValueError("Invalid archived identity binding")
                for role in ("continuity_reviewer", "style_reviewer"):
                    review = _single(c["decision_reviews"][role], "decision_id", key)
                    if (
                        review["status"] != "PASS"
                        or review["quote"] != old.quote
                        or not isinstance(review["reason"], str)
                        or not review["reason"].strip()
                    ):
                        raise ValueError("Missing identity review")
                expected[target] = entity.name
                targets.add(target)
            if any(getattr(new, k) != v for k, v in expected.items()):
                raise ValueError("Accepted identity does not match reviewed text")
        groups = [
            c["approved_decision_ids"],
            [v["id"] for v in source["extraction_decisions"]],
            [v["decision_id"] for v in c["decision_proposals"]],
            *(
                [v["decision_id"] for v in c["decision_reviews"][role]]
                for role in ("continuity_reviewer", "style_reviewer")
            ),
        ]
        if len(set(used)) != len(used) or any(
            sorted(g) != sorted(used) for g in groups
        ):
            raise ValueError("Incomplete identity coverage")


def _single(rows, field, value):
    matches = [row for row in rows if row[field] == value]
    if len(matches) != 1:
        raise ValueError("Ambiguous or absent decision evidence")
    return matches[0]


def _check_occurrences(commit, coverage, facts, entities):
    from .scene_occurrences import PREDICATE
    from .semantic import entity_name_key

    expected = sorted(
        k
        for k in commit.fact_ids
        if facts[k].predicate.strip().casefold() == PREDICATE
        and facts[k].source_type == "model_extraction"
    )
    rows = coverage.get("scene_occurrences", [])
    if sorted(row["fact_id"] for row in rows) != expected:
        raise ValueError("Missing or duplicate accepted scene occurrence")
    for row in rows:
        fact = facts[row["fact_id"]]
        actor = entities[row["actor_id"]]
        names = {entity_name_key(v) for v in [actor.name, *actor.aliases]}
        if (
            actor.kind != "character"
            or entity_name_key(fact.subject) not in names
            or fact.source_revision_id != commit.revision_id
            or fact.value != fact.quote
            or row["quote_sha256"] != fact.quote_sha256
            or row["scope"] != "scene_only"
            or row["meaning_check"] != "probabilistic"
        ):
            raise ValueError("Invalid archived scene occurrence")
        for role in ("continuity_reviewer", "style_reviewer"):
            review = row["reviews"][role]["assessment"]
            if (
                review["status"] != "PASS"
                or review["quote"] != fact.quote
                or review["subject"] != fact.subject
                or not review["scope_reason"].strip()
                or not review["actor_reason"].strip()
            ):
                raise ValueError("Missing scene occurrence review")
