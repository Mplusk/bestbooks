"""Append-only inputs for batch draft disclosure (not yet enabled)."""

from alembic import op
import sqlalchemy as sa

revision = '0067_batch_disclosure_intents'
down_revision = '0066_auto_fact_state_origins'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('batch_disclosure_intents',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('project_id', sa.String(36), sa.ForeignKey('literature_projects.id'), nullable=False),
        sa.Column('run_id', sa.String(36), sa.ForeignKey('editorial_runs.id'), nullable=False),
        sa.Column('source_run_id', sa.String(36), sa.ForeignKey('editorial_runs.id'), nullable=False),
        sa.Column('snapshot', sa.JSON, nullable=False),
        sa.Column('snapshot_sha256', sa.String(64), nullable=False),
        sa.UniqueConstraint('run_id', name='uq_batch_disclosure_run'))
    op.create_index('ix_batch_disclosure_intents_project_id', 'batch_disclosure_intents', ['project_id'])
    bind = op.get_bind()
    if bind.dialect.name == 'postgresql':
        schema = bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema:
            raise RuntimeError('No current schema for batch disclosure')
        q = bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'''CREATE FUNCTION {q}.protect_batch_disclosure_intent() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION 'Batch disclosure intent is immutable'; END;
            $$ LANGUAGE plpgsql''')
        op.execute(f'''CREATE TRIGGER batch_disclosure_intent_immutable BEFORE UPDATE OR DELETE
            ON {q}.batch_disclosure_intents FOR EACH ROW
            EXECUTE FUNCTION {q}.protect_batch_disclosure_intent()''')
    elif bind.dialect.name == 'sqlite':
        for action in ('UPDATE', 'DELETE'):
            op.execute(f'''CREATE TRIGGER batch_disclosure_intent_no_{action.lower()}
                BEFORE {action} ON batch_disclosure_intents
                BEGIN SELECT RAISE(ABORT, 'Batch disclosure intent is immutable'); END''')


def downgrade():
    bind = op.get_bind()
    schema = None
    if bind.dialect.name == 'postgresql':
        schema = bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema:
            raise RuntimeError('No current schema for batch disclosure')
        q = bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'LOCK TABLE {q}.batch_disclosure_intents IN ACCESS EXCLUSIVE MODE')
    table = sa.table('batch_disclosure_intents', sa.column('id', sa.String), schema=schema)
    if bind.execute(sa.select(table.c.id).limit(1)).first():
        raise RuntimeError('Cannot discard batch disclosure evidence')
    op.drop_table('batch_disclosure_intents', schema=schema)
    if schema:
        op.execute(f'DROP FUNCTION IF EXISTS {q}.protect_batch_disclosure_intent()')
