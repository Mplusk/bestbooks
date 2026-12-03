"""Rotate encryption keys without invalidating a provider connection or historic backups."""

import base64
import json
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import pytest
from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import provider_keys
from bookfactory.providers import Connection


def random_key():
    return base64.urlsafe_b64encode(os.urandom(32)).decode()


def test_original_rows_rotate_and_rollback_as_a_unit(isolated_engine, monkeypatch):
    legacy, new = random_key(), random_key()
    monkeypatch.setenv("APP_SECRET", legacy)
    monkeypatch.delenv("BOOKFACTORY_KEYRING_FILE", raising=False)
    monkeypatch.setenv(
        "BOOKFACTORY_KEYRING", json.dumps({"active": "second", "keys": {"second": new}})
    )
    with Session(isolated_engine) as db, db.begin():
        c = Connection(id="a", name="Test", provider="openai", generation=5)
        nonce = os.urandom(12)
        original = AESGCM(base64.urlsafe_b64decode(legacy)).encrypt(
            nonce, b"test-only-1234", provider_keys.aad(c)
        )
        c.secret = base64.urlsafe_b64encode(nonce + original).decode()
        db.add(c)
        db.add(Connection(id="z", name="Broken", provider="gemini", generation=2, secret=c.secret))
    with pytest.raises(InvalidTag), Session(isolated_engine) as db, db.begin():
        provider_keys.rewrap(db)
    with Session(isolated_engine) as db, db.begin():
        c = db.get(Connection, "a")
        assert not c.secret.startswith("bf1.") and provider_keys.decrypt(c) == "test-only-1234"
        db.get(Connection, "z").secret = ""
        db.flush()
        assert provider_keys.rewrap(db) == 1
    with Session(isolated_engine) as db, db.begin():
        c = db.get(Connection, "a")
        assert c.generation == 5 and provider_keys.key_hint(c) == "1234"
        assert provider_keys.decrypt(c) == "test-only-1234"
        assert provider_keys.rewrap(db) == 0
        c.generation += 1
        with pytest.raises(InvalidTag):
            provider_keys.decrypt(c)
