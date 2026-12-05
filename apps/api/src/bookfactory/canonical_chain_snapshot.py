"""Experimental typed snapshots of a canon commit chain.

These checks do not cover every entity referenced from model evidence and do
not authorise import, acceptance, or release.
"""
import copy

from .literature import manifest_hash


def capture_chain(db, project_id, head_id):
    from .branches import Branch, CanonCommit
    from .literature import Fact, Revision, Scene, Validation

    schemas = {
        "commit": (CanonCommit, ("id", "project_id", "branch_id", "parent_id", "scene_id", "revision_id", "validation_id", "snapshot", "fact_ids")),
        "branch": (Branch, ("id", "project_id", "title", "is_main", "archived", "parent_id", "parent_snapshot")),
        "scene": (Scene, ("id", "project_id", "book_id", "title", "order")),
        "revision": (Revision, ("id", "scene_id", "parent_id", "text", "sha256", "source", "provider", "document", "source_file_id")),
        "validation": (Validation, ("id", "project_id", "scene_id", "revision_id", "status", "coverage", "issues")),
        "fact": (Fact, ("id", "project_id", "subject", "predicate", "value", "source_type", "status", "source_revision_id", "quote", "quote_sha256", "start_offset", "end_offset", "modality", "holder", "basis_event_id")),
    }
    records = {kind: {} for kind in schemas}

    def add(kind, identifier):
        if not isinstance(identifier, str) or not identifier:
            raise ValueError("Отсутствует ссылка канонической цепочки")
        model, fields = schemas[kind]
        obj = db.get(model, identifier)
        if obj is None or (hasattr(obj, "project_id") and obj.project_id != project_id):
            raise ValueError("Объект цепочки отсутствует в проекте")
        record = {field: copy.deepcopy(getattr(obj, field)) for field in fields}
        records[kind][identifier] = record
        return obj

    seen, cursor = set(), head_id
    while cursor is not None:
        if cursor in seen or len(seen) >= 10000:
            raise ValueError("Цепочка канона содержит цикл или слишком длинная")
        seen.add(cursor)
        commit = add("commit", cursor)
        add("branch", commit.branch_id)
        scene = add("scene", commit.scene_id)
        revision = add("revision", commit.revision_id)
        report = add("validation", commit.validation_id)
        if revision.scene_id != scene.id or report.scene_id != scene.id or report.revision_id != revision.id:
            raise ValueError("Ревизия и отчёт относятся к другой сцене")
        if not isinstance(commit.fact_ids, list) or len(set(commit.fact_ids)) != len(commit.fact_ids):
            raise ValueError("Некорректный список фактов коммита")
        for fact_id in commit.fact_ids:
            add("fact", fact_id)
        if not isinstance(commit.snapshot, dict):
            raise ValueError("Некорректный снимок коммита")
        for scene_id, heads in commit.snapshot.items():
            snapshot_scene = add("scene", scene_id)
            if not isinstance(heads, dict):
                raise ValueError("Некорректный снимок сцены")
            for name in ("draft_revision_id", "accepted_revision_id"):
                if heads.get(name) is not None and add("revision", heads[name]).scene_id != snapshot_scene.id:
                    raise ValueError("Снимок содержит ревизию другой сцены")
        cursor = commit.parent_id
    data = {"project_id": project_id, "head_id": head_id, "records": records}
    return {"format": "canonical-chain-v1", "data": data, "sha256": manifest_hash(data)}


def verify_chain_mapping(db, local_project_id, snapshot, mapping):
    from .archive_full import remap_refs

    if (not isinstance(snapshot, dict) or set(snapshot) != {"format", "data", "sha256"}
        or snapshot["format"] != "canonical-chain-v1" or manifest_hash(snapshot["data"]) != snapshot["sha256"]):
        raise ValueError("Повреждён снимок канонической цепочки")
    data = snapshot["data"]
    if (not isinstance(mapping, dict) or any(not isinstance(k, str) or not isinstance(v, str) or not k or not v for k, v in mapping.items())
        or len(set(mapping.values())) != len(mapping) or mapping.get(data["project_id"]) != local_project_id):
        raise ValueError("Некорректная карта проекта")
    records = data["records"]
    if set(records) != {"commit", "branch", "scene", "revision", "validation", "fact"}:
        raise ValueError("Некорректные типы объектов")
    source_ids = [identifier for entries in records.values() for identifier in entries]
    if len(set(source_ids)) != len(source_ids) or any(identifier not in mapping for identifier in source_ids):
        raise ValueError("Неполная или неоднозначная карта цепочки")
    local = capture_chain(db, local_project_id, mapping[data["head_id"]])["data"]
    for kind, entries in records.items():
        if set(local["records"][kind]) != {mapping[identifier] for identifier in entries}:
            raise ValueError("Состав восстановленной цепочки изменён")
        for identifier, record in entries.items():
            if local["records"][kind][mapping[identifier]] != remap_refs(record, mapping):
                raise ValueError("Содержимое объекта цепочки изменено")
    return True


def capture_passport_chain(db, passport, revision_text):
    """Bind a passport to its current canon chain and the three named entities.

    This experimental envelope is not an archive or publication permission.
    """
    from .portable_review_bundle import verify_canonical_passport
    from .semantic import Entity

    verify_canonical_passport(passport, revision_text)
    evidence = passport["evidence"]
    link = evidence["link"]
    snapshot = capture_chain(db, link["project_id"], link["commit_id"])
    records = snapshot["data"]["records"]
    for key, kind in (("fact", "fact"), ("commit", "commit"), ("acceptance_report", "validation")):
        expected = dict(evidence[key])
        if key == "fact":
            expected.pop("source_scene_id")
        if records[kind].get(expected["id"]) != expected:
            raise ValueError("Паспорт не соответствует исходной цепочке")
    identities = link["evidence"]["intention_review_run"]["source"]["intention_entities"]
    entities = {}
    for item in identities.values():
        entity = db.get(Entity, item["id"])
        if (not entity or entity.project_id != link["project_id"]
            or any(getattr(entity, field) != item[field] for field in ("id", "name", "kind", "aliases"))):
            raise ValueError("Сущность паспорта не соответствует проекту")
        entities[entity.id] = {key: copy.deepcopy(getattr(entity, key))
                               for key in ("id", "project_id", "name", "kind", "description", "aliases")}
    data = {"passport": copy.deepcopy(passport), "chain": snapshot, "entities": entities}
    return {"format": "canonical-chain-passport-v1", "data": data, "sha256": manifest_hash(data)}


def verify_passport_chain_mapping(db, project_id, envelope, mapping, revision_text):
    from .archive_full import remap_refs
    from .portable_review_bundle import verify_canonical_passport
    from .semantic import Entity

    if (not isinstance(envelope, dict) or set(envelope) != {"format", "data", "sha256"}
        or envelope["format"] != "canonical-chain-passport-v1" or manifest_hash(envelope["data"]) != envelope["sha256"]):
        raise ValueError("Повреждён связанный паспорт")
    data = envelope["data"]
    if not isinstance(data, dict) or set(data) != {"passport", "chain", "entities"}:
        raise ValueError("Неполный связанный паспорт")
    verify_canonical_passport(data["passport"], revision_text)
    evidence = data["passport"]["evidence"]
    chain = data["chain"]["data"]
    if chain["project_id"] != evidence["link"]["project_id"] or chain["head_id"] != evidence["commit"]["id"]:
        raise ValueError("Цепочка не соответствует паспорту")
    for key, kind in (("fact", "fact"), ("commit", "commit"), ("acceptance_report", "validation")):
        expected = dict(evidence[key])
        if key == "fact":
            expected.pop("source_scene_id")
        if chain["records"][kind].get(expected["id"]) != expected:
            raise ValueError("Паспорт не соответствует снимку цепочки")
    verify_chain_mapping(db, project_id, data["chain"], mapping)
    identities = evidence["link"]["evidence"]["intention_review_run"]["source"]["intention_entities"]
    entities = data["entities"]
    if not isinstance(entities, dict) or set(entities) != {item["id"] for item in identities.values()}:
        raise ValueError("Неполный список сущностей намерения")
    for item in identities.values():
        source = entities[item["id"]]
        if any(source.get(field) != item[field] for field in ("id", "name", "kind", "aliases")):
            raise ValueError("Снимок сущности не соответствует модели")
        if item["id"] not in mapping:
            raise ValueError("Не сопоставлена сущность намерения")
        entity = db.get(Entity, mapping[item["id"]])
        expected = remap_refs(source, mapping)
        if not entity or entity.project_id != project_id or any(getattr(entity, k, None) != v for k, v in expected.items()):
            raise ValueError("Восстановленная сущность изменена")
    return True
