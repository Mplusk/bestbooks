"""Preserve provenance for future reviewed canon corrections."""

from alembic import op
import sqlalchemy as sa

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "decision_canon_provenance",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("scene_id", sa.String(36), sa.ForeignKey("literature_scenes.id"), nullable=False),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("literature_revisions.id"), nullable=False),
        sa.Column("commit_id", sa.String(36), sa.ForeignKey("literature_canon_commits.id"), nullable=False),
        sa.Column("original_fact_id", sa.String(36), sa.ForeignKey("literature_facts.id"), nullable=False),
        sa.Column("decision_id", sa.String(36), sa.ForeignKey("extraction_decisions.id"), nullable=False),
        sa.Column("validation_id", sa.String(36), sa.ForeignKey("literature_validations.id"), nullable=False),
        sa.Column("accepted_fact_id", sa.String(36), sa.ForeignKey("literature_facts.id"), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("evidence_hash", sa.String(64), nullable=False),
        sa.UniqueConstraint("commit_id", "accepted_fact_id", name="uq_decision_canon_fact"),
    )
    op.create_index("ix_decision_canon_provenance_project_id", "decision_canon_provenance", ["project_id"])
    op.create_index("ix_decision_canon_provenance_commit_id", "decision_canon_provenance", ["commit_id"])


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM decision_canon_provenance LIMIT 1")).first():
        raise RuntimeError("Cannot discard provenance for accepted canon facts")
    op.drop_table("decision_canon_provenance")
