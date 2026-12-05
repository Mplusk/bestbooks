"""Migration 0055 must keep existing disclosure records and imported history separate."""

import importlib.util
import os
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import main  # noqa: F401,E402 — register the complete application schema
from bookfactory.anchor_disclosure import DisclosureTask
from bookfactory.anchor_disclosure_archive import AnchorDisclosureArchive
from bookfactory.anchor_disclosure_continuation import Continuation
from bookfactory.anchor_local_certificate import LocalCertificate
from bookfactory.db import Base  # noqa: E402

MIGRATION_PATH = (
    Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0055_drop_anchor_disclosure.py"
)
SOURCE_TABLES = tuple(
    model.__table__ for model in (DisclosureTask, Continuation, LocalCertificate)
)


def load_migration():
    spec = importlib.util.spec_from_file_location("migration_0055", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(params=["sqlite", "postgresql"])
def migration_database(request, tmp_path):
    if request.param == "sqlite":
        engine = sa.create_engine(f"sqlite:///{tmp_path / 'migration.db'}")

        @sa.event.listens_for(engine, "connect")
        def enable_foreign_keys(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        try:
            yield engine, "main"
        finally:
            engine.dispose()
        return

    address = os.getenv("BOOKFACTORY_TEST_POSTGRES")
    if not address:
        pytest.skip("Требуется отдельная тестовая PostgreSQL")
    admin = sa.create_engine(address)
    schema = "bf_mig_" + uuid4().hex
    with admin.begin() as db:
        db.execute(sa.schema.CreateSchema(schema))
    engine = sa.create_engine(
        address, connect_args={"options": "-csearch_path=" + schema + ",public"}
    )
    try:
        yield engine, schema
    finally:
        engine.dispose()
        with admin.begin() as db:
            db.execute(sa.schema.DropSchema(schema, cascade=True))
        admin.dispose()


def populate(conn):
    meta = Base.metadata

    def insert(table, **row):
        conn.execute(sa.insert(meta.tables[table]), [row])

    insert("literature_projects", id="p1", title="Проект")
    insert("literature_books", id="b1", project_id="p1", title="Книга")
    insert("literature_scenes", id="s1", project_id="p1", book_id="b1", title="Сцена")
    insert("literature_revisions", id="r1", scene_id="s1", text="Тим открыл окно.", sha256="a" * 64)
    insert("literature_facts", id="f1", project_id="p1", subject="Тим", predicate="decorative_detail",
           value="Тайна будущей сцены")
    insert("literature_branches", id="br1", project_id="p1", title="main")
    insert("literature_validations", id="v1", project_id="p1", scene_id="s1", revision_id="r1",
           status="PASS", coverage={}, issues=[])
    insert("literature_canon_commits", id="cc1", project_id="p1", branch_id="br1", scene_id="s1",
           revision_id="r1", validation_id="v1", snapshot={}, fact_ids=["f1"])
    insert("world_assertion_time_anchors", id="a1", project_id="p1", scene_id="s1", revision_id="r1",
           fact_id="f1", fingerprint="b" * 64, at=1000, calendar_id="gregorian", layer="reality",
           justification="Цитата в тексте")

    def task(task_id, key):
        return {
            "id": task_id, "project_id": "p1", "scene_id": "s1", "revision_id": "r1",
            "anchor_id": "a1", "request_key": key, "body_hash": "c" * 64, "status": "succeeded",
            "phase": "second", "snapshot": {"operator": "owner", "fields": ["value"],
                                            "payload": {"supporting_quotes": ["Тим открыл окно."]}},
            "snapshot_hash": "d" * 64,
            "first_result": {"output": {"status": "PASS"}, "provider": "openai"},
            "second_result": {"output": {"status": "PASS"}, "provider": "deepseek"},
            "error": None, "lease": 0, "fence": 1, "due": 0, "created_at": 1700000000,
        }

    conn.execute(sa.insert(DisclosureTask.__table__), [task("t1", "key-1"), task("t2", "key-2")])
    conn.execute(sa.insert(Continuation.__table__), [{
        "id": "cn1", "project_id": "p1", "source_task_id": "t1", "child_task_id": "t2",
        "request_key": "key-c", "output_limit": 16000, "operator": "owner",
        "source_snapshot_hash": "d" * 64, "first_result_hash": "e" * 64,
        "source_terminal_hash": "f" * 64, "created_at": 1700000001,
    }])
    conn.execute(sa.insert(LocalCertificate.__table__), [{
        "id": "lc1", "task_id": "t1", "project_id": "p1", "scene_id": "s1", "revision_id": "r1",
        "anchor_id": "a1", "source_canon_head_id": "cc1",
        "payload": {"status": "PASS", "quote": "Тим открыл окно."},
        "certificate_sha256": "0" * 64, "created_at": 1700000002,
    }])


def run_migration(engine, step):
    with engine.connect() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            step()
        conn.commit()


def archived(engine, schema):
    with engine.connect() as conn:
        archive = sa.Table(
            "anchor_disclosure_archive", sa.MetaData(), schema=schema, autoload_with=conn
        )
        return [dict(row) for row in conn.execute(sa.select(archive)).mappings()]


@pytest.fixture
def populated_history(migration_database):
    migration = load_migration()
    engine, schema = migration_database
    metadata = sa.MetaData()
    for table in Base.metadata.tables.values():
        if table.name != migration.ARCHIVE_TABLE:
            table.to_metadata(metadata)
    with engine.begin() as conn:
        metadata.create_all(conn, checkfirst=False)
        populate(conn)
    return engine, schema, migration


def source_rows(engine):
    with engine.connect() as conn:
        return {
            (table.name, row["id"]): dict(row)
            for table in SOURCE_TABLES
            for row in conn.execute(sa.select(table)).mappings()
        }


def test_upgrade_and_downgrade_preserve_existing_disclosure_records(populated_history):
    engine, schema, migration = populated_history
    original = source_rows(engine)
    assert len(original) == 4

    run_migration(engine, migration.upgrade)

    inspector = sa.inspect(engine)
    assert inspector.has_table(migration.ARCHIVE_TABLE, schema=schema)
    assert all(inspector.has_table(table.name, schema=schema) for table in SOURCE_TABLES)
    assert source_rows(engine) == original
    assert archived(engine, schema) == []

    run_migration(engine, migration.downgrade)

    inspector = sa.inspect(engine)
    assert not inspector.has_table(migration.ARCHIVE_TABLE, schema=schema)
    assert all(inspector.has_table(table.name, schema=schema) for table in SOURCE_TABLES)
    assert source_rows(engine) == original

    run_migration(engine, migration.upgrade)
    assert source_rows(engine) == original
    assert archived(engine, schema) == []


def test_imported_history_cannot_be_restored_into_worker_tables(populated_history):
    engine, schema, migration = populated_history
    run_migration(engine, migration.upgrade)
    source = source_rows(engine)
    with engine.begin() as conn:
        conn.execute(sa.insert(AnchorDisclosureArchive.__table__), [{
            "source_table": DisclosureTask.__tablename__,
            "payload": source[(DisclosureTask.__tablename__, "t1")],
            "archived_at": 1700000003,
            "imported": True,
        }])
    original = archived(engine, schema)
    assert len(original) == 1

    with pytest.raises(RuntimeError, match="archived anchor disclosure history"):
        run_migration(engine, migration.downgrade)

    inspector = sa.inspect(engine)
    assert inspector.has_table(migration.ARCHIVE_TABLE, schema=schema)
    assert all(inspector.has_table(table.name, schema=schema) for table in SOURCE_TABLES)
    assert source_rows(engine) == source
    assert archived(engine, schema) == original
