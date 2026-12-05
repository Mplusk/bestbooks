"""Safe canon append: exact quote, immutable revision, intention guard, anti-substitution.

Synthetic fixtures only; no external transport or model is called. The
concurrency case runs only on a provisioned PostgreSQL pair in CI.
"""

import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import jobs, literature
from bookfactory.branches import CanonCommit, main_branch
from bookfactory.canon_append import CanonAppend, append_to_canon
from bookfactory.literature import Fact
from test_reviewer_anchor_evidence import accepted_fixture

TEXT = "Тим открыл окно. Затем он сел за стол."
QUOTE_NEW = "Затем он сел за стол."


def build_accepted(db, monkeypatch):
    monkeypatch.setattr(literature, "require_current_scene_review_method", lambda *_: None)
    context = {"scene_revision_id": None, "text": TEXT, "fixed": True}
    monkeypatch.setattr(jobs, "scene_context", lambda *_: context)
    project = literature.create_project(literature.ProjectCreate(title="Мир"), db)["id"]
    book = literature.create_book(project, literature.BookCreate(title="Книга"), db)["id"]
    scene = literature.create_scene(project, book, literature.SceneCreate(title="Сцена", text=TEXT), db)
    branch = main_branch(db, project)
    anchor, old_fact = accepted_fixture(db, project, scene, "Тим открыл окно.", branch, 1000)
    result = literature.save_ai_extractions(db, project, scene["id"], scene["revision_id"], [{
        "subject": "Тим", "predicate": "scene_occurrence", "value": QUOTE_NEW,
        "quote": QUOTE_NEW, "modality": "narrated_observation", "holder": None,
        "basis_event_id": None,
    }])
    new_fact_id = result["ids"][0]
    # Archive validation requires reviewed scene_occurrence rows per commit.
    from bookfactory.semantic import Entity
    actor = Entity(id=literature.uid(), project_id=project, name="Тим", kind="character", aliases=[])

    def occurrence_row(fact):
        return {"fact_id": fact.id, "actor_id": actor.id, "quote_sha256": fact.quote_sha256,
                "scope": "scene_only", "meaning_check": "probabilistic",
                "reviews": {role: {"assessment": {"status": "PASS", "quote": fact.quote,
                                                  "subject": fact.subject,
                                                  "scope_reason": "Бытовое действие без последствий",
                                                  "actor_reason": "Действие Тима"}}
                            for role in ("continuity_reviewer", "style_reviewer")}}

    first_check = db.get(literature.Validation,
                         db.get(CanonCommit, branch.canon_head_id).validation_id)
    first_check.coverage = {"scene_occurrences": [occurrence_row(old_fact)]}
    new_fact = db.get(Fact, new_fact_id)
    db.add(actor)
    db.flush()
    report = literature.Validation(
        id=literature.uid(), project_id=project, scene_id=scene["id"],
        revision_id=scene["revision_id"], status="PASS", issues=[], coverage={
            "kind": "final_validation", "branch_id": None, "not_run": [],
            "base_canon_head_id": branch.canon_head_id,
            "source_manifest_hash": literature.manifest_hash(context),
            "canon_fact_ids": [new_fact_id],
            "scene_occurrences": [occurrence_row(old_fact), occurrence_row(new_fact)]},
    )
    db.add(report)
    db.commit()
    return SimpleNamespace(project=project, scene=scene, branch=branch,
                           scene_id=scene["id"], revision_id=scene["revision_id"],
                           expected_head=branch.canon_head_id, report_id=report.id,
                           new_fact_id=new_fact_id, report=report)


@pytest.fixture
def accepted_scene(isolated_engine, monkeypatch):
    with Session(isolated_engine) as db:
        fx = build_accepted(db, monkeypatch)
        fx.db = db
        yield fx


def body(fx, **overrides):
    values = {"check_id": fx.report_id, "expected_revision_id": fx.revision_id,
              "expected_canon_head_id": fx.expected_head, "fact_ids": [fx.new_fact_id]}
    return CanonAppend(**(values | overrides))


def test_append_adds_fact_without_touching_existing_canon(accepted_scene):
    fx = accepted_scene
    old_head = fx.branch.canon_head_id
    old_commit = fx.db.get(CanonCommit, old_head)
    append_to_canon(fx.project, fx.scene["id"], body(fx), fx.db)
    fact = fx.db.get(Fact, fx.new_fact_id)
    assert fact.status == "accepted"
    head = fx.db.get(CanonCommit, fx.branch.canon_head_id)
    assert head.id != old_head and head.parent_id == old_head
    # Both the previously accepted and the appended facts remain in the chain.
    assert set(head.fact_ids) == set(old_commit.fact_ids) | {fx.new_fact_id}
    # Existing canon is untouched: the old commit row is unchanged.
    assert fx.db.get(CanonCommit, old_head).fact_ids == old_commit.fact_ids
    revision = fx.db.get(literature.Revision, fx.scene["revision_id"])
    assert revision.sha256 == literature.digest(revision.text)
    assert fx.db.get(literature.Revision, fx.scene["revision_id"]).text == TEXT


@pytest.mark.parametrize("override,match", [
    ({"expected_canon_head_id": "wrong"}, "STALE_VALIDATION"),
    ({"expected_revision_id": "wrong"}, "неизменной принятой версии"),
    ({"fact_ids": ["missing"]}, "требуют рассмотрения"),
])
def test_append_rejects_stale_or_unknown_inputs(accepted_scene, override, match):
    fx = accepted_scene
    with pytest.raises(HTTPException) as error:
        append_to_canon(fx.project, fx.scene["id"], body(fx, **override), fx.db)
    assert error.value.status_code == 409 and match in error.value.detail
    assert fx.db.get(Fact, fx.new_fact_id).status == "proposal"


def test_append_rejects_intention_and_substituted_quote(accepted_scene):
    fx = accepted_scene
    fact = fx.db.get(Fact, fx.new_fact_id)
    fact.modality = "narrated_intention"
    fx.db.flush()
    with pytest.raises(HTTPException, match="Намерения не принимаются"):
        append_to_canon(fx.project, fx.scene["id"], body(fx), fx.db)
    fact.modality = "narrated_observation"
    fact.quote_sha256 = "0" * 64
    fx.db.flush()
    with pytest.raises(HTTPException, match="Отпечаток цитаты"):
        append_to_canon(fx.project, fx.scene["id"], body(fx), fx.db)
    fact.quote_sha256 = literature.digest(fact.quote)
    fact.quote = "Фраза, которой нет в сцене."
    fx.db.flush()
    with pytest.raises(HTTPException, match="не подтверждена текстом"):
        append_to_canon(fx.project, fx.scene["id"], body(fx), fx.db)
    assert fx.db.get(Fact, fx.new_fact_id).status == "proposal"
    assert fx.branch.canon_head_id == fx.report.coverage["base_canon_head_id"]


def test_append_failure_rolls_back_atomically(accepted_scene, monkeypatch):
    fx = accepted_scene
    import bookfactory.revalidation as revalidation

    def broken(*_):
        raise RuntimeError("queue unavailable")

    monkeypatch.setattr(revalidation, "enqueue_snapshot_change", broken)
    head_before = fx.branch.canon_head_id
    with pytest.raises(RuntimeError):
        append_to_canon(fx.project, fx.scene["id"], body(fx), fx.db)
    fx.db.rollback()
    assert fx.db.get(Fact, fx.new_fact_id).status == "proposal"
    assert fx.db.scalar(select(CanonCommit).where(CanonCommit.parent_id == head_before)) is None
    assert main_branch(fx.db, fx.project).canon_head_id == head_before


def test_appended_canon_survives_archive_export_import(accepted_scene):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from bookfactory import archive_full
    from bookfactory.db import get_db

    fx = accepted_scene
    append_to_canon(fx.project, fx.scene["id"], body(fx), fx.db)
    # Как и при обычном принятии, у дополненного факта есть временная привязка.
    from bookfactory.assertion_anchors import AssertionTimeAnchor, assertion_fingerprint
    fact = fx.db.get(Fact, fx.new_fact_id)
    revision = fx.db.get(literature.Revision, fx.scene["revision_id"])
    fx.db.add(AssertionTimeAnchor(
        id=literature.uid(), project_id=fx.project, scene_id=fx.scene["id"],
        revision_id=revision.id, fact_id=fact.id,
        fingerprint=assertion_fingerprint(fact, revision),
        at=1100, calendar_id="story", layer="reality",
        justification="Синтетическое доказательство", version=1))
    fx.db.commit()
    engine = fx.db.get_bind()
    factory = sessionmaker(engine, expire_on_commit=False)
    app = FastAPI()
    app.include_router(archive_full.router, prefix="/api/v1")

    def override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override
    client = TestClient(app)
    archive = client.get(f"/api/v1/projects/{fx.project}/archive-export")
    assert archive.status_code == 200, archive.text
    restored = client.post("/api/v1/archives/import",
                           files={"file": ("project.zip", archive.content, "application/zip")})
    assert restored.status_code == 201, restored.text
    new_project = restored.json()["id"]
    with factory() as db:
        facts = db.scalars(select(Fact).where(Fact.project_id == new_project)).all()
        appended = [f for f in facts if f.quote == QUOTE_NEW]
        assert len(appended) == 1 and appended[0].status == "accepted"
        commits = db.scalars(select(CanonCommit).where(CanonCommit.project_id == new_project)).all()
        assert any(fx.scene["revision_id"] and appended[0].id in (c.fact_ids or []) for c in commits)


def test_concurrent_appends_have_one_winner(isolated_engine, monkeypatch):
    import os as _os
    if not _os.getenv("BOOKFACTORY_TEST_POSTGRES"):
        pytest.skip("Требуется отдельная тестовая PostgreSQL")
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    with Session(isolated_engine) as db:
        fx = build_accepted(db, monkeypatch)
        branch_id, head0 = fx.branch.id, fx.branch.canon_head_id
    factory = sessionmaker(isolated_engine, expire_on_commit=False)
    ready = Barrier(2, timeout=10)

    def append():
        with factory() as db:
            ready.wait()
            try:
                append_to_canon(fx.project, fx.scene["id"], body(fx), db)
                return 200
            except HTTPException as error:
                return error.status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(lambda _: append(), range(2))) == [200, 409]
    with factory() as db:
        branch = main_branch(db, fx.project)
        assert branch.canon_head_id != head0
        assert db.get(Fact, fx.new_fact_id).status == "accepted"
        commits = db.scalars(select(CanonCommit).where(CanonCommit.project_id == fx.project)).all()
        assert sum(fx.new_fact_id in (c.fact_ids or []) for c in commits) == 1
