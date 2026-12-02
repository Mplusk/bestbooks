"""Durable canon revalidation tasks and storyline deadlines."""

from alembic import op
import sqlalchemy as sa

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "canon_revalidations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False
        ),
        sa.Column(
            "change_id", sa.String(36), sa.ForeignKey("canon_change_requests.id"), nullable=False
        ),
        sa.Column("scene_id", sa.String(36), sa.ForeignKey("literature_scenes.id"), nullable=False),
        sa.Column(
            "revision_id", sa.String(36), sa.ForeignKey("literature_revisions.id"), nullable=False
        ),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("run_id", sa.String(36), sa.ForeignKey("editorial_runs.id"), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.Integer(), nullable=False),
        sa.UniqueConstraint("change_id", "scene_id"),
    )
    for col in ("project_id", "change_id", "scene_id"):
        op.create_index("ix_canon_revalidations_" + col, "canon_revalidations", [col])
    op.create_table(
        "storyline_deadlines",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False
        ),
        sa.Column("entity_id", sa.String(36), sa.ForeignKey("world_entities.id"), nullable=False),
        sa.Column(
            "due_book_id", sa.String(36), sa.ForeignKey("literature_books.id"), nullable=False
        ),
        sa.Column("description", sa.Text(), nullable=False),
        sa.UniqueConstraint("project_id", "entity_id", "due_book_id"),
    )
    for col in ("project_id", "entity_id", "due_book_id"):
        op.create_index("ix_storyline_deadlines_" + col, "storyline_deadlines", [col])


def downgrade():
    op.drop_table("storyline_deadlines")
    op.drop_table("canon_revalidations")
