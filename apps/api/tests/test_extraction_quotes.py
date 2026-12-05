"""Synthetic evidence only. No provider calls."""
import copy
import os
from types import SimpleNamespace

import pytest

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import jobs
from bookfactory.adapters import Result
from bookfactory.extraction_quotes import METHOD, fragments, resolve, verify, verify_input


def test_selection_uses_literal_source_and_retains_raw_model_reply():
    text = "Лиса нашла ключ. Он лежал под столом!"
    raw = {"facts": [{"subject": "Ключ", "predicate": "location", "value": "под столом",
                      "quote": "Ключ лежал под столом.", "source_quote_id": "s2"}]}
    before = copy.deepcopy(raw)
    effective = resolve(text, raw)
    assert raw == before
    assert effective["facts"][0]["quote"] == "Он лежал под столом!"
    record = {"extractor_input_version": 2, "quote_selection_method": METHOD,
              "provider_output": raw, "output": effective}
    assert verify(text, record)
    assert not verify(text, {**record, "output": raw})
    assert not verify("Лиса нашла ключ. Он лежал на столе!", record)
    assert not verify(text, {**record, "provider_output": None})
    assert not verify(text, {"extractor_input_version": 2, "output": effective})
    assert verify(text, {"extractor_input_version": 1, "output": effective})


def test_invalid_or_ambiguous_selector_never_guesses():
    raw = {"facts": [{"quote": "утро", "source_quote_id": "s1"}]}
    with pytest.raises(ValueError):
        resolve("Утро. Утро.", raw)
    with pytest.raises(ValueError):
        resolve("Утро.", {"facts": [{"quote": "утро", "source_quote_id": "s9"}]})
    assert fragments("а" * 12001) == []
    with pytest.raises(ValueError):
        resolve("а" * 12001, raw)
    unchanged = {"facts": [{"quote": "Отсутствует.", "source_quote_id": None}]}
    assert resolve("Утро.", unchanged)["facts"][0]["quote"] == "Отсутствует."


def test_occurrence_updates_only_value_identical_to_original_quote():
    text = "Лиса помахала!"
    raw = {"facts": [{"predicate": "scene_occurrence", "value": "Лиса помахала.",
                      "quote": "Лиса помахала.", "source_quote_id": "s1"}]}
    selected = resolve(text, raw)["facts"][0]
    assert selected["quote"] == selected["value"] == text
    raw["facts"][0]["value"] = "Лиса сказала привет"
    selected = resolve(text, raw)["facts"][0]
    assert selected["quote"] == text
    assert selected["value"] == "Лиса сказала привет"


def test_model_call_sends_fragments_and_keeps_raw_response(monkeypatch):
    class Transport:
        def count_tokens(self, *_): return 1
        def generate(self, model, family, instruction, payload, output, schema, stream=False):
            import json
            self.payload = json.loads(payload)
            item = {"subject": "Ключ", "predicate": "location", "value": "под столом",
                    "quote": "Ключ лежал под столом.", "modality": "narrated_observation",
                    "holder": None, "basis_event_id": None, "source_quote_id": "s2"}
            return Result(json.dumps({"facts": [item]}, ensure_ascii=False), model, "fixture")
        def close(self): pass
    transport = Transport()
    monkeypatch.setattr(jobs, "adapter", lambda _: transport)
    record = jobs.call({"family": "responses", "model": "fixture", "input_limit": 10000},
                       SimpleNamespace(provider="openai"), "extractor",
                       {"text": "Лиса нашла ключ. Он лежал под столом!"}, "", [], {})
    assert transport.payload["исходные_цитаты"][1]["id"] == "s2"
    assert record["provider_output"]["facts"][0]["quote"] == "Ключ лежал под столом."
    assert record["output"]["facts"][0]["quote"] == "Он лежал под столом!"
    assert verify("Лиса нашла ключ. Он лежал под столом!", record)
    record["target_revision_id"] = "r"
    run = SimpleNamespace(source={"text": "Лиса нашла ключ. Он лежал под столом!"},
                          instructions="", routing={"configuration": {}})
    assert verify_input(run, record)
    assert not verify_input(SimpleNamespace(source={"text": "Лиса нашла ключ."},
                           instructions="", routing={"configuration": {}}), record)
    assert record["transport"] == "test"


def test_legacy_schema_rejects_unadvertised_selector(monkeypatch):
    class Transport:
        def count_tokens(self, *_): return 1
        def generate(self, model, family, instruction, payload, output, schema, stream=False):
            import json
            return Result(json.dumps({"facts": [{"subject": "Лиса", "predicate": "status", "value": "спит",
                "quote": "Лиса спит.", "modality": "narrated_observation",
                "holder": None, "basis_event_id": None, "source_quote_id": "s1"}]}), model, "fixture")
        def close(self): pass
    monkeypatch.setattr(jobs, "adapter", lambda _: Transport())
    old_schema = jobs.strict_schema(jobs.Extraction)
    del old_schema["$defs"]["Assertion"]["properties"]["source_quote_id"]
    old_schema["$defs"]["Assertion"]["required"].remove("source_quote_id")
    configuration = {"output_schemas": {"Extraction": old_schema}}
    with pytest.raises(jobs.ProviderError, match="invalid_source_quote_selector"):
        jobs.call({"family": "responses", "model": "fixture", "input_limit": 10000},
                  SimpleNamespace(provider="openai"), "extractor",
                  {"text": "Лиса спит."}, "", [], configuration)
