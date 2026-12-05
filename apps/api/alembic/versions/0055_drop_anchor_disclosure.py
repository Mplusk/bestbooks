"""Archive the deprecated anchor_disclosure tables, then drop them.

History is preserved verbatim in anchor_disclosure_archive (one JSON payload
per original row); downgrade recreates the original tables and restores rows.
"""
import time

import sqlalchemy as sa
from alembic import op

revision = "0055_drop_anchor_disclosure"
down_revision = "0054_restored_evidence"
branch_labels = None
depends_on = None

ARCHIVE_TABLE = "anchor_disclosure_archive"

_schema = sa.MetaData()

tasks = sa.Table(
    "anchor_disclosure_tasks", _schema,
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False, index=True),
    sa.Column("scene_id", sa.String(36), sa.ForeignKey("literature_scenes.id"), nullable=False, index=True),
    sa.Column("revision_id", sa.String(36), sa.ForeignKey("literature_revisions.id"), nullable=False),
    sa.Column("anchor_id", sa.String(36), sa.ForeignKey("world_assertion_time_anchors.id"), nullable=False),
    sa.Column("request_key", sa.String(128), nullable=False),
    sa.Column("body_hash", sa.String(64), nullable=False),
    sa.Column("status", sa.String(32), nullable=False, index=True),
    sa.Column("phase", sa.String(16), nullable=False),
    sa.Column("snapshot", sa.JSON, nullable=False),
    sa.Column("snapshot_hash", sa.String(64), nullable=False),
    sa.Column("first_result", sa.JSON, nullable=True),
    sa.Column("second_result", sa.JSON, nullable=True),
    sa.Column("error", sa.String(500), nullable=True),
    sa.Column("lease", sa.Integer, nullable=False),
    sa.Column("fence", sa.Integer, nullable=False),
    sa.Column("due", sa.Integer, nullable=False),
    sa.Column("created_at", sa.Integer, nullable=False),
    sa.UniqueConstraint("project_id", "request_key"),
)

continuations = sa.Table(
    "anchor_disclosure_continuations", _schema,
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
    sa.Column("source_task_id", sa.String(36), sa.ForeignKey("anchor_disclosure_tasks.id"), nullable=False, unique=True),
    sa.Column("child_task_id", sa.String(36), sa.ForeignKey("anchor_disclosure_tasks.id"), nullable=False, unique=True),
    sa.Column("request_key", sa.String(128), nullable=False),
    sa.Column("output_limit", sa.Integer, nullable=False),
    sa.Column("operator", sa.String(24), nullable=False),
    sa.Column("source_snapshot_hash", sa.String(64), nullable=False),
    sa.Column("first_result_hash", sa.String(64), nullable=False),
    sa.Column("source_terminal_hash", sa.String(64), nullable=False),
    sa.Column("created_at", sa.Integer, nullable=False),
    sa.UniqueConstraint("project_id", "request_key"),
)

certificates = sa.Table(
    "anchor_disclosure_local_certificates", _schema,
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column("task_id", sa.String(36), sa.ForeignKey("anchor_disclosure_tasks.id"), nullable=False, unique=True),
    sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False, index=True),
    sa.Column("scene_id", sa.String(36), sa.ForeignKey("literature_scenes.id"), nullable=False, index=True),
    sa.Column("revision_id", sa.String(36), sa.ForeignKey("literature_revisions.id"), nullable=False),
    sa.Column("anchor_id", sa.String(36), sa.ForeignKey("world_assertion_time_anchors.id"), nullable=False, index=True),
    sa.Column("source_canon_head_id", sa.String(36), sa.ForeignKey("literature_canon_commits.id"), nullable=False),
    sa.Column("payload", sa.JSON, nullable=False),
    sa.Column("certificate_sha256", sa.String(64), nullable=False),
    sa.Column("created_at", sa.Integer, nullable=False),
)

# Children reference tasks; archive/drop children first, restore parents first.
DROP_ORDER = (certificates, continuations, tasks)
RESTORE_ORDER = (tasks, continuations, certificates)
# Referenced parents must exist in metadata for foreign keys to resolve.
PARENT_TABLES = (
    "literature_projects",
    "literature_scenes",
    "literature_revisions",
    "literature_canon_commits",
    "world_assertion_time_anchors",
)


def archive_columns():
    return [
        sa.Column("seq", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column("source_table", sa.String(64), nullable=False, index=True),
        sa.Column("payload", sa.JSON, nullable=False),
        sa.Column("archived_at", sa.Integer, nullable=False),
    ]


def upgrade():
    op.create_table(ARCHIVE_TABLE, *archive_columns())
    bind = op.get_bind()
    reflected = sa.MetaData()
    archive = sa.Table(ARCHIVE_TABLE, reflected, autoload_with=bind)
    now = int(time.time())
    for table in DROP_ORDER:
        source = sa.Table(table.name, reflected, autoload_with=bind)
        rows = [dict(row) for row in bind.execute(sa.select(source)).mappings()]
        if rows:
            bind.execute(
                sa.insert(archive),
                [{"source_table": table.name, "payload": row, "archived_at": now} for row in rows],
            )
        op.drop_table(table.name)


def downgrade():
    bind = op.get_bind()
    restored = sa.MetaData()
    for name in PARENT_TABLES:
        sa.Table(name, restored, autoload_with=bind)
    targets = {}
    for table in RESTORE_ORDER:
        copy = table.to_metadata(restored)
        copy.create(bind)
        targets[table.name] = copy
    reflected = sa.MetaData()
    archive = sa.Table(ARCHIVE_TABLE, reflected, autoload_with=bind)
    pending = {}
    for row in bind.execute(sa.select(archive).order_by(archive.c.seq)).mappings():
        pending.setdefault(row["source_table"], []).append(row["payload"])
    for table in RESTORE_ORDER:
        batch = pending.get(table.name)
        if batch:
            bind.execute(sa.insert(targets[table.name]), batch)
    op.drop_table(ARCHIVE_TABLE)
