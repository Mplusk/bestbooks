"""Independent, version-bound review of a narrated intention.

This verifies saved provider evidence only; it does not create a worker run,
accept facts, or prove that a later scene executes (or never executes) a plan.
"""

from fastapi import HTTPException
from .intentions import validate_text
from .literature import distinct_scene_reviewers, manifest_hash, scene_step_identity

METHOD = "independent-intention-v1"


def verify(run, revision, effective_fact):
    def reject():
        raise HTTPException(409, "Не подтверждена независимая проверка намерения")
    if not isinstance(effective_fact, dict):
        reject()
    quote = effective_fact.get("quote")
    try:
        intention = validate_text(effective_fact.get("intention"), quote, revision.text)
    except HTTPException:
        reject()
    if (effective_fact.get("predicate") != "intention"
        or effective_fact.get("subject_entity_id") != intention["actor_entity_id"]):
        reject()
    source = getattr(run, "source", None)
    evidence = {"method": METHOD, "revision_id": revision.id,
                "fact_hash": manifest_hash(effective_fact), "quote": quote,
                "intention_hash": manifest_hash(intention)}
    if (not isinstance(source, dict) or run.kind != "intention_review" or run.status != "succeeded"
        or run.scene_id != revision.scene_id or source.get("scene_id") != revision.scene_id
        or source.get("project_id") != run.project_id or source.get("scene_revision_id") != revision.id
        or source.get("text") != revision.text or source.get("intention_evidence") != evidence):
        reject()
    wanted = manifest_hash(source)
    identities = []
    for role in ("intention_reviewer_a", "intention_reviewer_b"):
        steps = [s for s in (run.steps or []) if isinstance(s, dict) and s.get("role") == role
                 and s.get("status") == "succeeded" and s.get("target_revision_id") == revision.id
                 and s.get("source_manifest_hash") == wanted]
        if len(steps) != 1:
            reject()
        step = steps[0]
        identity = scene_step_identity(run, role, step)
        output = step.get("output")
        if (not identity or identity.get("provider") not in {"openai", "deepseek", "gigachat", "ollama"}
            or not isinstance(output, dict) or any(output.get(k) != evidence[k] for k in ("fact_hash", "quote", "intention_hash"))
            or any(output.get(k) != "PASS" for k in ("actor_coreference", "object_identity", "recipient_identity",
                "narrated_intention", "actor_only_visibility", "action_not_shown_completed"))
            or not isinstance(output.get("reason"), str) or not output["reason"].strip()):
            reject()
        identities.append(identity)
    if not distinct_scene_reviewers(*identities):
        reject()
    return {"status": "reviewed", "method": METHOD, "fact_hash": evidence["fact_hash"],
            "limitations": ["Проверка не утверждает, что действие совершено или никогда не совершится."]}
