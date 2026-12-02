"""Durable branch chapter audits."""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"


def upgrade():
    with op.batch_alter_table("literature_campaigns") as batch:
        batch.add_column(sa.Column("branch_id", sa.String(36), nullable=True))
        batch.create_foreign_key("fk_campaign_branch", "literature_branches", ["branch_id"], ["id"])
    op.create_table(
        "literature_chapter_audits",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False
        ),
        sa.Column(
            "chapter_id", sa.String(36), sa.ForeignKey("literature_chapters.id"), nullable=False
        ),
        sa.Column(
            "branch_id", sa.String(36), sa.ForeignKey("literature_branches.id"), nullable=False
        ),
        sa.Column("status", sa.String(40), nullable=False),
        sa.Column("binding", sa.JSON(), nullable=False),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("manifest_sha256", sa.String(64), nullable=False),
        sa.Column("report", sa.JSON(), nullable=True),
        sa.Column("error", sa.String(500), nullable=True),
        sa.Column("fence", sa.Integer(), nullable=False),
        sa.Column("lease", sa.Integer(), nullable=False),
        sa.Column("due", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    for column in ("project_id", "chapter_id", "branch_id", "status"):
        op.create_index(
            "ix_literature_chapter_audits_" + column, "literature_chapter_audits", [column]
        )


def downgrade():
    raise RuntimeError("Restore the matching pre-upgrade snapshot.")
