"""Persist independent chapter finding reviews."""

from alembic import op
import sqlalchemy as sa

revision = "0056_chapter_finding_reviews"
down_revision = "0055_drop_anchor_disclosure"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "chapter_finding_reviews",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), sa.ForeignKey("literature_projects.id"), nullable=False),
        sa.Column("audit_id", sa.String(36), sa.ForeignKey("literature_chapter_audits.id"), nullable=False),
        sa.Column("side", sa.String(16), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("snapshot", sa.JSON, nullable=False),
        sa.Column("snapshot_sha256", sa.String(64), nullable=False),
        sa.Column("result", sa.JSON), sa.Column("error", sa.String(500)),
        sa.Column("fence", sa.Integer, nullable=False), sa.Column("lease", sa.Integer, nullable=False),
        sa.Column("due", sa.Integer, nullable=False), sa.Column("created_at", sa.Integer, nullable=False),
        sa.UniqueConstraint("audit_id", "side", "snapshot_sha256"),
    )
    for column in ("project_id", "audit_id", "status"):
        op.create_index("ix_chapter_finding_reviews_" + column, "chapter_finding_reviews", [column])


def downgrade():
    bind = op.get_bind()
    reviews = sa.table("chapter_finding_reviews", sa.column("id", sa.String))
    if bind.execute(sa.select(reviews.c.id).limit(1)).first():
        raise RuntimeError("Cannot downgrade with chapter finding review evidence")
    op.drop_table("chapter_finding_reviews")
