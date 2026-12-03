"""Store the GigaChat authorization scope."""
from alembic import op
import sqlalchemy as sa

revision = "0037_gigachat_scope"
down_revision = "0036_textru"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("provider_connections", sa.Column("gigachat_scope", sa.String(24), nullable=True))

def downgrade():
    op.drop_column("provider_connections", "gigachat_scope")
