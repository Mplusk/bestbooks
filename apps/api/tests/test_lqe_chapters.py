"""Complete chapter review with a synthetic provider and actual durable task."""

import json
from contextlib import nullcontext
from types import SimpleNamespace

from test_literature import client, make_scene  # noqa: F401

from bookfactory import (
    campaigns,
    permits,
    providers,
)
from bookfactory import (
    chapter_audits as audits,
)
from bookfactory import (
    lqe_chapters as chapters,
)
from bookfactory.lqe_metrics import KEYS


def setup(client, monkeypatch, *, requested=None, observed=None):  # noqa: F811
    client.app.include_router(campaigns.router, prefix="/api/v1")
    client.app.include_router(audits.router, prefix="/api/v1")
    p, b, first = make_scene(client)
    base = "/api/v1/projects/" + p["id"]
    book = base + "/books/" + b["id"]
    second = client.post(
        book + "/scenes", json={"title": "Письмо", "text": "Листок упал на тропу."}
    ).json()
    ch = client.post(book + "/chapters", json={"title": "Переход"}).json()
    path = base + "/chapters/" + ch["id"]
    for ix, s in enumerate([first, second]):
        assert (
            client.post(
                path + "/scenes", json={"scene_id": s["id"], "order": ix}
            ).status_code
            == 201
        )
    monkeypatch.setattr(
        providers,
        "effective",
        lambda *_: {
            "preset": "custom",
            "bindings": {"style_reviewer": {"model": "m", "connection_id": "c", "output_limit": requested}},
        },
    )
    binding = (
        SimpleNamespace(generation=1, provider="openai"),
        SimpleNamespace(input_limit=64000, output_limit=8000),
        "responses",
    )
    for module in (providers, audits):
        monkeypatch.setattr(module, "get_binding", lambda *_: binding)
    monkeypatch.setattr(providers, "require_operation", lambda *_: None)
    monkeypatch.setattr(audits, "SessionLocal", client.factory)
    monkeypatch.setattr(audits, "heartbeat", lambda *_: nullcontext())
    monkeypatch.setattr(permits, "permit", lambda: nullcontext())
    raw = {
        "spelling": "CLEAR",
        "punctuation": "CLEAR",
        "contradictions": "CLEAR",
        "findings": [],
        "coverage": [
            {
                "criterion": k,
                "status": "CHECKED",
                "quote": first["text"],
                "reason": "Основание",
            }
            for k in KEYS
        ],
        "transitions": [
            {
                "left_revision_id": first["revision_id"],
                "right_revision_id": second["revision_id"],
                "left_quote": first["text"],
                "right_quote": second["text"],
                "reason": "Связаны",
                "status": "PASS",
            }
        ],
    }

    class Transport:
        def count_tokens(self, *args):
            return 100

        def generate(self, model, family, system, payload, limit, schema):
            if observed is not None:
                observed.append(limit)
            assert "transitions" in schema["properties"]
            assert [s["text"] for s in json.loads(payload)["scenes"]] == [
                first["text"],
                second["text"],
            ]
            assert "connection_id" not in payload
            return SimpleNamespace(
                text=json.dumps(raw), model="resolved", response_id="fixture"
            )

        def close(self):
            pass

    monkeypatch.setattr(audits, "adapter", lambda _: Transport())
    return base, path + "/quality", first, second, raw, p["id"], b["id"]


def test_chapter_role_budget_and_shared_window(client, monkeypatch):  # noqa: F811
    from bookfactory import capabilities

    observed = []
    _, path, *_ = setup(client, monkeypatch, requested=32000, observed=observed)
    flags = {"output_limit": 24000, "shared_window": 64000}
    monkeypatch.setattr(capabilities, "manual", lambda *_: SimpleNamespace(id=1, flags=flags))

    def run():
        audits.audit_chapter.run(client.post(path).json()["id"])
        return client.get(path).json()["reports"][0]

    assert run()["status"] == "PASS"
    assert observed == [24000]
    flags["shared_window"] = 26048
    assert run()["error"] == "context_overflow_required"
    assert observed == [24000]


def test_whole_chapter_and_freshness(client, monkeypatch):  # noqa: F811
    base, path, first, second, raw, p, b = setup(client, monkeypatch)
    assert client.get(path).json()["reports"] == []

    def queue():
        res = client.post(path)
        assert res.status_code == 202, res.text
        return res.json()["id"]

    def latest():
        return client.get(path).json()["reports"][0]

    def blocked():
        with client.factory() as db:
            return bool(chapters.publication_blockers(db, p, b))

    assert blocked()
    id = queue()
    assert queue() == id
    audits.audit_chapter.run(id)
    row = latest()
    assert row["status"] == "PASS", row
    assert row["report"]["quality"]["scope"] == "chapter"
    assert row["report"]["coverage"][0]["revision_id"] == first["revision_id"]
    assert not blocked()
    batch = base + "/books/" + b + "/chapter-quality"
    assert client.post(batch).json()["chapters"][0]["id"] == id
    assert client.post(batch.replace(p, "another")).status_code == 404
    assert client.get(path.replace("/quality", "/branch-audits")).json() == []
    raw["transitions"][0]["status"] = "FAIL"
    audits.audit_chapter.run(queue())
    assert latest()["status"] == "FAIL" and blocked()
    raw["transitions"][0]["right_quote"] = "Выдумка"
    retry_id = queue()
    audits.audit_chapter.run(retry_id)
    assert latest()["status"] == "queued"
    audits.audit_chapter.run(retry_id)
    assert latest()["status"] == "INCONCLUSIVE"
    assert latest()["report"]["first_invalid"]
    raw["transitions"] = []
    audits.audit_chapter.run(queue())
    assert latest()["status"] == "INCONCLUSIVE"
    id = queue()
    with client.factory.begin() as db:
        fence = audits.claim(db, id)["fence"]
    assert (
        client.put(
            base + "/scenes/" + second["id"],
            json={"expected_revision_id": second["revision_id"], "text": "Новый текст"},
        ).status_code
        == 200
    )
    with client.factory.begin() as db:
        audits.complete(db, id, fence, report=raw)
    assert (
        latest()["status"] == "paused_stale" and not latest()["current"] and blocked()
    )


def test_protect_snapshot_atomic(client, monkeypatch):  # noqa: F811
    _base, path, first, second, _, p, _b = setup(client, monkeypatch)
    revisions = {s["id"]: s["revision_id"] for s in (first, second)}
    lock = path + "/protect"
    assert (
        client.post(
            lock, json={"expected_revisions": {second["id"]: "stale"}}
        ).status_code
        == 409
    )
    assert not any(s["locked"] for s in client.get(path).json()["scenes"])
    assert client.post(
        lock, json={"expected_revisions": revisions, "scene_id": first["id"]}
    ).json() == {"protected": 1}
    for count in (1, 0):
        assert client.post(lock, json={"expected_revisions": revisions}).json() == {
            "protected": count
        }
    assert all(s["locked"] for s in client.get(path).json()["scenes"])
    assert (
        client.post(
            lock.replace(p, "another"), json={"expected_revisions": revisions}
        ).status_code
        == 404
    )


def test_segmented_chapter_queue_and_replay(client, monkeypatch):  # noqa: F811
    import copy

    _, path, first, second, raw, p, b = setup(client, monkeypatch)
    calls = []
    block = False

    class Transport:
        def count_tokens(self, model, material):
            return (
                100000
                if first["text"] in material
                and second["text"] in material
                and "opening" not in material
                else 100
            )

        def generate(self, model, family, system, payload, limit, schema):
            scenes = json.loads(payload)["scenes"]
            calls.append(scenes)
            out = copy.deepcopy(raw)
            if len(scenes) == 1:
                out["transitions"] = []
                if block and scenes[0]["text"] == first["text"]:
                    out["contradictions"] = "ISSUES"
                    out["findings"] = [
                        dict(
                            criterion="plot",
                            severity="HIGH",
                            quote=first["text"],
                            explanation="Разрыв",
                            recommendation="Сверить",
                        )
                    ]
                for item in out["coverage"]:
                    item["quote"] = "Выдумка" if len(calls) == 1 else scenes[0]["text"]
            else:
                assert [s["opening"] for s in scenes] == [first["text"], second["text"]]
                assert all(s["review"]["coverage"] for s in scenes)
            return SimpleNamespace(
                text=json.dumps(out), model="resolved", response_id="fixture"
            )

        def close(self):
            pass

    monkeypatch.setattr(audits, "adapter", lambda _: Transport())
    rid = client.post(path).json()["id"]
    for expected in ["queued", "queued", "queued", "PASS"]:
        audits.audit_chapter.run(rid)
        row = client.get(path).json()["reports"][0]
        assert row["status"] == expected, row
    assert len(calls) == 4
    assert row["report"]["segments"][0]["first_invalid"]
    with client.factory.begin() as db:
        assert not chapters.publication_blockers(db, p, b)
        audit = db.get(audits.ChapterAudit, rid)
        audit.report = {**audit.report, "segments": audit.report["segments"][::-1]}
        assert chapters.publication_blockers(db, p, b)

    block = True
    rid = client.post(path).json()["id"]
    for _ in range(3):
        audits.audit_chapter.run(rid)
    row = client.get(path).json()["reports"][0]
    assert row["status"] == "FAIL"
    assert row["report"]["quality"]["checks"]["contradictions"] == "ISSUES"
    assert (
        row["report"]["quality"]["evidence"][0]["revision_id"] == first["revision_id"]
    )

    # A single scene that cannot fit must never be silently cut.
    monkeypatch.setattr(Transport, "count_tokens", lambda *_: 100000)
    rid = client.post(path).json()["id"]
    audits.audit_chapter.run(rid)
    row = client.get(path).json()["reports"][0]
    assert row["status"] == "paused_provider"
    assert len(calls) == 7
