"""Opt-in PostgreSQL HTTP test; no providers or model calls."""

from datetime import datetime, timedelta, timezone
import os

os.environ.setdefault("DATABASE_URL", "sqlite://")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from bookfactory import book_triage, jobs, literature, review_triage
from bookfactory.db import get_db
from test_postgres_integration import postgres  # noqa: F401


def test_postgres_page_and_final_report_json_filter(postgres):
    with postgres() as db:
        project = literature.create_project(literature.ProjectCreate(title="Triage PG"), db)["id"]
        book = literature.create_book(project, literature.BookCreate(title="Book"), db)["id"]
        scenes = [literature.create_scene(project, book, literature.SceneCreate(title=str(i), text="Текст"), db)
                  for i in range(3)]
        scene = scenes[1]
        source = {"project_id": project, "scene_id": scene["id"], "scene_revision_id": scene["revision_id"],
                  "branch_id": None, "text": scene["text"]}
        issues = [{"severity": "major", "category": "FORMAL_CANON", "quote": "Текст", "description": "Проверить"}]
        coverage = {"kind": "final_validation", "branch_id": None, "revision_id": scene["revision_id"],
                    "source_manifest": source, "source_manifest_hash": literature.manifest_hash(source),
                    "not_run": [], "blocked_facts": [], "triage": review_triage.build(issues, [], [], source["text"])}
        report = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene["id"],
            revision_id=scene["revision_id"], status="FAIL", issues=issues, coverage=coverage)
        run = jobs.Run(id=literature.uid(), project_id=project, scene_id=scene["id"], kind="write", body_hash="test",
            status="paused_review", source=source, routing={}, steps=[{"role": "final_validate", "status": "FAIL",
                "output": {"id": report.id, "status": "FAIL", "issues": issues, "coverage": coverage}}])
        db.add_all([report, run])
        for extra in ({"kind": "other"}, {"kind": "final_validation", "branch_id": "other"}):
            db.add(literature.Validation(id=literature.uid(), project_id=project, scene_id=scene["id"],
                revision_id=scene["revision_id"], status="FAIL", issues=[], coverage=extra,
                created_at=datetime.now(timezone.utc) + timedelta(days=1)))
        db.commit()
        report_id = report.id
    app = FastAPI()
    app.include_router(book_triage.router, prefix="/api/v1")
    def override():
        with postgres() as db:
            yield db
    app.dependency_overrides[get_db] = override
    with TestClient(app) as client:
        endpoint = f"/api/v1/projects/{project}/books/{book}/triage"
        first = client.get(endpoint, params={"limit": 2})
        assert first.status_code == 200, first.text
        page1 = first.json()
        second = client.get(endpoint, params={"limit": 2, "after": page1["next_after"]})
        assert second.status_code == 200, second.text
        page2 = second.json()
        all_scenes = [*page1["scenes"], *page2["scenes"]]
        assert [x["scene_id"] for x in all_scenes] == sorted(s["id"] for s in scenes)
        assert page2["next_after"] is None
        matched = next(x for x in all_scenes if x["scene_id"] == scene["id"])
        assert matched["report_id"] == report_id and matched["report_state"] == "saved_snapshot_consistent"
