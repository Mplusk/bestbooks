"""Frozen inputs and provider records for a narrowly checked event effect.

This verifies historical consistency only; it creates no facts, event or
canon and does not authenticate a self-signed archive against an attacker.
"""

import copy
from types import SimpleNamespace

from fastapi import HTTPException

from .literature import manifest_hash

ENTITY_FIELDS = ("id", "project_id", "name", "kind", "aliases")
EVENT_FIELDS = ("id", "project_id", "entity_id", "predicate", "value", "at", "reading_order",
                "layer", "holder_id", "source", "basis_id", "timing")
METHOD = "portable-effect-state-v1"


def state_snapshot(project_id, entities, events):
    if not isinstance(project_id, str) or not project_id or len(project_id) > 36:
        raise ValueError("Invalid effect project")
    def rows(items, fields):
        result = [{k: copy.deepcopy(getattr(item, k)) for k in fields} for item in items]
        if any(not isinstance(row["id"], str) or not row["id"] or row["project_id"] != project_id for row in result):
            raise ValueError("Invalid effect state")
        result.sort(key=lambda row: row["id"])
        if len({row["id"] for row in result}) != len(result):
            raise ValueError("Duplicate effect state")
        return result
    result = {"method": METHOD, "project_id": project_id,
              "entities": rows(entities, ENTITY_FIELDS), "events": rows(events, EVENT_FIELDS)}
    ids = {row["id"] for row in result["entities"]}
    event_ids = {row["id"] for row in result["events"]}
    if any(row["entity_id"] not in ids or (row["holder_id"] and row["holder_id"] not in ids)
           or (row["basis_id"] and row["basis_id"] not in event_ids) for row in result["events"]):
        raise ValueError("Invalid effect state references")
    return result


def verify_current(db, bundle, revision_text):
    """Check saved evidence and compare every frozen formal input to the DB."""
    from sqlalchemy import select
    from .semantic import Entity, WorldEvent

    result = verify(bundle, revision_text)
    project_id = bundle["state"]["project_id"]
    entities = db.scalars(select(Entity).where(Entity.project_id == project_id)).all()
    events = db.scalars(select(WorldEvent).where(WorldEvent.project_id == project_id)).all()
    if state_snapshot(project_id, entities, events) != bundle["state"]:
        raise ValueError("Состояние мира изменилось после проверки последствий")
    return result


def verify(bundle, revision_text):
    """Re-run saved derivative, model and formal checks against bound state."""
    from .event_effect_review import verify as verify_effect
    from .semantic import Entity, WorldEvent
    try:
        if not isinstance(bundle, dict) or set(bundle) not in ({"state", "derivative", "effect"},
                                                              {"state", "derivative", "effect", "chain"}):
            raise ValueError("Invalid bundle")
        state, raw_derivative, raw_effect = bundle["state"], bundle["derivative"], bundle["effect"]
        if not isinstance(state, dict) or set(state) != {"method", "project_id", "entities", "events"}:
            raise ValueError("Invalid state")
        if state["method"] != METHOD or not isinstance(state["entities"], list) or not isinstance(state["events"], list):
            raise ValueError("Invalid state")
        if any(not isinstance(row, dict) or set(row) != set(ENTITY_FIELDS) for row in state["entities"]):
            raise ValueError("Invalid entities")
        if any(not isinstance(row, dict) or set(row) != set(EVENT_FIELDS) for row in state["events"]):
            raise ValueError("Invalid events")
        # Formal projection reads table metadata; these detached objects never
        # enter a database session or create live world state.
        entities = [Entity(**row) for row in state["entities"]]
        events = [WorldEvent(**row) for row in state["events"]]
        if state_snapshot(state["project_id"], entities, events) != state:
            raise ValueError("Invalid state snapshot")
        run_fields = {"id", "project_id", "scene_id", "kind", "status", "source", "routing", "steps", "instructions"}
        if any(not isinstance(row, dict) or set(row) != run_fields for row in (raw_derivative, raw_effect)):
            raise ValueError("Invalid saved run")
        derivative, effect = SimpleNamespace(**raw_derivative), SimpleNamespace(**raw_effect)
        source = effect.source
        context = source.get("effect_review_context") if isinstance(source, dict) else None
        proposal = source.get("event_proposal") if isinstance(source, dict) else None
        if (not isinstance(revision_text, str) or not isinstance(source, dict)
            or effect.project_id != state["project_id"] or derivative.project_id != state["project_id"]
            or source.get("event_state_hash") != manifest_hash(state)
            or not isinstance(source.get("world"), dict) or not isinstance(context, dict)
            or set(context) != {"validation_id", "derivative_run_id", "parent_review_run_id", "decision_id", "atom_hash"}
            or any(not isinstance(value, str) or not value for value in context.values())
            or not isinstance(proposal, dict) or context.get("derivative_run_id") != derivative.id
            or context.get("decision_id") != proposal.get("decision_id")
            or context.get("atom_hash") != proposal.get("atom_hash")):
            raise ValueError("Unbound source or state")
        from .literature import digest as revision_digest
        revision = SimpleNamespace(id=source["scene_revision_id"], scene_id=source["scene_id"], text=revision_text,
                                   sha256=revision_digest(revision_text))
        return verify_effect(None, state["project_id"], revision, derivative, effect,
                             source["event_proposal"], source["world"].get("frame"), entities, events)
    except (HTTPException, KeyError, TypeError, AttributeError, IndexError, ValueError) as exc:
        raise ValueError("Не подтверждены переносимые доказательства последствий") from exc


def verify_full(bundle, revision_text):
    """Verify source extraction, author decision, parent and derivative reviews.

    Reused extractor steps are intentionally rejected: the link to the original
    provider run must be explicitly carried and checked before supporting reuse.
    This verifies stored historical evidence, not current state or canon.
    """
    from .archived_decision_evidence import validate_decision_provenance
    from .correction_snapshot_review import verify as verify_parent
    from .literature import scene_step_identity
    try:
        if not isinstance(bundle, dict) or set(bundle) != {"state", "derivative", "effect", "chain"}:
            raise ValueError("Missing effect chain")
        chain = bundle["chain"]
        if not isinstance(chain, dict) or set(chain) != {"original_report", "original_run", "parent_run", "decision"}:
            raise ValueError("Incomplete effect chain")
        report, original_data, parent_data, decision = (chain[k] for k in
            ("original_report", "original_run", "parent_run", "decision"))
        required_run = {"id", "project_id", "scene_id", "kind", "status", "source", "routing", "steps", "instructions"}
        if (not isinstance(report, dict) or not isinstance(decision, dict)
            or any(not isinstance(item, dict) or set(item) != required_run for item in (original_data, parent_data))):
            raise ValueError("Invalid effect chain")
        original, parent = SimpleNamespace(**original_data), SimpleNamespace(**parent_data)
        effect, derivative = bundle["effect"], bundle["derivative"]
        source, derivative_source = effect["source"], derivative["source"]
        context, coverage = source["effect_review_context"], report["coverage"]
        snapshot = coverage["extraction_snapshot_v1"]
        from .literature import digest as revision_digest
        revision = SimpleNamespace(id=source["scene_revision_id"], scene_id=source["scene_id"], text=revision_text,
                                   sha256=revision_digest(revision_text))
        project_id = source["project_id"]
        if (report.get("id") != context["validation_id"] or report.get("project_id") != project_id
            or report.get("scene_id") != revision.scene_id or report.get("revision_id") != revision.id
            or original.id != snapshot.get("review_run_id") or original.id != snapshot.get("origin_run_id")
            or original.project_id != project_id or original.scene_id != revision.scene_id
            or original.kind != "review" or parent.id != context["parent_review_run_id"]
            or parent.project_id != project_id or parent.scene_id != revision.scene_id
            or not isinstance(original.source, dict) or manifest_hash(original.source) != snapshot.get("source_manifest_hash")
            or {k: v for k, v in parent.source.items() if k != "correction_snapshot"} != original.source
            or {k: v for k, v in derivative_source.items() if k not in {
                "correction_snapshot", "corrected_span_method", "omission_proposal_versions"}} != original.source
            or {k: v for k, v in source.items() if k not in {"correction_snapshot", "event_proposal", "typed_fact",
                "event_effect_evidence", "effect_review_context", "event_state_hash"}} != original.source
            or derivative_source["correction_snapshot"].get("parent_snapshot_hash") != snapshot.get("snapshot_hash")
            or parent.source.get("correction_snapshot") != snapshot):
            raise ValueError("Stale or foreign source")
        extraction = [s for s in original.steps if isinstance(s, dict) and s.get("role") == "extractor"
                      and s.get("target_revision_id") == revision.id and s.get("status") in {"succeeded", "reused"}]
        from .extraction_quotes import verify as verify_selected_quotes, verify_input
        if (len(extraction) != 1 or not verify_selected_quotes(revision_text, extraction[0])
            or not verify_input(original, extraction[0])):
            raise ValueError("Unverified quote selection")
        finals = [s for s in original.steps if isinstance(s, dict) and s.get("role") == "final_validate"
                  and isinstance(s.get("output"), dict) and s["output"].get("id") == report["id"]
                  and s["output"].get("coverage") == coverage]
        if (len(extraction) != 1 or len(finals) != 1 or extraction[0].get("status") != "succeeded"
            or not scene_step_identity(original, "extractor", extraction[0])
            or extraction[0].get("provider") not in {"openai", "deepseek", "gigachat", "ollama"}
            or extraction[0].get("output") != snapshot.get("original_output")
            or extraction[0].get("extraction", {}).get("ids") != snapshot.get("original_fact_ids")
            or decision.get("id") != context["decision_id"] or decision.get("kind") != "classify_event"
            or decision.get("active") is not True or decision not in snapshot.get("decisions", [])
            or decision.get("fact_id") != source["event_proposal"].get("original_fact_id")):
            raise ValueError("Unverified extractor or decision")
        atoms = decision.get("payload", {}).get("atoms", [])
        if (not isinstance(atoms, list) or sum(isinstance(atom, dict) and manifest_hash(atom) == context["atom_hash"]
                                               for atom in atoms) != 1):
            raise ValueError("Unknown event atom")
        validate_decision_provenance({"decision": decision, "run": original_data, "step": extraction[0]}, text=revision_text)
        if verify_parent(parent, snapshot, revision, manifest_hash(original.source)) != snapshot.get("snapshot_hash"):
            raise ValueError("Unverified parent")
        return verify(bundle, revision_text)
    except (HTTPException, KeyError, TypeError, AttributeError, IndexError, ValueError) as exc:
        raise ValueError("Не подтверждена полная цепочка проверки события") from exc


def capture(db, run_id):
    """Capture only a currently reproducible run; no archive or canon write."""
    from .event_effect_source import build
    from .extraction_decisions import ExtractionDecision, encode_decision
    from .jobs import Run
    from .literature import Validation
    from .portable_review_bundle import _run_dict
    run = db.get(Run, run_id)
    if not run or not isinstance(run.source, dict):
        raise ValueError("Запуск проверки последствий отсутствует")
    source, (revision, derivative, proposal, frame, entities, events) = build(
        db, run.project_id, run.scene_id, run.source.get("effect_review_context"))
    if source != run.source:
        raise ValueError("Источник проверки последствий устарел")
    context = source["effect_review_context"]
    report, parent = db.get(Validation, context["validation_id"]), db.get(Run, context["parent_review_run_id"])
    decision = db.get(ExtractionDecision, context["decision_id"])
    if not report or not isinstance(report.coverage, dict) or not decision:
        raise ValueError("История проверки события отсутствует")
    snapshot = report.coverage.get("extraction_snapshot_v1")
    original = db.get(Run, snapshot.get("review_run_id")) if isinstance(snapshot, dict) else None
    if not original or snapshot.get("origin_run_id") != original.id:
        raise ValueError("Повторно использованное извлечение пока не переносится")
    state = state_snapshot(run.project_id, entities, events)
    report_data = {key: copy.deepcopy(getattr(report, key)) for key in
                   ("id", "project_id", "scene_id", "revision_id", "status", "coverage", "issues")}
    result = {"state": state, "derivative": _run_dict(derivative), "effect": _run_dict(run),
              "chain": {"original_report": report_data, "original_run": _run_dict(original),
                        "parent_run": _run_dict(parent), "decision": encode_decision(decision)}}
    verify_full(result, revision.text)
    return result
