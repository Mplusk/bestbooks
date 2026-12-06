"""Immutable opt-in marker for executable local scene preflights."""
from alembic import op
import sqlalchemy as sa

revision = '0061_scene_pipeline_intent'
down_revision = '0060_semantic_guard_evidence'
branch_labels = None
depends_on = None


def upgrade():
    bind=op.get_bind(); schema=None; quoted=None
    if bind.dialect.name == 'postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema for scene pipeline upgrade')
        quoted=bind.dialect.identifier_preparer.quote_schema(schema)
    prefix=(schema+'.') if schema else ''
    op.create_table('scene_pipeline_intents',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),sa.ForeignKey(prefix+'literature_projects.id'),nullable=False),
        sa.Column('run_id',sa.String(36),sa.ForeignKey(prefix+'editorial_runs.id'),nullable=False),
        sa.Column('intent',sa.JSON,nullable=False),sa.Column('intent_hash',sa.String(64),nullable=False),
        sa.UniqueConstraint('run_id',name='uq_scene_pipeline_intent_run'),schema=schema)
    op.create_index('ix_scene_pipeline_intents_project_id','scene_pipeline_intents',['project_id'],schema=schema)
    op.create_index('ix_scene_pipeline_intents_run_id','scene_pipeline_intents',['run_id'],schema=schema)
    if bind.dialect.name == 'postgresql':
        op.execute(f"""CREATE FUNCTION {quoted}.prevent_scene_pipeline_intent_mutation() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION 'scene pipeline intent is immutable'; END;
        $$ LANGUAGE plpgsql""")
        op.execute(f"""CREATE TRIGGER scene_pipeline_intent_immutable BEFORE UPDATE OR DELETE
        ON {quoted}.scene_pipeline_intents FOR EACH ROW EXECUTE FUNCTION {quoted}.prevent_scene_pipeline_intent_mutation()""")
    elif bind.dialect.name == 'sqlite':
        op.execute("""CREATE TRIGGER scene_pipeline_intent_no_update BEFORE UPDATE ON scene_pipeline_intents
        BEGIN SELECT RAISE(ABORT, 'scene pipeline intent is immutable'); END""")
        op.execute("""CREATE TRIGGER scene_pipeline_intent_no_delete BEFORE DELETE ON scene_pipeline_intents
        BEGIN SELECT RAISE(ABORT, 'scene pipeline intent is immutable'); END""")


def downgrade():
    bind=op.get_bind(); schema=None; quoted=None
    if bind.dialect.name == 'postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema for scene pipeline downgrade')
        quoted=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'LOCK TABLE {quoted}.scene_pipeline_intents IN ACCESS EXCLUSIVE MODE')
    table=sa.table('scene_pipeline_intents',sa.column('id',sa.String),schema=schema)
    if bind.execute(sa.select(table.c.id).limit(1)).first():
        raise RuntimeError('Cannot discard scene pipeline intent evidence')
    op.drop_index('ix_scene_pipeline_intents_run_id',table_name='scene_pipeline_intents',schema=schema)
    op.drop_index('ix_scene_pipeline_intents_project_id',table_name='scene_pipeline_intents',schema=schema)
    op.drop_table('scene_pipeline_intents',schema=schema)
    if bind.dialect.name == 'postgresql':
        op.execute(f'DROP FUNCTION IF EXISTS {quoted}.prevent_scene_pipeline_intent_mutation()')
