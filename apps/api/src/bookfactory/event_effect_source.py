"""Rebuild an effect review's input from current, independently reviewed evidence."""

from fastapi import HTTPException
from sqlalchemy import select

from . import literature, semantic


def build(db, project_id, scene_id, context):
    from .action_contracts import check_action_contract
    from .corrected_span_coverage import verify as verify_spans
    from .correction_snapshot_review import require as require_parent
    from .extraction_decisions import latest_scene_decisions
    from .jobs import Run, current_run_source, scene_context

    def reject():
        raise HTTPException(409, "Источник проверки последствий устарел или не подтверждён")

    if not isinstance(context, dict) or set(context) != {"validation_id", "derivative_run_id", "parent_review_run_id", "decision_id", "atom_hash"}:
        reject()
    scene = literature.scene(db, project_id, scene_id)
    revision = db.get(literature.Revision, scene.revision_id)
    report = db.get(literature.Validation, context["validation_id"])
    derivative = db.get(Run, context["derivative_run_id"])
    if (not revision or not report or report.project_id != project_id or report.scene_id != scene_id
        or report.revision_id != revision.id or not derivative or derivative.project_id != project_id
        or derivative.scene_id != scene_id or current_run_source(db, derivative) != derivative.source):
        reject()
    require_parent(db, project_id, scene_id, revision, report, context["parent_review_run_id"])
    snapshot = derivative.source.get("correction_snapshot")
    verify_spans(derivative, snapshot, revision)
    parent = report.coverage.get("extraction_snapshot_v1")
    if not isinstance(parent, dict) or snapshot.get("parent_snapshot_hash") != parent.get("snapshot_hash"):
        reject()
    matching = [d for d in latest_scene_decisions(db, project_id, scene_id, revision.id)
                if d.get("id") == context["decision_id"] and d.get("kind") == "classify_event"]
    if len(matching) != 1 or matching[0] not in snapshot.get("decisions", []):
        reject()
    decision = matching[0]
    payload = decision.get("payload") or {}
    atoms = [a for a in payload.get("atoms", []) if isinstance(a, dict)
             and literature.manifest_hash(a) == context["atom_hash"]]
    if len(atoms) != 1:
        reject()
    atom = atoms[0]
    quote, timing = atom.get("quote"), atom.get("timing")
    if not isinstance(quote, str) or not quote or revision.text.count(quote) != 1 or not isinstance(timing, dict):
        reject()
    proposal = {"decision_id": decision["id"], "original_fact_id": decision["fact_id"],
                "kind": "classify_event", "entity_id": atom.get("actor_entity_id"), "quote": quote,
                "atom_hash": context["atom_hash"], "start_offset": revision.text.index(quote),
                "time_status": "author_declared", "timing": timing, "action": atom.get("action"),
                "consequences": atom.get("consequences"), "consequences_reason": atom.get("consequences_reason"),
                "contract": atom.get("contract")}
    base = scene_context(db, project_id, scene_id)
    entities = db.scalars(select(semantic.Entity).where(semantic.Entity.project_id == project_id)).all()
    events = db.scalars(select(semantic.WorldEvent).where(semantic.WorldEvent.project_id == project_id)).all()
    from .portable_effect_bundle import state_snapshot
    # Bind full formal input without disclosing unrelated world facts to models.
    state_hash = literature.manifest_hash(state_snapshot(project_id, entities, events))
    frame = base.get("world", {}).get("frame")
    proof, reason = check_action_contract(project_id, proposal, revision, frame, entities, events)
    if reason or not isinstance(proof, dict):
        reject()
    contract = proposal["contract"]
    facts = [fact for fact in snapshot.get("effective_facts", []) if isinstance(fact, dict)
             and fact.get("subject_entity_id") == contract.get("target_entity_id")
             and fact.get("predicate") == proof.get("predicate") and fact.get("value") == contract.get("after")
             and fact.get("quote") == quote]
    if len(facts) != 1:
        reject()
    evidence = {"snapshot_hash": snapshot["snapshot_hash"], "fact_hash": literature.manifest_hash(facts[0]),
                "proposal_hash": literature.manifest_hash(proposal), "effect_hash": literature.manifest_hash(proof),
                "quote": quote, "formal_proof": proof}
    return {**base, "correction_snapshot": snapshot, "event_proposal": proposal,
            "typed_fact": facts[0], "event_effect_evidence": evidence,
            "effect_review_context": context, "event_state_hash": state_hash}, (revision, derivative, proposal, frame, entities, events)
