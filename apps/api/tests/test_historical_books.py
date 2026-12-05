"""An author-recognized import is an explicit unverified predecessor, never a release."""

import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
from bookfactory.db import get_db
from bookfactory import literature, historical_books


def test_original_pinned_predecessor_and_archive_roundtrip(isolated_engine, tmp_path, monkeypatch):
    from bookfactory.files import save
    from bookfactory.branches import BranchHead, CanonCommit, main_branch
    from bookfactory.book_audits import BookAudit, build_book_manifest
    from bookfactory import jobs, book_audits, lqe_publication
    from bookfactory.literature import Scene, Revision, Validation, manifest_hash, uid
    # This synthetic fixture isolates historical-book archive behavior.
    monkeypatch.setattr(literature, "require_current_scene_review_method", lambda *_: None)

    monkeypatch.setenv("BLOB_DIR", str(tmp_path / "blobs"))
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    app = FastAPI()
    app.include_router(literature.router, prefix="/api/v1")
    app.include_router(historical_books.router, prefix="/api/v1")

    def override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override
    with TestClient(app) as c:
        p = c.post("/api/v1/projects", json={"title": "Серия"}).json()
        base = "/api/v1/projects/" + p["id"]
        b1 = c.post(base + "/books", json={"title": "Первая", "order": 0}).json()
        b2 = c.post(base + "/books", json={"title": "Вторая", "order": 1}).json()
        s1 = c.post(
            base + "/books/" + b1["id"] + "/scenes",
            json={"title": "Оригинал", "text": "Первая книга"},
        ).json()
        s2 = c.post(
            base + "/books/" + b2["id"] + "/scenes",
            json={"title": "Продолжение", "text": "Вторая книга"},
        ).json()
        with factory.begin() as db:
            file = save(
                db, p["id"], "Первая книга".encode(), "original.txt", "text/plain", "import_source"
            )
            db.flush()
            db.get(Revision, s1["revision_id"]).source_file_id = file.id
            file_id = file.id
        route = base + "/books/" + b1["id"] + "/historical-sources"
        created = c.post(route, json={"source_file_id": file_id})
        assert created.status_code == 201, created.text
        original = created.json()
        assert original["status"] == "pending"
        recognized = c.post(route + "/" + original["id"] + "/recognize", json={"confirm": True})
        assert recognized.status_code == 200
        assert recognized.json()["status"] == "author_recognized_unverified"
        assert (
            c.put(
                base + "/scenes/" + s1["id"],
                json={"text": "Исправленная версия", "expected_revision_id": s1["revision_id"]},
            ).status_code
            == 200
        )
        source = {
            "scene_revision_id": s2["revision_id"],
            "text": s2["text"],
            "plan": {"id": "p"},
            "style": {"id": "s"},
        }
        monkeypatch.setattr(jobs, "scene_context", lambda *_: source)
        # This test exercises historical sources and archive remapping; separate
        # audit tests validate the two-model release gate with complete reports.
        monkeypatch.setattr(book_audits, "verified_book_audit", lambda *_: True)
        monkeypatch.setattr(lqe_publication, "_route_current", lambda *_: True)
        with factory.begin() as db:
            branch = main_branch(db, p["id"])
            scene = db.get(Scene, s2["id"])
            scene.accepted_revision_id = scene.revision_id
            head = db.get(BranchHead, (branch.id, scene.id))
            head.accepted_revision_id = scene.revision_id
            report = Validation(
                id=uid(),
                project_id=p["id"],
                scene_id=scene.id,
                revision_id=scene.revision_id,
                status="PASS",
                issues=[],
                coverage={
                    "kind": "final_validation",
                    "not_run": [],
                    "source_manifest_hash": manifest_hash(source),
                },
            )
            db.add(report)
            db.flush()
            commit = CanonCommit(
                id=uid(),
                project_id=p["id"],
                branch_id=branch.id,
                scene_id=scene.id,
                revision_id=scene.revision_id,
                validation_id=report.id,
                snapshot={},
                fact_ids=[],
            )
            db.add(commit)
            branch.canon_head_id = commit.id
            db.flush()
            manifest = build_book_manifest(db, p["id"], b2["id"])
            prev = manifest["previous_releases"][0]
            assert (
                prev["release_id"] is None
                and prev["quality"] == "author_source_unverified"
                and prev["manifest"]["scenes"][0]["text"] == "Первая книга"
            )
            audit_id = uid()
            db.add(
                BookAudit(
                    id=audit_id,
                    project_id=p["id"],
                    book_id=b2["id"],
                    status="PASS",
                    binding={"preset": "custom", "routing_version": None},
                    verification_binding={},
                    verification_report={},
                    manifest=manifest,
                    manifest_sha256=manifest_hash(manifest),
                    report={
                        "manifest_sha256": manifest_hash(manifest),
                        "findings": [],
                        "problems": [],
                        "summary": "Проверка",
                    },
                )
            )
        released = c.post(base + "/books/" + b2["id"] + "/releases", json={"audit_id": audit_id})
        assert released.status_code == 201, released.text
        assert (
            released.json()["manifest"]["previous_releases"][0]["quality"]
            == "author_source_unverified"
        )
        output = c.get(
            base + "/books/" + b2["id"] + "/releases/" + released.json()["id"] + "/export"
        )
        assert (
            output.headers["x-bookfactory-quality"] == "validated-book-with-unverified-predecessor"
        )
        archive = c.get(base + "/archive-export")
        assert archive.status_code == 200, archive.text
        restored = c.post(
            "/api/v1/archives/import",
            files={"file": ("project.zip", archive.content, "application/zip")},
        )
        assert restored.status_code == 201, restored.text
        newbase = "/api/v1/projects/" + restored.json()["id"]
        books = c.get(newbase + "/books").json()
        old = next(x for x in books if x["title"] == "Первая")
        sources = c.get(newbase + "/books/" + old["id"] + "/historical-sources").json()
        assert (
            len(sources) == 1
            and sources[0]["manifest"]["scenes"][0]["text"] == "Первая книга"
            and sources[0]["status"] == "author_recognized_unverified"
        )
        new_second = next(x for x in books if x["title"] == "Вторая")
        releases = c.get(newbase + "/books/" + new_second["id"] + "/releases").json()
        assert (
            releases[0]["manifest"]["previous_releases"][0]["historical_source_id"]
            == sources[0]["id"]
        )
