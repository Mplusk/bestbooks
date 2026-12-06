"""Versioned encryption for provider credentials, including pre-keyring rows."""

import base64
import json
import os
import re
import secrets
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def keyring():
    file = os.getenv("BOOKFACTORY_KEYRING_FILE")
    value = Path(file).read_text(encoding="utf-8") if file else os.getenv("BOOKFACTORY_KEYRING")
    keys = {"legacy": os.environ["APP_SECRET"]}
    active = "legacy"
    if value:
        try:
            config = json.loads(value)
            active = config["active"]
            configured = config["keys"]
            if (
                not isinstance(configured, dict)
                or active not in configured
                or "legacy" in configured
            ):
                raise ValueError()
            for name in configured:
                if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", name):
                    raise ValueError()
            keys.update(configured)
        except (TypeError, ValueError, KeyError) as error:
            raise RuntimeError("Некорректная конфигурация ключей шифрования") from error
    return active, keys


def encryption_key(keys, version):
    if version not in keys:
        raise RuntimeError("Требуется предыдущая версия ключа шифрования")
    try:
        raw = base64.b64decode(keys[version], altchars=b"-_", validate=True)
        if len(raw) != 32:
            raise ValueError()
        return AESGCM(raw)
    except (ValueError, TypeError) as error:
        raise RuntimeError("Некорректный ключ шифрования") from error


def aad(connection):
    return f"owner:{connection.provider}:{connection.id}:{connection.generation}".encode()


def encrypt(connection, secret, ring=None):
    version, keys = ring or keyring()
    nonce = secrets.token_bytes(12)
    suffix = base64.urlsafe_b64encode(secret[-4:].encode()).decode()
    header = f"bf1.{version}.{suffix}."
    sealed = encryption_key(keys, version).encrypt(
        nonce, secret.encode(), aad(connection) + header.encode()
    )
    return header + base64.urlsafe_b64encode(nonce + sealed).decode()


def decrypt(connection, ring=None):
    _, keys = ring or keyring()
    body = connection.secret
    header = ""
    version = "legacy"
    if body.startswith("bf1."):
        _, version, suffix, body = body.split(".", 3)
        header = f"bf1.{version}.{suffix}."
    raw = base64.urlsafe_b64decode(body)
    return (
        encryption_key(keys, version)
        .decrypt(raw[:12], raw[12:], aad(connection) + header.encode())
        .decode()
    )


def rewrap(db):
    from sqlalchemy import select
    from .providers import Connection, lock_model_configuration

    lock_model_configuration(db)
    ring = keyring()
    active, keys = ring
    encryption_key(keys, active)
    count = 0
    for connection in db.scalars(
        select(Connection)
        .where(Connection.managed.is_(False), Connection.secret != "")
        .order_by(Connection.id)
        .with_for_update()
    ):
        secret = decrypt(connection, ring)
        if not connection.secret.startswith(f"bf1.{active}."):
            connection.secret = encrypt(connection, secret, ring)
            count += 1
    return count


def key_hint(connection):
    if connection.secret and connection.secret.startswith("bf1."):
        encoded = connection.secret.split(".", 3)[2]
        return base64.urlsafe_b64decode(encoded).decode()[-4:]
    return None
