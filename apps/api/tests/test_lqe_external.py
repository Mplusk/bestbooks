import json
import os
import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import literature as lit, lqe_external as ext


def sample():
    return {
        "version": "fixture",
        "documents": [
            {
                "predicted_class": "mixed",
                "class_probabilities": {"human": 0.1, "mixed": 0.8, "ai": 0.1},
            }
        ],
    }


def test_adapter_contract_and_no_untrusted_error_echo():
    def respond(request):
        assert request.url == "https://api.gptzero.me/v2/predict/text"
        assert request.headers["x-api-key"] == "fixture-key"
        assert json.loads(request.content) == {"document": "Сцена"}
        return httpx.Response(200, json=sample())

    result = ext.detect("Сцена", "fixture-key", httpx.MockTransport(respond))
    assert result["raw"] == sample() and result["classification"] == "mixed"
    for status, payload in [
        (429, {}),
        (200, {}),
        (200, dict(sample(), debug="fixture-key")),
    ]:
        result = ext.detect(
            "Сцена",
            "fixture-key",
            httpx.MockTransport(lambda request: httpx.Response(status, json=payload)),
        )
        assert result["status"] == "INCONCLUSIVE" and "fixture-key" not in str(result)


def test_consent_bound_to_revision(isolated_engine, monkeypatch):
    monkeypatch.delenv("GPTZERO_API_KEY", raising=False)
    with Session(isolated_engine) as db:
        p = lit.create_project(lit.ProjectCreate(title="Проект"), db)["id"]
        b = lit.create_book(p, lit.BookCreate(title="Книга"), db)["id"]
        lit.create_scene(p, b, lit.SceneCreate(title="Начало", text="Снег."), db)
        consent = ext.Consent(
            send_to="GPTZero", fingerprint=ext.inspect(db, p, b)["fingerprint"]
        )
        with pytest.raises(HTTPException) as exc:
            ext.run(p, b, consent, db)
        assert exc.value.status_code == 409
        monkeypatch.setenv("GPTZERO_API_KEY", "fixture-key")
        monkeypatch.setattr(
            ext,
            "detect",
            lambda text, key: dict(
                status="COMPLETE", classification="mixed", raw=sample()
            ),
        )
        assert ext.run(p, b, consent, db)["current"]
        lit.create_scene(p, b, lit.SceneCreate(title="Утро", text="Свет."), db)
        assert not ext.inspect(db, p, b)["current"]
        with pytest.raises(HTTPException) as exc:
            ext.run(p, b, consent, db)
        assert exc.value.status_code == 409
