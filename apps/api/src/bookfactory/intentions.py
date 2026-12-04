"""Evidence for a narrated decision, distinct from completing its action.

This contract is an author proposal, not independent review or canon.
Its holder-only visibility is deliberately conservative.
"""

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from typing import Literal
import re

from .literature import normalized
from .semantic import Entity


class IntentionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    actor_entity_id: str = Field(min_length=1, max_length=36)
    actor_quote: str = Field(min_length=1, max_length=8000)
    action_quote: str = Field(min_length=1, max_length=4000)
    object_entity_id: str = Field(min_length=1, max_length=36)
    object_quote: str = Field(min_length=1, max_length=1000)
    recipient_entity_id: str = Field(min_length=1, max_length=36)
    recipient_quote: str = Field(min_length=1, max_length=1000)
    modality: Literal["narrated_intention"]
    visibility: Literal["actor_only"]


def validate_text(intent, quote, text):
    """Validate literal spans only; coreference still needs model review."""
    try:
        value = IntentionInput.model_validate(intent).model_dump()
        if (not isinstance(quote, str) or not quote or not isinstance(text, str)
            or text.count(quote) != 1 or text.count(value["actor_quote"]) != 1
            or any(value[k] not in quote for k in ("action_quote", "object_quote", "recipient_quote"))):
            raise ValueError("bad evidence")
    except Exception as exc:
        raise HTTPException(422, "Цитаты намерения не подтверждены текстом") from exc
    return value


def validate_entities(db, project_id, subject_id, intent, quote, text):
    value = validate_text(intent, quote, text)
    actor = db.get(Entity, value["actor_entity_id"])
    obj = db.get(Entity, value["object_entity_id"])
    recipient = db.get(Entity, value["recipient_entity_id"])
    if (not actor or not obj or not recipient or any(e.project_id != project_id for e in (actor, obj, recipient))
        or actor.kind != "character" or obj.kind != "item" or recipient.kind != "character"
        or actor.id != subject_id):
        raise HTTPException(422, "Сущности намерения не относятся к проекту или имеют неверный тип")
    def names(entity):
        return {normalized(x).casefold().strip() for x in [entity.name, *(entity.aliases or [])] if isinstance(x, str) and x.strip()}
    # Russian names and noun phrases may be inflected ("Соне", "письмо").
    # Preserve the selected registered entities as *unconfirmed proposals*;
    # never alter aliases or infer identity from these strings. Two reviewers
    # must independently assess object and recipient coreference later.
    actor_quote = normalized(value["actor_quote"]).casefold()
    if not any(re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", actor_quote) for name in names(actor)):
        raise HTTPException(422, "Цитата актора не содержит его зарегистрированного имени")
    return value
