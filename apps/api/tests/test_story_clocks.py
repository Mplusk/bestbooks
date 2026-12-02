import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
from hypothesis import given, strategies as st
from bookfactory.semantic import WorldEvent, project_state


def event(id, at, value, field="health", layer="reality", reader=None, holder=None):
    return WorldEvent(
        id=id,
        project_id="a",
        entity_id="mark",
        predicate=field,
        value=value,
        at=at,
        layer=layer,
        reading_order=reader,
        holder_id=holder,
        source="fixture",
    )


@given(st.permutations([0, 1, 2]))
def test_reordering_events_preserves_state(sequence):
    rows = [event("a", 1, "здоров"), event("b", 5, "перелом"), event("c", 12, "восстановился")]
    reordered = [rows[i] for i in sequence]
    for moment, expected in [(2, "здоров"), (7, "перелом"), (15, "восстановился")]:
        result = project_state(reordered, moment, "reality", 0)
        assert [i["value"] for i in result["items"]] == [expected]


def test_layers_unknown_reading_and_inventory_are_independent():
    rows = [
        event("a", 1, "музей", "owner"),
        event("b", 2, "Марк", "holder"),
        event("c", 4, "утерян", "lost"),
        event("d", 8, "у Лины", "holder", "dream"),
        event("e", None, "в подвале", "location"),
        event("f", 1, "тайна", "revealed", reader=7),
        event("g", 3, "тайна", "knows", holder="nora"),
    ]
    state = project_state(rows, 5, "reality", 3)
    assert {e["predicate"] for e in state["items"]} == {"owner", "lost", "knows"}
    assert [e["id"] for e in state["uncertain"]] == ["e"]
    assert {e["id"] for e in project_state(rows, 1, "reality", 9)["items"]} == {"a", "f"}
    assert [e["id"] for e in project_state(rows, 9, "dream", 9)["items"]] == ["d"]


def test_ambiguous_time_is_not_resolved_by_insert_order():
    result = project_state([event("a", 2, "архив"), event("b", 2, "вокзал")], 2, "reality", 1)
    assert not result["items"] and len(result["uncertain"]) == 2
