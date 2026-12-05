"""Private issue lineage uses synthetic scenes and no model transport."""
import hashlib
import os

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import issue_registry as registry, literature, jobs


def seed(db):
    db.add(literature.Project(id="p", title="P"))
    db.add(literature.Project(id="other", title="Other"))
    db.flush()
    db.add(literature.Book(id="b", project_id="p", title="B", order=0))
    db.flush()
    db.add(literature.Scene(id="s", project_id="p", book_id="b", title="S", order=0))
    db.flush()
    for id, text in [("r1", "Тим нашёл письмо."), ("r2", "Вчера Тим нашёл письмо."),
                     ("r3", "Тим поднял письмо.")]:
        db.add(literature.Revision(id=id, scene_id="s", text=text,
                                  sha256=hashlib.sha256(text.encode()).hexdigest()))
    db.commit()


def test_persisted_links_recheck_sources_and_reject_failed_appends(isolated_engine):
    with Session(isolated_engine) as db:
        seed(db)
        id = registry.create(db, "p", "s", "r1", 0, 16)
        registry.append(db, "p", "s", id, "r2", 6, 22)
        db.commit()
    with Session(isolated_engine) as db:
        record, _ = registry.read(db, "p", "s", id)
        assert len(record["links"]) == 1
        with pytest.raises(ValueError):
            registry.append(db, "p", "s", id, "r3", 0, 16)
        with pytest.raises(ValueError):
            registry.append(db, "other", "s", id, "r3", 0, 16)
        assert len(db.scalars(select(registry.IssueLink)).all()) == 1
        db.commit()
    with Session(isolated_engine) as db:
        assert len(registry.read(db, "p", "s", id)[0]["links"]) == 1


def test_failure_after_link_insert_rolls_back_savepoint(isolated_engine, monkeypatch):
    with Session(isolated_engine) as db:
        seed(db)
        id = registry.create(db, "p", "s", "r1", 0, 16)
        db.commit()
        original_flush = db.flush

        def fail_after_insert(*args, **kwargs):
            original_flush(*args, **kwargs)
            raise RuntimeError("simulated failure after insertion")

        monkeypatch.setattr(db, "flush", fail_after_insert)
        with pytest.raises(RuntimeError):
            registry.append(db, "p", "s", id, "r2", 6, 22)
        monkeypatch.setattr(db, "flush", original_flush)
        db.commit()
    with Session(isolated_engine) as db:
        assert registry.read(db, "p", "s", id)[0]["links"] == []


def test_snapshot_registration_retains_run_history_and_checks_quotes(isolated_engine):
    with Session(isolated_engine) as db:
        seed(db)
        revision = db.get(literature.Revision, "r1")
        snapshot = {"revision_id": "r1", "omissions": [{"start_offset": 0, "end_offset": 16,
                    "quote": "Тим нашёл письмо"}]}
        runs = []
        for number in range(2):
            run = jobs.Run(id=f"run-{number}", project_id="p", scene_id="s", kind="correction_review",
                           body_hash="h", status="paused_review", stage=0,
                           source={"correction_snapshot": snapshot}, routing={}, instructions="", steps=[])
            db.add(run)
            db.flush()
            registry.attach_snapshot(db, "p", "s", revision, snapshot, run)
            runs.append(run)
        db.commit()
        items = registry.run_issues(db, runs[1])
        assert len(items) == 1
        assert {row["id"] for row in items[0]["runs"]} == {"run-0", "run-1"}
        bad = {"revision_id": "r1", "omissions": [{"start_offset": 0, "end_offset": 16, "quote": "wrong"}]}
        with pytest.raises(ValueError):
            registry.attach_snapshot(db, "p", "s", revision, bad, runs[0])
        assert len(db.scalars(select(registry.IssueRun)).all()) == 2
        runs[0].source = {"correction_snapshot": bad}
        db.flush()
        with pytest.raises(ValueError, match="evidence mismatch"):
            registry.run_issues(db, runs[1])
