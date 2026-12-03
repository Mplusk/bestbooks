import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
import pytest
from fastapi import HTTPException
from bookfactory.model_compatibility import compatibility
from bookfactory.providers import Catalog, Connection, require_operation


def test_metadata_excludes_only_explicitly_incompatible_operations():
    embedding = compatibility("gemini", ["embedContent", "countTokens"], {})
    assert embedding["generation"]["state"] == "unsupported"
    assert embedding["embeddings"]["state"] == "unknown"
    image = compatibility("gemini", ["predict"], {})
    assert image["generation"]["state"] == "unsupported"
    media = compatibility("gemini", ["generateContent"], {"supported_output_types": ["IMAGE"]})
    assert media["generation"]["state"] == "unsupported"
    audio = compatibility("gemini", ["generateContent"], {"output_modalities": ["AUDIO"]})
    assert audio["generation"]["state"] == "unsupported"
    assert (
        compatibility("gemini", ["generateContent"], {"supported_output_types": ["TEXT", "IMAGE"]})[
            "generation"
        ]["state"]
        == "unknown"
    )
    assert compatibility("gemini", [], {})["generation"]["state"] == "unknown"
    # The OpenAI Models endpoint currently does not publish capabilities; a name
    # alone is not enough to disqualify a new or multimodal model.
    assert (
        compatibility("openai", [], {"id": "an-unknown-model"})["generation"]["state"] == "unknown"
    )


def test_unknown_requires_current_probe_but_known_incompatibility_is_blocked():
    conn = Connection(id="c", provider="gemini", name="x", generation=2, enabled=True)
    model = Catalog(connection_id="c", model="m", raw={}, methods=[], probes={}, name="x")
    with pytest.raises(HTTPException):
        require_operation(conn, model, "generateContent", "writer")
    model.probes = {"generateContent/stream": {"result": "supported", "generation": 2}}
    require_operation(conn, model, "generateContent", "writer")
    model.methods = ["embedContent"]
    with pytest.raises(HTTPException):
        require_operation(conn, model, "generateContent", "writer")
