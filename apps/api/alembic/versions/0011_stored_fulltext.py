"""Rank precomputed Russian text vectors without parsing whole books for each search."""

from alembic import op

revision = "0011"
down_revision = "0010"


def upgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP INDEX IF EXISTS ix_revision_fts_ru")
        op.execute(
            "ALTER TABLE literature_revisions ADD COLUMN search_vector tsvector GENERATED ALWAYS AS (to_tsvector('russian'::regconfig,text)) STORED"
        )
        op.execute(
            "CREATE INDEX ix_revision_search_vector ON literature_revisions USING gin(search_vector)"
        )


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP INDEX ix_revision_search_vector")
        op.execute("ALTER TABLE literature_revisions DROP COLUMN search_vector")
        op.execute(
            "CREATE INDEX ix_revision_fts_ru ON literature_revisions USING gin(to_tsvector('russian'::regconfig,text))"
        )
