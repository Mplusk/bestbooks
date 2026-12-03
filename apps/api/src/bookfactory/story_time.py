"""Author-defined story clocks, interval uncertainty and ordering constraints."""

from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema, model_validator

Tick = Annotated[
    int,
    Field(ge=-(2**63), le=2**63 - 1),
    WithJsonSchema(
        {
            "anyOf": [
                {"type": "string", "pattern": "^-?[0-9]+$"},
                {"type": "integer", "format": "int64"},
            ]
        },
        mode="validation",
    ),
]
RELATIONS = ("before", "after", "during", "overlaps", "causes", "requires")


class Relation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["before", "after", "during", "overlaps", "causes", "requires"]
    event_id: str = Field(min_length=1, max_length=36)


class Timing(BaseModel):
    model_config = ConfigDict(extra="forbid")
    calendar_id: str = Field(default="story", min_length=1, max_length=80)
    time_kind: Literal["exact", "interval", "relative", "unknown"] = "unknown"
    event_shape: Literal["instant", "duration"] = "instant"
    start_min: Tick | None = None
    start_max: Tick | None = None
    end_min: Tick | None = None
    end_max: Tick | None = None
    open_started: bool = False
    open_ended: bool = False
    anchor_event_id: str | None = None
    offset_min: Tick | None = None
    offset_max: Tick | None = None
    display_label: str = Field(default="", max_length=200)
    precision: str = Field(default="tick", max_length=50)
    links: list[Relation] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def bounds(self):
        if self.time_kind == "exact" and (
            self.start_min is None or self.start_min != self.start_max
        ):
            raise ValueError("Для точного начала нужны две одинаковые границы")
        if (
            self.time_kind == "interval"
            and not self.open_started
            and self.start_min is None
            and self.start_max is None
        ):
            raise ValueError("Укажите хотя бы одну границу интервала")
        if self.time_kind == "unknown" and any(
            x is not None for x in (self.start_min, self.start_max, self.end_min, self.end_max)
        ):
            raise ValueError("Для известных границ выберите интервал")
        if self.time_kind == "relative" and (
            not self.anchor_event_id or self.offset_min is None or self.offset_max is None
        ):
            raise ValueError("Укажите исходное событие и границы смещения")
        if self.time_kind != "relative" and self.anchor_event_id:
            raise ValueError("Якорь допустим для относительного времени")
        for lo, hi in (
            (self.start_min, self.start_max),
            (self.end_min, self.end_max),
            (self.offset_min, self.offset_max),
        ):
            if lo is not None and hi is not None and lo > hi:
                raise ValueError("Обратные границы времени")
        if self.event_shape == "instant" and (
            self.end_min is not None
            or self.end_max is not None
            or self.open_started
            or self.open_ended
        ):
            raise ValueError("Для длительности выберите интервал действия")
        if (
            self.end_max is not None
            and self.start_min is not None
            and self.end_max <= self.start_min
        ):
            raise ValueError("Окончание длительности должно быть позже начала")
        return self

    def external(self):
        data = self.model_dump()
        for field in ("start_min", "start_max", "end_min", "end_max", "offset_min", "offset_max"):
            if data[field] is not None:
                data[field] = str(data[field])
        return data


def timing_of(event):
    timing = getattr(event, "timing", None)
    return (
        Timing.model_validate(timing)
        if timing
        else Timing(time_kind="exact", start_min=event.at, start_max=event.at)
        if event.at is not None
        else Timing()
    )


def prepare(candidate_id, timing, existing, *, validate_graph=True):
    """Derive immutable relative bounds and reject impossible or cyclic constraints."""
    by_id = existing if isinstance(existing, dict) else {event.id: event for event in existing}
    if timing.time_kind == "relative":
        anchor = by_id.get(timing.anchor_event_id)
        if not anchor:
            raise ValueError("Якорь отсутствует в этом мире")
        base = timing_of(anchor)
        if base.calendar_id != timing.calendar_id:
            raise ValueError("Якорь принадлежит другому календарю")
        raw = timing.model_dump()
        for bound in ("min", "max"):
            val = getattr(base, "start_" + bound)
            raw["start_" + bound] = (
                val + getattr(timing, "offset_" + bound) if val is not None else None
            )
        timing = Timing.model_validate(raw)
    graph = TopologicalSorter()
    records = [(candidate_id, timing)]
    if validate_graph:
        records.extend(
            (e.id, timing_of(e))
            for e in by_id.values()
            if e.id != candidate_id and getattr(e, "timing", None)
        )
    for id, item in records:
        for relation in item.links:
            if relation.event_id not in by_id or relation.event_id == id:
                raise ValueError("Отношение должно связывать два события этого мира")
            other = timing_of(by_id[relation.event_id])
            if other.calendar_id != item.calendar_id:
                raise ValueError("Для отношения нужен общий календарь")
            if relation.kind in ("before", "causes", "after", "requires"):
                left, right = (
                    (id, relation.event_id)
                    if relation.kind in ("before", "causes")
                    else (relation.event_id, id)
                )
                graph.add(right, left)
                early, late = (item, other) if left == id else (other, item)
                if (
                    early.start_min is not None
                    and late.start_max is not None
                    and early.start_min > late.start_max
                ):
                    raise ValueError("Отношение противоречит зарегистрированному времени")
            elif relation.kind in ("during", "overlaps"):
                a_end = item.end_max if item.event_shape == "duration" else item.start_max
                b_end = other.end_max if other.event_shape == "duration" else other.start_max
                if (
                    a_end is not None and other.start_min is not None and a_end < other.start_min
                ) or (b_end is not None and item.start_min is not None and b_end < item.start_min):
                    raise ValueError("Интервалы событий не пересекаются")
                if relation.kind == "during" and (
                    (
                        item.start_max is not None
                        and other.start_min is not None
                        and item.start_max < other.start_min
                    )
                    or (b_end is not None and item.end_min is not None and item.end_min > b_end)
                ):
                    raise ValueError("Событие не помещается в интервал родителя")
    try:
        list(graph.static_order())
    except CycleError as exc:
        raise ValueError("Цикл временных или причинных зависимостей") from exc
    return timing


def validate_archive(events):
    ordering = TopologicalSorter()
    anchors = TopologicalSorter()
    for id, event in events.items():
        if not event.timing:
            continue
        timing = Timing.model_validate(event.timing)
        if timing.anchor_event_id:
            anchors.add(id, timing.anchor_event_id)
        for relation in timing.links:
            if relation.kind in ("before", "causes"):
                ordering.add(relation.event_id, id)
            if relation.kind in ("after", "requires"):
                ordering.add(id, relation.event_id)
        if prepare(id, timing, events, validate_graph=False).external() != timing.external():
            raise ValueError("Границы времени не соответствуют основанию")
    try:
        list(ordering.static_order())
        list(anchors.static_order())
    except CycleError as exc:
        raise ValueError("Цикл ограничений времени в архиве") from exc


def active_window(event, at, calendar):
    """Return eligibility and the range of possible activation times."""
    t = timing_of(event)
    if t.calendar_id != calendar:
        return "outside", None, None
    if at is None:
        return "uncertain", None, None
    if t.start_min is not None and t.start_min > at:
        return "outside", None, None
    if t.event_shape == "duration" and t.end_max is not None and at >= t.end_max:
        return "outside", None, None
    if not t.open_started and (t.start_max is None or t.start_max > at):
        return "uncertain", t.start_min, t.start_max
    if t.event_shape == "duration" and not t.open_ended and (t.end_min is None or at >= t.end_min):
        return "uncertain", t.start_min, t.start_max
    return "active", t.start_min, t.start_max


def strictly_before(left, right, edges):
    pending = [left]
    visited = set()
    while pending:
        current = pending.pop()
        if current in visited:
            continue
        visited.add(current)
        for next_id in edges.get(current, ()):
            if next_id == right:
                return True
            pending.append(next_id)
    return False
