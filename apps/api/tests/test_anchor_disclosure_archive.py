"""Migration 0055 must preserve anchor_disclosure history on a populated PostgreSQL.

Creates the pre-migration schema, fills the deprecated tables with rows, runs
the real upgrade/downgrade functions through Alembic's operations context and
verifies that history survives archiving and restoration. No external transport
or model is called by this test.
"""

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
from bookfactory.db import Base  # noqa: E402

MIGRATION_PATH = (
    Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0055_drop_anchor_disclosure.py"
)
SOURCE_TABLES = (
    "anchor_disclosure_tasks",
    "anchor_disclosure_continuations",
    "anchor_disclosure_local_certificates",
)


def load_migration():
    spec = importlib.util.spec_from_file_location("migration_0055", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def postgres():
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
        yield engine
    finally:
        engine.dispose()
        with admin.begin() as db:
            db.execute(sa.schema.DropSchema(schema, cascade=True))
        admin.dispose()


def populate(conn, migration):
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

    conn.execute(sa.insert(migration.tasks), [task("t1", "key-1"), task("t2", "key-2")])
    conn.execute(sa.insert(migration.continuations), [{
        "id": "cn1", "project_id": "p1", "source_task_id": "t1", "child_task_id": "t2",
        "request_key": "key-c", "output_limit": 16000, "operator": "owner",
        "source_snapshot_hash": "d" * 64, "first_result_hash": "e" * 64,
        "source_terminal_hash": "f" * 64, "created_at": 1700000001,
    }])
    conn.execute(sa.insert(migration.certificates), [{
        "id": "lc1", "task_id": "t1", "project_id": "p1", "scene_id": "s1", "revision_id": "r1",
        "anchor_id": "a1", "source_canon_head_id": "cc1",
        "payload": {"status": "PASS", "quote": "Тим открыл окно."},
        "certificate_sha256": "0" * 64, "created_at": 1700000002,
    }])


def run_migration(engine, migration, step):
    with engine.connect() as conn:
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            step()
        conn.commit()


def archived(engine):
    with engine.connect() as conn:
        rows = conn.execute(sa.text(
            "SELECT source_table, payload FROM anchor_disclosure_archive ORDER BY seq"
        )).mappings()
        return [(row["source_table"], row["payload"]) for row in rows]


def test_history_survives_archiving_and_restoration(postgres):
    migration = load_migration()
    engine = postgres
    with engine.begin() as conn:
        for table in migration.RESTORE_ORDER:
            table.to_metadata(Base.metadata)
        Base.metadata.create_all(conn, checkfirst=False)
        conn.execute(sa.text("DROP TABLE anchor_disclosure_archive"))
        populate(conn, migration)

    run_migration(engine, migration, migration.upgrade)

    inspector = sa.inspect(engine)
    assert not any(inspector.has_table(name) for name in SOURCE_TABLES)
    rows = archived(engine)
    assert sorted(name for name, _ in rows) == sorted(
        ["anchor_disclosure_tasks", "anchor_disclosure_tasks",
         "anchor_disclosure_continuations", "anchor_disclosure_local_certificates"]
    )
    tasks = {payload["id"]: payload for name, payload in rows if name == "anchor_disclosure_tasks"}
    assert tasks["t1"]["snapshot"]["payload"]["supporting_quotes"] == ["Тим открыл окно."]
    assert tasks["t1"]["first_result"] == {"output": {"status": "PASS"}, "provider": "openai"}
    certificate = next(payload for name, payload in rows
                       if name == "anchor_disclosure_local_certificates")
    assert certificate["payload"] == {"status": "PASS", "quote": "Тим открыл окно."}
    assert certificate["source_canon_head_id"] == "cc1"

    run_migration(engine, migration, migration.downgrade)

    inspector = sa.inspect(engine)
    assert all(inspector.has_table(name) for name in SOURCE_TABLES)
    assert not inspector.has_table("anchor_disclosure_archive")
    with engine.connect() as conn:
        restored = conn.execute(sa.text(
            "SELECT id, status, snapshot, second_result FROM anchor_disclosure_tasks ORDER BY id"
        )).mappings().all()
        assert [row["id"] for row in restored] == ["t1", "t2"]
        assert restored[0]["snapshot"]["fields"] == ["value"]
        assert restored[0]["second_result"] == {"output": {"status": "PASS"}, "provider": "deepseek"}
        continuation = conn.execute(sa.text(
            "SELECT source_task_id, child_task_id, output_limit FROM anchor_disclosure_continuations"
        )).mappings().one()
        assert (continuation["source_task_id"], continuation["child_task_id"],
                continuation["output_limit"]) == ("t1", "t2", 16000)
        certificate = conn.execute(sa.text(
            "SELECT certificate_sha256, payload FROM anchor_disclosure_local_certificates"
        )).mappings().one()
        assert certificate["certificate_sha256"] == "0" * 64
        assert certificate["payload"]["quote"] == "Тим открыл окно."

    # Re-upgrading after a downgrade must archive the restored rows again.
    run_migration(engine, migration, migration.upgrade)
    assert len(archived(engine)) == 4
