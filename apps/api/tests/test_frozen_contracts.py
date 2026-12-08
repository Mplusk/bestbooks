"""Frozen instructions, structured responses and conservative context preflight."""

import copy
import hashlib
import json
import os
from types import SimpleNamespace
import pytest
from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import jobs, settings
from bookfactory.adapters import ProviderError, Result


class Transport:
    def __init__(self, count, text):
        self.count = count
        self.text = text
        self.requests = []

    def count_tokens(self, model, material):
        return self.count

    def generate(self, model, family, instruction, payload, limit, schema, stream=False):
        self.requests.append((model, instruction, schema))
        return Result(self.text, model, "fixture")

    def close(self):
        pass


def test_extractor_instruction_preserves_unclassified_assertions():
    from bookfactory.formal_predicates import FORMAL_PREDICATES

    instruction = jobs.PROMPTS["extractor"]
    assert all(predicate in instruction for predicate in FORMAL_PREDICATES)
    assert "predicate unclassified" in instruction
    assert "Не скрывай значимые утверждения" in instruction


def test_style_reviewer_receives_counted_scene_words_only(isolated_engine, monkeypatch):
    from bookfactory import literature

    with Session(isolated_engine) as db:
        project = literature.create_project(literature.ProjectCreate(title="Книга"), db)["id"]
        book = literature.create_book(project, literature.BookCreate(title="История"), db)["id"]
        scene = literature.create_scene(
            project,
            book,
            literature.SceneCreate(title="Сцена", text="— Привет, кот-почтальон!\n... 42 —"),
            db,
        )["id"]
        source = jobs.scene_context(db, project, scene)
    assert source["style_scene_word_count"] == 3

    class CapturingTransport(Transport):
        def generate(self, model, family, instruction, payload, limit, schema, stream=False):
            self.payload = json.loads(payload)
            return super().generate(model, family, instruction, payload, limit, schema, stream)

    configuration = {}
    for role, response in (("style_reviewer", '{"findings":[],"summary":"ok"}'), ("writer", "Текст")):
        transport = CapturingTransport(5, response)
        monkeypatch.setattr(jobs, "adapter", lambda _: transport)
        jobs.call(
            {"family": "responses", "model": role, "input_limit": 10000},
            SimpleNamespace(provider="openai"), role, source, "", [], configuration,
        )
        assert "style_scene_word_count" not in transport.payload["источники"]
        if role == "style_reviewer":
            assert transport.payload["объём_сцены"]["количество"] == 3
            assert "отдельно стоящее тире не считается" in transport.payload["объём_сцены"]["метод"]
        else:
            assert "объём_сцены" not in transport.payload
    assert "без изменений и сокращений" in jobs.PROMPTS["style_reviewer"]


def invoke(role, transport, configuration, monkeypatch, input_limit=10000):
    monkeypatch.setattr(jobs, "adapter", lambda _: transport)
    return jobs.call(
        {"family": "responses", "model": role, "input_limit": input_limit},
        SimpleNamespace(provider="openai"),
        role,
        {"text": "Рукопись"},
        "",
        [],
        configuration,
    )


def test_durable_prompt_version_and_schema_are_used_after_settings_change(
    isolated_engine, monkeypatch
):
    with Session(isolated_engine) as db:
        settings.set_prompt(
            settings.PromptBody(role="extractor", instruction="Первое указание"), db
        )
        frozen = settings.snapshot(db)
        settings.set_prompt(
            settings.PromptBody(role="extractor", instruction="Следующее указание"), db
        )
    monkeypatch.setitem(jobs.PROMPTS, "extractor", "Новая версия базового шаблона")
    original_template = frozen["prompts"]["base_templates"]["extractor"]
    original_schema = copy.deepcopy(frozen['output_schemas']['Extraction'])
    transport = Transport(85, '{"facts":[]}')
    record = invoke("extractor", transport, frozen, monkeypatch)
    model, instruction, schema = transport.requests[0]
    assert original_template in instruction and instruction.endswith("Первое указание")
    assert frozen['output_schemas']['Extraction'] == original_schema
    original_schema['$defs']['Assertion']['properties']['basis_event_id'] = {'type':'null'}
    assert schema == original_schema
    assert record["prompt_version"] == frozen["prompts"]["version"]
    assert record["prompt_sha256"] == hashlib.sha256(instruction.encode()).hexdigest()
    assert record['schema_sha256'] == hashlib.sha256(json.dumps(original_schema, sort_keys=True).encode()).hexdigest()
    assert record['output'] == {'facts': []}


def test_new_extractor_guidance_keeps_legacy_wire_and_schema(isolated_engine, monkeypatch):
    from bookfactory.extraction_guidance import OUTPUT_GUIDANCE

    with Session(isolated_engine) as db:
        configuration = settings.snapshot(db)
    legacy = copy.deepcopy(configuration)
    legacy["prompts"]["base_version"] = 1
    legacy["prompts"]["base_templates"]["extractor"] = jobs.PROMPTS["extractor"]

    captured = []
    for snapshot in (legacy, configuration):
        transport = Transport(20, '{"facts":[]}')
        record = invoke("extractor", transport, snapshot, monkeypatch)
        _, instruction, schema = transport.requests[0]
        captured.append((instruction, schema, record["source_hash"]))
        assert record["transport"] == "test"
    old_instruction, old_schema, old_payload_hash = captured[0]
    instruction, schema, payload_hash = captured[1]
    assert instruction.replace(OUTPUT_GUIDANCE, "") == old_instruction
    assert OUTPUT_GUIDANCE in instruction and OUTPUT_GUIDANCE not in old_instruction
    assert schema == old_schema and payload_hash == old_payload_hash
    quote = schema["$defs"]["Assertion"]["properties"]["quote"]
    assert quote["type"] == "string"


def test_model_counts_and_malformed_structured_output(monkeypatch):
    writer = Transport(8, "Написанная сцена")
    assert invoke("writer", writer, {}, monkeypatch, input_limit=100)["token_count"] == 8
    reviewer = Transport(98, "ignored")
    with pytest.raises(ProviderError, match="context_overflow_required"):
        invoke("style_reviewer", reviewer, {}, monkeypatch, input_limit=100)
    assert reviewer.requests == []
    for malformed in ('{"findings":', '{"unexpected":42}', '{"findings":[{}],"summary":"ok"}'):
        reviewer = Transport(10, malformed)
        with pytest.raises(ProviderError, match="invalid_structured_output"):
            invoke("style_reviewer", reviewer, {}, monkeypatch, input_limit=100)
        assert len(reviewer.requests) == 1
