"""Persist bounded previous-scene disclosure reviews."""

from alembic import op
import sqlalchemy as sa

revision = "0057_scene_disclosure"
down_revision = "0056_chapter_finding_reviews"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "scene_disclosure_tasks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("target_scene_id", sa.String(36), sa.ForeignKey("literature_scenes.id"), nullable=False),
        sa.Column("status", sa.String(32), nullable=False), sa.Column("phase", sa.String(16), nullable=False),
        sa.Column("request_key", sa.String(128), nullable=False), sa.Column("body_hash", sa.String(64), nullable=False),
        sa.Column("snapshot", sa.JSON, nullable=False), sa.Column("snapshot_hash", sa.String(64), nullable=False),
        sa.Column("first_result", sa.JSON), sa.Column("second_result", sa.JSON), sa.Column("error", sa.String(500)),
        sa.Column("lease", sa.Integer, nullable=False), sa.Column("fence", sa.Integer, nullable=False),
        sa.Column("due", sa.Integer, nullable=False), sa.Column("created_at", sa.Integer, nullable=False),
        sa.UniqueConstraint("project_id", "request_key"),
    )
    for column in ("project_id", "target_scene_id", "status"):
        op.create_index("ix_scene_disclosure_tasks_" + column, "scene_disclosure_tasks", [column])


def downgrade():
    bind = op.get_bind()
    tasks = sa.table("scene_disclosure_tasks", sa.column("id", sa.String))
    if bind.execute(sa.select(tasks.c.id).limit(1)).first():
        raise RuntimeError("Cannot downgrade with scene disclosure evidence")
    op.drop_table("scene_disclosure_tasks")
