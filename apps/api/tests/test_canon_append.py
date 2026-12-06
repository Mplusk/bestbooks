"""Safe canon append: exact quote, immutable revision, intention guard, anti-substitution.

Synthetic fixtures only; no external transport or model is called. The
concurrency case runs only on a provisioned PostgreSQL pair in CI.
"""

import hashlib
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


def test_append_rejects_unportable_story_event_before_changing_canon(accepted_scene, monkeypatch):
    from bookfactory import portable_story_event

    fx = accepted_scene
    fx.report.coverage = {**fx.report.coverage, "story_events": [{"fact_id": fx.new_fact_id}]}
    fx.db.commit()
    def reject_capture(*_):
        raise ValueError("bad evidence")

    monkeypatch.setattr(portable_story_event, "capture", reject_capture)
    with pytest.raises(HTTPException, match="переносимые доказательства"):
        append_to_canon(fx.project, fx.scene["id"], body(fx), fx.db)
    assert fx.db.get(Fact, fx.new_fact_id).status == "proposal"
    assert fx.branch.canon_head_id == fx.expected_head


def test_reviewed_proposal_cannot_be_substituted_after_review(accepted_scene):
    fx = accepted_scene
    fact = fx.db.get(Fact, fx.new_fact_id)
    rev = fx.db.get(literature.Revision, fx.revision_id)
    keys = ("subject", "predicate", "value", "quote", "modality", "holder", "basis_event_id")
    item = {key: getattr(fact, key) for key in keys}
    extractor = {"extraction": {"ids": [fact.id], "rejected": []}, "output": {"facts": [item]}}
    literature.verify_reviewed_proposals(fx.db, fx.project, rev, extractor, [fact.id])
    with pytest.raises(HTTPException):
        literature.verify_reviewed_proposals(fx.db, fx.project, rev, extractor, ["not-reviewed"])
    fact.value = "Он закрыл окно."
    with pytest.raises(HTTPException):
        literature.verify_reviewed_proposals(fx.db, fx.project, rev, extractor, [fact.id])
    fact.value = item["value"]
    fact.start_offset += 1
    with pytest.raises(HTTPException):
        literature.verify_reviewed_proposals(fx.db, fx.project, rev, extractor, [fact.id])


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


def test_append_requires_current_independent_lqe(accepted_scene):
    """A stale or unfinished independent quality check must block the append."""
    fx = accepted_scene
    fx.db.add(jobs.Run(id=literature.uid(), project_id=fx.project, scene_id=fx.scene_id,
                       kind="quality", body_hash="x", status="succeeded",
                       source={"scene_revision_id": fx.revision_id, "branch_id": None},
                       routing={}, steps=[]))
    fx.db.flush()
    with pytest.raises(HTTPException) as error:
        append_to_canon(fx.project, fx.scene_id, body(fx), fx.db)
    assert error.value.status_code == 409
    assert "литературную проверку" in error.value.detail
    assert fx.db.get(Fact, fx.new_fact_id).status == "proposal"
    assert main_branch(fx.db, fx.project).canon_head_id == fx.expected_head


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


def archive_client(fx):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from bookfactory import archive_full
    from bookfactory.db import get_db

    engine = fx.db.get_bind()
    factory = sessionmaker(engine, expire_on_commit=False)
    app = FastAPI()
    app.include_router(archive_full.router, prefix="/api/v1")

    def override():
        with factory() as db:
            yield db

    app.dependency_overrides[get_db] = override
    return TestClient(app), factory


def seed_disclosure_archive(fx):
    from bookfactory.anchor_disclosure_archive import AnchorDisclosureArchive
    snapshot = {"operator": "owner"}
    certificate = {"scene_id": fx.scene_id}
    rows = [
        AnchorDisclosureArchive(source_table="anchor_disclosure_tasks", archived_at=1700000000,
                                payload={"id": "t1", "project_id": fx.project, "scene_id": fx.scene_id,
                                         "revision_id": fx.revision_id, "status": "succeeded",
                                         "snapshot": snapshot, "snapshot_hash": literature.manifest_hash(snapshot)}),
        AnchorDisclosureArchive(source_table="anchor_disclosure_local_certificates", archived_at=1700000001,
                                payload={"id": "lc1", "project_id": fx.project, "task_id": "t1",
                                         "payload": certificate, "certificate_sha256": literature.manifest_hash(certificate)}),
    ]
    fx.db.add_all(rows)
    fx.db.commit()
    return rows


def test_appended_canon_survives_archive_export_import(accepted_scene, tmp_path):
    fx = accepted_scene
    from bookfactory.review_triage import build as build_triage
    finding = {"severity": "minor", "category": "STYLE", "quote": QUOTE_NEW,
               "message": "Проверить ритм"}
    issues = [{**finding, "reviewer_role": "style_reviewer", "evidence_status": "verified_quote"}]
    source = jobs.scene_context(fx.db, fx.project, fx.scene_id)
    source.update(project_id=fx.project, scene_id=fx.scene_id, scene_revision_id=fx.revision_id)
    source_hash = literature.manifest_hash(source)
    fx.report.issues = issues
    fx.report.coverage = {**fx.report.coverage, "source_manifest_hash": source_hash, "blocked_facts": [],
                          "triage": build_triage(issues, [], [], TEXT)}
    bindings = {role: {"provider": "ollama", "model": model} for role, model in
                (("continuity_reviewer", "first"), ("style_reviewer", "second"))}
    steps = [{"role": role, "status": "succeeded", "target_revision_id": fx.revision_id,
              "source_manifest_hash": source_hash, "provider": "ollama", "model": route["model"],
              "actual_model": route["model"], "transport": "provider",
              "output": {"findings": [finding] if role == "style_reviewer" else []}}
             for role, route in bindings.items()]
    steps.append({"role": "final_validate", "output": {"id": fx.report.id,
                 "coverage": fx.report.coverage, "issues": issues}})
    fx.db.add(jobs.Run(id=literature.uid(), project_id=fx.project, scene_id=fx.scene_id, kind="review",
        body_hash="synthetic", status="succeeded", source=source, instructions="", steps=steps,
        routing={"triage_method": "triage-v1", "bindings": bindings}))
    fx.db.commit()
    with pytest.raises(HTTPException, match="предупреждения"):
        append_to_canon(fx.project, fx.scene["id"], body(fx), fx.db)
    assert fx.db.get(Fact, fx.new_fact_id).status == 'proposal'
    append_to_canon(fx.project, fx.scene["id"], body(fx, warnings_acknowledged=True), fx.db)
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
    seed_disclosure_archive(fx)
    client, _ = archive_client(fx)
    archive = client.get(f"/api/v1/projects/{fx.project}/archive-export?include_evidence=true")
    assert archive.status_code == 200, archive.text
    def alter_ack(project):
        commit = next(c for c in project['canon_commits'] if c['validation_id'] == fx.report_id)
        commit['snapshot'][fx.scene_id]['acknowledged_warning_digest'] = '0' * 64
    from test_disclosure_archive_portability import _edit_zip
    from test_restore_original_ids import client_for
    rejected_target, rejected_engine = client_for(tmp_path / 'rejected.db')
    try:
        assert rejected_target.post('/api/v1/archives/import?preserve_ids=true', files={
            'file': ('bad.zip', _edit_zip(archive.content, alter_ack), 'application/zip')}).status_code == 422
        assert rejected_target.get('/api/v1/projects').json() == []
    finally:
        rejected_target.close()
        rejected_engine.dispose()
    blocked = client.post("/api/v1/archives/import",
                           files={"file": ("project.zip", archive.content, "application/zip")})
    assert blocked.status_code == 422  # Evidence bundles require original IDs.
    target, engine = client_for(tmp_path / "restored.db")
    restored = target.post("/api/v1/archives/import?preserve_ids=true",
                           files={"file": ("project.zip", archive.content, "application/zip")})
    assert restored.status_code == 201, restored.text
    new_project = restored.json()["id"]
    with Session(engine) as db:
        facts = db.scalars(select(Fact).where(Fact.project_id == new_project)).all()
        appended = [f for f in facts if f.quote == QUOTE_NEW]
        assert len(appended) == 1 and appended[0].status == "accepted"
        commits = db.scalars(select(CanonCommit).where(CanonCommit.project_id == new_project)).all()
        assert any(fx.scene["revision_id"] and appended[0].id in (c.fact_ids or []) for c in commits)
        # История удалённого контура перенесена с перепривязкой к новому проекту.
        from bookfactory.anchor_disclosure_archive import AnchorDisclosureArchive
        rows = db.scalars(select(AnchorDisclosureArchive)).all()
        mine = [r for r in rows if isinstance(r.payload, dict)
                and r.payload.get("project_id") == new_project]
        assert len(mine) == 2
        task = next(r for r in mine if r.source_table == "anchor_disclosure_tasks")
        assert task.payload["status"] == "succeeded" and task.payload["scene_id"] == fx.scene_id
        assert task.archived_at == 1700000000
    target.close()
    engine.dispose()


def test_redacted_scope_pass_never_verifies_hidden_meaning(accepted_scene):
    """Сквозная проверка: PASS рецензентов с disclosure_scope="redacted"
    свидетельствует лишь о цитате/версии/времени привязки. Скрытый смысл факта
    не становится проверенным: допуск в канон требует точной цитаты, поэтому
    факт, построенный на скрытом значении, не может быть принят — ни через
    дополнение канона, ни как «уже проверенный»."""
    fx = accepted_scene
    # Привязка исходного факта имеет скрытое значение «Тайна будущей сцены».
    from bookfactory.anchor_review import assess
    anchor = {"anchor_id": "a", "anchor_version": 1, "fingerprint": "f",
              "quote": "Тим открыл окно.", "redacted_fields": ["value"]}
    review = {k: anchor[k] for k in ("anchor_id", "anchor_version", "fingerprint", "quote")}
    review.update(status="PASS", reason="Цитата и время подтверждены",
                  disclosure_scope="redacted")
    selected = {role: {"output": {"anchor_assessments": [dict(review)]}}
                for role in ("continuity_reviewer", "style_reviewer")}
    incomplete, _ = assess([anchor], selected, anchor["quote"], "PASS")
    assert set(incomplete) == {"continuity_reviewer_anchor_redacted", "style_reviewer_anchor_redacted"}
    # Но этот ограниченный PASS не даёт права принять в канон факт о скрытом
    # смысле: цитаты «Тайна будущей сцены» нет в тексте ревизии. Уже на входе
    # конвейер извлечения отклоняет такое предложение.
    rejected = literature.save_ai_extractions(fx.db, fx.project, fx.scene["id"], fx.scene["revision_id"], [{
        "subject": "Тим", "predicate": "knows", "value": "Тайна будущей сцены",
        "quote": "Тайна будущей сцены", "modality": "narrated_observation", "holder": None,
        "basis_event_id": None,
    }])
    assert rejected["ids"] == [] and rejected["rejected"][0]["reason"] == "INVALID_OR_AMBIGUOUS_EVIDENCE"
    # И даже если proposal каким-то путём существует, допуск в канон отклонён.
    import hashlib as _hashlib
    hidden_fact = Fact(
        id=literature.uid(), project_id=fx.project,
        subject="Тим", predicate="knows", value="Тайна будущей сцены",
        source_type="model_extraction", status="proposal",
        quote="Тайна будущей сцены", quote_sha256=_hashlib.sha256("Тайна будущей сцены".encode()).hexdigest(),
        source_revision_id=fx.revision_id,
        modality="narrated_observation", holder=None, basis_event_id=None)
    fx.db.add(hidden_fact)
    fx.report.coverage = {**fx.report.coverage, "canon_fact_ids": [hidden_fact.id]}
    fx.db.commit()
    with pytest.raises(HTTPException) as excinfo:
        append_to_canon(fx.project, fx.scene["id"],
                        CanonAppend(check_id=fx.report_id, expected_revision_id=fx.revision_id,
                                    expected_canon_head_id=fx.expected_head,
                                    fact_ids=[hidden_fact.id]), fx.db)
    assert excinfo.value.status_code == 409
    assert fx.db.get(Fact, hidden_fact.id).status == "proposal"


def test_zip_never_mixes_disclosure_history_of_two_projects(accepted_scene):
    fx = accepted_scene
    other_project = literature.create_project(literature.ProjectCreate(title="Другой"), fx.db)["id"]
    seed_disclosure_archive(fx)
    from bookfactory.anchor_disclosure_archive import AnchorDisclosureArchive
    fx.db.add(AnchorDisclosureArchive(
        source_table="anchor_disclosure_tasks", archived_at=1700000002,
        payload={"id": "foreign", "project_id": other_project, "status": "succeeded"}))
    fx.db.commit()
    client, factory = archive_client(fx)
    archive = client.get(f"/api/v1/projects/{fx.project}/archive-export")
    assert archive.status_code == 200, archive.text
    import io
    import json
    import zipfile
    with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
        project = json.loads(z.read("project.json"))
    rows = project["anchor_disclosure_archive"]
    assert len(rows) == 2
    assert all(r["payload"]["project_id"] == fx.project for r in rows)
    assert "foreign" not in json.dumps(rows, ensure_ascii=False)
    # Копирование с новыми ID закрыто: история связана с исходными объектами.
    restored = client.post("/api/v1/archives/import",
                           files={"file": ("project.zip", archive.content, "application/zip")})
    assert restored.status_code == 409


def test_append_rejects_contradiction_with_retained_canon(accepted_scene):
    fx = accepted_scene
    # Противоречие с удержанным фактом канона (status Тима), а не внутри батча.
    old = fx.db.get(Fact, fx.new_fact_id)
    old.predicate = "status"
    old.value = "жив"
    old.status = "accepted"
    fx.report.coverage = {**fx.report.coverage, "canon_fact_ids": []}
    # Отпечаток якоря зависит от содержимого факта — обновляем синхронно.
    from bookfactory.assertion_anchors import AssertionTimeAnchor, assertion_fingerprint
    revision = fx.db.get(literature.Revision, fx.revision_id)
    old_anchor = fx.db.scalar(select(AssertionTimeAnchor).where(
        AssertionTimeAnchor.fact_id == old.id, AssertionTimeAnchor.revision_id == fx.revision_id))
    if old_anchor is None:
        fx.db.add(AssertionTimeAnchor(
            id=literature.uid(), project_id=fx.project, scene_id=fx.scene["id"],
            revision_id=fx.revision_id, fact_id=old.id,
            fingerprint=assertion_fingerprint(old, revision),
            at=1000, calendar_id="story", layer="reality",
            justification="Синтетическое доказательство", version=1))
    else:
        old_anchor.fingerprint = assertion_fingerprint(old, revision)
    fx.db.commit()
    head_commit = fx.db.get(CanonCommit, fx.expected_head)
    head_commit.fact_ids = sorted(set(head_commit.fact_ids or []) | {old.id})
    conflict = Fact(
        id=literature.uid(), project_id=fx.project,
        subject="Тим", predicate="status", value="мёртв",
        source_type="model_extraction", status="proposal",
        quote=QUOTE_NEW, quote_sha256=hashlib.sha256(QUOTE_NEW.encode()).hexdigest(),
        start_offset=len("Тим открыл окно. "), end_offset=len(TEXT),
        source_revision_id=fx.revision_id,
        modality="narrated_observation", holder=None, basis_event_id=None)
    fx.db.add(conflict)
    fx.report.coverage = {**fx.report.coverage, "canon_fact_ids": [conflict.id]}
    fx.db.commit()
    with pytest.raises(HTTPException) as excinfo:
        append_to_canon(fx.project, fx.scene["id"], body(fx, fact_ids=[conflict.id]), fx.db)
    assert excinfo.value.status_code == 409 and "хронологии" in str(excinfo.value.detail)
    assert fx.db.get(Fact, conflict.id).status == "proposal"


def test_append_does_not_rewrite_review_for_duplicate_evidence(accepted_scene):
    fx = accepted_scene
    # Повторное извлечение уже принятого действия: коммит хранит исходный ID,
    # а доказательства повторно привязываются к нему — экспорт не ломается.
    old = fx.db.get(Fact, fx.new_fact_id)
    old.status = "accepted"
    head_commit = fx.db.get(CanonCommit, fx.expected_head)
    head_commit.fact_ids = sorted(set(head_commit.fact_ids or []) | {old.id})
    duplicate = Fact(
        id=literature.uid(), project_id=fx.project,
        subject=old.subject, predicate=old.predicate, value=old.value,
        source_type="model_extraction", status="proposal",
        quote=QUOTE_NEW, quote_sha256=hashlib.sha256(QUOTE_NEW.encode()).hexdigest(),
        start_offset=len("Тим открыл окно. "), end_offset=len(TEXT),
        source_revision_id=fx.revision_id,
        modality="narrated_observation", holder=None, basis_event_id=None)
    other_result = literature.save_ai_extractions(fx.db, fx.project, fx.scene["id"], fx.revision_id, [{
        "subject": "Тим", "predicate": "scene_occurrence", "value": "Он закрыл окно.",
        "quote": "Затем он сел за стол.", "modality": "narrated_observation", "holder": None,
        "basis_event_id": None,
    }])
    fx.db.add(duplicate)
    rows = fx.report.coverage["scene_occurrences"]
    fx.report.coverage = {**fx.report.coverage,
                          "canon_fact_ids": [duplicate.id, other_result["ids"][0]],
                          "scene_occurrences": [{**rows[1], "fact_id": duplicate.id},
                                                {**rows[1], "fact_id": other_result["ids"][0]}]}
    fx.db.commit()
    before = dict(fx.report.coverage)
    with pytest.raises(HTTPException, match="без изменения отчёта"):
        append_to_canon(fx.project, fx.scene["id"],
                        body(fx, fact_ids=[duplicate.id, other_result["ids"][0]]), fx.db)
    assert fx.report.coverage == before
    assert fx.db.get(Fact, duplicate.id).status == "proposal"
    assert fx.branch.canon_head_id == fx.expected_head


def test_anchor_registration_allowed_for_proposal_on_accepted_revision(accepted_scene):
    fx = accepted_scene
    from bookfactory.assertion_anchors import AnchorInput, stage_anchor
    anchor = stage_anchor(fx.project, fx.scene["id"], AnchorInput(
        expected_revision_id=fx.revision_id, fact_id=fx.new_fact_id,
        at=1100, calendar_id="story", layer="reality",
        justification="Авторское основание"), fx.db)
    assert anchor.fact_id == fx.new_fact_id
    # Но для уже принятого факта — по-прежнему 409.
    fx.db.get(Fact, fx.new_fact_id).status = "accepted"
    fx.db.flush()
    with pytest.raises(HTTPException) as excinfo:
        stage_anchor(fx.project, fx.scene["id"], AnchorInput(
            expected_revision_id=fx.revision_id, fact_id=fx.new_fact_id,
            at=1200, calendar_id="story", layer="reality",
            justification="Попытка сдвинуть принятое время"), fx.db)
    assert excinfo.value.status_code == 409





def tampered_archive(content, mutate):
    import io
    import json
    import zipfile

    source = zipfile.ZipFile(io.BytesIO(content))
    project = json.loads(source.read("project.json"))
    manifest = json.loads(source.read("manifest.json"))
    mutate(project)
    payload = json.dumps(project, ensure_ascii=False).encode("utf-8")
    manifest["sha256"] = hashlib.sha256(payload).hexdigest()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name in source.namelist():
            if name == "project.json":
                z.writestr(name, payload)
            elif name == "manifest.json":
                z.writestr(name, json.dumps(manifest, ensure_ascii=False).encode("utf-8"))
            else:
                z.writestr(name, source.read(name))
    return out.getvalue()





def test_tampered_disclosure_history_is_rejected(accepted_scene):
    fx = accepted_scene
    seed_disclosure_archive(fx)
    client, factory = archive_client(fx)
    archive = client.get(f"/api/v1/projects/{fx.project}/archive-export")
    assert archive.status_code == 200, archive.text

    def corrupt_payload(project):
        row = project["anchor_disclosure_archive"][0]
        row["payload"]["status"] = "forged"  # хеш payload_sha256 оставлен прежним

    forged = client.post("/api/v1/archives/import",
                         files={"file": ("project.zip", tampered_archive(archive.content, corrupt_payload),
                                          "application/zip")})
    assert forged.status_code == 422 and "Повреждена архивная история сверки привязок" in forged.text

    def corrupt_table(project):
        project["anchor_disclosure_archive"][0]["source_table"] = "literature_facts"
        row = project["anchor_disclosure_archive"][0]
        from bookfactory.literature import manifest_hash
        row["payload_sha256"] = manifest_hash(row["payload"])  # даже согласованный хеш не спасает

    wrong_table = client.post("/api/v1/archives/import",
                              files={"file": ("project.zip", tampered_archive(archive.content, corrupt_table),
                                               "application/zip")})
    assert wrong_table.status_code == 422 and "Повреждена архивная история" in wrong_table.text

    def wrong_project(project):
        project["anchor_disclosure_archive"][0]["payload"]["project_id"] = "other-project"
        row = project["anchor_disclosure_archive"][0]
        from bookfactory.literature import manifest_hash
        row["payload_sha256"] = manifest_hash(row["payload"])

    alien = client.post("/api/v1/archives/import",
                        files={"file": ("project.zip", tampered_archive(archive.content, wrong_project),
                                         "application/zip")})
    assert alien.status_code == 422 and "Повреждена архивная история" in alien.text
    with factory() as db:
        from bookfactory.anchor_disclosure_archive import AnchorDisclosureArchive
        rows = db.scalars(select(AnchorDisclosureArchive)).all()
        assert all(r.payload.get("project_id") == fx.project for r in rows)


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
