"""Append-only checkpoints of deterministic scene stages."""
from alembic import op
import sqlalchemy as sa

revision='0078_scene_local_checkpoints'
down_revision='0077_semantic_carry'
branch_labels=None
depends_on=None


def upgrade():
    op.create_table('scene_local_checkpoints',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),sa.ForeignKey('literature_projects.id'),nullable=False),
        sa.Column('run_id',sa.String(36),sa.ForeignKey('editorial_runs.id'),nullable=False),
        sa.Column('stage_index',sa.Integer(),nullable=False),
        sa.Column('record',sa.JSON(),nullable=False),sa.Column('record_hash',sa.String(64),nullable=False),
        sa.UniqueConstraint('run_id','stage_index',name='uq_scene_local_checkpoint_stage'))
    op.create_index('ix_scene_local_checkpoints_project_id','scene_local_checkpoints',['project_id'])
    op.create_index('ix_scene_local_checkpoints_run_id','scene_local_checkpoints',['run_id'])
    bind=op.get_bind()
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema')
        q=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f"""CREATE FUNCTION {q}.prevent_scene_local_checkpoint_mutation() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION 'scene local checkpoint is immutable'; END;
        $$ LANGUAGE plpgsql""")
        op.execute(f"""CREATE TRIGGER scene_local_checkpoint_immutable BEFORE UPDATE OR DELETE
        ON {q}.scene_local_checkpoints FOR EACH ROW EXECUTE FUNCTION {q}.prevent_scene_local_checkpoint_mutation()""")
    elif bind.dialect.name=='sqlite':
        op.execute("""CREATE TRIGGER scene_local_checkpoint_no_update BEFORE UPDATE ON scene_local_checkpoints
        BEGIN SELECT RAISE(ABORT, 'scene local checkpoint is immutable'); END""")
        op.execute("""CREATE TRIGGER scene_local_checkpoint_no_delete BEFORE DELETE ON scene_local_checkpoints
        BEGIN SELECT RAISE(ABORT, 'scene local checkpoint is immutable'); END""")


def downgrade():
    bind=op.get_bind()
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        q=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'LOCK TABLE {q}.scene_local_checkpoints IN ACCESS EXCLUSIVE MODE')
    table=sa.table('scene_local_checkpoints',sa.column('id',sa.String))
    if bind.execute(sa.select(table.c.id).limit(1)).first():
        raise RuntimeError('Cannot discard local checkpoint evidence')
    op.drop_index('ix_scene_local_checkpoints_run_id',table_name='scene_local_checkpoints')
    op.drop_index('ix_scene_local_checkpoints_project_id',table_name='scene_local_checkpoints')
    op.drop_table('scene_local_checkpoints')
    if bind.dialect.name=='postgresql':
        op.execute(f'DROP FUNCTION {q}.prevent_scene_local_checkpoint_mutation()')
