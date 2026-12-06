"""Fixture-based checks of extraction reuse provenance; no external provider is called."""

import copy
import hashlib
import json
import os
from types import SimpleNamespace

import pytest
from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import jobs, literature


@pytest.mark.parametrize("status", ["queued", "running", "paused_provider", "paused_user", "unknown_remote_outcome", "cancelled"])
@pytest.mark.parametrize("pinned", [True, False])
def test_reuse_rejects_resumable_or_uncertain_source_before_routing(status, pinned):
    source = SimpleNamespace(status=status, steps=[])
    class SourceOnlyDB:
        def scalar(self, query):
            return source
    data = jobs.TaskInput(project_id="p", scene_id="s", kind="review", reuse_extraction_run_id="old",
                          reuse_expected_revision_id="r" if pinned else None)
    with pytest.raises(jobs.IncompatibleExtraction):
        jobs.start(SourceOnlyDB(), data)


def test_reuse_source_with_prior_unknown_outcome_is_rejected():
    for status in ("succeeded", "paused_review"):
        assert not jobs.reusable_source_status(SimpleNamespace(
            status=status, steps=[{"error": "unknown_remote_outcome"}]))
        assert jobs.reusable_source_status(SimpleNamespace(status=status, steps=[{"status": "succeeded"}]))


def test_reuse_extractor_needs_confirmed_provider_and_frozen_identity():
    binding = {"provider": "gigachat", "model": "GigaChat-3-Ultra"}
    source = SimpleNamespace(routing={"bindings": {"extractor": binding}})
    step = {"role": "extractor", "status": "succeeded", "provider": "gigachat",
            "model": "GigaChat-3-Ultra", "actual_model": "GigaChat-3-Ultra:32.9.16.9",
            "transport": "provider"}
    assert not jobs.reusable_extractor_identity(source, step)
    binding["resolved_model"] = "GigaChat-3-Ultra:32.9.16.9"
    assert jobs.reusable_extractor_identity(source, step)
    for changed in ({"transport": "test"}, {"transport": None}, {"actual_model": "unrelated"}):
        assert not jobs.reusable_extractor_identity(source, step | changed)
    binding.pop("resolved_model")
    assert jobs.reusable_extractor_identity(source, step | {"actual_model": "GigaChat-3-Ultra"})


@pytest.mark.parametrize(
    "tamper",
    [
        "source_manifest_hash", "payload_hash", "quote_hash", "quote",
        "source_project", "source_scene", "source_revision", "provider", "model",
        "schema", "prompt", "fact_project", "fact_revision", "fallback", "evidence_ids",
        "changed_extractor_instruction", "changed_extractor_template", "changed_extractor_schema",
        "changed_limits", "changed_credentials", "changed_fallback_binding", "story_event_reuse",
    ],
)
def test_reuse_rejects_altered_provenance(isolated_engine, tamper):
    with Session(isolated_engine) as db:
        project = literature.create_project(literature.ProjectCreate(title="Серия"), db)["id"]
        book = literature.create_book(project, literature.BookCreate(title="Книга"), db)["id"]
        scene = literature.create_scene(
            project, book, literature.SceneCreate(title="Сцена", text="Тим взял письмо."), db
        )
        extracted = literature.save_ai_extractions(db, project, scene["id"], scene["revision_id"], [{
            "subject": "Тим", "predicate": "holder", "value": "письмо",
            "quote": "Тим взял письмо.", "modality": "narrated_observation",
            "holder": None, "basis_event_id": None,
        }])
        db.flush()
        fact = db.get(literature.Fact, extracted["ids"][0])
        source = {"project_id": project, "scene_id": scene["id"],
                  "scene_revision_id": scene["revision_id"], "text": scene["text"]}
        schema = jobs.strict_schema(jobs.Extraction)
        # This fixture represents a persisted run made before quote selectors.
        del schema["$defs"]["Assertion"]["properties"]["source_quote_id"]
        schema["$defs"]["Assertion"]["required"].remove("source_quote_id")
        routing = {"bindings": {"extractor": {"provider": "openai", "model": "m"}},
                   "configuration": {"output_schemas": {"Extraction": schema}}}
        prompt = jobs.EDITORIAL_INSTRUCTION + jobs.PROMPTS["extractor"] + "\n"
        data = {k: getattr(fact, k) for k in (
            "subject", "predicate", "value", "quote", "modality", "holder", "basis_event_id")}
        step = {"role": "extractor", "status": "succeeded", "extractor_input_version": 1,
                "provider": "openai", "model": "m", "fallback_index": None,
                "target_revision_id": scene["revision_id"],
                "source_manifest_hash": literature.manifest_hash(source),
                "source_hash": hashlib.sha256(jobs.extractor_payload(source, "").encode()).hexdigest(),
                "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
                "schema_sha256": hashlib.sha256(json.dumps(schema, sort_keys=True).encode()).hexdigest(),
                "output": {"facts": [data]}, "extraction": extracted}
        original = SimpleNamespace(id="old", project_id=project, scene_id=scene["id"], kind="review",
                                   source=source, instructions="", routing=routing, steps=[step])
        current = copy.deepcopy(original)
        current.id = "new"
        assert jobs.reusable_extraction(db, original, current) == step
        if tamper in {"source_manifest_hash", "payload_hash", "schema", "prompt"}:
            field = {"payload_hash": "source_hash", "schema": "schema_sha256",
                     "prompt": "prompt_sha256"}.get(tamper, tamper)
            step[field] = "fake"
        elif tamper == "quote_hash":
            fact.quote_sha256 = "fake"
        elif tamper == "quote":
            step["output"]["facts"][0]["quote"] = "подмена"
        elif tamper == "source_project":
            current.project_id = "another"
        elif tamper == "source_scene":
            current.scene_id = "another"
        elif tamper == "source_revision":
            current.source["scene_revision_id"] = "another"
        elif tamper == "provider":
            step["provider"] = "another"
        elif tamper == "model":
            step["model"] = "another"
        elif tamper == "fact_project":
            fact.project_id = "another"
        elif tamper == "fact_revision":
            fact.source_revision_id = "another"
        elif tamper == "fallback":
            step["fallback_index"] = 0
        elif tamper == "evidence_ids":
            step["extraction"]["ids"] = []
        elif tamper == "changed_extractor_instruction":
            current.routing["configuration"]["prompts"] = {"values": {"extractor": "другая инструкция"}}
        elif tamper == "changed_extractor_template":
            current.routing["configuration"]["prompts"] = {"base_templates": {"extractor": "другой шаблон"}}
        elif tamper == "changed_extractor_schema":
            current.routing["configuration"]["output_schemas"] = {"Extraction": {"type": "object"}}
        elif tamper == "changed_limits":
            current.routing["configuration"]["limits"] = {"values": {"review_output": 1024}}
        elif tamper == "changed_credentials":
            current.routing["bindings"]["extractor"]["credential_generation"] = 2
        elif tamper == "changed_fallback_binding":
            current.routing["bindings"]["extractor"]["fallbacks"] = [{"model": "other"}]
        elif tamper == "story_event_reuse":
            step["output"]["facts"][0]["predicate"] = "story_event"
            fact.predicate = "story_event"
        # Tampering is in-memory only; the database foreign keys remain intact.
        with db.no_autoflush:
            assert jobs.reusable_extraction(db, original, current) is None
