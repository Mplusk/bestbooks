"""Independent, version-bound review of one explicitly modelled event effect.

No worker currently creates this contract. It never writes canon or proves
that a literary interpretation is objectively complete.
"""

from fastapi import HTTPException

from .literature import distinct_scene_reviewers, manifest_hash, scene_step_identity


def verify(db, project_id, revision, derivative_run, effect_run, proposal, scoped, entities, events):
    """Require two genuine reviewers plus independently registered world state.

    This narrow contract covers exactly one holder/opened transition. It must
    bind the reviewed typed fact, its exact quote, and the formal before/after
    evidence to the same revision and corrected extraction. PASS in a model
    response is only a probabilistic judgement, not a proof of absence of all
    other possible effects. This function does not authorise a canon commit.
    """
    from .action_contracts import check_action_contract
    from .corrected_span_coverage import verify as verify_spans

    def reject():
        raise HTTPException(409, "Не подтверждены последствия события")

    if (not isinstance(proposal, dict) or getattr(derivative_run, "project_id", None) != project_id
        or getattr(derivative_run, "scene_id", None) != revision.scene_id
        or not isinstance(getattr(derivative_run, "source", None), dict)):
        reject()
    verify_spans(derivative_run, derivative_run.source.get("correction_snapshot"), revision)
    snapshot = derivative_run.source["correction_snapshot"]
    proof, reason = check_action_contract(project_id, proposal, revision, scoped, entities, events)
    if reason or not isinstance(proof, dict):
        reject()
    contract = proposal.get("contract")
    if not isinstance(contract, dict):
        reject()
    candidates = [fact for fact in snapshot.get("effective_facts", [])
        if isinstance(fact, dict) and fact.get("subject_entity_id") == contract.get("target_entity_id")
        and fact.get("predicate") == proof.get("predicate") and fact.get("value") == contract.get("after")
        and fact.get("quote") == proposal.get("quote")]
    if len(candidates) != 1:
        reject()
    item_hash, proposal_hash = manifest_hash(candidates[0]), manifest_hash(proposal)
    proof_hash = manifest_hash(proof)
    evidence = {"snapshot_hash": snapshot["snapshot_hash"], "fact_hash": item_hash,
                "proposal_hash": proposal_hash, "effect_hash": proof_hash,
                "quote": proposal["quote"], "formal_proof": proof}
    source = getattr(effect_run, "source", None)
    if (getattr(effect_run, "kind", None) != "effect_review" or effect_run.status != "succeeded"
        or effect_run.project_id != project_id or effect_run.scene_id != revision.scene_id
        or not isinstance(source, dict) or source.get("scene_revision_id") != revision.id
        or source.get("project_id") != project_id or source.get("scene_id") != revision.scene_id
        or source.get("text") != revision.text
        or source.get("correction_snapshot") != snapshot or source.get("event_proposal") != proposal
        or source.get("typed_fact") != candidates[0]
        or source.get("event_effect_evidence") != evidence):
        reject()
    source_hash = manifest_hash(source)
    identities = []
    for role in ("effect_reviewer_a", "effect_reviewer_b"):
        steps = [s for s in (effect_run.steps or []) if isinstance(s, dict)
                 and s.get("role") == role and s.get("status") == "succeeded"
                 and s.get("target_revision_id") == revision.id
                 and s.get("source_manifest_hash") == source_hash]
        if len(steps) != 1:
            reject()
        step = steps[0]
        identity = scene_step_identity(effect_run, role, step)
        output = step.get("output")
        if (not identity or identity.get("provider") not in {"openai", "deepseek", "gigachat", "ollama"}
            or not isinstance(output, dict) or output.get("status") != "PASS"
            or output.get("completeness") != "COMPLETE" or output.get("quote") != evidence["quote"]
            or any(output.get(k) != evidence[k] for k in ("snapshot_hash", "fact_hash", "proposal_hash", "effect_hash"))
            or not isinstance(output.get("reason"), str) or not output["reason"].strip()):
            reject()
        identities.append(identity)
    if not distinct_scene_reviewers(*identities):
        reject()
    return {"status": "reviewed_complete", "evidence": evidence,
            "limitations": ["Полнота последствий оценена двумя моделями и не является математическим доказательством."]}
