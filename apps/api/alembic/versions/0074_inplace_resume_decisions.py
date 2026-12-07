"""Persist immutable in-place continuation decisions."""
from alembic import op
import sqlalchemy as sa

revision='0074_inplace_resume_decisions'
down_revision='0073_semantic_source_guard'
branch_labels=None
depends_on=None


def upgrade():
    op.add_column('editorial_runs',sa.Column('inplace_resume_fence',sa.Integer,nullable=True))
    op.create_table('scene_inplace_resume_decisions',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),sa.ForeignKey('literature_projects.id'),nullable=False),
        sa.Column('run_id',sa.String(36),sa.ForeignKey('editorial_runs.id'),nullable=False),
        sa.Column('key_hash',sa.String(64),nullable=False),sa.Column('stage',sa.Integer,nullable=False),
        sa.Column('fence',sa.Integer,nullable=False),sa.Column('snapshot',sa.JSON,nullable=False),
        sa.Column('snapshot_hash',sa.String(64),nullable=False),
        sa.UniqueConstraint('project_id','key_hash',name='uq_inplace_resume_key'),
        sa.UniqueConstraint('run_id','stage','fence',name='uq_inplace_resume_fence'))
    op.create_index('ix_scene_inplace_resume_decisions_project_id','scene_inplace_resume_decisions',['project_id'])
    op.create_index('ix_scene_inplace_resume_decisions_run_id','scene_inplace_resume_decisions',['run_id'])
    bind=op.get_bind()
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema for inplace resume')
        q=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'''CREATE FUNCTION {q}.protect_inplace_resume() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION 'Inplace resume decision is immutable'; END;
            $$ LANGUAGE plpgsql''')
        op.execute(f'''CREATE TRIGGER inplace_resume_immutable BEFORE UPDATE OR DELETE
            ON {q}.scene_inplace_resume_decisions FOR EACH ROW EXECUTE FUNCTION {q}.protect_inplace_resume()''')
    elif bind.dialect.name=='sqlite':
        for action in ('UPDATE','DELETE'):
            op.execute(f'''CREATE TRIGGER inplace_resume_no_{action.lower()}
                BEFORE {action} ON scene_inplace_resume_decisions
                BEGIN SELECT RAISE(ABORT, 'Inplace resume decision is immutable'); END''')


def downgrade():
    bind=op.get_bind(); schema=None
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema for inplace resume')
        q=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'LOCK TABLE {q}.scene_inplace_resume_decisions IN ACCESS EXCLUSIVE MODE')
    table=sa.table('scene_inplace_resume_decisions',sa.column('id',sa.String),schema=schema)
    if bind.execute(sa.select(table.c.id).limit(1)).first():
        raise RuntimeError('Cannot discard inplace resume history')
    op.drop_table('scene_inplace_resume_decisions',schema=schema)
    op.drop_column('editorial_runs','inplace_resume_fence',schema=schema)
    if schema: op.execute(f'DROP FUNCTION IF EXISTS {q}.protect_inplace_resume()')
