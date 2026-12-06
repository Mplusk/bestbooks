"""Append-only historical batch disclosure answers, not dispatch proof."""

from alembic import op
import sqlalchemy as sa

revision = '0069_batch_disclosure_results'
down_revision = '0068_scene_resume_intents'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('batch_disclosure_results',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('project_id', sa.String(36), sa.ForeignKey('literature_projects.id'), nullable=False),
        sa.Column('intent_id', sa.String(36), sa.ForeignKey('batch_disclosure_intents.id'), nullable=False),
        sa.Column('ordinal', sa.Integer, nullable=False),
        sa.Column('result', sa.JSON, nullable=False),
        sa.Column('result_sha256', sa.String(64), nullable=False),
        sa.CheckConstraint('ordinal IN (1, 2)', name='ck_batch_disclosure_result_ordinal'),
        sa.UniqueConstraint('intent_id','ordinal',name='uq_batch_disclosure_result_ordinal'))
    op.create_index('ix_batch_disclosure_results_project_id', 'batch_disclosure_results', ['project_id'])
    op.create_index('ix_batch_disclosure_results_intent_id', 'batch_disclosure_results', ['intent_id'])
    bind = op.get_bind()
    if bind.dialect.name == 'postgresql':
        schema = bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema for batch disclosure')
        q = bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'''CREATE FUNCTION {q}.protect_batch_disclosure_result() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION 'Batch disclosure result is immutable'; END;
            $$ LANGUAGE plpgsql''')
        op.execute(f'''CREATE TRIGGER batch_disclosure_result_immutable BEFORE UPDATE OR DELETE
            ON {q}.batch_disclosure_results FOR EACH ROW
            EXECUTE FUNCTION {q}.protect_batch_disclosure_result()''')
    elif bind.dialect.name == 'sqlite':
        for action in ('UPDATE','DELETE'):
            op.execute(f'''CREATE TRIGGER batch_disclosure_result_no_{action.lower()}
                BEFORE {action} ON batch_disclosure_results
                BEGIN SELECT RAISE(ABORT, 'Batch disclosure result is immutable'); END''')


def downgrade():
    bind = op.get_bind(); schema = None
    if bind.dialect.name == 'postgresql':
        schema = bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema for batch disclosure')
        q = bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'LOCK TABLE {q}.batch_disclosure_results IN ACCESS EXCLUSIVE MODE')
    table = sa.table('batch_disclosure_results',sa.column('id',sa.String),schema=schema)
    if bind.execute(sa.select(table.c.id).limit(1)).first():
        raise RuntimeError('Cannot discard batch disclosure results')
    op.drop_table('batch_disclosure_results',schema=schema)
    if schema: op.execute(f'DROP FUNCTION IF EXISTS {q}.protect_batch_disclosure_result()')
