"""Archive provenance remains viewable but cannot resume tasks."""

import os, json, io, zipfile

os.environ.setdefault("DATABASE_URL", "sqlite://")
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
from bookfactory.db import get_db
from bookfactory import literature, history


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
                    binding={"provider": "openai", "model": "model-x", "api_key": "secret-audit"},
                    manifest={},
                    manifest_sha256="0" * 64,
                    report=None,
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
        restored = c.post(
            "/api/v1/archives/import",
            files={"file": ("project.zip", full.content, "application/zip")},
        )
        assert restored.status_code == 201, restored.text
        new_id = restored.json()["id"]
        items = c.get("/api/v1/projects/" + new_id + "/history").json()
        assert {x["kind"] for x in items} == {"run", "campaign", "chapter_audit"} and all(
            x["read_only"] for x in items
        )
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
