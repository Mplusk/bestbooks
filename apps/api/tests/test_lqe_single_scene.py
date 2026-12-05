"""One-scene chapter review with synthetic provider responses only."""
import copy
import json
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")

from bookfactory import chapter_audits, literature, lqe_chapters, lqe_segments
from test_lqe_chapters import client, setup  # noqa: F401


REASON = "Проверяемая глава содержит одну сцену, поэтому переходов между соседними сценами нет."


def placeholder(revision):
    return {"left_revision_id": revision, "right_revision_id": revision,
            "left_quote": "", "right_quote": "", "status": "INCOMPLETE", "reason": REASON}


@pytest.mark.parametrize("change", [
    {"status": "FAIL"},
    {"status": "PASS"},
    {"left_revision_id": "different"},
    {"right_revision_id": "different"},
    {"left_quote": "проблема"},
    {"right_quote": "проблема"},
    {"reason": "Переход не проверен, есть логическая ошибка."},
    {"reason": REASON + " Но начало главы противоречиво."},
])
def test_real_criticism_or_ambiguity_is_never_discarded(change):
    scenes = [{"revision_id": "revision"}]
    raw = {"findings": [], "transitions": [{**placeholder("revision"), **change}]}
    assert lqe_chapters.single_scene_output(scenes, raw) is raw
    with_finding = {"findings": [{"quote": "проблема"}], "transitions": [placeholder("revision")]}
    assert lqe_chapters.single_scene_output(scenes, with_finding) is with_finding
    assert lqe_chapters.single_scene_output(scenes * 2, raw) is raw


def test_schema_constraint_keeps_frozen_schema_and_multiple_scenes():
    schema = {"properties": {"transitions": {"type": "array", "items": {"type": "object"}}}}
    old = copy.deepcopy(schema)
    constrained = lqe_chapters.provider_schema(schema, 1)
    assert constrained["properties"]["transitions"]["maxItems"] == 0
    assert schema == old
    assert lqe_chapters.provider_schema(schema, 2) == old


def test_primary_and_verifier_keep_raw_placeholder_and_prior_digest(client, monkeypatch):  # noqa: F811
    _, path, first, second, raw, project, book = setup(client, monkeypatch)
    assert client.delete(path.removesuffix("/quality") + "/scenes/" + second["id"]).status_code == 200
    original = placeholder(first["revision_id"])
    calls = []

    class Transport:
        def count_tokens(self, *_): return 100
        def generate(self, model, family, system, payload, limit, schema):
            assert schema["properties"]["transitions"]["maxItems"] == 0
            assert len(json.loads(payload)["scenes"]) == 1
            calls.append(model)
            response = {**raw, "transitions": [original] if model == "m" else []}
            return SimpleNamespace(text=json.dumps(response), model="resolved-" + model,
                                   response_id="fixture")
        def close(self): pass

    monkeypatch.setattr(chapter_audits, "adapter", lambda _: Transport())
    run = client.post(path).json()["id"]
    with client.factory() as db:
        saved = db.get(chapter_audits.ChapterAudit, run)
        digest = saved.manifest_sha256
        assert "maxItems" not in saved.manifest["schema"]["properties"]["transitions"]
    chapter_audits.audit_chapter.run(run)
    chapter_audits.audit_chapter.run(run)
    latest = client.get(path).json()["reports"][0]
    assert latest["status"] == "PASS" and latest["admission_confirmed"]
    assert latest["report"]["output"]["transitions"] == [original]
    assert calls == ["m", "v"]
    with client.factory() as db:
        row = db.get(chapter_audits.ChapterAudit, run)
        assert row.manifest_sha256 == digest == literature.manifest_hash(row.manifest)
        assert lqe_chapters.ensure_current(db, row)
        assert not lqe_chapters.publication_blockers(db, project, book)


def test_segment_placeholder_is_normalized_only_in_followup_context():
    scene = {"revision_id": "revision", "source": {"text": "Рукопись"}, "title": "Сцена"}
    original = {"transitions": [placeholder("revision")], "findings": [],
                "coverage": [], "_actual_model": "one"}
    result = lqe_segments.excerpts(scene, original)
    assert result["review"]["transitions"] == []
    assert original["transitions"] == [placeholder("revision")]


def test_segmented_primary_and_verifier_keep_transition_evidence(client, monkeypatch):  # noqa: F811
    _, path, first, second, raw, _, _ = setup(client, monkeypatch)
    calls = []

    class Transport:
        def count_tokens(self, model, material):
            return (100000 if first["text"] in material and second["text"] in material
                    and "opening" not in material else 100)
        def generate(self, model, family, system, payload, limit, schema):
            scenes = json.loads(payload)["scenes"]
            out = copy.deepcopy(raw)
            calls.append((model, len(scenes)))
            if len(scenes) == 1:
                # The historical segment schema stays untouched.
                assert "maxItems" not in schema["properties"]["transitions"]
                out["transitions"] = [placeholder(scenes[0]["revision_id"])]
                for item in out["coverage"]:
                    item["quote"] = scenes[0]["text"]
            else:
                assert all(scene["review"]["transitions"] == [] for scene in scenes)
            return SimpleNamespace(text=json.dumps(out), model="resolved-" + model,
                                   response_id="fixture")
        def close(self): pass

    monkeypatch.setattr(chapter_audits, "adapter", lambda _: Transport())
    run = client.post(path).json()["id"]
    for _ in range(6):
        chapter_audits.audit_chapter.run(run)
    report = client.get(path).json()["reports"][0]
    assert report["status"] == "PASS" and report["admission_confirmed"], report
    assert calls == [("m", 1), ("m", 1), ("m", 2),
                     ("v", 1), ("v", 1), ("v", 2)]
    assert report["report"]["segments"][0]["output"]["transitions"] == [placeholder(first["revision_id"])]
