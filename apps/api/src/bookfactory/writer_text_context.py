"""Reproduce the two text-dependent projections of a writer source."""

import re
from types import SimpleNamespace

from . import literature, semantic, style

FIELD = "text_context_proof"
METHOD = "writer-text-context-v1"
CARD_PROJECTION = ("fields", "locks", "samples")


def capture(db, before, after):
    names = set(before.get("extractor_entity_hints", [])) | set(after.get("extractor_entity_hints", []))
    voices = style.named_voices(db, before["project_id"], names)
    cards = [style.json_card(db.get(style.StyleCard, voices[name]["revision_id"])) for name in sorted(voices)]
    return {"method": METHOD, "voice_cards": cards}


def _literal_hints(entities, text):
    """Replay the version-one jobs.extractor_entity_hints rule without a database."""
    names = semantic.entity_index(entities)
    text = literature.normalized(text).casefold()
    hints = []
    for entity in entities:
        labels = [entity.name, *(entity.aliases or [])]
        canonical = semantic.entity_name_key(entity.name)
        if len(names.get(canonical, {})) != 1 or entity.kind not in {"character", "place", "item", "organization"}:
            continue
        for label in labels:
            key = semantic.entity_name_key(label)
            if key and len(names.get(key, {})) == 1 and re.search(r"(?<!\w)" + re.escape(key) + r"(?!\w)", text):
                hints.append(label)
                break
    return sorted(hints)


def _without_projections(source, hints, voices):
    if ("extractor_entity_hints" in source) != bool(hints) or hints and source["extractor_entity_hints"] != hints:
        raise ValueError("Подсказки о сущностях не подтверждены текстом")
    stable = {key: value for key, value in source.items() if key != "extractor_entity_hints"}
    cards = stable.get("style_cards")
    has_voices = isinstance(cards, dict) and "character_voices" in cards
    if has_voices != bool(voices) or voices and cards["character_voices"] != voices:
        raise ValueError("Голоса персонажей не подтверждены текстом и паспортами")
    if not voices:
        return stable
    base = {key: value for key, value in cards.items() if key != "character_voices"}
    if base == style.combine([]):
        # A profile with no approved general cards is emitted only for named voices.
        stable.pop("style_cards")
    else:
        stable["style_cards"] = base
        if stable.get("style") == cards:
            # scene_context mirrors the combined profile when there is no legacy style document.
            stable["style"] = base
    return stable


def verify(before, after, plan, proof):
    """Compare context after replaying both projections from frozen sources."""
    project_id = before.get("project_id")
    world = plan["routing"].get("story_event_world_snapshot")
    if (
        not isinstance(proof, dict) or set(proof) != {"method", "voice_cards"}
        or proof["method"] != METHOD or not isinstance(proof["voice_cards"], list)
        or not isinstance(world, dict) or not isinstance(world.get("entities"), list)
        or literature.manifest_hash(world) != before.get("world", {}).get("source_hash")
    ):
        return False
    entities = [SimpleNamespace(**entry) for entry in world["entities"]]
    if any(entity.project_id != project_id for entity in entities):
        return False
    before_hints = _literal_hints(entities, before["text"])
    after_hints = _literal_hints(entities, after["text"])
    literal_names = set(before_hints) | set(after_hints)
    characters = {
        entity.id: entity.name for entity in entities
        if entity.kind == "character" and entity.name in literal_names
    }
    recorded_voices = {}
    for card in proof["voice_cards"]:
        name = characters.get(card["target_id"])
        if (
            not name or name in recorded_voices or card["project_id"] != project_id
            or card["scope"] != "voice" or type(card["approved_at"]) is not int
            or not isinstance(card["id"], str) or not card["id"]
        ):
            return False
        recorded_voices[name] = {"revision_id": card["id"], **{key: card[key] for key in CARD_PROJECTION}}
    before_voices = {name: recorded_voices[name] for name in before_hints if name in recorded_voices}
    after_voices = {name: recorded_voices[name] for name in after_hints if name in recorded_voices}
    from .scene_stage_evidence import stable_writer_context

    return (
        stable_writer_context(_without_projections(before, before_hints, before_voices))
        == stable_writer_context(_without_projections(after, after_hints, after_voices))
    )


def verify_archive_cards(proof, styles, project_id):
    """Bind the proof to the independently archived, approved card revisions."""
    if not isinstance(proof, dict) or not isinstance(proof.get("voice_cards"), list):
        raise ValueError("Не найдены паспорта голосов для перехода черновика")
    for card in proof["voice_cards"]:
        card_id = card.get("id") if isinstance(card, dict) else None
        archived = styles.get(card_id) if isinstance(card_id, str) else None
        if not archived or card != {**archived.model_dump(), "project_id": project_id}:
            raise ValueError("Паспорт голоса не соответствует архивной ревизии")
