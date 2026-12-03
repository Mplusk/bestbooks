import pytest
from bookfactory.semantic import WorldEvent, project_state
from bookfactory.story_time import Timing, prepare, validate_archive


def event(id, value, timing):
    return WorldEvent(
        id=id,
        project_id="p",
        entity_id="hero",
        predicate="location",
        layer="reality",
        value=value,
        source="автор",
        timing=timing.external(),
    )


def test_overlapping_starts_and_half_open_durations():
    a = event("a", "Маяк", Timing(time_kind="interval", start_min=2, start_max=5))
    b = event("b", "Порт", Timing(time_kind="interval", start_min=4, start_max=8))
    assert not project_state([a, b], 1, "reality", 0)["items"]
    assert project_state([a, b], 7, "reality", 0)["uncertain"]
    assert len(project_state([a, b], 10, "reality", 0)["uncertain"]) == 2
    b.timing = {**b.timing, "links": [{"kind": "after", "event_id": "a"}]}
    assert [r["value"] for r in project_state([a, b], 10, "reality", 0)["items"]] == ["Порт"]
    duration = event(
        "d",
        "Пещера",
        Timing(
            time_kind="exact",
            start_min=3,
            start_max=3,
            event_shape="duration",
            end_min=7,
            end_max=7,
        ),
    )
    assert project_state([duration], 6, "reality", 0)["items"]
    assert not project_state([duration], 7, "reality", 0)["items"]


def test_http_clock_round_trip_exceeds_javascript_safe_integer(isolated_engine):
    from test_revalidation_storylines import client_for

    moment = "9007199254740993"
    with client_for(isolated_engine) as client:
        project = client.post("/api/v1/projects", json={"title": "Календарь"}).json()["id"]
        path = f"/api/v1/projects/{project}"
        entity = client.post(path + "/entities", json={"kind": "place", "name": "Архив"}).json()[
            "id"
        ]
        event = {
            "entity_id": entity,
            "predicate": "status",
            "value": "открыт",
            "at": moment,
            "source": "Автор",
        }
        response = client.post(path + "/timeline", json=event)
        assert response.status_code == 201 and response.json()["at"] == moment
        assert client.get(path + "/timeline").json()[0]["at"] == moment
        assert (
            client.get(path + "/world-state", params={"at": moment}).json()["items"][0]["at"]
            == moment
        )
        assert (
            client.get(path + "/world-state", params={"at": str(int(moment) - 1)}).json()["items"]
            == []
        )
        assert client.post(path + "/timeline", json={**event, "at": str(2**63)}).status_code == 422


def test_relative_calendar_and_cycles():
    base = event(
        "a",
        "дом",
        Timing(time_kind="exact", start_min=2**40, start_max=2**40, calendar_id="сезоны"),
    )
    relative = Timing(
        time_kind="relative", calendar_id="сезоны", anchor_event_id="a", offset_min=2, offset_max=4
    )
    t = prepare("b", relative, [base])
    assert t.external()["start_min"] == str(2**40 + 2)
    assert not project_state([base], 2**40, "reality", 0)["items"]
    assert project_state([base], 2**40, "reality", 0, "сезоны")["items"]
    b = event("b", "порт", t)
    validate_archive({"a": base, "b": b})
    base.timing = {**base.timing, "links": [{"kind": "after", "event_id": "b"}]}
    b.timing = {**b.timing, "links": [{"kind": "after", "event_id": "a"}]}
    with pytest.raises(ValueError):
        validate_archive({"a": base, "b": b})
