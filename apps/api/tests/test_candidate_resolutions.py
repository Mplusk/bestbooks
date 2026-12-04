"""Synthetic candidate records in an isolated DB; no provider/model calls."""

import copy
import hashlib
import os

import pytest
from sqlalchemy import select

os.environ.setdefault("DATABASE_URL", "sqlite://")
from test_private_workspace import site, login, P  # noqa: F401
from test_reviewer_anchor_evidence import accepted_fixture
from bookfactory import jobs, literature
from bookfactory.branches import main_branch


@pytest.fixture
def prepared(site):
    client, mailbox, factory = site
    assert client.get(P + "/projects/p/scenes/s/extractions/r/f/candidate-resolutions").status_code == 401
    login(client, mailbox)
    with factory() as db:
        project = literature.create_project(literature.ProjectCreate(title="Мир"), db)["id"]
        book = literature.create_book(project, literature.BookCreate(title="Книга"), db)["id"]
        scene = literature.create_scene(project, book,
            literature.SceneCreate(title="Сцена", text="Тим открыл окно. Письмо лежало рядом."), db)
        branch = main_branch(db, project)
        anchor, accepted_fact = accepted_fixture(db, project, scene, "Тим открыл окно.", branch, 1000)
        # A complete synthetic acceptance record makes the archive fixture valid
        # without bypassing the archive's existing occurrence-evidence checks.
        from bookfactory.semantic import Entity
        from bookfactory.branches import CanonCommit
        actor = Entity(id=literature.uid(), project_id=project, name="Тим", kind="character", description="", aliases=[])
        db.add(actor)
        commit = db.get(CanonCommit, branch.canon_head_id)
        validation = db.get(literature.Validation, commit.validation_id)
        assessment = {"status": "PASS", "quote": accepted_fact.quote, "subject": "Тим",
                      "scope_reason": "Синтетическое действие", "actor_reason": "Синтетический участник"}
        validation.coverage = {"scene_occurrences": [{"fact_id": accepted_fact.id, "actor_id": actor.id,
            "quote_sha256": accepted_fact.quote_sha256, "scope": "scene_only", "meaning_check": "probabilistic",
            "reviews": {role: {"assessment": assessment} for role in ("continuity_reviewer", "style_reviewer")}}]}
        db.flush()
        source = jobs.scene_context(db, project, scene["id"])
        raw = {"subject": "Письмо", "predicate": "unclassified", "value": "лежало рядом",
               "quote": "Письмо лежало рядом.", "modality": "narrated_observation", "holder": None, "basis_event_id": None}
        evidence = literature.save_ai_extractions(db, project, scene["id"], scene["revision_id"], [raw])
        binding = {"provider": "openai", "model": "synthetic", "resolved_model": "synthetic"}
        run = jobs.Run(id=literature.uid(), project_id=project, scene_id=scene["id"], kind="review",
            body_hash="synthetic", status="paused_review", stage=3, source=source, instructions="",
            routing={"bindings": {"extractor": binding}}, steps=[{
                "role": "extractor", "status": "succeeded", "target_revision_id": scene["revision_id"],
                "source_manifest_hash": literature.manifest_hash(source), "output": {"facts": [raw]},
                "extraction": evidence, "provider": "openai", "model": "synthetic", "actual_model": "synthetic",
                # Synthetic record exercises the provider branch without calling any external provider.
                "transport": "provider"}])
        db.add(run)
        db.flush()
        run_id, fact_id, anchor_id, accepted_id = run.id, evidence["ids"][0], anchor.id, accepted_fact.id
        db.commit()
    path = P + f"/projects/{project}/scenes/{scene['id']}/extractions/{run_id}/{fact_id}/candidate-resolutions"
    return client, factory, path, project, scene, run_id, fact_id, anchor_id, accepted_id


def request_body(client, path, disposition="exclude_noncanonical"):
    response = client.get(path)
    assert response.status_code == 200, response.text
    data = response.json()
    return {"expected_revision_id": data["revision_id"], "expected_snapshot_hash": data["snapshot_hash"],
            "expected_version": data["latest_version"], "operator": "delegated_codex",
            "disposition": disposition, "reason": "Локальная синтетическая оценка"}


def test_review_is_append_only_noncanonical_and_owner_only(prepared, monkeypatch):
    def no_provider(*_args, **_kwargs):
        raise AssertionError("Candidate declarations must not call a model")
    monkeypatch.setattr(jobs, "adapter", no_provider)
    monkeypatch.setattr(jobs, "call", no_provider)
    client, factory, path, project, scene, run_id, fact_id, anchor_id, _ = prepared
    body = request_body(client, path)
    with factory() as db:
        before = (copy.deepcopy(jobs.scene_context(db, project, scene["id"])),
                  main_branch(db, project).canon_head_id,
                  db.get(literature.Scene, scene["id"]).accepted_revision_id,
                  db.get(literature.Fact, fact_id).status)
    created = client.post(path, json=body)
    assert created.status_code == 201, created.text
    assert client.post(path, json=body).status_code == 409
    next_body = request_body(client, path, "revoke")
    assert next_body["expected_version"] == 1
    revoked = client.post(path, json=next_body)
    assert revoked.status_code == 201, revoked.text
    after_get = client.get(path).json()
    assert after_get["latest_version"] == 2 and len(after_get["history"]) == 2
    with factory() as db:
        after = (jobs.scene_context(db, project, scene["id"]), main_branch(db, project).canon_head_id,
                 db.get(literature.Scene, scene["id"]).accepted_revision_id,
                 db.get(literature.Fact, fact_id).status)
    assert after == before
    assert client.post(P + "/auth/logout").status_code == 200
    assert client.get(path).status_code == 401
    assert client.post(path, json=body).status_code == 401


def test_revision_snapshot_and_source_identity_must_be_current(prepared):
    client, factory, path, _, _, run_id, _, _, _ = prepared
    body = request_body(client, path)
    assert client.post(path, json={**body, "expected_snapshot_hash": "0" * 64}).status_code == 409
    assert client.post(path, json={**body, "expected_revision_id": "wrong"}).status_code == 409
    with factory.begin() as db:
        run = db.get(jobs.Run, run_id)
        steps = copy.deepcopy(run.steps)
        steps[0]["transport"] = "test"
        run.steps = steps
    result = client.post(path, json=body)
    assert result.status_code == 409, result.text


def test_unverified_actual_model_cannot_support_declaration(prepared):
    client, factory, path, _, _, run_id, *_ = prepared
    body = request_body(client, path)
    with factory.begin() as db:
        run = db.get(jobs.Run, run_id)
        steps = copy.deepcopy(run.steps)
        steps[0]["actual_model"] = "different-model"
        run.steps = steps
    assert client.get(path).json()["producer_verified"] is False
    new_body = request_body(client, path)
    assert client.post(path, json=new_body).status_code == 409


@pytest.mark.parametrize("field", ["reason", "snapshot", "snapshot_hash", "record_hash"])
def test_existing_history_tamper_fails_closed(prepared, field):
    from bookfactory.candidate_resolutions import CandidateResolution

    client, factory, path, *_ = prepared
    body = request_body(client, path)
    result = client.post(path, json=body)
    assert result.status_code == 201, result.text
    with factory.begin() as db:
        row = db.get(CandidateResolution, result.json()["id"])
        if field == "snapshot":
            row.snapshot = {**row.snapshot, "method": "подмена"}
        else:
            setattr(row, field, "0" * 64)
    assert client.get(path).status_code == 409
    assert client.post(path, json={**body, "expected_version": 1}).status_code == 409


@pytest.mark.parametrize("field", ["commit", "validation"])
def test_changed_acceptance_evidence_invalidates_preview(prepared, field):
    from bookfactory.branches import CanonCommit

    client, factory, path, project, _, *_ = prepared
    body = request_body(client, path)
    with factory.begin() as db:
        commit = db.get(CanonCommit, main_branch(db, project).canon_head_id)
        if field == "commit":
            commit.fact_ids = []
        else:
            validation = db.get(literature.Validation, commit.validation_id)
            validation.coverage = {"synthetic_change": True}
    assert client.post(path, json=body).status_code == 409


def test_self_parented_scene_commit_is_not_accepted_lineage(prepared):
    from bookfactory.branches import CanonCommit

    client, factory, path, project, _, *_ = prepared
    with factory.begin() as db:
        commit = db.get(CanonCommit, main_branch(db, project).canon_head_id)
        commit.parent_id = commit.id
    assert client.get(path).status_code == 409


def test_archive_roundtrip_preserves_declarations_only_as_unverified_history(prepared):
    import io
    import json
    import zipfile
    from bookfactory.archived_candidate_resolutions import ArchivedCandidateResolution
    from bookfactory.candidate_resolutions import CandidateResolution

    client, factory, path, project, _, *_ = prepared
    first = client.post(path, json=request_body(client, path))
    assert first.status_code == 201, first.text
    second = client.post(path, json=request_body(client, path, "revoke"))
    assert second.status_code == 201, second.text
    exported = client.get(P + f"/projects/{project}/archive-export")
    assert exported.status_code == 200, exported.text
    with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
        rows = json.loads(archive.read("project.json"))["archived_candidate_resolutions"]
        originals = {row["original"]["id"]: row["original"] for row in rows}
        assert set(originals) == {first.json()["id"], second.json()["id"]}
        assert originals[first.json()["id"]]["record_hash"] == first.json()["record_hash"]
    imported = client.post(P + "/archives/import", files={"file": ("project.zip", exported.content, "application/zip")})
    assert imported.status_code == 201, imported.text
    restored_id = imported.json()["id"]
    with factory() as db:
        assert db.get(literature.Project, restored_id).restored_unverified
        restored = db.scalars(select(ArchivedCandidateResolution).where(
            ArchivedCandidateResolution.project_id == restored_id)).all()
        assert {row.original["id"]: row.original for row in restored} == originals
        assert not db.scalars(select(CandidateResolution).where(CandidateResolution.project_id == restored_id)).all()
        restored_scene = restored[0].scene_id
    history_path = P + f"/projects/{restored_id}/scenes/{restored_scene}/candidate-resolution-history"
    history = client.get(history_path)
    assert history.status_code == 200 and len(history.json()) == 2
    assert all(row["status"] == "imported_unverified" and row["active"] is False for row in history.json())
    assert {row["original"]["id"]: row["original"] for row in history.json()} == originals
    restore_state = client.get(P + f"/projects/{restored_id}/restoration").json()
    attested = client.post(P + f"/projects/{restored_id}/restoration/attest",
        json={"content_sha256": restore_state["content_sha256"], "confirm": True})
    assert attested.status_code == 200, attested.text
    assert all(row["status"] == "imported_unverified" and not row["active"] for row in client.get(history_path).json())
    again = client.get(P + f"/projects/{restored_id}/archive-export")
    assert again.status_code == 200, again.text
    with zipfile.ZipFile(io.BytesIO(again.content)) as archive:
        copied = json.loads(archive.read("project.json"))["archived_candidate_resolutions"]
        assert {row["original"]["id"]: row["original"] for row in copied} == originals
    imported_again = client.post(P + "/archives/import", files={"file": ("project2.zip", again.content, "application/zip")})
    assert imported_again.status_code == 201, imported_again.text
    with factory() as db:
        again_rows = db.scalars(select(ArchivedCandidateResolution).where(
            ArchivedCandidateResolution.project_id == imported_again.json()["id"])).all()
        assert {row.original["id"]: row.original for row in again_rows} == originals


def test_archived_revision_digest_uses_canonical_unicode_and_line_endings(prepared):
    from datetime import datetime
    from types import SimpleNamespace
    from bookfactory.archived_candidate_resolutions import export_original, validate_original
    from bookfactory.candidate_resolutions import CandidateResolution, _record_hash

    client, factory, path, _, scene, *_ = prepared
    result = client.post(path, json=request_body(client, path))
    assert result.status_code == 201
    with factory() as db:
        record = export_original(db.get(CandidateResolution, result.json()["id"]))
    composed = scene["text"] + "\r\n\u00e9"
    decomposed = scene["text"] + "\ne\u0301"
    assert literature.digest(composed) == literature.digest(decomposed)
    record["snapshot"]["revision_sha256"] = literature.digest(composed)
    record["snapshot"]["revision_raw_sha256"] = hashlib.sha256(composed.encode("utf-8")).hexdigest()
    record["snapshot_hash"] = literature.manifest_hash(record["snapshot"])
    record["record_hash"] = _record_hash(SimpleNamespace(**(record | {"created_at": datetime.fromisoformat(record["created_at"])})))
    validate_original(record, composed)
    with pytest.raises(ValueError):
        validate_original(record, decomposed)
    record["snapshot"]["revision_raw_sha256"] = hashlib.sha256(decomposed.encode("utf-8")).hexdigest()
    record["snapshot_hash"] = literature.manifest_hash(record["snapshot"])
    record["record_hash"] = _record_hash(SimpleNamespace(**(record | {"created_at": datetime.fromisoformat(record["created_at"])})))
    validate_original(record, decomposed)


@pytest.mark.parametrize("field", ["reason", "snapshot", "snapshot_hash", "record_hash", "basis_event_id", "fingerprint"])
def test_archive_rejects_tampered_declaration_even_if_outer_hash_updated(prepared, field):
    import io
    import json
    import zipfile

    client, _, path, project, _, *_ = prepared
    assert client.post(path, json=request_body(client, path)).status_code == 201
    exported = client.get(P + f"/projects/{project}/archive-export")
    assert exported.status_code == 200, exported.text
    with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    document = json.loads(files["project.json"])
    record = document["archived_candidate_resolutions"][0]["original"]
    if field in {"basis_event_id", "fingerprint"}:
        from datetime import datetime
        from types import SimpleNamespace
        from bookfactory.candidate_resolutions import _record_hash
        if field == "basis_event_id":
            record["snapshot"]["candidate"]["basis_event_id"] = "foreign-event"
        else:
            record["snapshot"]["candidate_fingerprint"] = "0" * 64
        record["snapshot_hash"] = literature.manifest_hash(record["snapshot"])
        record["record_hash"] = _record_hash(SimpleNamespace(**(record | {"created_at": datetime.fromisoformat(record["created_at"])})))
    elif field == "snapshot":
        record["snapshot"]["method"] = "подмена"
    else:
        record[field] = "0" * 64
    files["project.json"] = json.dumps(document, ensure_ascii=False).encode()
    meta = json.loads(files["manifest.json"])
    meta["sha256"] = hashlib.sha256(files["project.json"]).hexdigest()
    meta.pop("content_sha256", None)
    files["manifest.json"] = json.dumps(meta, ensure_ascii=False).encode()
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    response = client.post(P + "/archives/import", files={"file": ("tampered.zip", buffer.getvalue(), "application/zip")})
    assert response.status_code in {400, 409, 422}, response.text


def test_candidate_with_knowledge_basis_is_not_declared_without_verified_archive_mapping(prepared):
    from bookfactory.semantic import Entity, WorldEvent

    client, factory, path, project, _, run_id, fact_id, *_ = prepared
    with factory.begin() as db:
        actor = db.scalar(select(Entity).where(Entity.project_id == project, Entity.name == "Тим"))
        event = WorldEvent(id=literature.uid(), project_id=project, entity_id=actor.id,
            predicate="knows", value="письмо", at=900, reading_order=1, layer="reality", source="author")
        db.add(event)
        db.flush()
        db.get(literature.Fact, fact_id).basis_event_id = event.id
        run = db.get(jobs.Run, run_id)
        steps = copy.deepcopy(run.steps)
        steps[0]["output"]["facts"][0]["basis_event_id"] = event.id
        run.steps = steps
    result = client.post(path, json=request_body(client, path, "retain"))
    assert result.status_code == 409, result.text


def test_source_validation_change_makes_existing_declaration_stale(prepared):
    from bookfactory.branches import CanonCommit

    client, factory, path, project, _, *_ = prepared
    body = request_body(client, path)
    result = client.post(path, json=body)
    assert result.status_code == 201, result.text
    with factory.begin() as db:
        commit = db.get(CanonCommit, main_branch(db, project).canon_head_id)
        validation = db.get(literature.Validation, commit.validation_id)
        validation.coverage = {"synthetic_change": True}
    state = client.get(path)
    assert state.status_code == 200 and state.json()["history"][0]["current"] is False
    assert client.post(path, json={**body, "expected_version": 1}).status_code == 409


def test_cross_project_or_scene_access_is_rejected(prepared):
    client, factory, path, project, scene, *_ = prepared
    with factory() as db:
        other = literature.create_project(literature.ProjectCreate(title="Другой"), db)["id"]
        other_book = literature.create_book(project, literature.BookCreate(title="Книга 2"), db)["id"]
        other_scene = literature.create_scene(project, other_book,
            literature.SceneCreate(title="Другая", text="Тим вернулся."), db)["id"]
    assert client.get(path.replace(project, other)).status_code == 404
    assert client.get(path.replace(scene["id"], other_scene)).status_code == 404


def test_exclusion_cannot_change_accepted_fact(prepared):
    client, factory, path, _, _, _, fact_id, _, _ = prepared
    body = request_body(client, path)
    with factory.begin() as db:
        db.get(literature.Fact, fact_id).status = "accepted"
    result = client.post(path, json=body)
    assert result.status_code == 409, result.text


def test_overlapping_accepted_anchor_blocks_exclusion_not_retain(prepared):
    client, factory, path, _, _, run_id, fact_id, _, _ = prepared
    quote = "Тим открыл окно."
    with factory.begin() as db:
        fact = db.get(literature.Fact, fact_id)
        fact.quote, fact.start_offset, fact.end_offset = quote, 0, len(quote)
        fact.quote_sha256 = hashlib.sha256(quote.encode()).hexdigest()
        run = db.get(jobs.Run, run_id)
        steps = copy.deepcopy(run.steps)
        steps[0]["output"]["facts"][0]["quote"] = quote
        run.steps = steps
    body = request_body(client, path)
    excluded = client.post(path, json=body)
    assert excluded.status_code == 409, excluded.text
    retained = client.post(path, json={**body, "disposition": "retain"})
    assert retained.status_code == 201, retained.text


@pytest.mark.skipif(not os.getenv("BOOKFACTORY_TEST_POSTGRES"), reason="Требуется отдельная тестовая PostgreSQL")
def test_postgres_parallel_same_version_has_one_winner(prepared):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    client, _, path, *_ = prepared
    body = request_body(client, path)
    barrier = Barrier(2, timeout=10)
    def submit(_):
        barrier.wait()
        return client.post(path, json=body).status_code
    with ThreadPoolExecutor(2) as pool:
        statuses = list(pool.map(submit, range(2)))
    assert sorted(statuses) == [201, 409]
    state = client.get(path).json()
    assert state["latest_version"] == 1 and len(state["history"]) == 1


@pytest.mark.skipif(not os.getenv("BOOKFACTORY_TEST_POSTGRES"), reason="Требуется отдельная тестовая PostgreSQL")
def test_postgres_busy_extractor_run_is_rejected_without_waiting(prepared):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    client, factory, path, _, _, run_id, *_ = prepared
    body = request_body(client, path)
    held, release = Event(), Event()
    def lock_run():
        with factory.begin() as db:
            db.scalar(select(jobs.Run).where(jobs.Run.id == run_id).with_for_update())
            held.set()
            assert release.wait(10)
    with ThreadPoolExecutor(1) as pool:
        writer = pool.submit(lock_run)
        try:
            assert held.wait(10)
            response = client.post(path, json=body)
            assert response.status_code == 409, response.text
        finally:
            release.set()
        writer.result(timeout=10)


@pytest.mark.skipif(not os.getenv("BOOKFACTORY_TEST_POSTGRES"), reason="Требуется отдельная тестовая PostgreSQL")
def test_postgres_archive_waits_for_declaration_and_contains_committed_history(prepared):
    import io
    import json
    import zipfile
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event
    from bookfactory import candidate_resolutions

    client, factory, path, project, scene, run_id, fact_id, *_ = prepared
    body = candidate_resolutions.ResolutionRequest(**request_body(client, path))
    held, release, contender_started = Event(), Event(), Event()
    def declare():
        with factory() as db:
            literature.project(db, project, True)
            held.set()
            assert release.wait(10)
            return candidate_resolutions.create(project, scene["id"], run_id, fact_id, body, db)
    def export():
        assert held.wait(10)
        contender_started.set()
        return client.get(P + f"/projects/{project}/archive-export")
    with ThreadPoolExecutor(2) as pool:
        writer, contender = pool.submit(declare), pool.submit(export)
        try:
            assert contender_started.wait(10)
            with pytest.raises(TimeoutError):
                contender.result(timeout=0.2)
        finally:
            release.set()
        result = writer.result(timeout=10)
        archive_response = contender.result(timeout=10)
    assert archive_response.status_code == 200, archive_response.text
    with zipfile.ZipFile(io.BytesIO(archive_response.content)) as archive:
        rows = json.loads(archive.read("project.json"))["archived_candidate_resolutions"]
    assert [row["original"]["id"] for row in rows] == [result["id"]]


@pytest.mark.skipif(not os.getenv("BOOKFACTORY_TEST_POSTGRES"), reason="Требуется отдельная тестовая PostgreSQL")
def test_postgres_concurrent_accepted_revision_change_rejects_submission(prepared):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError
    from threading import Event

    client, factory, path, project, scene, *_ = prepared
    body = request_body(client, path)
    held, release, contender_started = Event(), Event(), Event()
    def change():
        with factory.begin() as db:
            literature.project(db, project, True)
            db.get(literature.Scene, scene["id"]).accepted_revision_id = None
            held.set()
            assert release.wait(10)
    def submit():
        assert held.wait(10)
        contender_started.set()
        return client.post(path, json=body)
    with ThreadPoolExecutor(2) as pool:
        writer, contender = pool.submit(change), pool.submit(submit)
        try:
            assert contender_started.wait(10)
            with pytest.raises(TimeoutError):
                contender.result(timeout=0.2)
        finally:
            release.set()
        writer.result(timeout=10)
        result = contender.result(timeout=10)
    assert result.status_code == 409, result.text
