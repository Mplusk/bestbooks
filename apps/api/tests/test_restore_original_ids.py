"""Restoration in an empty workspace keeps IDs for supported archive records."""

import io
import hashlib
from datetime import datetime, timedelta, timezone
import json
import os
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import main, literature  # register application tables
from bookfactory.db import Base, get_db


def client_for(path):
    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    app = FastAPI()
    app.include_router(literature.router, prefix="/api/v1")
    from bookfactory import omission_proposals
    app.include_router(omission_proposals.router, prefix="/api/v1")
    def override():
        with factory() as db:
            yield db
    app.dependency_overrides[get_db] = override
    return TestClient(app), engine


def post_archive(client, content):
    return client.post("/api/v1/archives/import?preserve_ids=true",
                       files={"file": ("book.zip", content, "application/zip")})


def test_history_rejects_sensitive_fields_and_unknown_nested_routing():
    from bookfactory import archive_evidence
    with pytest.raises(ValueError):
        archive_evidence.check_sensitive({"output": [{"api_key": "hidden"}]})
    with pytest.raises(ValueError):
        archive_evidence.check_sensitive({"instructions": "Bearer hidden"})
    with pytest.raises(ValueError):
        archive_evidence.check_routing({"bindings": {"reviewer": {"fallbacks": [{"unknown": "hidden"}]}}})


def test_repeated_archive_snapshots_still_validate_every_distinct_key_and_text():
    from bookfactory.archive_evidence import check_sensitive

    snapshot = {'scene_id': 'synthetic', 'text': 'Лиса посмотрела в окно.'}
    payload = [{'old': snapshot, 'new': dict(snapshot)} for _ in range(50)]
    check_sensitive(payload)
    with pytest.raises(ValueError, match='закрытые поля'):
        check_sensitive([*payload, {'Client-Secret': snapshot}])
    with pytest.raises(ValueError, match='признаки секрета'):
        check_sensitive([*payload, {'new': {**snapshot, 'text': 'api_key=synthetic-fixture'}}])


@pytest.mark.parametrize("legacy", [False, True])
def test_restore_dates_across_postgres_and_sqlite(tmp_path, legacy):
    from bookfactory import archive_full as archive

    a, ea = client_for(tmp_path / "source.db")
    b, eb = client_for(tmp_path / "target.db")
    try:
        project = a.post("/api/v1/projects", json={"title": "Мир"}).json()["id"]
        book = a.post(f"/api/v1/projects/{project}/books", json={"title": "Книга"}).json()["id"]
        a.post(f"/api/v1/projects/{project}/books/{book}/scenes", json={"title": "Сцена", "text": "Утро."})
        route = f"/api/v1/projects/{project}/archive-export"
        with zipfile.ZipFile(io.BytesIO(a.get(route).content)) as z:
            manifest = json.loads(z.read("manifest.json"))
            data = archive.Archive.model_validate_json(z.read("project.json"))
        instant = datetime(2025, 1, 1, 1, 15, 0, 123456, tzinfo=timezone(timedelta(hours=3)))
        data.revisions[0].created_at = instant.replace(tzinfo=None) if legacy else instant
        payload = data.model_dump_json().encode()
        manifest["sha256"] = hashlib.sha256(payload).hexdigest()
        manifest["content_sha256"] = (archive._stored_content_hash if legacy else archive.content_hash)(data)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("manifest.json", json.dumps(manifest))
            z.writestr("project.json", payload)
        response = post_archive(b, buf.getvalue())
        assert response.status_code == 201, response.text
        with zipfile.ZipFile(io.BytesIO(b.get(route).content)) as z:
            restored = archive.Archive.model_validate_json(z.read("project.json"))
            assert json.loads(z.read("manifest.json"))["content_sha256"] == response.json()["content_sha256"]
        expected = instant.replace(tzinfo=None) if legacy else instant.astimezone(timezone.utc).replace(tzinfo=None)
        assert restored.revisions[0].created_at.replace(tzinfo=None) == expected
        restored.revisions[0].created_at += timedelta(seconds=1)
        assert archive.content_hash(restored) != response.json()["content_sha256"]
    finally:
        a.close()
        b.close()
        ea.dispose()
        eb.dispose()


def test_late_ai_variant_survives_without_replacing_current_text(tmp_path):
    a, ea = client_for(tmp_path / "a.db")
    b, eb = client_for(tmp_path / "b.db")
    try:
        pid = a.post("/api/v1/projects", json={"title": "Мир"}).json()["id"]
        url = f"/api/v1/projects/{pid}"
        bid = a.post(url + "/books", json={"title": "Книга"}).json()["id"]
        scene = a.post(f"{url}/books/{bid}/scenes", json={"title": "Сцена", "text": "Утро."}).json()
        sid, parent = scene["id"], scene["revision_id"]
        route = f"{url}/scenes/{sid}"
        current = a.put(route, json={"expected_revision_id": parent, "text": "Рассвет."}).json()
        with sessionmaker(ea).begin() as db:
            variant = literature.save_alternate(db, pid, sid, parent, "Светает.", "synthetic")
            assert variant
        archive = a.get(url + "/archive-export?include_evidence=true")
        assert archive.status_code == 200
        assert post_archive(b, archive.content).status_code == 201
        assert b.get(route).json()["revision_id"] == current["revision_id"]
        with sessionmaker(eb)() as db:
            rev = db.get(literature.Revision, variant)
            assert (rev.source, rev.parent_id, rev.text) == ("ai_variant", parent, "Светает.")
    finally:
        a.close()
        b.close()
        ea.dispose()
        eb.dispose()


def test_two_original_id_restores_and_busy_installation_rejected(tmp_path):
    a, ea = client_for(tmp_path / "a.db")
    b, eb = client_for(tmp_path / "b.db")
    c, ec = client_for(tmp_path / "c.db")
    try:
        project = a.post("/api/v1/projects", json={"title": "Мир"}).json()["id"]
        book = a.post(f"/api/v1/projects/{project}/books", json={"title": "Книга"}).json()["id"]
        scene = a.post(f"/api/v1/projects/{project}/books/{book}/scenes",
                       json={"title": "Сцена", "text": "Кот нашёл письмо."}).json()["id"]
        original = a.get(f"/api/v1/projects/{project}/archive-export")
        assert original.status_code == 200, original.text
        first = post_archive(b, original.content)
        assert first.status_code == 201, first.text
        assert first.json()["id"] == project
        assert first.json()["identifiers_preserved"] is True
        assert first.json()["restored_unverified"] is True
        assert post_archive(b, original.content).status_code == 409
        again = b.get(f"/api/v1/projects/{project}/archive-export")
        assert again.status_code == 200, again.text
        second = post_archive(c, again.content)
        assert second.status_code == 201, second.text
        assert second.json()["id"] == project
        assert second.json()["content_sha256"] == first.json()["content_sha256"]
        with zipfile.ZipFile(io.BytesIO(original.content)) as archive:
            initial = json.loads(archive.read("project.json"))
        with zipfile.ZipFile(io.BytesIO(again.content)) as archive:
            data = json.loads(archive.read("project.json"))
        assert data["books"][0]["id"] == book
        assert data["scenes"][0]["id"] == scene
        for key in ("books", "scenes", "revisions", "facts", "entities", "world_events", "canon_commits"):
            assert data[key] == initial[key]
    finally:
        for client, engine in ((a, ea), (b, eb), (c, ec)):
            client.close()
            engine.dispose()


def test_corrupted_archive_does_not_create_project(tmp_path):
    a, ea = client_for(tmp_path / "source.db")
    b, eb = client_for(tmp_path / "target.db")
    try:
        project = a.post("/api/v1/projects", json={"title": "Мир"}).json()["id"]
        archive = a.get(f"/api/v1/projects/{project}/archive-export").content
        with zipfile.ZipFile(io.BytesIO(archive)) as original:
            manifest, payload = original.read("manifest.json"), original.read("project.json")
        damaged = io.BytesIO()
        with zipfile.ZipFile(damaged, "w") as rebuilt:
            rebuilt.writestr("manifest.json", manifest)
            rebuilt.writestr("project.json", payload + b" ")
        assert post_archive(b, damaged.getvalue()).status_code == 422
        assert post_archive(b, archive).status_code == 201
    finally:
        a.close()
        b.close()
        ea.dispose()
        eb.dispose()


@pytest.mark.parametrize("scene_text", ["Кот нашёл письмо.", "Кот нашёл письмо.\r\nДомой.", "Кот нашёл е\u0308лку."])
def test_issue_history_roundtrip_is_inert_and_rejects_tampering(tmp_path, scene_text):
    from sqlalchemy.orm import Session
    from bookfactory import archive_evidence, issue_registry, jobs
    clients = [client_for(tmp_path / f"history-{n}.db") for n in range(3)]
    (a, ea), (b, eb), (c, ec) = clients
    try:
        p = a.post("/api/v1/projects", json={"title": "Мир"}).json()["id"]
        book = a.post(f"/api/v1/projects/{p}/books", json={"title": "Книга"}).json()["id"]
        scene = a.post(f"/api/v1/projects/{p}/books/{book}/scenes",
                       json={"title": "Сцена", "text": scene_text}).json()["id"]
        with Session(ea) as db:
            revision = db.get(literature.Revision, db.get(literature.Scene, scene).revision_id)
            snapshot = {"revision_id": revision.id, "omissions": [
                {"start_offset": 0, "end_offset": 3, "quote": "Кот"}]}
            run = jobs.Run(project_id=p, scene_id=scene, kind="correction_review", status="succeeded",
                           body_hash="synthetic", request_key="private-request-marker",
                           source={"correction_snapshot": snapshot}, routing={"api_key": "private-routing-marker"})
            db.add(run)
            db.flush()
            issue_registry.attach_snapshot(db, p, scene, revision, snapshot, run)
            db.commit()
        url = f"/api/v1/projects/{p}/archive-export"
        response = a.get(url + "?include_evidence=true")
        assert response.status_code == 200, response.text
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            parts = {name: archive.read(name) for name in archive.namelist()}
        source = json.loads(parts["evidence.json"])["batches"][0][0]["lineage"]["root"]["source"]
        if literature.digest(scene_text) != hashlib.sha256(scene_text.encode()).hexdigest():
            assert source["revision_hash_method"] == "normalized-and-raw-v1"
            assert source["revision_raw_sha256"] == hashlib.sha256(scene_text.encode()).hexdigest()
        else:
            assert "revision_hash_method" not in source and "revision_raw_sha256" not in source
        assert all(b"private-routing-marker" not in raw and b"private-request-marker" not in raw
                   for raw in parts.values())
        assert b.post("/api/v1/archives/import", files={"file": ("a.zip", response.content)}).status_code == 422
        for damage in ("missing", "quote", "run", "secret", "raw_hash"):
            changed = dict(parts)
            value = json.loads(parts["evidence.json"])
            item = value["batches"][0][0]
            if damage == "missing":
                del changed["evidence.json"]
            else:
                if damage == "quote":
                    item["lineage"]["root"]["source"]["quote"] = "Пёс"
                elif damage == "raw_hash":
                    from bookfactory import issue_lineage
                    source = item["lineage"]["root"]["source"]
                    source["revision_hash_method"] = "normalized-and-raw-v1"
                    source["revision_raw_sha256"] = "0" * 64
                    item["lineage"]["id"] = issue_lineage._hash(item["lineage"]["root"])
                    item["runs"][0]["issue_run_id"] = issue_lineage._hash([item["lineage"]["id"], item["runs"][0]["id"]])
                elif damage == "run":
                    item["runs"][0]["id"] = "other"
                else:
                    item["runs"][0]["api_key"] = "forbidden"
                changed["evidence.json"] = archive_evidence.encode(value)
                manifest = json.loads(parts["manifest.json"])
                manifest["evidence_sha256"] = archive_evidence.digest(changed["evidence.json"])
                changed["manifest.json"] = json.dumps(manifest).encode()
            damaged = io.BytesIO()
            with zipfile.ZipFile(damaged, "w") as archive:
                for name, raw in changed.items():
                    archive.writestr(name, raw)
            assert post_archive(b, damaged.getvalue()).status_code == 422
        assert post_archive(b, response.content).status_code == 201
        again = b.get(url)
        assert again.status_code == 200
        assert post_archive(c, again.content).status_code == 201
        with Session(ec) as db:
            assert db.get(archive_evidence.RestoredEvidence, p).payload.encode() == parts["evidence.json"]
            assert db.query(jobs.Run).count() == db.query(issue_registry.IssueRecord).count() == 0
    finally:
        for client, engine in clients:
            client.close()
            engine.dispose()


def test_postgres_concurrent_restores_only_one_succeeds(isolated_engine, tmp_path):
    if isolated_engine.dialect.name != "postgresql":
        pytest.skip("requires PostgreSQL")
    a, ea = client_for(tmp_path / "concurrent-a.db")
    b, eb = client_for(tmp_path / "concurrent-b.db")
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    app = FastAPI()
    app.include_router(literature.router, prefix="/api/v1")
    def override():
        with factory() as db:
            yield db
    app.dependency_overrides[get_db] = override
    target = TestClient(app)
    try:
        archives = []
        for source in (a, b):
            project = source.post("/api/v1/projects", json={"title": "Книга"}).json()["id"]
            archives.append(source.get(f"/api/v1/projects/{project}/archive-export").content)
        with ThreadPoolExecutor(max_workers=2) as pool:
            responses = list(pool.map(lambda payload: post_archive(target, payload), archives))
        assert sorted(response.status_code for response in responses) == [201, 409]
        with factory() as db:
            assert len(db.query(literature.Project).all()) == 1
    finally:
        a.close()
        b.close()
        target.close()
        ea.dispose()
        eb.dispose()


def test_canonical_intention_history_is_exact_inert_and_rejects_tampering(tmp_path):
    """Synthetic provider-shaped responses, real admission and public ZIP endpoints."""
    from sqlalchemy.orm import Session
    from bookfactory import archive_full, jobs, omission_canon
    from test_omission_canon_e2e import _prepare, _admit
    clients = [client_for(tmp_path / f"canon-{n}.db") for n in range(3)]
    (a, ea), (b, eb), (c, ec) = clients
    path = "/api/v1/projects/p"
    try:
        with Session(ea) as db:
            _admit(db, _prepare(db, source_type="author_declaration"))
            db.commit()
        exported = a.get(path + "/archive-export?include_evidence=true")
        assert exported.status_code == 200, exported.text[:300]
        with zipfile.ZipFile(io.BytesIO(exported.content)) as z:
            parts = {name: z.read(name) for name in z.namelist()}
        assert b.post("/api/v1/archives/import", files={"file": ("a.zip", exported.content)}).status_code == 422
        for key in ("coverage", "issues", "snapshot", "parent", "entity", "branch"):
            data = json.loads(parts["project.json"])
            saved = data["archived_omission_proposals"][0]["original"]["canonical_evidence"][0]
            report = next(r for r in data["validations"] if r["id"] == saved["acceptance_report"]["id"])
            commit = next(r for r in data["canon_commits"] if r["id"] == saved["commit"]["id"])
            if key == "coverage":
                report[key]["forged"] = True
            elif key == "issues":
                report[key].append({"severity": "blocker"})
            elif key == "snapshot":
                commit[key]["s"]["draft_revision_id"] = None
            elif key == "parent":
                next(r for r in data["validations"] if r["id"] == "seed-validation")["coverage"] = {"forged": True}
            elif key == "branch":
                data["branches"][0]["title"] = "Подмена"
            else:
                data["entities"][0]["description"] = "Подмена"
            changed = dict(parts)
            changed["project.json"] = json.dumps(data).encode()
            import hashlib
            manifest = json.loads(parts["manifest.json"])
            manifest["sha256"] = hashlib.sha256(changed["project.json"]).hexdigest()
            manifest["content_sha256"] = archive_full.content_hash(archive_full.Archive.model_validate(data))
            changed["manifest.json"] = json.dumps(manifest).encode()
            damaged = io.BytesIO()
            with zipfile.ZipFile(damaged, "w") as z:
                for name, raw in changed.items():
                    z.writestr(name, raw)
            rejected = post_archive(b, damaged.getvalue())
            assert rejected.status_code == 422, (key, rejected.text[:300])
        for target, engine in ((b, eb), (c, ec)):
            response = post_archive(target, exported.content)
            assert response.status_code == 201, response.text[:300]
            assert response.json()["status"] == "archived" and response.json()["restored_unverified"]
            assert target.post(path + "/unarchive").status_code == 409
            assert target.post(path + "/restoration/attest", json={
                "confirm": True, "content_sha256": response.json()["content_sha256"]}).status_code == 409
            history = target.get(path + "/scenes/s/omission-proposal-history")
            assert history.status_code == 200, history.text[:300]
            assert history.json()["items"][0]["status"] == "restored_unverified"
            with Session(engine) as db:
                assert db.query(jobs.Run).count() == db.query(omission_canon.OmissionCanonProvenance).count() == 0
            exported = target.get(path + "/archive-export")
            assert exported.status_code == 200, exported.text[:300]
            with zipfile.ZipFile(io.BytesIO(exported.content)) as z:
                assert z.read("evidence.json") == parts["evidence.json"]
        with Session(ec) as db:
            db.get(literature.Validation, "seed-validation").issues = [{"severity": "blocker"}]
            db.commit()
        assert c.get(path + "/scenes/s/omission-proposal-history").status_code == 409
        assert c.get(path + "/archive-export").status_code == 409
    finally:
        for client, engine in clients:
            client.close()
            engine.dispose()
