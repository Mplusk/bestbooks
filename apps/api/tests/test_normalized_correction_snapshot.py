"""Frozen correction and lineage evidence pin both forms; no provider calls."""

import copy
import hashlib
import json

import pytest
from fastapi import HTTPException

from test_correction_snapshot import input_data
from test_correction_snapshot_review import scenario
from bookfactory import correction_snapshot as snapshots, issue_lineage, literature
from bookfactory.correction_snapshot_review import verify
from bookfactory.corrected_span_coverage import build_effective_snapshot


@pytest.mark.parametrize("prefix", ["е\u0308ж ", "Ночь.\r\n"])
def test_v2_snapshot_and_derivative_pin_original_bytes(prefix):
    revision, source, extractor, decisions, omissions = input_data()
    revision.text = prefix + revision.text
    revision.sha256 = literature.digest(revision.text)
    for issue in omissions:
        issue["start_offset"] += len(prefix)
        issue["end_offset"] += len(prefix)
    decisions[0]["kind"] = "correct_assertion"
    decisions[0]["payload"] = {"corrections": [{"subject_entity_id": "fox", "predicate": "location",
        "value": "почта", "quote": "Лиса заметила конверт."}]}
    snapshot = snapshots.build("p", "s", "run", revision, source, extractor, decisions, omissions)
    assert snapshot["method"] == snapshots.NORMALIZED_METHOD
    assert snapshot["revision_raw_sha256"] == hashlib.sha256(revision.text.encode()).hexdigest()
    assert snapshots.revision_matches(json.loads(json.dumps(snapshot, ensure_ascii=False)), revision.text)
    without_omissions = copy.deepcopy(snapshot)
    without_omissions["omissions"] = []
    without_omissions["snapshot_hash"] = literature.manifest_hash({k: v for k, v in without_omissions.items() if k != "snapshot_hash"})
    derivative = build_effective_snapshot(without_omissions, revision)
    assert derivative["effective_facts"][-1]["predicate"] == "location"
    altered = revision.text.replace("\r\n", "\n").replace("е\u0308", "ё")
    assert literature.digest(altered) == revision.sha256 and altered != revision.text
    assert not snapshots.revision_matches(snapshot, altered)
    assert not snapshots.revision_matches({**snapshot, "method": snapshots.METHOD}, revision.text)
    downgraded = {k: v for k, v in snapshot.items() if k != "revision_raw_sha256"}
    downgraded.update(method=snapshots.METHOD, revision_sha256=hashlib.sha256(revision.text.encode()).hexdigest())
    downgraded["snapshot_hash"] = literature.manifest_hash({k: v for k, v in downgraded.items() if k != "snapshot_hash"})
    assert not snapshots.revision_matches(downgraded, revision.text)
    falsely_upgraded = {**snapshot, "revision_sha256": literature.digest(altered),
                        "revision_raw_sha256": hashlib.sha256(altered.encode()).hexdigest()}
    assert not snapshots.revision_matches(falsely_upgraded, altered)
    assert not snapshots.revision_matches({k: v for k, v in snapshot.items() if k != "revision_raw_sha256"}, revision.text)


def test_v2_two_reviewer_record_replays_but_tampered_bytes_fail():
    run, snapshot, revision = scenario()
    revision.text += "\r\nДомой."
    revision.sha256 = literature.digest(revision.text)
    snapshot["method"] = snapshots.NORMALIZED_METHOD
    snapshot["revision_sha256"] = literature.digest(revision.text)
    snapshot["revision_raw_sha256"] = hashlib.sha256(revision.text.encode()).hexdigest()
    snapshot["snapshot_hash"] = literature.manifest_hash({k: v for k, v in snapshot.items() if k != "snapshot_hash"})
    run.source["correction_snapshot"] = copy.deepcopy(snapshot)
    for step in run.steps:
        step["source_manifest_hash"] = literature.manifest_hash(run.source)
        step["output"]["snapshot_hash"] = snapshot["snapshot_hash"]
    assert verify(run, snapshot, revision, "a" * 64) == snapshot["snapshot_hash"]
    revision.sha256 = "0" * 64
    with pytest.raises(HTTPException):
        verify(run, snapshot, revision, "a" * 64)
    revision.sha256 = literature.digest(revision.text)
    revision.text = revision.text.replace("\r\n", "\n")
    with pytest.raises(HTTPException):
        verify(run, snapshot, revision, "a" * 64)


def test_mixed_legacy_and_dual_hash_lineage_roundtrip():
    from types import SimpleNamespace
    first = SimpleNamespace(id="r1", scene_id="s", text="Кот нашёл письмо.")
    first.sha256 = literature.digest(first.text)
    second = SimpleNamespace(id="r2", scene_id="s", text="Вчера.\r\nКот нашёл письмо.")
    second.sha256 = literature.digest(second.text)
    record = issue_lineage.open_omission("p", "s", first, 0, len(first.text))
    # Legacy ID is fixed by the v1 source payload and canonical JSON encoding.
    legacy = issue_lineage.open_omission("p", "s", first, 0, 16)
    assert legacy["id"] == "097b7867142c8ed57f9493ef0a13325018e12c157e54808faaf9eb21b6329438"
    old_root = copy.deepcopy(record["root"])
    start = second.text.index(first.text)
    record = issue_lineage.extend(record, "p", "s", {"r1": first}, second, start, start + len(first.text))
    restored = json.loads(json.dumps(record, ensure_ascii=False))
    assert restored["root"] == old_root and "revision_raw_sha256" not in old_root["source"]
    assert restored["links"][0]["source"]["revision_hash_method"] == "normalized-and-raw-v1"
    assert issue_lineage.verify(restored, "p", "s", {"r1": first, "r2": second}) == record["id"]
    second.text = second.text.replace("\r\n", "\n")
    with pytest.raises(ValueError):
        issue_lineage.verify(restored, "p", "s", {"r1": first, "r2": second})


def test_attempt_history_rejects_rehashed_source_not_matching_saved_revision(isolated_engine):
    from sqlalchemy.orm import Session
    from bookfactory import jobs
    from test_issue_registry import seed
    with Session(isolated_engine) as db:
        seed(db)
        original = db.get(literature.Revision, "r1")
        snap = {"method": snapshots.METHOD, "project_id": "p", "scene_id": "s", "revision_id": "r1",
                "revision_sha256": original.sha256}
        snap["snapshot_hash"] = literature.manifest_hash(snap)
        run = jobs.Run(id="history", project_id="p", scene_id="s", kind="correction_review",
                       body_hash="test", status="paused_review", source={"scene_revision_id": "r1",
                       "text": original.text, "correction_snapshot": snap}, routing={}, steps=[])
        db.add(run); db.commit()
        assert jobs.lock_snapshot_attempt_history(db, "p", "s", [run])[0].id == run.id
        forged_text = "Совершенно другая сцена."
        forged_snap = {**snap, "revision_sha256": literature.digest(forged_text)}
        forged_snap["snapshot_hash"] = literature.manifest_hash({k: v for k, v in forged_snap.items() if k != "snapshot_hash"})
        run.source = {"scene_revision_id": "r1", "text": forged_text, "correction_snapshot": forged_snap}
        db.flush()
        with pytest.raises(HTTPException):
            jobs.lock_snapshot_attempt_history(db, "p", "s", [run])


@pytest.mark.parametrize("prefix", ["е\u0308ж ", "Ночь.\r\n"])
def test_v2_typed_omission_archive_replays_as_read_only(tmp_path, prefix):
    import io
    import zipfile
    from sqlalchemy.orm import Session
    from bookfactory import archive_full, jobs, semantic
    from test_restore_original_ids import client_for, post_archive

    (source, source_engine), (target, target_engine) = [client_for(tmp_path / f"candidate-{n}.db") for n in range(2)]
    try:
        project = source.post("/api/v1/projects", json={"title": "Мир"}).json()["id"]
        base = f"/api/v1/projects/{project}"
        book = source.post(base + "/books", json={"title": "Книга"}).json()["id"]
        text = prefix + "Тим поставил чайник."
        scene = source.post(base + f"/books/{book}/scenes", json={"title": "Утро", "text": text}).json()
        quote = "поставил чайник"
        start = text.index(quote)
        issue = {"category": "EXTRACTION_OMISSION", "quote": quote, "start_offset": start,
                 "end_offset": start + len(quote), "quote_sha256": hashlib.sha256(quote.encode()).hexdigest(),
                 "reviewer_role": "continuity_reviewer", "description": "Пропуск", "suggestion": "Уточнить"}
        with Session(source_engine) as db:
            entity = semantic.Entity(id=literature.uid(), project_id=project, name="Тим", kind="character", description="", aliases=[])
            db.add(entity); db.flush()
            revision = db.get(literature.Revision, scene["revision_id"])
            context = jobs.scene_context(db, project, scene["id"])
            run = jobs.Run(id=literature.uid(), project_id=project, scene_id=scene["id"], kind="review", body_hash="synthetic", status="paused_review", source=context, routing={}, steps=[])
            db.add(run); db.flush()
            extractor = {"output": {"facts": []}, "source_manifest_hash": literature.manifest_hash(context),
                         "target_revision_id": revision.id, "extraction": {"ids": [], "rejected": []}}
            snap = snapshots.build(project, scene["id"], run.id, revision, literature.manifest_hash(context), extractor, [], [issue])
            assert snap["method"] == snapshots.NORMALIZED_METHOD
            coverage = {"source_manifest_hash": literature.manifest_hash(context), "extraction_snapshot_v1": snap}
            report = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene["id"], revision_id=revision.id, status="FAIL", issues=[issue], coverage=coverage)
            db.add(report); db.flush()
            run.steps = [extractor, {"role": "final_validate", "output": {"id": report.id, "coverage": coverage}}]
            entity_id, report_id = entity.id, report.id
            db.commit()
        url = base + f"/scenes/{scene['id']}/validations/{report_id}/omission-proposals"
        body = {"expected_revision_id": scene["revision_id"], "expected_snapshot_hash": snap["snapshot_hash"],
                "omission_hash": literature.manifest_hash(issue), "expected_version": 0,
                "subject_entity_id": entity_id, "predicate": "location", "value": "стол",
                "timing": {"at": "101", "calendar_id": "story", "layer": "reality",
                           "justification": "Утром", "quote": quote}}
        proposed = source.post(url, json=body)
        assert proposed.status_code == 201, proposed.text
        assert source.get(url).status_code == 200
        exported = source.get(base + "/archive-export?include_evidence=true")
        assert exported.status_code == 200, exported.text
        with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
            parts = {name: archive.read(name) for name in archive.namelist()}
        data = json.loads(parts["project.json"])
        next(rev for rev in data["revisions"] if rev["id"] == scene["revision_id"])["sha256"] = "0" * 64
        parts["project.json"] = json.dumps(data, ensure_ascii=False).encode()
        manifest = json.loads(parts["manifest.json"])
        manifest["sha256"] = hashlib.sha256(parts["project.json"]).hexdigest()
        manifest["content_sha256"] = archive_full.content_hash(archive_full.Archive.model_validate(data))
        parts["manifest.json"] = json.dumps(manifest).encode()
        malformed = io.BytesIO()
        with zipfile.ZipFile(malformed, "w") as archive:
            for name, raw in parts.items():
                archive.writestr(name, raw)
        assert post_archive(target, malformed.getvalue()).status_code == 422
        restored = post_archive(target, exported.content)
        assert restored.status_code == 201, restored.text
        history = target.get(base + f"/scenes/{scene['id']}/omission-proposal-history")
        assert history.status_code == 200 and history.json()["items"][0]["read_only"] is True
        assert history.json()["items"][0]["original"]["snapshot"]["method"] == snapshots.NORMALIZED_METHOD
        assert target.get(base + "/archive-export?include_evidence=true").status_code == 200
    finally:
        source.close(); target.close()
        source_engine.dispose(); target_engine.dispose()
