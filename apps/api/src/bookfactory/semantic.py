"""Author-declared world events, independent story and reading clocks, and POV memory."""

import hashlib
import json
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import JSON, BigInteger, ForeignKey, Integer, String, Text, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base, get_db
from .literature import PlanningDocument, project, scene, uid

from .story_time import Tick, Timing, active_window, prepare, strictly_before

router = APIRouter(prefix="/projects/{project_id}", tags=["Мир"])
Layer = Literal["reality", "dream", "memory", "plan"]
EntityKind = Literal[
    "character", "place", "item", "secret", "thread", "rule", "organization", "other"
]
Predicate = Literal[
    "status",
    "health",
    "location",
    "owner",
    "holder",
    "lost",
    "holds_clue",
    "knows",
    "inferred",
    "revealed",
    "belief",
    "opened",
    "resolved",
    "exception",
    "ability",
]


class Entity(Base):
    __tablename__ = "world_entities"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    name: Mapped[str] = mapped_column(String(300))
    kind: Mapped[str] = mapped_column(String(32))
    description: Mapped[str] = mapped_column(Text, default="")
    aliases: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list, server_default="[]")


class WorldEvent(Base):
    __tablename__ = "world_events"
    timing: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    entity_id: Mapped[str] = mapped_column(ForeignKey("world_entities.id"), index=True)
    predicate: Mapped[str] = mapped_column(String(40))
    value: Mapped[str] = mapped_column(Text)
    at: Mapped[int | None] = mapped_column(
        Integer().with_variant(BigInteger(), "postgresql"), index=True
    )
    reading_order: Mapped[int | None] = mapped_column(Integer)
    layer: Mapped[str] = mapped_column(String(24))
    holder_id: Mapped[str | None] = mapped_column(ForeignKey("world_entities.id"))
    source: Mapped[str] = mapped_column(Text)
    basis_id: Mapped[str | None] = mapped_column(ForeignKey("world_events.id"))


class SceneScope(Base):
    __tablename__ = "world_scene_scopes"
    calendar_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey("literature_scenes.id"), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    at: Mapped[int | None] = mapped_column(Integer().with_variant(BigInteger(), "postgresql"))
    reading_order: Mapped[int | None] = mapped_column(Integer)
    layer: Mapped[str] = mapped_column(String(24))
    plan_id: Mapped[str | None] = mapped_column(ForeignKey("literature_planning_documents.id"))
    pov_id: Mapped[str | None] = mapped_column(ForeignKey("world_entities.id"))


class EntityBody(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    kind: EntityKind
    description: str = Field(default="", max_length=8000)


class EntityAliasesBody(BaseModel):
    aliases: list[str] = Field(default_factory=list, max_length=100)


def entity_name_key(value):
    from .literature import normalized

    return normalized(value).strip().casefold()


def entity_index(entities):
    """Resolve exact names/approved aliases only; collisions remain ambiguous."""
    result = {}
    for entity in entities:
        for value in [entity.name, *(entity.aliases or [])]:
            key = entity_name_key(value)
            if key:
                result.setdefault(key, {})[entity.id] = entity
    return result


class WorldBody(BaseModel):
    timing: Timing | None = None
    entity_id: str
    predicate: Predicate
    value: str = Field(min_length=1, max_length=2000)
    at: Tick | None = None
    reading_order: int | None = Field(default=None, ge=-(2**31), le=2**31 - 1)
    layer: Layer = "reality"
    holder_id: str | None = None
    source: str = Field(min_length=1, max_length=8000)
    basis_id: str | None = None


class ScopeBody(BaseModel):
    calendar_id: str | None = Field(default=None, min_length=1, max_length=80)
    plan_id: str | None = None
    at: Tick | None = None
    reading_order: int | None = Field(default=None, ge=-(2**31), le=2**31 - 1)
    layer: Layer = "reality"
    pov_id: str | None = None


def record(obj):
    return {col.name: getattr(obj, col.name) for col in obj.__table__.columns}


def public_clock(row):
    """Keep 64-bit ticks exact when a JSON response is consumed by a browser."""
    at = row.get("at")
    return {**row, "at": str(at) if at is not None else None}


def scoped_entity(db, project_id, id, kind=None):
    e = db.get(Entity, id)
    if not e or e.project_id != project_id:
        raise HTTPException(404, "Сущность отсутствует в этом мире")
    if kind and e.kind != kind:
        raise HTTPException(422, "Требуется персонаж этого мира")
    return e


@router.get("/entities")
def entities(project_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    return [
        record(e)
        for e in db.scalars(
            select(Entity).where(Entity.project_id == project_id).order_by(Entity.name, Entity.id)
        )
    ]


@router.post("/entities", status_code=201)
def add_entity(project_id: str, body: EntityBody, db: Session = Depends(get_db)):
    project(db, project_id, True)
    existing = db.scalars(select(Entity).where(Entity.project_id == project_id)).all()
    if entity_name_key(body.name) in entity_index(existing):
        raise HTTPException(409, "Имя уже используется сущностью или её псевдонимом")
    e = Entity(project_id=project_id, **body.model_dump())
    db.add(e)
    db.flush()
    from .revalidation import enqueue_snapshot_change
    enqueue_snapshot_change(db, project_id, "entity:" + e.id, "entity")
    db.commit()
    return record(e)


@router.put("/entities/{entity_id}/aliases")
def set_entity_aliases(project_id: str, entity_id: str, body: EntityAliasesBody, db: Session = Depends(get_db)):
    project(db, project_id, True)
    entity = scoped_entity(db, project_id, entity_id)
    existing = db.scalars(select(Entity).where(Entity.project_id == project_id)).all()
    index = entity_index([e for e in existing if e.id != entity_id])
    own_name = entity_name_key(entity.name)
    seen = set()
    cleaned = []
    for alias in body.aliases:
        if not isinstance(alias, str) or not alias.strip() or len(alias) > 300:
            raise HTTPException(422, "Некорректный псевдоним")
        alias = alias.strip()
        key = entity_name_key(alias)
        if key == own_name or key in seen or key in index:
            raise HTTPException(409, "Псевдоним неоднозначен или повторяется")
        seen.add(key)
        cleaned.append(alias)
    # Facts and branch proposals retain literal names, so removing or renaming an
    # alias could stop recognizing an already recorded secret. Until references
    # are versioned by entity ID, confirmed aliases are strictly additive.
    if not set(entity.aliases or []).issubset(cleaned):
        raise HTTPException(409, "Подтверждённые псевдонимы нельзя удалять или переименовывать")
    changed = (entity.aliases or []) != cleaned
    entity.aliases = cleaned
    if changed:
        from .revalidation import enqueue_snapshot_change
        enqueue_snapshot_change(db, project_id, "alias:" + uid(), "alias")
    db.commit()
    return record(entity)


@router.get("/timeline")
def timeline(project_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    return [
        public_clock(record(e))
        for e in db.scalars(
            select(WorldEvent)
            .where(WorldEvent.project_id == project_id)
            .order_by(WorldEvent.at.nulls_last(), WorldEvent.id)
        )
    ]


@router.post("/timeline", status_code=201)
def add_event(project_id: str, body: WorldBody, db: Session = Depends(get_db)):
    event = stage_event(project_id, body, db)
    from .revalidation import enqueue_snapshot_change
    enqueue_snapshot_change(db, project_id, "event:" + event.id, "world_event")
    db.commit()
    return public_clock(record(event))


def stage_event(project_id: str, body: WorldBody, db: Session):
    """Validate and stage an event. The caller schedules revalidation and commits."""
    project(db, project_id, True)
    scoped_entity(db, project_id, body.entity_id)
    if body.holder_id:
        scoped_entity(db, project_id, body.holder_id, "character")
    if body.predicate in {"knows", "inferred", "holds_clue", "belief"} and not body.holder_id:
        raise HTTPException(422, "Укажите носителя знания или убеждения")
    if body.predicate == "revealed" and body.reading_order is None:
        raise HTTPException(422, "Укажите момент раскрытия читателю")
    if body.predicate == "inferred" and not body.basis_id:
        raise HTTPException(422, "Для вывода нужна зарегистрированная улика")
    if body.basis_id:
        basis = db.get(WorldEvent, body.basis_id)
        if not basis or basis.project_id != project_id:
            raise HTTPException(422, "Основание отсутствует в этом мире")
        if body.predicate == "inferred" and (
            basis.holder_id != body.holder_id
            or basis.predicate not in {"holds_clue", "knows", "inferred"}
            or basis.layer != "reality"
            or basis.at is None
            or body.at is None
            or basis.at > body.at
        ):
            raise HTTPException(422, "Персонаж не имел этого основания в указанный момент")
    event_id = uid()
    values = body.model_dump(exclude={"timing"})
    if body.timing:
        existing = db.scalars(select(WorldEvent).where(WorldEvent.project_id == project_id)).all()
        try:
            normalized_time = prepare(event_id, body.timing, existing)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if body.at is not None and (
            normalized_time.start_min != body.at or normalized_time.start_max != body.at
        ):
            raise HTTPException(422, "Точное время расходится с заданными границами")
        values["timing"] = normalized_time.external()
        values["at"] = (
            normalized_time.start_min
            if normalized_time.start_min == normalized_time.start_max
            else None
        )
    event = WorldEvent(id=event_id, project_id=project_id, **values)
    db.add(event)
    return event


def project_state(events, at, layer, reading_order, calendar="story"):
    events = list(events)
    if calendar != "story" or any(getattr(e, "timing", None) for e in events):
        return timed_state(events, at, layer, reading_order, calendar)
    latest = {}
    uncertain = []
    for e in events:
        if e.layer != layer:
            continue
        if e.predicate == "revealed":
            if reading_order is None or e.reading_order is None or e.reading_order > reading_order:
                continue
            clock = e.reading_order
        else:
            if at is None or e.at is None:
                uncertain.append(record(e))
                continue
            if e.at > at:
                continue
            clock = e.at
        field = (
            "holder"
            if e.predicate == "lost"
            else ("knows" if e.predicate == "inferred" else e.predicate)
        )
        key = (e.entity_id, field, e.holder_id)
        prev = latest.get(key)
        if not prev or clock > prev[0]:
            latest[key] = (clock, [e])
        elif clock == prev[0]:
            prev[1].append(e)
    items = []
    for _, records in latest.values():
        values = {(e.predicate, e.value) for e in records}
        if len(values) > 1:
            uncertain.extend(record(e) for e in records)
        else:
            items.append(record(sorted(records, key=lambda e: e.id)[0]))
    return {
        "items": sorted(items, key=lambda e: e["id"]),
        "uncertain": sorted(uncertain, key=lambda e: e["id"]),
    }


def timed_state(events, at, layer, reading_order, calendar):
    edges = {}
    grouped = {}
    for event in events:
        if event.layer != layer:
            continue
        clock = event.timing or {}
        for relation in clock.get("links", []):
            kind = relation["kind"]
            if kind in ("before", "causes", "after", "requires"):
                first, last = (
                    (event.id, relation["event_id"])
                    if kind in ("before", "causes")
                    else (relation["event_id"], event.id)
                )
                edges.setdefault(first, set()).add(last)
        if event.predicate == "revealed":
            if (
                reading_order is None
                or event.reading_order is None
                or event.reading_order > reading_order
            ):
                continue
            status, lo, hi = "active", event.reading_order, event.reading_order
        else:
            status, lo, hi = active_window(event, at, calendar)
            if status == "outside":
                continue
        field = {"lost": "holder", "inferred": "knows"}.get(event.predicate, event.predicate)
        grouped.setdefault((event.entity_id, field, event.holder_id), []).append(
            (event, status, lo, hi)
        )
    items = []
    uncertain = []
    for candidates in grouped.values():
        # Ignore effects definitively superseded by another effect. Overlapping
        # windows without an explicit order cannot select a new winner.
        latest_lower = max(
            (lo for _, st, lo, _ in candidates if st == "active" and lo is not None), default=None
        )
        possible = [
            row
            for row in candidates
            if row[3] is None or latest_lower is None or row[3] >= latest_lower
        ]
        if edges:
            possible = [
                row
                for row in possible
                if not any(
                    other[1] == "active" and strictly_before(row[0].id, other[0].id, edges)
                    for other in possible
                    if other[0].id != row[0].id
                )
            ]
        if len({(e.predicate, e.value) for e, _, _, _ in possible}) == 1 and all(
            st == "active" for _, st, _, _ in possible
        ):
            items.append(record(min((e for e, _, _, _ in possible), key=lambda e: e.id)))
        else:
            uncertain.extend(record(e) for e, _, _, _ in possible)
    return {
        "items": sorted(items, key=lambda e: e["id"]),
        "uncertain": sorted(uncertain, key=lambda e: e["id"]),
    }


@router.get("/world-state")
def world_state(
    project_id: str,
    at: int | None = None,
    layer: Layer = "reality",
    reading_order: int | None = None,
    calendar_id: str = "story",
    db: Session = Depends(get_db),
):
    project(db, project_id)
    rows = db.scalars(select(WorldEvent).where(WorldEvent.project_id == project_id)).all()
    state = project_state(rows, at, layer, reading_order, calendar_id)
    return {group: [public_clock(row) for row in items] for group, items in state.items()}


@router.get("/scenes/{scene_id}/scope")
def scope(project_id: str, scene_id: str, db: Session = Depends(get_db)):
    scene(db, project_id, scene_id)
    row = db.get(SceneScope, scene_id)
    return public_clock(record(row)) if row else ScopeBody().model_dump()


@router.put("/scenes/{scene_id}/scope")
def set_scope(project_id: str, scene_id: str, body: ScopeBody, db: Session = Depends(get_db)):
    project(db, project_id, True)
    scene(db, project_id, scene_id)
    if body.plan_id:
        plan = db.get(PlanningDocument, body.plan_id)
        if (
            not plan
            or plan.project_id != project_id
            or plan.kind != "plan"
            or plan.approved_at is None
        ):
            raise HTTPException(422, "Укажите утверждённый план из этого проекта")
    if body.pov_id:
        scoped_entity(db, project_id, body.pov_id, "character")
    row = db.get(SceneScope, scene_id) or SceneScope(project_id=project_id, scene_id=scene_id)
    values = body.model_dump()
    changed = any(getattr(row, k, None) != v for k, v in values.items())
    for k, v in values.items():
        setattr(row, k, v)
    db.add(row)
    if changed:
        from .revalidation import enqueue_snapshot_change
        enqueue_snapshot_change(db, project_id, "scope:" + uid(), "scene_scope")
    db.commit()
    return public_clock(record(row))


def world_snapshot(db, project_id):
    from .campaigns import Chapter, ChapterScene
    from .literature import Book, Scene

    rows = db.scalars(select(WorldEvent).where(WorldEvent.project_id == project_id)).all()
    entity_rows = db.scalars(select(Entity).where(Entity.project_id == project_id)).all()
    # Bind validation to concealed as well as visible source data without
    # disclosing private canon to the writer's context.
    books = db.scalars(select(Book).where(Book.project_id == project_id)).all()
    chapters = db.scalars(select(Chapter).where(Chapter.project_id == project_id)).all()
    chapter_ids = [c.id for c in chapters]
    links = db.scalars(select(ChapterScene).where(ChapterScene.chapter_id.in_(chapter_ids))).all()
    scenes = db.scalars(select(Scene).where(Scene.project_id == project_id)).all()
    scopes = db.scalars(select(SceneScope).where(SceneScope.project_id == project_id)).all()
    source = {
        "entities": sorted((record(e) for e in entity_rows), key=lambda e: e["id"]),
        "events": sorted((record(e) for e in rows), key=lambda e: e["id"]),
        # Reordering invalidates old reader/reveal checks, including checks
        # for scenes whose own text and world time did not change.
        "reading_manifest": {
            "books": sorted((b.id, b.order) for b in books),
            "chapters": sorted((c.id, c.book_id, c.order) for c in chapters),
            "scenes": sorted((s.id, s.book_id, s.order) for s in scenes),
            "links": sorted((link.chapter_id, link.scene_id, link.order) for link in links),
            "scope": sorted((s.scene_id, s.reading_order) for s in scopes),
        },
    }
    # Anchors are author declarations which affect formal validation.  Include
    # them in every scene's world hash so old checks cannot survive an edit.
    from .assertion_anchors import AssertionTimeAnchor

    anchors = db.scalars(select(AssertionTimeAnchor).where(
        AssertionTimeAnchor.project_id == project_id
    )).all()
    if anchors:
        source["assertion_time_anchors"] = sorted(
            (record(a) for a in anchors), key=lambda a: a["id"]
        )
        # A change in another scene's story time/calendar/layer can alter
        # cross-scene temporal visibility even when reading order is unchanged.
        source["anchored_scope_manifest"] = sorted(
            (record(s) for s in scopes), key=lambda s: s["scene_id"]
        )
    return source


def scene_memory(db, project_id, scene_id):
    frame = db.get(SceneScope, scene_id)
    rows = db.scalars(select(WorldEvent).where(WorldEvent.project_id == project_id)).all()
    entity_rows = db.scalars(select(Entity).where(Entity.project_id == project_id)).all()
    source = world_snapshot(db, project_id)
    source_hash = hashlib.sha256(
        json.dumps(source, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()
    if not frame:
        return {"frame": None, "states": [], "source_hash": source_hash}
    states = project_state(
        rows, frame.at, frame.layer, frame.reading_order, frame.calendar_id or "story"
    )
    # Concealed information about a secret does not enter the writer context through author notes.
    visible = [
        e
        for e in states["items"]
        if e["predicate"] != "revealed"
        and (
            e["predicate"] not in {"knows", "holds_clue", "inferred", "belief"}
            or e["holder_id"] == frame.pov_id
        )
    ]
    entities = {e.id: e for e in entity_rows}
    visible = [
        e
        for e in visible
        if entities[e["entity_id"]].kind != "secret"
        or (frame.pov_id and e["holder_id"] == frame.pov_id)
    ]
    return {
        "frame": record(frame),
        "source_hash": source_hash,
        "states": [
            {
                "id": e["id"],
                "entity": entities[e["entity_id"]].name,
                "predicate": e["predicate"],
                "value": e["value"],
                "at": e["at"],
            }
            for e in visible
        ],
    }
