"""Rebuild the input of an intention review from current verified evidence."""

from fastapi import HTTPException
from . import literature


def build(db, project_id, scene_id, context):
    from .corrected_span_coverage import build_effective_snapshot, verify
    from .correction_snapshot_review import require
    from .intention_review import METHOD
    from .intentions import validate_entities
    from .jobs import Run, current_run_source, scene_context
    from .omission_proposals import latest_for_snapshot

    def reject():
        raise HTTPException(409, "Источник проверки намерения устарел или не подтверждён")
    keys = {"validation_id", "derivative_run_id", "parent_review_run_id", "proposal_id"}
    if not isinstance(context, dict) or set(context) != keys:
        reject()
    obj = literature.scene(db, project_id, scene_id)
    revision = db.get(literature.Revision, obj.revision_id)
    report = db.get(literature.Validation, context["validation_id"])
    derivative = db.get(Run, context["derivative_run_id"])
    if (not revision or not report or report.project_id != project_id or report.scene_id != scene_id
        or report.revision_id != revision.id or not isinstance(report.coverage, dict)
        or not derivative or derivative.project_id != project_id or derivative.scene_id != scene_id
        or current_run_source(db, derivative) != derivative.source):
        reject()
    require(db, project_id, scene_id, revision, report, context["parent_review_run_id"])
    parent = report.coverage.get("extraction_snapshot_v1")
    if not isinstance(parent, dict):
        reject()
    proposals, versions = latest_for_snapshot(db, project_id, scene_id, parent)
    if derivative.source.get("omission_proposal_versions") != versions:
        reject()
    try:
        snapshot = build_effective_snapshot(parent, revision, proposals)
    except (ValueError, KeyError, TypeError):
        reject()
    if derivative.source.get("correction_snapshot") != snapshot:
        reject()
    verify(derivative, snapshot, revision)
    match = [v for v in versions if v.get("proposal_id") == context["proposal_id"]]
    if len(match) != 1:
        reject()
    key = match[0]["omission_hash"]
    facts = [item for item in snapshot["effective_facts"] if isinstance(item, dict)
             and (item.get("source_omission_hash") == key or key in item.get("supporting_omission_hashes", []))]
    if len(facts) != 1 or facts[0].get("predicate") != "intention":
        reject()
    fact = facts[0]
    intent = validate_entities(db, project_id, fact["subject_entity_id"], fact.get("intention"), fact.get("quote"), revision.text)
    evidence = {"method": METHOD, "revision_id": revision.id, "fact_hash": literature.manifest_hash(fact),
                "quote": fact["quote"], "intention_hash": literature.manifest_hash(intent)}
    from .semantic import Entity
    entities = {role: {"id": entity.id, "name": entity.name, "aliases": entity.aliases, "kind": entity.kind}
                for role, entity in ((role, db.get(Entity, intent[key])) for role, key in (
                    ("actor", "actor_entity_id"), ("object", "object_entity_id"), ("recipient", "recipient_entity_id")))}
    base = scene_context(db, project_id, scene_id)
    return {**base, "intention_evidence": evidence, "intention_fact": fact,
            "intention_entities": entities, "intention_review_context": context}, (revision, fact)
