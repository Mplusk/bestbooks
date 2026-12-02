"""Use real isolated PostgreSQL schemas in CI and enforce SQLite foreign keys locally."""

import os
from uuid import uuid4
import pytest
import sqlalchemy as sa
from sqlalchemy import event


@pytest.fixture
def isolated_engine(tmp_path):
    from bookfactory import main  # noqa: F401 - register application models
    from bookfactory.db import Base

    address = os.getenv("BOOKFACTORY_TEST_POSTGRES")
    if not address:
        engine = sa.create_engine(
            f"sqlite:///{tmp_path / 'workspace.db'}", connect_args={"check_same_thread": False}
        )

        @event.listens_for(engine, "connect")
        def foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        try:
            Base.metadata.create_all(engine)
            yield engine
        finally:
            engine.dispose()
        return
    admin = sa.create_engine(address)
    schema = "bf_domain_" + uuid4().hex
    with admin.begin() as conn:
        conn.execute(sa.schema.CreateSchema(schema))
    engine = sa.create_engine(
        address, connect_args={"options": "-csearch_path=" + schema + ",public"}
    )
    try:
        Base.metadata.create_all(engine, checkfirst=False)
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(sa.schema.DropSchema(schema, cascade=True))
        admin.dispose()
