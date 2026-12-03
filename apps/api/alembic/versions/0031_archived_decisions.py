"""Preserve author-decision provenance as non-executable archive history."""

from alembic import op
import sqlalchemy as sa

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "archived_extraction_decisions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("scene_id", sa.String(36), sa.ForeignKey("literature_scenes.id"), nullable=False),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("literature_revisions.id"), nullable=False),
        sa.Column("fact_id", sa.String(36), sa.ForeignKey("literature_facts.id"), nullable=False),
        sa.Column("provenance", sa.JSON(), nullable=False),
    )
    for column in ("project_id", "scene_id", "revision_id", "fact_id"):
        op.create_index(f"ix_archived_extraction_decisions_{column}", "archived_extraction_decisions", [column])
    op.create_table(
        "archived_decision_canon", sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("scene_id", sa.String(36), sa.ForeignKey("literature_scenes.id"), nullable=False),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("literature_revisions.id"), nullable=False),
        sa.Column("commit_id", sa.String(36), sa.ForeignKey("literature_canon_commits.id"), nullable=False),
        sa.Column("original_fact_id", sa.String(36), sa.ForeignKey("literature_facts.id"), nullable=False),
        sa.Column("decision_id", sa.String(36), sa.ForeignKey("archived_extraction_decisions.id"), nullable=False),
        sa.Column("validation_id", sa.String(36), sa.ForeignKey("literature_validations.id"), nullable=False),
        sa.Column("accepted_fact_id", sa.String(36), sa.ForeignKey("literature_facts.id"), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("evidence_hash", sa.String(64), nullable=False),
        sa.Column("identity_bindings", sa.JSON(), nullable=False),
    )
    op.create_index("ix_archived_decision_canon_project_id", "archived_decision_canon", ["project_id"])
    op.create_table(
        "archived_decision_events", sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("scene_id", sa.String(36), sa.ForeignKey("literature_scenes.id"), nullable=False),
        sa.Column("revision_id", sa.String(36), sa.ForeignKey("literature_revisions.id"), nullable=False),
        sa.Column("commit_id", sa.String(36), sa.ForeignKey("literature_canon_commits.id"), nullable=False),
        sa.Column("original_fact_id", sa.String(36), sa.ForeignKey("literature_facts.id"), nullable=False),
        sa.Column("decision_id", sa.String(36), sa.ForeignKey("archived_extraction_decisions.id"), nullable=False),
        sa.Column("validation_id", sa.String(36), sa.ForeignKey("literature_validations.id"), nullable=False),
        sa.Column("actor_entity_id", sa.String(36), sa.ForeignKey("world_entities.id"), nullable=False),
        sa.Column("original", sa.JSON(), nullable=False),
        sa.Column("actor_snapshot", sa.JSON(), nullable=False),
    )
    op.create_index("ix_archived_decision_events_project_id", "archived_decision_events", ["project_id"])


def downgrade():
    if (op.get_bind().execute(sa.text("SELECT 1 FROM archived_extraction_decisions LIMIT 1")).first()
        or op.get_bind().execute(sa.text("SELECT 1 FROM archived_decision_canon LIMIT 1")).first()
        or op.get_bind().execute(sa.text("SELECT 1 FROM archived_decision_events LIMIT 1")).first()):
        raise RuntimeError("Cannot discard archived decision provenance")
    op.drop_table("archived_decision_events")
    op.drop_table("archived_decision_canon")
    op.drop_table("archived_extraction_decisions")
