"""Private source lineage for omission issues."""
from alembic import op
import sqlalchemy as sa

revision = "0052_issue_registry"
down_revision = "0051_archived_canon_refs"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("issue_records", sa.Column("id", sa.String(64), primary_key=True),
                    sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
                    sa.Column("scene_id", sa.String(36), sa.ForeignKey("literature_scenes.id"), nullable=False),
                    sa.Column("root", sa.JSON(), nullable=False))
    op.create_index("ix_issue_records_project_id", "issue_records", ["project_id"])
    op.create_index("ix_issue_records_scene_id", "issue_records", ["scene_id"])
    op.create_table("issue_source_links", sa.Column("id", sa.String(64), primary_key=True),
                    sa.Column("issue_id", sa.String(64), sa.ForeignKey("issue_records.id"), nullable=False),
                    sa.Column("revision_id", sa.String(36), sa.ForeignKey("literature_revisions.id"), nullable=False),
                    sa.Column("position", sa.Integer(), nullable=False), sa.Column("link", sa.JSON(), nullable=False),
                    sa.UniqueConstraint("issue_id", "position"), sa.UniqueConstraint("issue_id", "revision_id"))
    op.create_index("ix_issue_source_links_issue_id", "issue_source_links", ["issue_id"])


def downgrade():
    op.drop_index("ix_issue_source_links_issue_id", table_name="issue_source_links")
    op.drop_table("issue_source_links")
    op.drop_index("ix_issue_records_scene_id", table_name="issue_records")
    op.drop_index("ix_issue_records_project_id", table_name="issue_records")
    op.drop_table("issue_records")
