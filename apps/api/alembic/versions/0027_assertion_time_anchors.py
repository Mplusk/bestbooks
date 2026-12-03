"""Author-confirmed world-clock anchors for evidence-backed assertions."""

import sqlalchemy as sa

from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "world_assertion_time_anchors",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "project_id",
            sa.String(36),
            sa.ForeignKey("literature_projects.id"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "scene_id",
            sa.String(36),
            sa.ForeignKey("literature_scenes.id"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "revision_id",
            sa.String(36),
            sa.ForeignKey("literature_revisions.id"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "fact_id",
            sa.String(36),
            sa.ForeignKey("literature_facts.id"),
            nullable=False,
        ),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("at", sa.BigInteger(), nullable=False),
        sa.Column("calendar_id", sa.String(80), nullable=False),
        sa.Column("layer", sa.String(24), nullable=False),
        sa.Column("justification", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.UniqueConstraint(
            "project_id",
            "revision_id",
            "fingerprint",
            name="uq_assertion_anchor_fingerprint",
        ),
    )


def downgrade():
    op.drop_table("world_assertion_time_anchors")
