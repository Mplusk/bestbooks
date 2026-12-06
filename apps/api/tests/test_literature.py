import os

os.environ.setdefault("DATABASE_URL", "sqlite://")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from bookfactory.db import get_db
from bookfactory.literature import (
    router,
    digest,
    build_scene_context,
    save_ai_draft,
    save_ai_review,
    save_ai_extractions,
)


@pytest.fixture
def client(isolated_engine):
    engine = isolated_engine
    factory = sessionmaker(engine, expire_on_commit=False)
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")

    def override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override
    with TestClient(app) as c:
        c.factory = factory
        yield c
    engine.dispose()


def make_scene(client):
    p = client.post("/api/v1/projects", json={"title": "Мир"}).json()
    b = client.post(f"/api/v1/projects/{p['id']}/books", json={"title": "Книга"}).json()
    s = client.post(
        f"/api/v1/projects/{p['id']}/books/{b['id']}/scenes",
        json={"title": "Первая", "text": "Ёж 🦔"},
    ).json()
    return p, b, s


def test_revision_conflict_restore_and_scope(client):
    p, b, s = make_scene(client)
    path = f"/api/v1/projects/{p['id']}/scenes/{s['id']}"
    changed = client.put(
        path, json={"text": "Другая строка", "expected_revision_id": s["revision_id"]}
    )
    assert changed.status_code == 200
    latest = changed.json()
    assert (
        client.put(
            path, json={"text": "Потерянная правка", "expected_revision_id": s["revision_id"]}
        ).status_code
        == 409
    )
    assert client.get(path).json()["text"] == "Другая строка"
    assert len(client.get(path + "/revisions").json()) == 2
    restored = client.post(
        path + "/restore",
        json={"revision_id": s["revision_id"], "expected_revision_id": latest["revision_id"]},
    ).json()
    assert restored["text"] == "Ёж 🦔" and restored["revision_id"] != s["revision_id"]
    other = client.post("/api/v1/projects", json={"title": "Другой мир"}).json()
    assert client.get(f"/api/v1/projects/{other['id']}/scenes/{s['id']}").status_code == 404
    assert client.get(f"/api/v1/projects/{other['id']}/search", params={"q": "Ёж"}).json() == []


def test_hash_and_check_are_honest_and_archive_blocks_writes(client):
    assert digest("е\u0308\r\n🦔") == digest("ё\n🦔")
    p, _, s = make_scene(client)
    path = f"/api/v1/projects/{p['id']}/scenes/{s['id']}"
    report = client.post(path + "/checks", json={}).json()
    assert report["status"] == "INCONCLUSIVE"
    assert "semantic" in report["coverage"]["not_run"]
    assert (
        client.post(
            path + "/accept",
            json={"check_id": report["id"], "expected_revision_id": s["revision_id"]},
        ).status_code
        == 409
    )
    assert client.post(f"/api/v1/projects/{p['id']}/archive").status_code == 200
    assert (
        client.put(
            path, json={"text": "изменение", "expected_revision_id": s["revision_id"]}
        ).status_code
        == 409
    )
    assert client.get(path).status_code == 200


def test_ai_draft_transaction_and_review_do_not_accept(client):
    p, _, s = make_scene(client)
    with client.factory.begin() as db:
        assert build_scene_context(db, p["id"], s["id"])["scene_revision_id"] == s["revision_id"]
        new_id = save_ai_draft(db, p["id"], s["id"], s["revision_id"], "Дождь идёт.", "test")
    with client.factory.begin() as db:
        review_id = save_ai_review(
            db,
            p["id"],
            s["id"],
            new_id,
            "reviewer",
            {"findings": [{"quote": "Нет в тексте", "severity": "major"}], "summary": ""},
        )
        from bookfactory.literature import Validation

        report = db.get(Validation, review_id)
        assert report.status == "INCONCLUSIVE"
        assert report.issues[0]["evidence_status"] == "INVALID_EVIDENCE"
        extracted = save_ai_extractions(
            db,
            p["id"],
            s["id"],
            new_id,
            [
                {
                    "subject": "Погода",
                    "predicate": "состояние",
                    "value": "дождь",
                    "quote": "Дождь идёт.",
                    "modality": "belief",
                },
                {
                    "subject": "Ключ",
                    "predicate": "место",
                    "value": "порт",
                    "quote": "Несуществующая цитата",
                },
            ],
        )
        assert (
            len(extracted["ids"]) == 1
            and len(extracted["rejected"]) == 1
            and extracted["status"] == "INCONCLUSIVE"
        )
    path = f"/api/v1/projects/{p['id']}/scenes/{s['id']}"
    assert client.get(path).json()["accepted_revision_id"] is None
    facts = client.get(f"/api/v1/projects/{p['id']}/facts").json()
    assert (
        facts[0]["status"] == "proposal"
        and facts[0]["modality"] == "belief"
        and facts[0]["start_offset"] == 0
    )
    edit = client.put(path, json={"text": "Правка", "expected_revision_id": new_id}).json()
    history = client.get(path + "/revisions").json()
    assert next(r for r in history if r["id"] == edit["revision_id"])["provider"] == "test"
    restored = client.post(
        path + "/restore",
        json={"revision_id": s["revision_id"], "expected_revision_id": edit["revision_id"]},
    ).json()
    history = client.get(path + "/revisions").json()
    assert next(r for r in history if r["id"] == restored["revision_id"])["provider"] is None


def test_draft_export_import_and_zip_traversal(client):
    import io
    import zipfile

    p, b, s = make_scene(client)
    base = f"/api/v1/projects/{p['id']}/books/{b['id']}"
    for kind in ("txt", "md", "docx", "epub"):
        response = client.get(base + "/export", params={"format": kind})
        assert (
            response.status_code == 200
            and response.headers["x-bookfactory-quality"] == "unverified-draft"
        )
        if kind == "docx":
            preview_docx = client.post(
                "/api/v1/projects/import/preview",
                files={
                    "file": (
                        "book.docx",
                        response.content,
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    )
                },
            )
            assert preview_docx.status_code == 200 and "Ёж 🦔" in preview_docx.json()["text"]
    preview = client.post(
        "/api/v1/projects/import/preview",
        files={"file": ("book.txt", "Привет".encode(), "text/plain")},
    )
    assert preview.status_code == 200 and preview.json()["text"] == "Привет"
    assert len(client.get(base + "/scenes").json()) == 1
    original_path = f"/api/v1/projects/{p['id']}/scenes/{s['id']}"
    update = client.put(
        original_path, json={"text": "Вторая версия", "expected_revision_id": s["revision_id"]}
    ).json()
    client.post(original_path + "/checks", json={})
    style = client.post(
        f"/api/v1/projects/{p['id']}/documents",
        json={"kind": "style", "title": "Голос", "content": "Ровный"},
    ).json()
    client.post(f"/api/v1/projects/{p['id']}/documents/{style['id']}/approve")
    archive = client.get(f"/api/v1/projects/{p['id']}/archive-export")
    imported = client.post(
        "/api/v1/archives/import", files={"file": ("draft.zip", archive.content, "application/zip")}
    )
    assert imported.status_code == 201
    assert imported.json()["content_hash_verified"] is True
    new_id = imported.json()["id"]
    restoration = client.get(f"/api/v1/projects/{new_id}/restoration").json()
    assert restoration["restored_unverified"] is True
    attest_path = f"/api/v1/projects/{new_id}/restoration/attest"
    assert (
        client.post(attest_path, json={"content_sha256": "0" * 64, "confirm": True}).status_code
        == 409
    )
    assert (
        client.post(
            attest_path, json={"content_sha256": restoration["content_sha256"], "confirm": False}
        ).status_code
        == 422
    )
    assert (
        client.post(
            attest_path, json={"content_sha256": restoration["content_sha256"], "confirm": True}
        ).status_code
        == 200
    )
    books = client.get(f"/api/v1/projects/{new_id}/books").json()
    restored_scene = client.get(f"/api/v1/projects/{new_id}/books/{books[0]['id']}/scenes").json()[
        0
    ]
    assert restored_scene["text"] == update["text"]
    revisions = client.get(
        f"/api/v1/projects/{new_id}/scenes/{restored_scene['id']}/revisions"
    ).json()
    assert {r["text"] for r in revisions} == {"Ёж 🦔", "Вторая версия"}
    assert len(client.get(f"/api/v1/projects/{new_id}/documents").json()) == 1
    with client.factory.begin() as db:
        from bookfactory.literature import Validation
        from sqlalchemy import select

        reports = db.scalars(select(Validation).where(Validation.project_id == new_id)).all()
        assert len(reports) == 1 and reports[0].revision_id == restored_scene["revision_id"]
    malicious = io.BytesIO()
    with zipfile.ZipFile(malicious, "w") as z:
        z.writestr("../escape", "x")
    assert (
        client.post(
            "/api/v1/archives/import",
            files={"file": ("bad.zip", malicious.getvalue(), "application/zip")},
        ).status_code
        == 422
    )


def test_plans_and_styles_are_immutable_and_not_shared_between_projects(client):
    p, _, scene = make_scene(client)
    root = f"/api/v1/projects/{p['id']}/documents"
    a = client.post(
        root, json={"kind": "style", "title": "Стиль", "content": "Спокойный ритм"}
    ).json()
    b = client.post(
        root,
        json={"kind": "style", "title": "Стиль", "content": "Другой ритм", "parent_id": a["id"]},
    ).json()
    client.post(root + "/" + a["id"] + "/approve")
    with client.factory.begin() as db:
        context = build_scene_context(db, p["id"], scene["id"])
        assert context["style"]["id"] == a["id"]
        assert context["style"]["content"] == "Спокойный ритм"
    assert b["approved_at"] is None
    other = client.post("/api/v1/projects", json={"title": "Иной"}).json()
    assert (
        client.post(f"/api/v1/projects/{other['id']}/documents/{a['id']}/approve").status_code
        == 404
    )


def test_branch_isolated_and_archive_restores_branch_heads(client):
    p, b, s = make_scene(client)
    prefix = f"/api/v1/projects/{p['id']}"
    branch = client.post(prefix + "/branches", json={"title": "Черновик"}).json()
    branch_path = prefix + f"/branches/{branch['id']}/scenes/{s['id']}"
    main_path = prefix + f"/scenes/{s['id']}"
    edit = client.put(
        main_path, json={"text": "Главная ветка", "expected_revision_id": s["revision_id"]}
    )
    assert edit.status_code == 200
    assert client.get(branch_path).json()["text"] == "Ёж 🦔"
    from uuid import uuid4

    rich = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "attrs": {"blockId": str(uuid4())},
                "content": [
                    {"type": "text", "text": "Альтернативный вариант", "marks": [{"type": "bold"}]}
                ],
            }
        ],
    }
    changed = client.put(
        branch_path,
        json={
            "text": "Альтернативный вариант",
            "document": rich,
            "expected_revision_id": s["revision_id"],
        },
    )
    assert changed.status_code == 200
    assert changed.json()["document"] == rich
    assert client.get(main_path).json()["text"] == "Главная ветка"
    assert (
        client.put(
            branch_path, json={"text": "Конфликт", "expected_revision_id": s["revision_id"]}
        ).status_code
        == 409
    )
    assert len(client.get(prefix + f"/branches/{branch['id']}/changes").json()) == 1
    archive = client.get(prefix + "/archive-export")
    imported = client.post(
        "/api/v1/archives/import",
        files={"file": ("project.zip", archive.content, "application/zip")},
    )
    assert imported.status_code == 201, imported.text
    new_id = imported.json()["id"]
    branches = client.get(f"/api/v1/projects/{new_id}/branches").json()
    restored_branch = next(x for x in branches if x["title"] == "Черновик")
    restored_books = client.get(f"/api/v1/projects/{new_id}/books").json()
    restored_scenes = client.get(
        f"/api/v1/projects/{new_id}/books/{restored_books[0]['id']}/scenes"
    ).json()
    sid = restored_scenes[0]["id"]
    restored = client.get(
        f"/api/v1/projects/{new_id}/branches/{restored_branch['id']}/scenes/{sid}"
    )
    assert restored.status_code == 200 and restored.json()["text"] == "Альтернативный вариант"
    assert restored.json()["document"] == rich


def test_rich_text_survives_transfer_and_keeps_protected_anchor(client):
    import io
    import zipfile
    from docx import Document
    from uuid import uuid4

    p, b, s = make_scene(client)
    path = f"/api/v1/projects/{p['id']}/scenes/{s['id']}"
    doc = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "attrs": {"blockId": str(uuid4())},
                "content": [
                    {"type": "text", "text": "Ёж", "marks": [{"type": "bold"}]},
                    {"type": "text", "text": " 🦔"},
                ],
            }
        ],
    }
    updated = client.put(
        path, json={"text": "Ёж 🦔", "document": doc, "expected_revision_id": s["revision_id"]}
    ).json()
    from bookfactory.editor import ProtectedSpan
    import hashlib

    with client.factory.begin() as db:
        db.add(
            ProtectedSpan(
                id=str(uuid4()),
                project_id=p["id"],
                scene_id=s["id"],
                revision_id=updated["revision_id"],
                quote="Ёж",
                sha256=hashlib.sha256("Ёж".encode()).hexdigest(),
                start_offset=0,
                active=True,
            )
        )
    base = f"/api/v1/projects/{p['id']}/books/{b['id']}"
    docx = Document(io.BytesIO(client.get(base + "/export", params={"format": "docx"}).content))
    assert any(
        run.text == "Ёж" and run.bold for paragraph in docx.paragraphs for run in paragraph.runs
    )
    epub = zipfile.ZipFile(
        io.BytesIO(client.get(base + "/export", params={"format": "epub"}).content)
    )
    assert b"<strong>" in epub.read("OEBPS/scene-0.xhtml")
    original_text_export = client.get(base + "/export", params={"format": "txt"}).content
    archive = client.get(f"/api/v1/projects/{p['id']}/archive-export")
    result = client.post(
        "/api/v1/archives/import",
        files={"file": ("project.zip", archive.content, "application/zip")},
    )
    assert result.status_code == 201 and result.json()["content_hash_verified"]
    newp = result.json()["id"]
    newb = client.get(f"/api/v1/projects/{newp}/books").json()[0]
    news = client.get(f"/api/v1/projects/{newp}/books/{newb['id']}/scenes").json()[0]
    assert news["document"] == doc
    assert (
        client.get(
            f"/api/v1/projects/{newp}/books/{newb['id']}/export", params={"format": "txt"}
        ).content
        == original_text_export
    )
    with client.factory.begin() as db:
        from sqlalchemy import select

        spans = db.scalars(select(ProtectedSpan).where(ProtectedSpan.project_id == newp)).all()
        assert (
            len(spans) == 1
            and spans[0].quote == "Ёж"
            and spans[0].revision_id == news["revision_id"]
        )


def test_original_blob_style_and_source_link_survive_portable_archive(
    client, tmp_path, monkeypatch
):
    import io
    import zipfile
    from sqlalchemy import select
    from bookfactory.files import FileObject, save, storage_path
    from bookfactory.style import StyleCard
    from bookfactory.literature import Revision

    p, b, s = make_scene(client)
    monkeypatch.setenv("BLOB_DIR", str(tmp_path / "source-blobs"))
    original = "Рукопись ёж 🦔".encode("utf-8")
    from docx import Document

    doc = Document()
    doc.add_paragraph("Оригинал DOCX")
    docx_buffer = io.BytesIO()
    doc.save(docx_buffer)
    original_docx = docx_buffer.getvalue()
    with client.factory.begin() as db:
        obj = save(db, p["id"], original, "источник.txt", "text/plain", "import_source")
        os.utime(storage_path(obj.sha256), (0, 0))
        docx_file = save(
            db,
            p["id"],
            original_docx,
            "источник.docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "import_source",
        )
        db.get(Revision, s["revision_id"]).source_file_id = obj.id
        db.add(
            StyleCard(
                project_id=p["id"],
                scope="author",
                target_id=p["id"],
                title="Голос",
                fields={"tone": "спокойный"},
                locks=["tone"],
                samples=[],
                created_at=1,
                approved_at=2,
            )
        )
        docx_id = docx_file.id
    assert (
        client.post(
            f"/api/v1/projects/{p['id']}/books/{b['id']}/scenes",
            json={"title": "DOCX", "text": "Оригинал DOCX", "source_file_id": docx_id},
        ).status_code
        == 201
    )
    archive = client.get(f"/api/v1/projects/{p['id']}/archive-export")
    assert archive.status_code == 200
    zipped = zipfile.ZipFile(io.BytesIO(archive.content))
    assert any(name.startswith("blobs/") for name in zipped.namelist())
    corrupted = io.BytesIO()
    with zipfile.ZipFile(corrupted, "w") as broken:
        for name in zipped.namelist():
            value = zipped.read(name)
            if name.startswith("blobs/") and value:
                value = bytes([value[0] ^ 1]) + value[1:]
            broken.writestr(name, value)
    count_before = len(client.get("/api/v1/projects").json())
    failed = client.post(
        "/api/v1/archives/import",
        files={"file": ("corrupt.zip", corrupted.getvalue(), "application/zip")},
    )
    assert failed.status_code == 422 and len(client.get("/api/v1/projects").json()) == count_before
    monkeypatch.setenv("BLOB_DIR", str(tmp_path / "destination-blobs"))
    restored = client.post(
        "/api/v1/archives/import",
        files={"file": ("project.zip", archive.content, "application/zip")},
    )
    assert restored.status_code == 201 and restored.json()["content_hash_verified"], restored.text
    newp = restored.json()["id"]
    with client.factory.begin() as db:
        sources = db.scalars(select(FileObject).where(FileObject.project_id == newp)).all()
        assert {storage_path(source.sha256).read_bytes() for source in sources} == {
            original,
            original_docx,
        }
        assert all(
            db.scalar(select(Revision).where(Revision.source_file_id == source.id)) is not None
            for source in sources
        )
        cards = db.scalars(select(StyleCard).where(StyleCard.project_id == newp)).all()
        assert (
            len(cards) == 1
            and cards[0].target_id == newp
            and cards[0].fields["tone"] == "спокойный"
        )


def test_demo_seed_is_explicit_and_scoped(client, monkeypatch):
    from bookfactory.seed import load_fixture

    fixture = load_fixture()
    assert len(fixture.books) == 2 and all(len(b.scenes) == 6 for b in fixture.books)
    assert all(
        300 <= len(scene.text.split()) <= 500 for book in fixture.books for scene in book.scenes
    )
    monkeypatch.delenv("BOOKFACTORY_DEMO_ENABLED", raising=False)
    assert client.post("/api/v1/demo/seed").status_code == 403
    monkeypatch.setenv("BOOKFACTORY_DEMO_ENABLED", "true")
    result = client.post("/api/v1/demo/seed")
    assert result.status_code == 201
    one, two = result.json()["project_ids"]
    seeded_books = client.get(f"/api/v1/projects/{one}/books").json()
    assert len(seeded_books) == 2
    assert client.get(f"/api/v1/projects/{two}/facts").json()[0]["value"] == "картограф"
    from sqlalchemy import select
    from bookfactory.campaigns import Chapter, ChapterScene
    from bookfactory.semantic import WorldEvent, SceneScope

    with client.factory.begin() as db:
        chapters = db.scalars(select(Chapter).where(Chapter.project_id == one)).all()
        assert len(chapters) == 6
        assert (
            sum(
                len(db.scalars(select(ChapterScene).where(ChapterScene.chapter_id == c.id)).all())
                for c in chapters
            )
            == 12
        )
        assert len(db.scalars(select(SceneScope).where(SceneScope.project_id == one)).all()) == 12
        events = db.scalars(select(WorldEvent).where(WorldEvent.project_id == one)).all()
        assert any(e.predicate == "health" and "правого" in e.value for e in events)
        assert sum(e.predicate == "holder" for e in events) >= 4


def test_final_validation_is_explicitly_inconclusive_without_all_formal_checks(client, monkeypatch):
    from bookfactory.literature import final_validate, manifest_hash

    p, _, s = make_scene(client)
    source = {
        "scene_revision_id": s["revision_id"],
        "text": s["text"],
        "plan": {"id": "p"},
        "style": {"id": "s"},
        "world": {"frame": {"at": 1, "layer": "reality"}},
    }
    monkeypatch.setattr("bookfactory.jobs.scene_context", lambda *_: source)
    source_hash = manifest_hash(source)
    steps = [
        {
            "role": "extractor",
            "status": "succeeded",
            "target_revision_id": s["revision_id"],
            "source_manifest_hash": source_hash,
            "output": {"facts": []},
            "extraction": {"ids": [], "rejected": []},
        },
        {
            "role": "continuity_reviewer",
            "status": "succeeded",
            "target_revision_id": s["revision_id"],
            "source_manifest_hash": source_hash,
            "output": {
                "findings": [],
                "plan_compliance": {"status": "PASS", "reason": "Выполнено", "quote": "Ёж"},
                "extraction_coverage": {"status": "PASS", "reason": "Проверено"},
            },
        },
        {
            "role": "style_reviewer",
            "status": "succeeded",
            "target_revision_id": s["revision_id"],
            "source_manifest_hash": source_hash,
            "output": {"findings": []},
        },
    ]
    with client.factory.begin() as db:
        from bookfactory.semantic import Entity

        db.add(Entity(project_id=p["id"], name="Запрет сверхсил", kind="rule", description=""))
        db.flush()
        result = final_validate(db, p["id"], s["id"], s["revision_id"], source, steps)
        assert result["status"] == "INCONCLUSIVE"
        assert "uncompiled_hard_rules" in result["coverage"]["not_run"]


def test_complete_scoped_validation_accepts_atomically_and_rejects_reuse(client, monkeypatch):
    from bookfactory import independent_audits, providers, lqe_publication
    monkeypatch.setattr(independent_audits, 'current', lambda *_: True)
    monkeypatch.setattr(providers, 'effective', lambda *_: {'version': 1, 'preset': 'custom', 'bindings': {'series_auditor': {}}})
    monkeypatch.setattr(lqe_publication, '_route_current', lambda *_: True)
    from bookfactory.literature import final_validate, manifest_hash

    p, book, s = make_scene(client)
    source = {
        "scene_revision_id": s["revision_id"],
        "text": s["text"],
        "plan": {"id": "p"},
        "style": {"id": "s"},
        "world": {"frame": {"at": 1, "layer": "reality"}},
    }
    monkeypatch.setattr("bookfactory.jobs.scene_context", lambda *_: source)
    h = manifest_hash(source)
    steps = [
        {
            "role": "extractor",
            "status": "succeeded",
            "target_revision_id": s["revision_id"],
            "source_manifest_hash": h,
            "output": {"facts": []},
            "extraction": {"ids": [], "rejected": []},
        },
        {
            "role": "continuity_reviewer",
            "status": "succeeded",
            "target_revision_id": s["revision_id"],
            "source_manifest_hash": h,
            "output": {
                "findings": [],
                "plan_compliance": {"status": "PASS", "reason": "Да", "quote": "Ёж"},
                "extraction_coverage": {"status": "PASS", "reason": "Проверено"},
            },
        },
        {
            "role": "style_reviewer",
            "status": "succeeded",
            "target_revision_id": s["revision_id"],
            "source_manifest_hash": h,
            "output": {"findings": []},
        },
    ]
    with client.factory.begin() as db:
        from bookfactory import jobs, literature
        from fastapi.encoders import jsonable_encoder
        steps[0].update(provider="openai", actual_model="extractor", model="extractor", transport="provider")
        steps[1].update(provider="openai", actual_model="critic-a", model="critic-a", transport="provider")
        steps[2].update(provider="deepseek", actual_model="critic-b", model="critic-b", transport="provider")
        run = jobs.Run(id=literature.uid(), project_id=p["id"], scene_id=s["id"], kind="review",
                       body_hash="synthetic", status="succeeded", source=source,
                       routing={"bindings": {step["role"]: {"provider": step["provider"], "model": step["model"]} for step in steps}}, instructions="", steps=[])
        db.add(run)
        report = final_validate(db, p["id"], s["id"], s["revision_id"], source, steps, run)
        assert report["status"] == "PASS"
        run.steps = steps + [{"role": "final_validate", "status": "PASS", "output": jsonable_encoder(report)}]
    route = f"/api/v1/projects/{p['id']}/scenes/{s['id']}/accept"
    payload = {
        "expected_revision_id": s["revision_id"],
        "check_id": report["id"],
        "expected_canon_head_id": None,
    }
    accepted = client.post(route, json=payload)
    assert accepted.status_code == 200 and accepted.json()["status"] == "accepted"
    assert client.post(route, json=payload).status_code == 409
    branch = client.get(f"/api/v1/projects/{p['id']}/branches").json()[0]
    assert branch["canon_head_id"] is not None
    release_path = f"/api/v1/projects/{p['id']}/books/{book['id']}/releases"
    with client.factory.begin() as db:
        from bookfactory.book_audits import BookAudit, build_book_manifest

        manifest = build_book_manifest(db, p["id"], book["id"])
        cov = {"status": "PASS", "reason": "Подтверждено"}
        report_data = {"manifest_sha256": manifest_hash(manifest), "problems": [], "summary": "OK",
                       "findings": [], "chapter_coverage": cov, "series_coverage": cov,
                       "anchor_coverage": [], "method": "complete_text", "calls": [{"model": "first"}]}
        audit = BookAudit(
            id="test-audit",
            project_id=p["id"],
            book_id=book["id"],
            status="PASS",
            binding={"routing_version": 1, "preset": "custom"},
            audit_phase="complete", primary_status="PASS", verification_status="PASS",
            verification_binding={"independent_review_method": "blind-source-only-v1", "model": "second", "provider": "fixture"},
            manifest=manifest,
            manifest_sha256=manifest_hash(manifest),
            report=report_data, primary_report=report_data,
            verification_report={"independent_review_method": "blind-source-only-v1", **report_data, "calls": [{"model": "second"}]},
        )
        db.add(audit)
    released = client.post(release_path, json={"audit_id": "test-audit"})
    assert released.status_code == 201, released.text
    release_id = released.json()["id"]
    archive = client.get(f"/api/v1/projects/{p['id']}/archive-export")
    restored = client.post(
        "/api/v1/archives/import",
        files={"file": ("project.zip", archive.content, "application/zip")},
    )
    assert restored.status_code == 201, restored.text
    new_p = restored.json()["id"]
    restored_book = client.get(f"/api/v1/projects/{new_p}/books").json()[0]
    restored_scene = client.get(
        f"/api/v1/projects/{new_p}/books/{restored_book['id']}/scenes"
    ).json()[0]
    assert restored_scene["status"] == "historical_unverified"
    edit = client.put(
        f"/api/v1/projects/{p['id']}/scenes/{s['id']}",
        json={"text": "новый текст", "expected_revision_id": s["revision_id"]},
    )
    assert edit.status_code == 200
    output = client.get(release_path + f"/{release_id}/export", params={"format": "txt"})
    assert output.status_code == 200 and "Ёж 🦔" in output.text and "новый текст" not in output.text
    releases = client.get(f"/api/v1/projects/{new_p}/books/{restored_book['id']}/releases").json()
    imported_output = client.get(
        f"/api/v1/projects/{new_p}/books/{restored_book['id']}/releases/{releases[0]['id']}/export"
    )
    assert imported_output.headers["x-bookfactory-quality"] == "restored-unverified"


@pytest.mark.parametrize("claim, expected", [("жив", "PASS"), ("мертв", "FAIL")])
def test_formal_fact_is_compared_to_scoped_world(client, monkeypatch, claim, expected):
    from bookfactory.literature import final_validate, manifest_hash
    from bookfactory.semantic import Entity, WorldEvent

    p, _, s = make_scene(client)
    source = {
        "scene_revision_id": s["revision_id"],
        "text": s["text"],
        "plan": {"id": "p"},
        "style": {"id": "s"},
        "world": {"frame": {"at": 10, "layer": "reality"}},
    }
    monkeypatch.setattr("bookfactory.jobs.scene_context", lambda *_: source)
    with client.factory.begin() as db:
        entity = Entity(project_id=p["id"], name="Ёж", kind="character", description="")
        db.add(entity)
        db.flush()
        db.add(
            WorldEvent(
                project_id=p["id"],
                entity_id=entity.id,
                predicate="status",
                value="жив",
                at=1,
                reading_order=None,
                layer="reality",
                holder_id=None,
                source="Декларация автора",
                basis_id=None,
            )
        )
        db.flush()
        assertion = {
            "subject": "Ёж",
            "predicate": "status",
            "value": claim,
            "quote": "Ёж",
            "modality": "narrated_observation",
        }
        result = save_ai_extractions(db, p["id"], s["id"], s["revision_id"], [assertion])
        h = manifest_hash(source)
        steps = [
            {
                "role": "extractor",
                "status": "succeeded",
                "target_revision_id": s["revision_id"],
                "source_manifest_hash": h,
                "output": {"facts": [assertion]},
                "extraction": result,
            },
            {
                "role": "continuity_reviewer",
                "status": "succeeded",
                "target_revision_id": s["revision_id"],
                "source_manifest_hash": h,
                "output": {
                    "findings": [],
                    "plan_compliance": {"status": "PASS", "reason": "Да", "quote": "Ёж"},
                    "extraction_coverage": {"status": "PASS", "reason": "Проверено"},
                },
            },
            {
                "role": "style_reviewer",
                "status": "succeeded",
                "target_revision_id": s["revision_id"],
                "source_manifest_hash": h,
                "output": {"findings": []},
            },
        ]
        report = final_validate(db, p["id"], s["id"], s["revision_id"], source, steps)
        assert report["status"] == expected
        if expected == "FAIL":
            assert report["issues"][0]["category"] == "FORMAL_CANON"


def test_multiscene_book_audit_and_release_are_bound_to_frozen_inputs(client, monkeypatch):
    from bookfactory import independent_audits, providers, lqe_publication, lqe_chapters, literature
    # This fixture constructs synthetic validations and isolates book snapshots.
    monkeypatch.setattr(literature, "require_current_scene_review_method", lambda *_: None)
    monkeypatch.setattr(independent_audits, 'current', lambda *_: True)
    monkeypatch.setattr(providers, 'effective', lambda *_: {'version': 1, 'preset': 'custom', 'bindings': {'series_auditor': {}}})
    monkeypatch.setattr(lqe_publication, '_route_current', lambda *_: True)
    # Chapter quality is exercised separately; this scenario isolates the book snapshot.
    monkeypatch.setattr(lqe_chapters, 'publication_blockers', lambda *_: [])
    from types import SimpleNamespace
    from bookfactory.book_audits import (
        BookAudit,
        build_book_manifest,
        claim_book_audit,
        complete_book_audit,
    )
    from bookfactory.branches import BranchHead, CanonCommit, main_branch
    from bookfactory.campaigns import Chapter, ChapterScene
    from bookfactory.literature import Scene, Validation, manifest_hash, uid

    p, b, first = make_scene(client)
    second = client.post(
        f"/api/v1/projects/{p['id']}/books/{b['id']}/scenes",
        json={"title": "Вторая", "text": "В порту дождь", "order": 1},
    ).json()
    sources = {
        s["id"]: {
            "scene_revision_id": s["revision_id"],
            "text": s["text"],
            "provider": None,
            "plan": {"id": "p"},
            "style": {"id": "s"},
            "world": {"frame": {"at": 1, "layer": "reality"}},
        }
        for s in (first, second)
    }
    monkeypatch.setattr("bookfactory.jobs.scene_context", lambda _db, _p, sid: sources[sid])
    monkeypatch.setattr(
        "bookfactory.book_audits.get_binding",
        lambda *_: (
            SimpleNamespace(generation=1, provider="openai"),
            SimpleNamespace(),
            "responses",
        ),
    )
    with client.factory.begin() as db:
        branch = main_branch(db, p["id"])
        chapter = Chapter(id=uid(), project_id=p["id"], book_id=b["id"], title="Глава", order=0)
        db.add(chapter)
        db.flush()
        for order, s in enumerate((first, second)):
            db.add(ChapterScene(chapter_id=chapter.id, scene_id=s["id"], order=order))
            obj = db.get(Scene, s["id"])
            obj.accepted_revision_id = s["revision_id"]
            db.get(BranchHead, (branch.id, s["id"])).accepted_revision_id = s["revision_id"]
            db.add(
                Validation(
                    id="report-" + str(order),
                    project_id=p["id"],
                    scene_id=s["id"],
                    revision_id=s["revision_id"],
                    status="PASS",
                    issues=[],
                    coverage={
                        "kind": "final_validation",
                        "not_run": [],
                        "source_manifest_hash": manifest_hash(sources[s["id"]]),
                    },
                )
            )
        db.flush()
        commit = CanonCommit(
            id=uid(),
            project_id=p["id"],
            branch_id=branch.id,
            scene_id=second["id"],
            revision_id=second["revision_id"],
            validation_id="report-1",
            snapshot={},
            fact_ids=[],
        )
        db.add(commit)
        branch.canon_head_id = commit.id
        db.flush()
        manifest = build_book_manifest(db, p["id"], b["id"])
        binding = {
            "credential_generation": 1,
            "provider": "openai",
            "family": "responses",
            "model": "test",
            "routing_version": 1, "preset": "custom",
        }
        for key in ("invalid-audit", "valid-audit"):
            db.add(
                BookAudit(
                    id=key,
                    project_id=p["id"],
                    book_id=b["id"],
                    status="queued",
                    manifest=manifest,
                    manifest_sha256=manifest_hash(manifest),
                    binding=binding,
                    verification_binding={"independent_review_method": "blind-source-only-v1", "provider": "fixture", "model": "second"},
                )
            )
    with client.factory.begin() as db:
        work = claim_book_audit(db, "invalid-audit")
        assert work and len(work["context"]["scenes"]) == 2
        fence = work["fence"]
    coverage = {"status": "PASS", "reason": "Все сцены проверены"}
    with client.factory.begin() as db:
        bad = complete_book_audit(
            db,
            "invalid-audit",
            fence,
            {
                "summary": "",
                "findings": [
                    {
                        "revision_id": first["revision_id"],
                        "quote": "несуществующая цитата",
                        "severity": "major",
                    }
                ],
                "chapter_coverage": coverage,
                "series_coverage": coverage,
                "method": "complete_text", "calls": [{"model": "first"}],
            },
        )
        assert bad["status"] == "queued"
        item = db.get(BookAudit, "invalid-audit")
        item.status, item.fence = "running", fence + 1
        second_bad = {"summary": "Проверено", "findings": [], "chapter_coverage": coverage,
                      "series_coverage": coverage, "method": "complete_text", "calls": [{"model": "second"}]}
        assert complete_book_audit(db, "invalid-audit", fence + 1, second_bad)["status"] == "INCONCLUSIVE"
    with client.factory.begin() as db:
        work = claim_book_audit(db, "valid-audit")
        fence = work["fence"]
    with client.factory.begin() as db:
        completed = complete_book_audit(
            db,
            "valid-audit",
            fence,
            {
                "summary": "Готово",
                "findings": [],
                "chapter_coverage": coverage,
                "series_coverage": coverage,
                "method": "complete_text", "calls": [{"model": "first"}],
            },
        )
        assert completed["status"] == "queued"
        item = db.get(BookAudit, "valid-audit")
        item.status, item.fence = "running", fence + 1
        second_report = {"summary": "Готово", "findings": [], "chapter_coverage": coverage,
                         "series_coverage": coverage, "method": "complete_text", "calls": [{"model": "second"}]}
        assert complete_book_audit(db, "valid-audit", fence + 1, second_report)["status"] == "PASS"
    route = f"/api/v1/projects/{p['id']}/books/{b['id']}/releases"
    release = client.post(route, json={"audit_id": "valid-audit"})
    assert release.status_code == 201, release.text
    response = client.get(route + f"/{release.json()['id']}/export")
    assert "Ёж 🦔" in response.text and "В порту дождь" in response.text
    archive = client.get(f"/api/v1/projects/{p['id']}/archive-export")
    restored = client.post(
        "/api/v1/archives/import",
        files={"file": ("project.zip", archive.content, "application/zip")},
    )
    assert restored.status_code == 201 and restored.json()["content_hash_verified"], restored.text
    newp = restored.json()["id"]
    newb = client.get(f"/api/v1/projects/{newp}/books").json()[0]
    assert len(client.get(f"/api/v1/projects/{newp}/books/{newb['id']}/releases").json()) == 1
    with client.factory.begin() as db:
        from sqlalchemy import select

        restored_audits = db.scalars(select(BookAudit).where(BookAudit.project_id == newp)).all()
        assert len(restored_audits) == 2 and all(
            a.status == "restored_unverified" for a in restored_audits
        )


def test_formal_rule_blocks_unless_scoped_exception_exists(client, monkeypatch):
    import json
    from bookfactory.literature import final_validate, manifest_hash
    from bookfactory.semantic import Entity, WorldEvent

    p, _, s = make_scene(client)
    source = {
        "scene_revision_id": s["revision_id"],
        "text": s["text"],
        "plan": {"id": "p"},
        "style": {"id": "s"},
        "world": {"frame": {"at": 4, "layer": "reality"}},
    }
    monkeypatch.setattr("bookfactory.jobs.scene_context", lambda *_: source)
    with client.factory.begin() as db:
        character = Entity(project_id=p["id"], name="Ёж", kind="character", description="")
        rule = Entity(project_id=p["id"], name="Запрет", kind="rule", description="")
        db.add_all([character, rule])
        db.flush()
        state = WorldEvent(
            project_id=p["id"],
            entity_id=character.id,
            predicate="ability",
            value="телепортация",
            at=1,
            layer="reality",
            source="Прежняя декларация",
        )
        rule_event = WorldEvent(
            project_id=p["id"],
            entity_id=rule.id,
            predicate="ability",
            value=json.dumps(
                {
                    "type": "forbidden_values",
                    "subject": "Ёж",
                    "predicate": "ability",
                    "values": ["телепортация"],
                }
            ),
            at=2,
            layer="reality",
            source="Правило мира",
        )
        db.add_all([state, rule_event])
        db.flush()
        assertion = {
            "subject": "Ёж",
            "predicate": "ability",
            "value": "телепортация",
            "quote": "Ёж",
            "modality": "narrated_observation",
        }
        result = save_ai_extractions(db, p["id"], s["id"], s["revision_id"], [assertion])
        h = manifest_hash(source)
        steps = [
            {
                "role": "extractor",
                "status": "succeeded",
                "target_revision_id": s["revision_id"],
                "source_manifest_hash": h,
                "output": {"facts": [assertion]},
                "extraction": result,
            },
            {
                "role": "continuity_reviewer",
                "status": "succeeded",
                "target_revision_id": s["revision_id"],
                "source_manifest_hash": h,
                "output": {
                    "findings": [],
                    "plan_compliance": {"status": "PASS", "reason": "Да", "quote": "Ёж"},
                    "extraction_coverage": {"status": "PASS", "reason": "Проверено"},
                },
            },
            {
                "role": "style_reviewer",
                "status": "succeeded",
                "target_revision_id": s["revision_id"],
                "source_manifest_hash": h,
                "output": {"findings": []},
            },
        ]
        blocked = final_validate(db, p["id"], s["id"], s["revision_id"], source, steps)
        assert blocked["status"] == "FAIL" and any(
            i["category"] == "FORMAL_RULE" for i in blocked["issues"]
        )
        exception = WorldEvent(
            project_id=p["id"],
            entity_id=rule.id,
            predicate="exception",
            value=json.dumps({"subject": "Ёж", "predicate": "ability", "until": 5}),
            at=3,
            layer="reality",
            source="Разрешённое событие",
            basis_id=rule_event.id,
        )
        db.add(exception)
        db.flush()
        permitted = final_validate(db, p["id"], s["id"], s["revision_id"], source, steps)
        assert permitted["status"] == "PASS"


def test_hidden_world_source_changes_invalidate_scene_context(client):
    from bookfactory.semantic import Entity, WorldEvent, SceneScope, scene_memory

    p, _, s = make_scene(client)
    with client.factory.begin() as db:
        hero = Entity(project_id=p["id"], name="Герой", kind="character", description="")
        secret = Entity(project_id=p["id"], name="Тайна", kind="secret", description="Секрет")
        db.add_all([hero, secret])
        db.flush()
        db.add(
            SceneScope(
                project_id=p["id"],
                scene_id=s["id"],
                at=10,
                reading_order=1,
                layer="reality",
                pov_id=hero.id,
            )
        )
        hidden = WorldEvent(
            project_id=p["id"],
            entity_id=secret.id,
            predicate="revealed",
            value="секретное",
            at=1,
            reading_order=10,
            layer="reality",
            source="Автор",
        )
        db.add(hidden)
        db.flush()
        before = scene_memory(db, p["id"], s["id"])
        assert "секретное" not in str(before) and not before["states"]
        hidden.value = "другая тайна"
        db.flush()
        after = scene_memory(db, p["id"], s["id"])
        assert after["source_hash"] != before["source_hash"] and not after["states"]


def test_knowledge_resolution_requires_unique_holder_and_registered_basis(client, monkeypatch):
    from bookfactory.literature import final_validate, manifest_hash
    from bookfactory.semantic import Entity, WorldEvent

    p, _, s = make_scene(client)
    source = {
        "scene_revision_id": s["revision_id"],
        "text": s["text"],
        "plan": {"id": "p"},
        "style": {"id": "s"},
        "world": {"frame": {"at": 10, "layer": "reality"}},
    }
    monkeypatch.setattr("bookfactory.jobs.scene_context", lambda *_: source)
    with client.factory.begin() as db:
        secret = Entity(project_id=p["id"], name="Тайна", kind="secret", description="")
        clue = Entity(project_id=p["id"], name="Улика", kind="other", description="")
        nora = Entity(project_id=p["id"], name="Нора", kind="character", description="")
        lina = Entity(project_id=p["id"], name="Лина", kind="character", description="")
        db.add_all([secret, clue, nora, lina])
        db.flush()
        basis = WorldEvent(
            project_id=p["id"],
            entity_id=clue.id,
            predicate="holds_clue",
            value="письмо",
            at=2,
            layer="reality",
            holder_id=nora.id,
            source="Письмо",
        )
        db.add(basis)
        db.flush()
        learned = WorldEvent(
            project_id=p["id"],
            entity_id=secret.id,
            predicate="inferred",
            value="истина",
            at=3,
            layer="reality",
            holder_id=nora.id,
            source="Вывод по письму",
            basis_id=basis.id,
        )
        db.add(learned)
        db.flush()

        def validate(holder, basis_id):
            fact = {
                "subject": "Тайна",
                "predicate": "inferred",
                "value": "истина",
                "quote": "Ёж",
                "modality": "narrated_observation",
                "holder": holder,
                "basis_event_id": basis_id,
            }
            extraction = save_ai_extractions(db, p["id"], s["id"], s["revision_id"], [fact])
            h = manifest_hash(source)
            steps = [
                {
                    "role": "extractor",
                    "status": "succeeded",
                    "target_revision_id": s["revision_id"],
                    "source_manifest_hash": h,
                    "output": {"facts": [fact]},
                    "extraction": extraction,
                },
                {
                    "role": "continuity_reviewer",
                    "status": "succeeded",
                    "target_revision_id": s["revision_id"],
                    "source_manifest_hash": h,
                    "output": {
                        "findings": [],
                        "plan_compliance": {"status": "PASS", "reason": "Да", "quote": "Ёж"},
                        "extraction_coverage": {"status": "PASS", "reason": "Проверено"},
                    },
                },
                {
                    "role": "style_reviewer",
                    "status": "succeeded",
                    "target_revision_id": s["revision_id"],
                    "source_manifest_hash": h,
                    "output": {"findings": []},
                },
            ]
            return final_validate(db, p["id"], s["id"], s["revision_id"], source, steps)

        assert validate("Нора", basis.id)["status"] == "PASS"
        assert validate("Лина", basis.id)["status"] == "INCONCLUSIVE"
        assert validate("Нора", None)["status"] == "INCONCLUSIVE"
        assert validate(None, basis.id)["status"] == "INCONCLUSIVE"
        db.add(Entity(project_id=p["id"], name="Нора", kind="character", description="Другая"))
        db.flush()
        assert validate("Нора", basis.id)["status"] == "INCONCLUSIVE"


def test_knowledge_provenance_survives_archive_with_remapped_event(client):
    from sqlalchemy import select
    from bookfactory.literature import Fact
    from bookfactory.semantic import Entity, WorldEvent

    p, _, s = make_scene(client)
    with client.factory.begin() as db:
        secret = Entity(project_id=p["id"], name="Тайна", kind="secret", description="")
        nora = Entity(project_id=p["id"], name="Нора", kind="character", description="")
        db.add_all([secret, nora])
        db.flush()
        basis = WorldEvent(
            project_id=p["id"],
            entity_id=secret.id,
            predicate="holds_clue",
            value="письмо",
            at=1,
            layer="reality",
            holder_id=nora.id,
            source="Источник",
        )
        db.add(basis)
        db.flush()
        old_basis = basis.id
        db.add(
            Fact(
                project_id=p["id"],
                subject="Тайна",
                predicate="inferred",
                value="истина",
                source_type="author_declaration",
                status="proposal",
                holder="Нора",
                basis_event_id=old_basis,
            )
        )
    archive = client.get(f"/api/v1/projects/{p['id']}/archive-export")
    restored = client.post(
        "/api/v1/archives/import",
        files={"file": ("project.zip", archive.content, "application/zip")},
    )
    assert restored.status_code == 201, restored.text
    with client.factory.begin() as db:
        fact = db.scalar(select(Fact).where(Fact.project_id == restored.json()["id"]))
        assert fact.holder == "Нора" and fact.basis_event_id != old_basis
        assert db.get(WorldEvent, fact.basis_event_id).source == "Источник"


def test_replacing_accepted_scene_requires_review_for_removed_facts_and_deduplicates(
    client, monkeypatch
):
    # This isolated regression exercises replacement/deduplication after the
    # separate review-provenance gate (covered by test_scene_independence).
    monkeypatch.setattr("bookfactory.literature.require_current_scene_review_method", lambda *_: None)
    from sqlalchemy import select
    from bookfactory.branches import BranchHead, main_branch
    from bookfactory.literature import Fact, Scene, Validation, manifest_hash, uid

    p, _, s = make_scene(client)
    with client.factory.begin() as db:
        scene = db.get(Scene, s["id"])
        scene.accepted_revision_id = s["revision_id"]
        head = db.get(BranchHead, (main_branch(db, p["id"]).id, s["id"]))
        head.accepted_revision_id = s["revision_id"]
        old = Fact(
            id=uid(),
            project_id=p["id"],
            subject="Ключ",
            predicate="holder",
            value="Нора",
            source_type="model_extraction",
            status="accepted",
            source_revision_id=s["revision_id"],
            modality="narrated_observation",
        )
        db.add(old)
        old_id = old.id
    revised = client.put(
        f"/api/v1/projects/{p['id']}/scenes/{s['id']}",
        json={"text": "Новая редакция", "expected_revision_id": s["revision_id"]},
    ).json()
    source = {"scene_revision_id": revised["revision_id"], "text": "Новая редакция"}
    monkeypatch.setattr("bookfactory.jobs.scene_context", lambda *_: source)
    report_id = uid()
    with client.factory.begin() as db:
        db.add(
            Validation(
                id=report_id,
                project_id=p["id"],
                scene_id=s["id"],
                revision_id=revised["revision_id"],
                status="PASS",
                issues=[],
                coverage={
                    "kind": "final_validation",
                    "not_run": [],
                    "base_canon_head_id": None,
                    "source_manifest_hash": manifest_hash(source),
                    "canon_fact_ids": [],
                },
            )
        )
    url = f"/api/v1/projects/{p['id']}/scenes/{s['id']}/accept"
    body = {
        "expected_revision_id": revised["revision_id"],
        "check_id": report_id,
        "expected_canon_head_id": None,
    }
    denied = client.post(url, json=body)
    assert denied.status_code == 409 and "изменения канона" in denied.json()["detail"]
    with client.factory.begin() as db:
        assert db.get(Fact, old_id).status == "accepted"
        a = Fact(
            id=uid(),
            project_id=p["id"],
            subject="Ключ",
            predicate="holder",
            value="Нора",
            source_type="model_extraction",
            status="proposal",
            source_revision_id=revised["revision_id"],
            modality="narrated_observation",
        )
        b = Fact(
            id=uid(),
            project_id=p["id"],
            subject="Ключ",
            predicate="holder",
            value="Нора",
            source_type="model_extraction",
            status="proposal",
            source_revision_id=revised["revision_id"],
            modality="narrated_observation",
        )
        db.add_all([a, b])
        db.get(Validation, report_id).coverage = {
            "kind": "final_validation",
            "not_run": [],
            "base_canon_head_id": None,
            "source_manifest_hash": manifest_hash(source),
            "canon_fact_ids": [a.id, b.id],
        }
    accepted = client.post(url, json=body)
    assert accepted.status_code == 409, accepted.text
    assert "Принятые факты сохранены" in accepted.json()["detail"]
    with client.factory.begin() as db:
        facts = db.scalars(select(Fact).where(Fact.project_id == p["id"])).all()
        assert db.get(Fact, old_id).status == "accepted"
        assert sum(f.status == "accepted" for f in facts) == 1
        assert sum(f.status == "proposal" for f in facts) == 2


def test_chapter_reorder_invalidates_frozen_reading_context(client):
    from bookfactory.campaigns import Chapter, ChapterScene
    from bookfactory.semantic import SceneScope, scene_memory

    p, b, s = make_scene(client)
    with client.factory.begin() as db:
        chapter = Chapter(project_id=p["id"], book_id=b["id"], title="Первая глава", order=0)
        db.add(chapter)
        db.flush()
        db.add(ChapterScene(chapter_id=chapter.id, scene_id=s["id"], order=0))
        db.add(
            SceneScope(project_id=p["id"], scene_id=s["id"], at=1, reading_order=1, layer="reality")
        )
        db.flush()
        before = scene_memory(db, p["id"], s["id"])["source_hash"]
        chapter.order = 1
        db.flush()
        assert scene_memory(db, p["id"], s["id"])["source_hash"] != before
        assert s["id"] == db.get(SceneScope, s["id"]).scene_id


def test_creative_detail_requires_independent_evidence_and_place(client, monkeypatch):
    from bookfactory.semantic import Entity
    from bookfactory.literature import final_validate, manifest_hash

    p, _, s = make_scene(client)
    source = {
        "scene_revision_id": s["revision_id"],
        "text": s["text"],
        "plan": {"id": "p"},
        "style": {"id": "s"},
        "world": {"frame": {"at": 1, "layer": "reality"}},
    }
    monkeypatch.setattr("bookfactory.jobs.scene_context", lambda *_: source)
    with client.factory.begin() as db:
        location = Entity(project_id=p["id"], name="Порт", kind="place", description="")
        db.add(location)
        db.flush()
        fact = {
            "subject": "Порт",
            "predicate": "decorative_detail",
            "value": "Ржавый фонарь",
            "quote": "Ёж",
            "modality": "narrated_observation",
        }
        extraction = save_ai_extractions(db, p["id"], s["id"], s["revision_id"], [fact])
        h = manifest_hash(source)
        continuity = {
            "findings": [],
            "plan_compliance": {"status": "PASS", "reason": "Да", "quote": "Ёж"},
            "extraction_coverage": {"status": "PASS", "reason": "Проверено"},
            "creative_details": [],
        }
        steps = [
            {
                "role": "extractor",
                "status": "succeeded",
                "target_revision_id": s["revision_id"],
                "source_manifest_hash": h,
                "output": {"facts": [fact]},
                "extraction": extraction,
            },
            {
                "role": "continuity_reviewer",
                "status": "succeeded",
                "target_revision_id": s["revision_id"],
                "source_manifest_hash": h,
                "output": continuity,
            },
            {
                "role": "style_reviewer",
                "status": "succeeded",
                "target_revision_id": s["revision_id"],
                "source_manifest_hash": h,
                "output": {"findings": []},
            },
        ]
        assert (
            final_validate(db, p["id"], s["id"], s["revision_id"], source, steps)["status"]
            == "INCONCLUSIVE"
        )
        continuity["creative_details"] = [
            {"status": "PASS", "reason": "Без влияния на сюжет", "quote": "Ёж"}
        ]
        assert (
            final_validate(db, p["id"], s["id"], s["revision_id"], source, steps)["status"]
            == "PASS"
        )
        # A meaningful assertion outside the vocabulary is retained but cannot pass
        # formal validation simply because the model returned valid JSON.
        unclassified = {**fact, "predicate": "unclassified"}
        unsupported_steps = [dict(step) for step in steps]
        unsupported_steps[0] = {
            **steps[0],
            "output": {"facts": [unclassified]},
            "extraction": save_ai_extractions(
                db, p["id"], s["id"], s["revision_id"], [unclassified]
            ),
        }
        report = final_validate(
            db, p["id"], s["id"], s["revision_id"], source, unsupported_steps
        )
        assert report["status"] == "INCONCLUSIVE"
        assert "unsupported_formal_predicate" in report["coverage"]["not_run"]
        assert any(d["predicate"] == "unclassified" and d["quote"] == unclassified["quote"]
                   and d["reason"] == "unsupported_formal_predicate"
                   for d in report["coverage"]["blocked_facts"])
        # A reviewer may not fabricate an abbreviated citation using ellipsis.
        invalid_quote_steps = [dict(step) for step in steps]
        invalid_quote_steps[2] = {
            **steps[2],
            "output": {"findings": [{"severity": "minor", "quote": "Ё..."}]},
        }
        bad_quote = final_validate(
            db, p["id"], s["id"], s["revision_id"], source, invalid_quote_steps
        )
        assert bad_quote["status"] == "INCONCLUSIVE"
        assert "style_reviewer_evidence" in bad_quote["coverage"]["not_run"]
        location.kind = "character"
        db.flush()
        assert (
            final_validate(db, p["id"], s["id"], s["revision_id"], source, steps)["status"]
            == "INCONCLUSIVE"
        )


def test_item_loss_blocks_holder_without_erasing_owner(client, monkeypatch):
    from bookfactory.semantic import Entity, WorldEvent
    from bookfactory.literature import final_validate, manifest_hash

    p, _, s = make_scene(client)
    source = {
        "scene_revision_id": s["revision_id"],
        "text": s["text"],
        "plan": {"id": "p"},
        "style": {"id": "s"},
        "world": {"frame": {"at": 4, "layer": "reality"}},
    }
    monkeypatch.setattr("bookfactory.jobs.scene_context", lambda *_: source)
    with client.factory.begin() as db:
        item = Entity(project_id=p["id"], name="Ключ", kind="item", description="")
        db.add(item)
        db.flush()

        def event(predicate, value, at):
            return WorldEvent(
                project_id=p["id"],
                entity_id=item.id,
                predicate=predicate,
                value=value,
                at=at,
                layer="reality",
                source="Автор",
            )

        db.add_all(
            [event("owner", "Музей", 1), event("holder", "Марк", 2), event("lost", "утерян", 3)]
        )
        db.flush()

        def validate(predicate, value):
            fact = {
                "subject": "Ключ",
                "predicate": predicate,
                "value": value,
                "quote": "Ёж",
                "modality": "narrated_observation",
            }
            extraction = save_ai_extractions(db, p["id"], s["id"], s["revision_id"], [fact])
            h = manifest_hash(source)
            steps = [
                {
                    "role": "extractor",
                    "status": "succeeded",
                    "target_revision_id": s["revision_id"],
                    "source_manifest_hash": h,
                    "output": {"facts": [fact]},
                    "extraction": extraction,
                },
                {
                    "role": "continuity_reviewer",
                    "status": "succeeded",
                    "target_revision_id": s["revision_id"],
                    "source_manifest_hash": h,
                    "output": {
                        "findings": [],
                        "plan_compliance": {"status": "PASS", "reason": "Да", "quote": "Ёж"},
                        "extraction_coverage": {"status": "PASS", "reason": "Проверено"},
                    },
                },
                {
                    "role": "style_reviewer",
                    "status": "succeeded",
                    "target_revision_id": s["revision_id"],
                    "source_manifest_hash": h,
                    "output": {"findings": []},
                },
            ]
            return final_validate(db, p["id"], s["id"], s["revision_id"], source, steps)

        assert validate("owner", "Музей")["status"] == "PASS"
        assert validate("holder", "Нора")["status"] == "FAIL"
        db.add(event("holder", "Нора", 4))
        db.flush()
        assert validate("holder", "Нора")["status"] == "PASS"
        assert validate("owner", "Музей")["status"] == "PASS"


def test_book_exports_follow_chapter_order_and_include_contents(client):
    import io, zipfile
    from docx import Document

    p, b, s = make_scene(client)
    base = f"/api/v1/projects/{p['id']}"
    second = client.post(
        base + f"/books/{b['id']}/scenes",
        json={"title": "Вторая", "text": "Вторая часть", "order": 1},
    ).json()
    from bookfactory.campaigns import Chapter, ChapterScene

    with client.factory.begin() as db:
        chapter = Chapter(project_id=p["id"], book_id=b["id"], title="Обратный порядок", order=0)
        db.add(chapter)
        db.flush()
        db.add_all(
            [
                ChapterScene(chapter_id=chapter.id, scene_id=second["id"], order=0),
                ChapterScene(chapter_id=chapter.id, scene_id=s["id"], order=1),
            ]
        )
    docx = client.get(base + f"/books/{b['id']}/export", params={"format": "docx"})
    document = Document(io.BytesIO(docx.content))
    headings = [x.text for x in document.paragraphs if x.style.name == "Heading 2"]
    assert headings == ["Вторая", "Первая"] and "Оглавление" in [
        x.text for x in document.paragraphs
    ]
    epub = client.get(base + f"/books/{b['id']}/export", params={"format": "epub"})
    with zipfile.ZipFile(io.BytesIO(epub.content)) as z:
        nav = z.read("OEBPS/nav.xhtml").decode()
        first = z.read("OEBPS/scene-0.xhtml").decode()
        second_page = z.read("OEBPS/scene-1.xhtml").decode()
        assert "Обратный порядок" in nav and nav.index("Вторая") < nav.index("Первая")
        assert "Вторая часть" in first and "Ёж" in second_page


def test_demo_arm_fracture_conflict_and_earlier_scene(client, monkeypatch):
    import json
    from pathlib import Path
    from bookfactory.semantic import Entity, WorldEvent
    from bookfactory.literature import final_validate, manifest_hash

    negative = json.loads(
        (
            Path(os.environ["BOOKFACTORY_DEMO_FIXTURE"]).with_name("negative.json")
            if os.getenv("BOOKFACTORY_DEMO_FIXTURE")
            else Path(__file__).resolve().parents[3] / "fixtures/demo/negative.json"
        ).read_text(encoding="utf-8")
    )
    case = (
        next(x for x in negative["cases"] if x["id"] == "broken-hand")
        if "cases" in negative
        else next(x for x in negative["scenarios"] if x["id"] == "broken-hand")
    )
    p = client.post("/api/v1/projects", json={"title": "Демо"}).json()
    base = f"/api/v1/projects/{p['id']}"
    b = client.post(base + "/books", json={"title": "Книга"}).json()
    s = client.post(
        base + f"/books/{b['id']}/scenes", json={"title": "Сцена", "text": case["text"]}
    ).json()
    frame = {"at": 6, "layer": "reality"}
    source = {
        "scene_revision_id": s["revision_id"],
        "text": s["text"],
        "plan": {"id": "p"},
        "style": {"id": "s"},
        "world": {"frame": frame},
    }
    monkeypatch.setattr("bookfactory.jobs.scene_context", lambda *_: source)
    with client.factory.begin() as db:
        mark = Entity(project_id=p["id"], name="Марк", kind="character", description="")
        db.add(mark)
        db.flush()
        for at, value in [(1, "здоровая правая рука"), (4, "перелом правого предплечья")]:
            db.add(
                WorldEvent(
                    project_id=p["id"],
                    entity_id=mark.id,
                    predicate="health",
                    value=value,
                    at=at,
                    layer="reality",
                    source="Декларация автора",
                )
            )
        db.flush()
        assertion = {
            "subject": "Марк",
            "predicate": "health",
            "value": "здоровая правая рука",
            "quote": case["evidence"],
            "modality": "narrated_observation",
        }
        extraction = save_ai_extractions(db, p["id"], s["id"], s["revision_id"], [assertion])

        def check():
            h = manifest_hash(source)
            steps = [
                {
                    "role": "extractor",
                    "status": "succeeded",
                    "target_revision_id": s["revision_id"],
                    "source_manifest_hash": h,
                    "output": {"facts": [assertion]},
                    "extraction": extraction,
                },
                {
                    "role": "continuity_reviewer",
                    "status": "succeeded",
                    "target_revision_id": s["revision_id"],
                    "source_manifest_hash": h,
                    "output": {
                        "findings": [],
                        "plan_compliance": {
                            "status": "PASS",
                            "reason": "Да",
                            "quote": case["evidence"],
                        },
                        "extraction_coverage": {"status": "PASS", "reason": "Проверено"},
                    },
                },
                {
                    "role": "style_reviewer",
                    "status": "succeeded",
                    "target_revision_id": s["revision_id"],
                    "source_manifest_hash": h,
                    "output": {"findings": []},
                },
            ]
            return final_validate(db, p["id"], s["id"], s["revision_id"], source, steps)

        report = check()
        assert report["status"] == "FAIL" and report["issues"][0]["category"] == "FORMAL_CANON"
        frame["at"] = 2
        assert check()["status"] == "PASS"


def test_demo_teleport_rule_and_explicit_authorized_exception(client, monkeypatch):
    import json
    from pathlib import Path
    from bookfactory.semantic import Entity, WorldEvent
    from bookfactory.literature import final_validate, manifest_hash

    data = json.loads(
        (
            Path(os.environ["BOOKFACTORY_DEMO_FIXTURE"]).with_name("negative.json")
            if os.getenv("BOOKFACTORY_DEMO_FIXTURE")
            else Path(__file__).resolve().parents[3] / "fixtures/demo/negative.json"
        ).read_text(encoding="utf-8")
    )
    case = next(x for x in data["cases"] if x["id"] == "unearned-ability")
    p = client.post("/api/v1/projects", json={"title": "Демо"}).json()
    base = f"/api/v1/projects/{p['id']}"
    b = client.post(base + "/books", json={"title": "Книга"}).json()
    s = client.post(
        base + f"/books/{b['id']}/scenes", json={"title": "Сцена", "text": case["text"]}
    ).json()
    source = {
        "scene_revision_id": s["revision_id"],
        "text": s["text"],
        "plan": {"id": "p"},
        "style": {"id": "s"},
        "world": {"frame": {"at": 5, "layer": "reality"}},
    }
    monkeypatch.setattr("bookfactory.jobs.scene_context", lambda *_: source)
    with client.factory.begin() as db:
        lina = Entity(project_id=p["id"], name="Лина", kind="character", description="")
        rule = Entity(project_id=p["id"], name="Без телепортации", kind="rule", description="")
        db.add_all([lina, rule])
        db.flush()
        rule_event = WorldEvent(
            project_id=p["id"],
            entity_id=rule.id,
            predicate="ability",
            value=json.dumps(
                {
                    "type": "forbidden_values",
                    "subject": "Лина",
                    "predicate": "ability",
                    "values": ["телепортация"],
                }
            ),
            at=1,
            layer="reality",
            source="Правило автора",
        )
        db.add(rule_event)
        db.flush()
        fact = {
            "subject": "Лина",
            "predicate": "ability",
            "value": "телепортация",
            "quote": case["evidence"],
            "modality": "narrated_observation",
        }
        extraction = save_ai_extractions(db, p["id"], s["id"], s["revision_id"], [fact])
        h = manifest_hash(source)
        steps = [
            {
                "role": "extractor",
                "status": "succeeded",
                "target_revision_id": s["revision_id"],
                "source_manifest_hash": h,
                "output": {"facts": [fact]},
                "extraction": extraction,
            },
            {
                "role": "continuity_reviewer",
                "status": "succeeded",
                "target_revision_id": s["revision_id"],
                "source_manifest_hash": h,
                "output": {
                    "findings": [],
                    "plan_compliance": {
                        "status": "PASS",
                        "reason": "Да",
                        "quote": case["evidence"],
                    },
                    "extraction_coverage": {"status": "PASS", "reason": "Проверено"},
                },
            },
            {
                "role": "style_reviewer",
                "status": "succeeded",
                "target_revision_id": s["revision_id"],
                "source_manifest_hash": h,
                "output": {"findings": []},
            },
        ]
        fail = final_validate(db, p["id"], s["id"], s["revision_id"], source, steps)
        assert fail["status"] == "FAIL" and fail["issues"][0]["category"] == "FORMAL_RULE"
        db.add(
            WorldEvent(
                project_id=p["id"],
                entity_id=rule.id,
                predicate="exception",
                value=json.dumps({"subject": "Лина", "predicate": "ability", "until": 6}),
                at=3,
                layer="reality",
                basis_id=rule_event.id,
                source="Разрешённое событие",
            )
        )
        db.add(
            WorldEvent(
                project_id=p["id"],
                entity_id=lina.id,
                predicate="ability",
                value="телепортация",
                at=4,
                layer="reality",
                source="Декларация автора",
            )
        )
        db.flush()
        assert (
            final_validate(db, p["id"], s["id"], s["revision_id"], source, steps)["status"]
            == "PASS"
        )


def test_docx_real_isolated_worker_preserves_cyrillic_paragraphs(client, monkeypatch):
    import io
    import subprocess
    from docx import Document

    source = Document()
    source.add_paragraph("Глава 1. Северный порт")
    source.add_paragraph("Лина открыла архив и нашла письмо.")
    source.add_paragraph("Ёж и Нора проверили ключ.")
    data = io.BytesIO()
    source.save(data)
    calls = []
    real_run = subprocess.run

    def observed(command, *args, **kwargs):
        calls.append((command, kwargs.get("env", {})))
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", observed)
    response = client.post(
        "/api/v1/projects/import/preview",
        files={
            "file": (
                "манускрипт.docx",
                data.getvalue(),
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
        },
    )
    assert response.status_code == 200, response.text
    assert (
        response.json()["text"]
        == "Глава 1. Северный порт\nЛина открыла архив и нашла письмо.\nЁж и Нора проверили ключ."
    )
    assert (
        len(calls) == 1 and calls[0][0][1] == "-I" and calls[0][0][2].endswith("import_worker.py")
    )
    assert "APP_SECRET" not in calls[0][1] and "OPENAI_API_KEY" not in calls[0][1]
