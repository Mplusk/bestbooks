"""Append-only intent for dependent review checkpoint reuse."""
from alembic import op
import sqlalchemy as sa

revision = '0064_review_reuse_chain'
down_revision = '0063_chapter_audit_evidence'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind(); schema = None; quoted = None
    if bind.dialect.name == 'postgresql':
        schema = bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema:
            raise RuntimeError('No current schema for review reuse chain')
        quoted = bind.dialect.identifier_preparer.quote_schema(schema)
    def target(table):
        return f'{schema}.{table}.id' if schema else f'{table}.id'
    op.create_table('stage_reuse_chain_intents',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('project_id', sa.String(36), sa.ForeignKey(target('literature_projects')), nullable=False),
        sa.Column('run_id', sa.String(36), sa.ForeignKey(target('editorial_runs')), nullable=False),
        sa.Column('parent_intent_id', sa.String(36), sa.ForeignKey(target('stage_reuse_intents')), nullable=False),
        sa.Column('plan_id', sa.String(36), sa.ForeignKey(target('stage_attempt_plans')), nullable=False),
        sa.Column('stage_index', sa.Integer, nullable=False),
        sa.Column('intent', sa.JSON, nullable=False), sa.Column('intent_hash', sa.String(64), nullable=False),
        sa.UniqueConstraint('run_id','stage_index',name='uq_stage_reuse_chain_run_index'),schema=schema)
    op.create_index('ix_stage_reuse_chain_intents_project_id','stage_reuse_chain_intents',['project_id'],schema=schema)
    op.create_index('ix_stage_reuse_chain_intents_run_id','stage_reuse_chain_intents',['run_id'],schema=schema)
    if bind.dialect.name == 'postgresql':
        op.execute(f"""CREATE FUNCTION {quoted}.prevent_reuse_chain_intent_mutation() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION 'review reuse chain intent is immutable'; END;
        $$ LANGUAGE plpgsql""")
        op.execute(f"""CREATE TRIGGER reuse_chain_intent_immutable BEFORE UPDATE OR DELETE
        ON {quoted}.stage_reuse_chain_intents FOR EACH ROW EXECUTE FUNCTION {quoted}.prevent_reuse_chain_intent_mutation()""")
    elif bind.dialect.name == 'sqlite':
        op.execute("""CREATE TRIGGER reuse_chain_intent_no_update BEFORE UPDATE ON stage_reuse_chain_intents
        BEGIN SELECT RAISE(ABORT, 'review reuse chain intent is immutable'); END""")
        op.execute("""CREATE TRIGGER reuse_chain_intent_no_delete BEFORE DELETE ON stage_reuse_chain_intents
        BEGIN SELECT RAISE(ABORT, 'review reuse chain intent is immutable'); END""")


def downgrade():
    bind = op.get_bind(); schema = None; quoted = None
    if bind.dialect.name == 'postgresql':
        schema = bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema:
            raise RuntimeError('No current schema for review reuse chain')
        quoted = bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'LOCK TABLE {quoted}.stage_reuse_chain_intents IN ACCESS EXCLUSIVE MODE')
    table = sa.table('stage_reuse_chain_intents', sa.column('id',sa.String),schema=schema)
    if bind.execute(sa.select(table.c.id).limit(1)).first():
        raise RuntimeError('Cannot discard review reuse chain evidence')
    op.drop_index('ix_stage_reuse_chain_intents_run_id',table_name='stage_reuse_chain_intents',schema=schema)
    op.drop_index('ix_stage_reuse_chain_intents_project_id',table_name='stage_reuse_chain_intents',schema=schema)
    op.drop_table('stage_reuse_chain_intents',schema=schema)
    if bind.dialect.name == 'postgresql':
        op.execute(f'DROP FUNCTION IF EXISTS {quoted}.prevent_reuse_chain_intent_mutation()')
