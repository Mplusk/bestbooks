"""Verify the worker registers metadata before saving an AI revision."""

import os
import subprocess
import sys


def test_celery_entrypoint_can_save_a_generated_revision(tmp_path):
    env = os.environ.copy()
    env["DATABASE_URL"] = "sqlite:///" + (tmp_path / "worker.db").as_posix()
    env.pop("BOOKFACTORY_TEST_POSTGRES", None)
    script = """
from celery.app.utils import find_app

# Matches the production command: celery -A bookfactory.jobs:celery worker.
app = find_app("bookfactory.jobs:celery")
app.loader.import_default_modules()

from bookfactory.db import Base, SessionLocal, engine
from bookfactory import literature

Base.metadata.create_all(engine)
with SessionLocal() as db:
    project = literature.create_project(literature.ProjectCreate(title="Тест"), db)["id"]
    book = literature.create_book(project, literature.BookCreate(title="Книга"), db)["id"]
    scene = literature.create_scene(
        project, book, literature.SceneCreate(title="Сцена", text=""), db
    )
    revision = literature.save_ai_draft(
        db, project, scene["id"], scene["revision_id"], "Синтетический текст.", "openai"
    )
    db.commit()
    saved = db.get(literature.Revision, revision)
    assert saved.source == "ai"
    assert saved.text == "Синтетический текст."
    assert db.get(literature.Scene, scene["id"]).revision_id == revision
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
