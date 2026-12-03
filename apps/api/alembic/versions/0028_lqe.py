"""Keep author decisions separate from immutable reviews."""

from alembic import op
import sqlalchemy as sa

revision = "0028_lqe"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "literary_decisions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "run_id", sa.String(36), sa.ForeignKey("editorial_runs.id"), nullable=False
        ),
        sa.Column(
            "revision_id",
            sa.String(36),
            sa.ForeignKey("literature_revisions.id"),
            nullable=False,
        ),
        sa.Column("result_id", sa.String(36), sa.ForeignKey("literature_revisions.id")),
        sa.Column("payload", sa.JSON(), nullable=False),
    )
    for column in ("run_id", "revision_id"):
        op.create_index(
            "ix_literary_decisions_" + column, "literary_decisions", [column]
        )


def downgrade():
    op.drop_table("literary_decisions")
