"""Append-only author consideration of original model extractions."""

from alembic import op
import sqlalchemy as sa

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "extraction_decisions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("scene_id", sa.String(36), sa.ForeignKey("literature_scenes.id"), nullable=False),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("literature_revisions.id"), nullable=False),
        sa.Column("run_id", sa.String(36), sa.ForeignKey("editorial_runs.id"), nullable=False),
        sa.Column("fact_id", sa.String(36), sa.ForeignKey("literature_facts.id"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("slot", sa.String(16), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("supersedes_id", sa.String(36), sa.ForeignKey("extraction_decisions.id"), nullable=True),
        sa.Column("original_manifest_hash", sa.String(64), nullable=False),
        sa.Column("original_output_hash", sa.String(64), nullable=False),
        sa.Column("evidence_fingerprint", sa.String(64), nullable=False),
        sa.Column("context_hash", sa.String(64), nullable=False),
        sa.Column("context_snapshot", sa.JSON(), nullable=False),
        sa.Column("evidence_snapshot", sa.JSON(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("run_id", "fact_id", "kind", "slot", "version", name="uq_extraction_decision_version"),
    )
    for column in ("project_id", "scene_id", "revision_id", "run_id", "fact_id"):
        op.create_index(f"ix_extraction_decisions_{column}", "extraction_decisions", [column])


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM extraction_decisions LIMIT 1")).first():
        raise RuntimeError("Cannot discard author extraction decisions on downgrade")
    op.drop_table("extraction_decisions")
