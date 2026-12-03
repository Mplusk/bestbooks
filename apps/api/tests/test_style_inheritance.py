from test_literature import client, make_scene  # noqa: F401
from bookfactory import campaigns, jobs, semantic, style, literature


def test_chapter_inheritance_approval_and_freshness(client):
    for module in (style, campaigns):
        client.app.include_router(module.router, prefix="/api/v1")
    p, b, s = make_scene(client)
    base = "/api/v1/projects/" + p["id"]
    path = base + "/style/cards"
    chapter = client.post(
        base + "/books/" + b["id"] + "/chapters", json={"title": "Окно"}
    ).json()
    assert (
        client.post(
            base + "/chapters/" + chapter["id"] + "/scenes",
            json={"scene_id": s["id"], "order": 0},
        ).status_code
        == 201
    )

    def approve(card):
        return client.post(path + "/" + card["id"] + "/approve")

    def snapshot():
        with client.factory() as db:
            return jobs.scene_context(db, p["id"], s["id"])

    revisions = []
    for scope, target, fields in [
        ("author", None, {"genre": "Сказка", "rhythm": "медленно"}),
        ("series", None, {"person": "третье"}),
        ("book", b["id"], {"tone": "светлый"}),
        ("chapter", chapter["id"], {"rhythm": "быстрее"}),
        ("scene", s["id"], {"emotion": "удивление"}),
    ]:
        before = snapshot()
        r = client.post(
            path,
            json={
                "scope": scope,
                "target_id": target,
                "title": scope,
                "fields": fields,
            },
        )
        assert r.status_code == 201, r.text
        revisions.append(r.json()["id"])
        assert snapshot() == before
        assert approve(r.json()).status_code == 200
        assert literature.manifest_hash(snapshot()) != literature.manifest_hash(before)
    profile = snapshot()["style_cards"]
    assert profile["source_revisions"] == revisions
    assert profile["fields"] == {
        "genre": "Сказка",
        "rhythm": "быстрее",
        "person": "третье",
        "tone": "светлый",
        "emotion": "удивление",
    }
    conflict = client.post(
        path,
        json={
            "scope": "author",
            "title": "Строже",
            "parent_id": revisions[0],
            "fields": {"rhythm": "медленно"},
            "locks": ["rhythm"],
        },
    ).json()
    assert approve(conflict).status_code == 409
    assert snapshot()["style_cards"] == profile
    archive = client.get(base + "/archive-export")
    assert archive.status_code == 200, archive.text
    restored = client.post(
        "/api/v1/archives/import",
        files={"file": ("project.zip", archive.content, "application/zip")},
    )
    assert restored.status_code == 201, restored.text
    other = "/api/v1/projects/" + restored.json()["id"]
    copied_book = client.get(other + "/books").json()[0]
    copied_scene = client.get(other + "/books/" + copied_book["id"] + "/scenes").json()[
        0
    ]
    copied = client.get(other + "/style/scenes/" + copied_scene["id"]).json()["profile"]
    assert copied["fields"] == profile["fields"]
    assert not set(copied["source_revisions"]).intersection(revisions)
    foreign = make_scene(client)[0]
    assert (
        client.post(
            "/api/v1/projects/" + foreign["id"] + "/style/cards",
            json={
                "scope": "chapter",
                "target_id": chapter["id"],
                "title": "Ошибка",
                "fields": {"genre": "Сказка"},
            },
        ).status_code
        == 404
    )


def test_named_voice_sample_and_privacy(client):
    client.app.include_router(style.router, prefix="/api/v1")
    p, _, s = make_scene(client)
    path = "/api/v1/projects/" + p["id"] + "/style/cards"
    with client.factory.begin() as db:
        hero = semantic.Entity(
            project_id=p["id"], kind="character", name="Ёж", aliases=["Гость"]
        )
        db.add(hero)
        db.flush()
        entity_id = hero.id
    payload = {
        "scope": "voice",
        "target_id": entity_id,
        "title": "Голос",
        "fields": {"address": "На вы"},
        "samples": [
            {"source": "Собственный пример", "text": "Сударь!", "purpose": "dialogue"}
        ],
    }
    assert client.post(path, json=payload).status_code == 422
    card = client.post(path, json={**payload, "sample_rights_confirmed": True}).json()
    assert card["samples"][0]["rights_confirmed"]
    assert client.post(path + "/" + card["id"] + "/approve").status_code == 200
    with client.factory() as db:
        context = jobs.scene_context(db, p["id"], s["id"])
        assert (
            context["style_cards"]["character_voices"]["Ёж"]["fields"]
            == payload["fields"]
        )
        assert context["style"] is None
        assert style.named_voices(db, p["id"], ["Гость"]) == {}
