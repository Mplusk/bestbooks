"""Whole-book multi-chapter autopilot table."""

from alembic import op
import sqlalchemy as sa

revision = "0083_book_autopilot"
down_revision = "0082_semantic_auto_carry"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "book_autopilot_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "project_id",
            sa.String(36),
            sa.ForeignKey("literature_projects.id"),
            nullable=False,
        ),
        sa.Column(
            "book_id",
            sa.String(36),
            sa.ForeignKey("literature_books.id"),
            nullable=False,
        ),
        sa.Column("request_key", sa.String(128), nullable=False),
        sa.Column("body_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(32), nullable=False, server_default="queued"),
        sa.Column("workflow_mode", sa.String(24), nullable=False, server_default="semi_auto"),
        sa.Column("chapter_ids", sa.JSON, nullable=False),
        sa.Column("cursor", sa.Integer, nullable=False, server_default="0"),
        sa.Column("attempt", sa.Integer, nullable=False, server_default="0"),
        sa.Column("current_branch_id", sa.String(36), nullable=True),
        sa.Column("current_campaign_id", sa.String(36), nullable=True),
        sa.Column("book_audit_id", sa.String(36), nullable=True),
        sa.Column("export_formats", sa.JSON, nullable=False),
        sa.Column("export_file_ids", sa.JSON, nullable=False),
        sa.Column("instructions", sa.Text, nullable=False, server_default=""),
        sa.Column("config_snapshot", sa.JSON, nullable=False),
        sa.Column("reason", sa.Text, nullable=True),
        sa.Column("created_at", sa.Integer, nullable=False),
        sa.Column("updated_at", sa.Integer, nullable=False),
        sa.UniqueConstraint(
            "project_id", "book_id", "request_key", name="uq_book_autopilot_request"
        ),
    )
    op.create_index("ix_book_autopilot_runs_project_id", "book_autopilot_runs", ["project_id"])
    op.create_index("ix_book_autopilot_runs_book_id", "book_autopilot_runs", ["book_id"])
    op.create_index("ix_book_autopilot_runs_status", "book_autopilot_runs", ["status"])


def downgrade():
    op.drop_index("ix_book_autopilot_runs_status", table_name="book_autopilot_runs")
    op.drop_index("ix_book_autopilot_runs_book_id", table_name="book_autopilot_runs")
    op.drop_index("ix_book_autopilot_runs_project_id", table_name="book_autopilot_runs")
    op.drop_table("book_autopilot_runs")
