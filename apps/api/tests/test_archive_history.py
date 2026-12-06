"""Archive provenance remains viewable but cannot resume tasks."""

import os, json, io, zipfile

os.environ.setdefault("DATABASE_URL", "sqlite://")
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
from bookfactory.db import get_db
from bookfactory import literature, history


def test_legacy_audit_archive_roundtrip_preserves_original_snapshot(isolated_engine):
    import hashlib
    from sqlalchemy import select
    from bookfactory.book_audits import BookAudit
    f = sessionmaker(isolated_engine, expire_on_commit=False)
    app = FastAPI()
    app.include_router(literature.router, prefix="/api/v1")
    def override():
        with f() as db:
            yield db
    app.dependency_overrides[get_db] = override
    with TestClient(app) as c:
        project = c.post('/api/v1/projects', json={'title': 'Архив'}).json()['id']
        book = c.post(f'/api/v1/projects/{project}/books', json={'title': 'Книга'}).json()['id']
        manifest = {'book_id': book, 'scenes': [], 'previous_releases': []}
        digest = literature.manifest_hash(manifest)
        with f.begin() as db:
            db.add(BookAudit(id=literature.uid(), project_id=project, book_id=book,
                status='INCONCLUSIVE', manifest=manifest, manifest_sha256=digest,
                report={'manifest_sha256': digest, 'problems': ['old']},
                binding={'provider': 'ollama', 'model': 'primary', 'reasoning_effort': 'high', 'quote_protocol': 'chapter-passage-ids-v1', 'api_key': 'secret-test'},
                verification_binding={'provider': 'ollama', 'model': 'review', 'reasoning_effort': 'high', 'quote_protocol': 'chapter-passage-ids-v1', 'api_key': 'secret-test'}))
        exported = c.get(f'/api/v1/projects/{project}/archive-export')
        assert exported.status_code == 200
        with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
            payload = json.loads(archive.read('project.json'))
            meta = json.loads(archive.read('manifest.json'))
        assert payload['audits'][0]['binding']['reasoning_effort'] == 'high'
        assert payload['audits'][0]['verification_binding']['reasoning_effort'] == 'high'
        assert payload['audits'][0]['binding']['quote_protocol'] == payload['audits'][0]['verification_binding']['quote_protocol'] == 'chapter-passage-ids-v1'
        assert 'secret-test' not in json.dumps(payload)
        for key in ('primary_status', 'primary_error', 'primary_report', 'verification_binding',
                    'verification_status', 'verification_report', 'archived_original'):
            payload['audits'][0].pop(key, None)
        encoded = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        meta['sha256'] = hashlib.sha256(encoded).hexdigest()
        content = io.BytesIO()
        with zipfile.ZipFile(content, 'w') as archive:
            archive.writestr('project.json', encoded)
            archive.writestr('manifest.json', json.dumps(meta, ensure_ascii=False))
        restored = c.post('/api/v1/archives/import', files={'file': ('old.zip', content.getvalue(), 'application/zip')})
        assert restored.status_code == 201, restored.text
        with f() as db:
            row = db.scalar(select(BookAudit).where(BookAudit.project_id == restored.json()['id']))
            assert row.status == 'restored_unverified'
            assert row.archived_original['manifest'] == manifest
            assert row.archived_original['manifest_sha256'] == digest
            assert row.archived_original['report']['problems'] == ['old']


def test_history_roundtrip_is_inert_and_strips_credentials(isolated_engine):
    from bookfactory import jobs
    from bookfactory.campaigns import Chapter, Campaign
    from bookfactory.chapter_audits import ChapterAudit
    from bookfactory.branches import Branch, main_branch
    from bookfactory.literature import uid
    from sqlalchemy import select, func

    f = sessionmaker(isolated_engine, expire_on_commit=False)
    app = FastAPI()
    app.include_router(literature.router, prefix="/api/v1")
    app.include_router(history.router, prefix="/api/v1")

    def override():
        with f() as db:
            yield db

    app.dependency_overrides[get_db] = override
    with TestClient(app) as c:
        p = c.post("/api/v1/projects", json={"title": "Мир"}).json()
        base = "/api/v1/projects/" + p["id"]
        b = c.post(base + "/books", json={"title": "Книга"}).json()
        s = c.post(
            base + "/books/" + b["id"] + "/scenes",
            json={"title": "Сцена", "text": "Литературный текст"},
        ).json()
        with f.begin() as db:
            generated = literature.PlanningDocument(id=uid(), project_id=p["id"], kind="plan", title="План ИИ",
                content="Черновик", sha256=literature.digest("Черновик"), origin="ai")
            db.add(generated)
            parent = main_branch(db, p["id"])
            branch = Branch(
                id=uid(),
                project_id=p["id"],
                title="Ветка",
                is_main=False,
                parent_id=parent.id,
                parent_snapshot={},
                canon_head_id=None,
                archived=False,
            )
            chapter = Chapter(id=uid(), project_id=p["id"], book_id=b["id"], title="Глава", order=0)
            db.add_all([branch, chapter])
            db.flush()
            db.add(
                jobs.Run(
                    id=uid(),
                    project_id=p["id"],
                    scene_id=s["id"],
                    kind="review",
                    request_key="secret-request",
                    body_hash="x",
                    status="queued",
                    stage=0,
                    source={
                        "branch_id": branch.id,
                        "text": "Литературный текст",
                        "api_key": "secret-source",
                    },
                    routing={
                        "bindings": {
                            "writer": {
                                "provider": "openai",
                                "model": "model-x",
                                "api_key": "secret-credential",
                            }
                        }
                    },
                    instructions="private instructions",
                    steps=[],
                )
            )
            db.add(
                Campaign(
                    id=uid(),
                    project_id=p["id"],
                    chapter_id=chapter.id,
                    branch_id=branch.id,
                    request_key="secret-campaign",
                    body_hash="x",
                    scene_ids=[s["id"]],
                    kind="review",
                    instructions="Авторская заметка",
                    config_snapshot={"api_key": "secret-campaign-config"},
                    cursor=0,
                    status="queued",
                )
            )
            db.add(
                ChapterAudit(
                    id=uid(),
                    project_id=p["id"],
                    chapter_id=chapter.id,
                    branch_id=branch.id,
                    status="queued",
                    binding={"provider": "openai", "model": "model-x", "reasoning_effort": "high", "quote_protocol": "chapter-passage-ids-v1", "api_key": "secret-audit"},
                    verification_binding={"provider": "ollama", "model": "verifier", "reasoning_effort": "high", "quote_protocol": "chapter-passage-ids-v1", "api_key": "secret-verifier"},
                    manifest={},
                    manifest_sha256="0" * 64,
                    audit_phase="verification", primary_status="PASS",
                    primary_report={"segments": [{"revision_id": s["revision_id"],
                        "output": {"coverage": [{"quote": "Литературный текст", "status": "CHECKED"}],
                                   "api_key": "secret-model"}}]},
                    report={"segments": [{"output": {"_actual_model": "verifier"}}]},
                    fence=0,
                    lease=0,
                    due=0,
                )
            )
        default = c.get(base + "/archive-export")
        assert default.status_code == 200
        with zipfile.ZipFile(io.BytesIO(default.content)) as z:
            payload = z.read("project.json")
            data = json.loads(payload)
        assert (
            len(data["history"]) == 3
            and b"secret-" not in payload
            and "Литературный текст" not in json.dumps(data["history"], ensure_ascii=False)
        )
        full = c.get(base + "/archive-export", params={"include_history_payload": "true"})
        with zipfile.ZipFile(io.BytesIO(full.content)) as z:
            full_data = z.read("project.json")
            parsed = json.loads(full_data)
        assert b"secret-" not in full_data and "Литературный текст" in json.dumps(
            parsed["history"], ensure_ascii=False
        )
        chapter_history = next(item['data'] for item in parsed['history'] if item['kind'] == 'chapter_audit')
        assert chapter_history['audit_phase'] == 'verification'
        assert chapter_history['reasoning_effort'] == chapter_history['verification_reasoning_effort'] == 'high'
        assert chapter_history['quote_protocol'] == chapter_history['verification_quote_protocol'] == 'chapter-passage-ids-v1'
        assert chapter_history['content']['primary_report']['segments'][0]['output']['coverage'][0]['quote'] == 'Литературный текст'
        assert chapter_history['content']['verification_report']['segments'][0]['output']['_actual_model'] == 'verifier'
        restored = c.post(
            "/api/v1/archives/import",
            files={"file": ("project.zip", full.content, "application/zip")},
        )
        assert restored.status_code == 201, restored.text
        new_id = restored.json()["id"]
        imported_docs = c.get("/api/v1/projects/" + new_id + "/documents").json()
        imported_ai = next(d for d in imported_docs if d["title"] == "План ИИ")
        assert imported_ai["origin"] == "ai_unverified"
        assert c.post("/api/v1/projects/" + new_id + "/documents/" + imported_ai["id"] + "/approve").status_code == 409
        items = c.get("/api/v1/projects/" + new_id + "/history").json()
        assert {x["kind"] for x in items} == {"run", "campaign", "chapter_audit"} and all(
            x["read_only"] for x in items
        )
        restored_chapter = next(x['data'] for x in items if x['kind'] == 'chapter_audit')
        assert restored_chapter['reasoning_effort'] == restored_chapter['verification_reasoning_effort'] == 'high'
        assert restored_chapter['quote_protocol'] == restored_chapter['verification_quote_protocol'] == 'chapter-passage-ids-v1'
        assert 'reasoning_effort' not in history.safe_data('chapter_audit', {'reasoning_effort': 'secret-audit'}, True)
        assert 'quote_protocol' not in history.safe_data('chapter_audit', {'quote_protocol': 'secret-audit'}, True)
        run_history = next(x for x in items if x["kind"] == "run")
        assert (
            run_history["data"]["scene_id"] != s["id"]
            and run_history["data"]["branch_id"] != branch.id
        )
        assert (
            c.get(
                "/api/v1/projects/" + new_id + "/scenes/" + run_history["data"]["scene_id"]
            ).status_code
            == 200
        )
        with f.begin() as db:
            assert (
                db.scalar(
                    select(func.count()).select_from(jobs.Run).where(jobs.Run.project_id == new_id)
                )
                == 0
            )
            assert (
                db.scalar(
                    select(func.count()).select_from(Campaign).where(Campaign.project_id == new_id)
                )
                == 0
            )
            assert (
                db.scalar(
                    select(func.count())
                    .select_from(ChapterAudit)
                    .where(ChapterAudit.project_id == new_id)
                )
                == 0
            )


def test_finding_review_blocks_archive_until_portable(isolated_engine):
    from bookfactory.campaigns import Chapter
    from bookfactory.chapter_audits import ChapterAudit
    from bookfactory.chapter_finding_adjudication import FindingReview
    from bookfactory.branches import main_branch
    f = sessionmaker(isolated_engine, expire_on_commit=False)
    app = FastAPI()
    app.include_router(literature.router, prefix='/api/v1')
    def override():
        with f() as db:
            yield db
    app.dependency_overrides[get_db] = override
    with TestClient(app) as c:
        project = c.post('/api/v1/projects', json={'title': 'Книга'}).json()['id']
        other = c.post('/api/v1/projects', json={'title': 'Другая книга'}).json()['id']
        book = c.post(f'/api/v1/projects/{project}/books', json={'title': 'Книга'}).json()['id']
        with f.begin() as db:
            chapter = Chapter(id=literature.uid(), project_id=project, book_id=book, title='Глава', order=0)
            db.add(chapter)
            db.flush()
            audit = ChapterAudit(id=literature.uid(), project_id=project, chapter_id=chapter.id,
                branch_id=main_branch(db, project).id, status='FAIL', binding={}, manifest={}, manifest_sha256='0'*64,
                fence=0, lease=0, due=0)
            db.add(audit)
            db.flush()
            db.add(FindingReview(id=literature.uid(), project_id=project, audit_id=audit.id, side='primary',
                status='succeeded', snapshot={}, snapshot_sha256='1'*64, result={}, fence=0, lease=0, due=0,
                created_at=1))
        for suffix in ('', '?include_evidence=true', '?include_history_payload=true'):
            assert c.get(f'/api/v1/projects/{project}/archive-export' + suffix).status_code == 409
        assert c.get(f'/api/v1/projects/{other}/archive-export').status_code == 200
