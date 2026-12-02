import os
os.environ.setdefault("DATABASE_URL", "sqlite://")

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from bookfactory.db import Base, get_db
from bookfactory.literature import router, digest, build_scene_context, save_ai_draft, save_ai_review, save_ai_extractions
from bookfactory import semantic  # register semantic models before test schema creation
from bookfactory import campaigns, book_audits  # register chapter, job and audit models


@pytest.fixture
def client(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}", connect_args={"check_same_thread": False})
    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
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
    s = client.post(f"/api/v1/projects/{p['id']}/books/{b['id']}/scenes", json={"title": "Первая", "text": "Ёж 🦔"}).json()
    return p, b, s


def test_revision_conflict_restore_and_scope(client):
    p, b, s = make_scene(client)
    path = f"/api/v1/projects/{p['id']}/scenes/{s['id']}"
    changed = client.put(path, json={"text": "Другая строка", "expected_revision_id": s["revision_id"]})
    assert changed.status_code == 200
    latest = changed.json()
    assert client.put(path, json={"text": "Потерянная правка", "expected_revision_id": s["revision_id"]}).status_code == 409
    assert client.get(path).json()["text"] == "Другая строка"
    assert len(client.get(path + "/revisions").json()) == 2
    restored = client.post(path + "/restore", json={"revision_id": s["revision_id"], "expected_revision_id": latest["revision_id"]}).json()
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
    assert client.post(path + "/accept", json={"check_id": report["id"], "expected_revision_id": s["revision_id"]}).status_code == 409
    assert client.post(f"/api/v1/projects/{p['id']}/archive").status_code == 200
    assert client.put(path, json={"text": "изменение", "expected_revision_id": s["revision_id"]}).status_code == 409
    assert client.get(path).status_code == 200


def test_ai_draft_transaction_and_review_do_not_accept(client):
    p, _, s = make_scene(client)
    with client.factory.begin() as db:
        assert build_scene_context(db, p["id"], s["id"])["scene_revision_id"] == s["revision_id"]
        new_id = save_ai_draft(db, p["id"], s["id"], s["revision_id"], "Дождь идёт.", "test")
    with client.factory.begin() as db:
        review_id = save_ai_review(db, p["id"], s["id"], new_id, "reviewer", {"findings": [{"quote": "Нет в тексте", "severity": "major"}], "summary": ""})
        from bookfactory.literature import Validation
        report = db.get(Validation, review_id)
        assert report.status == "INCONCLUSIVE"
        assert report.issues[0]["evidence_status"] == "INVALID_EVIDENCE"
        extracted = save_ai_extractions(db, p["id"], s["id"], new_id, [
            {"subject": "Погода", "predicate": "состояние", "value": "дождь", "quote": "Дождь идёт.", "modality": "belief"},
            {"subject": "Ключ", "predicate": "место", "value": "порт", "quote": "Несуществующая цитата"}])
        assert len(extracted["ids"]) == 1 and len(extracted["rejected"]) == 1 and extracted["status"] == "INCONCLUSIVE"
    path = f"/api/v1/projects/{p['id']}/scenes/{s['id']}"
    assert client.get(path).json()["accepted_revision_id"] is None
    facts = client.get(f"/api/v1/projects/{p['id']}/facts").json()
    assert facts[0]["status"] == "proposal" and facts[0]["modality"] == "belief" and facts[0]["start_offset"] == 0
    edit = client.put(path, json={"text": "Правка", "expected_revision_id": new_id}).json()
    history = client.get(path + "/revisions").json()
    assert next(r for r in history if r["id"] == edit["revision_id"])["provider"] == "test"
    restored = client.post(path + "/restore", json={"revision_id": s["revision_id"], "expected_revision_id": edit["revision_id"]}).json()
    history = client.get(path + "/revisions").json()
    assert next(r for r in history if r["id"] == restored["revision_id"])["provider"] is None


def test_draft_export_import_and_zip_traversal(client):
    import io
    import zipfile
    p, b, s = make_scene(client)
    base = f"/api/v1/projects/{p['id']}/books/{b['id']}"
    for kind in ("txt", "md", "docx", "epub"):
        response = client.get(base + "/export", params={"format": kind})
        assert response.status_code == 200 and response.headers["x-bookfactory-quality"] == "unverified-draft"
        if kind == "docx":
            preview_docx = client.post("/api/v1/projects/import/preview", files={"file": ("book.docx", response.content, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
            assert preview_docx.status_code == 200 and "Ёж 🦔" in preview_docx.json()["text"]
    preview = client.post("/api/v1/projects/import/preview", files={"file": ("book.txt", "Привет".encode(), "text/plain")})
    assert preview.status_code == 200 and preview.json()["text"] == "Привет"
    assert len(client.get(base + "/scenes").json()) == 1
    original_path = f"/api/v1/projects/{p['id']}/scenes/{s['id']}"
    update = client.put(original_path, json={"text": "Вторая версия", "expected_revision_id": s["revision_id"]}).json()
    client.post(original_path + "/checks", json={})
    style = client.post(f"/api/v1/projects/{p['id']}/documents", json={"kind": "style", "title": "Голос", "content": "Ровный"}).json()
    client.post(f"/api/v1/projects/{p['id']}/documents/{style['id']}/approve")
    archive = client.get(f"/api/v1/projects/{p['id']}/archive-export")
    imported = client.post("/api/v1/archives/import", files={"file": ("draft.zip", archive.content, "application/zip")})
    assert imported.status_code == 201
    new_id = imported.json()["id"]
    books = client.get(f"/api/v1/projects/{new_id}/books").json()
    restored_scene = client.get(f"/api/v1/projects/{new_id}/books/{books[0]['id']}/scenes").json()[0]
    assert restored_scene["text"] == update["text"]
    revisions = client.get(f"/api/v1/projects/{new_id}/scenes/{restored_scene['id']}/revisions").json()
    assert {r["text"] for r in revisions} == {"Ёж 🦔", "Вторая версия"}
    assert len(client.get(f"/api/v1/projects/{new_id}/documents").json()) == 1
    with client.factory.begin() as db:
        from bookfactory.literature import Validation
        from sqlalchemy import select
        reports = db.scalars(select(Validation).where(Validation.project_id == new_id)).all()
        assert len(reports) == 1 and reports[0].revision_id == restored_scene["revision_id"]
    malicious = io.BytesIO()
    with zipfile.ZipFile(malicious, "w") as z: z.writestr("../escape", "x")
    assert client.post("/api/v1/archives/import", files={"file": ("bad.zip", malicious.getvalue(), "application/zip")}).status_code == 422


def test_plans_and_styles_are_immutable_and_not_shared_between_projects(client):
    p, _, scene = make_scene(client)
    root = f"/api/v1/projects/{p['id']}/documents"
    a = client.post(root, json={"kind": "style", "title": "Стиль", "content": "Спокойный ритм"}).json()
    b = client.post(root, json={"kind": "style", "title": "Стиль", "content": "Другой ритм", "parent_id": a["id"]}).json()
    client.post(root + "/" + a["id"] + "/approve")
    with client.factory.begin() as db:
        context = build_scene_context(db, p["id"], scene["id"])
        assert context["style"]["id"] == a["id"]
        assert context["style"]["content"] == "Спокойный ритм"
    assert b["approved_at"] is None
    other = client.post("/api/v1/projects", json={"title": "Иной"}).json()
    assert client.post(f"/api/v1/projects/{other['id']}/documents/{a['id']}/approve").status_code == 404


def test_branch_isolated_and_archive_restores_branch_heads(client):
    p, b, s = make_scene(client)
    prefix = f"/api/v1/projects/{p['id']}"
    branch = client.post(prefix + "/branches", json={"title": "Черновик"}).json()
    branch_path = prefix + f"/branches/{branch['id']}/scenes/{s['id']}"
    main_path = prefix + f"/scenes/{s['id']}"
    edit = client.put(main_path, json={"text": "Главная ветка", "expected_revision_id": s["revision_id"]})
    assert edit.status_code == 200
    assert client.get(branch_path).json()["text"] == "Ёж 🦔"
    changed = client.put(branch_path, json={"text": "Альтернативный вариант", "expected_revision_id": s["revision_id"]})
    assert changed.status_code == 200
    assert client.get(main_path).json()["text"] == "Главная ветка"
    assert client.put(branch_path, json={"text": "Конфликт", "expected_revision_id": s["revision_id"]}).status_code == 409
    assert len(client.get(prefix + f"/branches/{branch['id']}/changes").json()) == 1
    archive = client.get(prefix + "/archive-export")
    imported = client.post("/api/v1/archives/import", files={"file": ("project.zip", archive.content, "application/zip")})
    assert imported.status_code == 201, imported.text
    new_id = imported.json()["id"]
    branches = client.get(f"/api/v1/projects/{new_id}/branches").json()
    restored_branch = next(x for x in branches if x["title"] == "Черновик")
    restored_books = client.get(f"/api/v1/projects/{new_id}/books").json()
    restored_scenes = client.get(f"/api/v1/projects/{new_id}/books/{restored_books[0]['id']}/scenes").json()
    sid = restored_scenes[0]["id"]
    restored = client.get(f"/api/v1/projects/{new_id}/branches/{restored_branch['id']}/scenes/{sid}")
    assert restored.status_code == 200 and restored.json()["text"] == "Альтернативный вариант"


def test_demo_seed_is_explicit_and_scoped(client, monkeypatch):
    from bookfactory.seed import load_fixture
    fixture = load_fixture()
    assert len(fixture.books) == 2 and all(len(b.scenes) == 6 for b in fixture.books)
    assert all(300 <= len(scene.text.split()) <= 500 for book in fixture.books for scene in book.scenes)
    monkeypatch.delenv("BOOKFACTORY_DEMO_ENABLED", raising=False)
    assert client.post("/api/v1/demo/seed").status_code == 403
    monkeypatch.setenv("BOOKFACTORY_DEMO_ENABLED", "true")
    result = client.post("/api/v1/demo/seed")
    assert result.status_code == 201
    one, two = result.json()["project_ids"]
    assert len(client.get(f"/api/v1/projects/{one}/books").json()) == 2
    assert client.get(f"/api/v1/projects/{two}/facts").json()[0]["value"] == "картограф"


def test_final_validation_is_explicitly_inconclusive_without_all_formal_checks(client, monkeypatch):
    import sys
    from types import ModuleType
    from bookfactory.literature import final_validate, manifest_hash
    p, _, s = make_scene(client)
    source = {"scene_revision_id": s["revision_id"], "text": s["text"], "plan": {"id": "p"}, "style": {"id": "s"}, "world": {"frame": {"at": 1, "layer": "reality"}}}
    fake_jobs = ModuleType("bookfactory.jobs")
    fake_jobs.scene_context = lambda *_: source
    monkeypatch.setitem(sys.modules, "bookfactory.jobs", fake_jobs)
    source_hash = manifest_hash(source)
    steps = [
        {"role": "extractor", "status": "succeeded", "target_revision_id": s["revision_id"], "source_manifest_hash": source_hash, "output": {"facts": []}, "extraction": {"ids": [], "rejected": []}},
        {"role": "continuity_reviewer", "status": "succeeded", "target_revision_id": s["revision_id"], "source_manifest_hash": source_hash, "output": {"findings": [], "plan_compliance": {"status": "PASS", "reason": "Выполнено", "quote": "Ёж"}, "extraction_coverage": {"status": "PASS", "reason": "Проверено"}}},
        {"role": "style_reviewer", "status": "succeeded", "target_revision_id": s["revision_id"], "source_manifest_hash": source_hash, "output": {"findings": []}},
    ]
    with client.factory.begin() as db:
        from bookfactory.semantic import Entity
        db.add(Entity(project_id=p["id"], name="Запрет сверхсил", kind="rule", description=""))
        db.flush()
        result = final_validate(db, p["id"], s["id"], s["revision_id"], source, steps)
        assert result["status"] == "INCONCLUSIVE"
        assert "uncompiled_hard_rules" in result["coverage"]["not_run"]


def test_complete_scoped_validation_accepts_atomically_and_rejects_reuse(client, monkeypatch):
    import sys
    from types import ModuleType
    from bookfactory.literature import final_validate, manifest_hash
    p, book, s = make_scene(client)
    source = {"scene_revision_id": s["revision_id"], "text": s["text"], "plan": {"id": "p"}, "style": {"id": "s"}, "world": {"frame": {"at": 1, "layer": "reality"}}}
    fake_jobs = ModuleType("bookfactory.jobs"); fake_jobs.scene_context = lambda *_: source
    monkeypatch.setitem(sys.modules, "bookfactory.jobs", fake_jobs)
    h = manifest_hash(source)
    steps = [
        {"role": "extractor", "status": "succeeded", "target_revision_id": s["revision_id"], "source_manifest_hash": h, "output": {"facts": []}, "extraction": {"ids": [], "rejected": []}},
        {"role": "continuity_reviewer", "status": "succeeded", "target_revision_id": s["revision_id"], "source_manifest_hash": h, "output": {"findings": [], "plan_compliance": {"status": "PASS", "reason": "Да", "quote": "Ёж"}, "extraction_coverage": {"status": "PASS", "reason": "Проверено"}}},
        {"role": "style_reviewer", "status": "succeeded", "target_revision_id": s["revision_id"], "source_manifest_hash": h, "output": {"findings": []}},
    ]
    with client.factory.begin() as db:
        report = final_validate(db, p["id"], s["id"], s["revision_id"], source, steps)
        assert report["status"] == "PASS"
    route = f"/api/v1/projects/{p['id']}/scenes/{s['id']}/accept"
    payload = {"expected_revision_id": s["revision_id"], "check_id": report["id"], "expected_canon_head_id": None}
    accepted = client.post(route, json=payload)
    assert accepted.status_code == 200 and accepted.json()["status"] == "accepted"
    assert client.post(route, json=payload).status_code == 409
    branch = client.get(f"/api/v1/projects/{p['id']}/branches").json()[0]
    assert branch["canon_head_id"] is not None
    release_path = f"/api/v1/projects/{p['id']}/books/{book['id']}/releases"
    with client.factory.begin() as db:
        from bookfactory.book_audits import BookAudit, build_book_manifest
        manifest = build_book_manifest(db, p["id"], book["id"])
        audit = BookAudit(id="test-audit", project_id=p["id"], book_id=book["id"], status="PASS", binding={}, manifest=manifest,
                          manifest_sha256=manifest_hash(manifest), report={"manifest_sha256": manifest_hash(manifest), "problems": [], "summary": "OK", "findings": []})
        db.add(audit)
    released = client.post(release_path, json={"audit_id": "test-audit"})
    assert released.status_code == 201, released.text
    release_id = released.json()["id"]
    archive = client.get(f"/api/v1/projects/{p['id']}/archive-export")
    restored = client.post("/api/v1/archives/import", files={"file": ("project.zip", archive.content, "application/zip")})
    assert restored.status_code == 201, restored.text
    new_p = restored.json()["id"]
    restored_book = client.get(f"/api/v1/projects/{new_p}/books").json()[0]
    restored_scene = client.get(f"/api/v1/projects/{new_p}/books/{restored_book['id']}/scenes").json()[0]
    assert restored_scene["status"] == "historical_unverified"
    edit = client.put(f"/api/v1/projects/{p['id']}/scenes/{s['id']}", json={"text": "новый текст", "expected_revision_id": s["revision_id"]})
    assert edit.status_code == 200
    output = client.get(release_path + f"/{release_id}/export", params={"format": "txt"})
    assert output.status_code == 200 and "Ёж 🦔" in output.text and "новый текст" not in output.text
    releases = client.get(f"/api/v1/projects/{new_p}/books/{restored_book['id']}/releases").json()
    imported_output = client.get(f"/api/v1/projects/{new_p}/books/{restored_book['id']}/releases/{releases[0]['id']}/export")
    assert imported_output.headers["x-bookfactory-quality"] == "restored-unverified"


@pytest.mark.parametrize("claim, expected", [("жив", "PASS"), ("мертв", "FAIL")])
def test_formal_fact_is_compared_to_scoped_world(client, monkeypatch, claim, expected):
    import sys
    from types import ModuleType
    from bookfactory.literature import final_validate, manifest_hash
    from bookfactory.semantic import Entity, WorldEvent
    p, _, s = make_scene(client)
    source = {"scene_revision_id": s["revision_id"], "text": s["text"], "plan": {"id": "p"}, "style": {"id": "s"}, "world": {"frame": {"at": 10, "layer": "reality"}}}
    fake_jobs = ModuleType("bookfactory.jobs"); fake_jobs.scene_context = lambda *_: source
    monkeypatch.setitem(sys.modules, "bookfactory.jobs", fake_jobs)
    with client.factory.begin() as db:
        entity = Entity(project_id=p["id"], name="Ёж", kind="character", description="")
        db.add(entity); db.flush()
        db.add(WorldEvent(project_id=p["id"], entity_id=entity.id, predicate="status", value="жив", at=1,
                          reading_order=None, layer="reality", holder_id=None, source="Декларация автора", basis_id=None))
        db.flush()
        assertion = {"subject": "Ёж", "predicate": "status", "value": claim, "quote": "Ёж", "modality": "narrated_observation"}
        result = save_ai_extractions(db, p["id"], s["id"], s["revision_id"], [assertion])
        h = manifest_hash(source)
        steps = [
            {"role": "extractor", "status": "succeeded", "target_revision_id": s["revision_id"], "source_manifest_hash": h, "output": {"facts": [assertion]}, "extraction": result},
            {"role": "continuity_reviewer", "status": "succeeded", "target_revision_id": s["revision_id"], "source_manifest_hash": h, "output": {"findings": [], "plan_compliance": {"status": "PASS", "reason": "Да", "quote": "Ёж"}, "extraction_coverage": {"status": "PASS", "reason": "Проверено"}}},
            {"role": "style_reviewer", "status": "succeeded", "target_revision_id": s["revision_id"], "source_manifest_hash": h, "output": {"findings": []}},
        ]
        report = final_validate(db, p["id"], s["id"], s["revision_id"], source, steps)
        assert report["status"] == expected
        if expected == "FAIL": assert report["issues"][0]["category"] == "FORMAL_CANON"
