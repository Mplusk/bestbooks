"""Append-only intent for content-bound scene resumption."""
from alembic import op
import sqlalchemy as sa

revision = '0068_scene_resume_intents'
down_revision = '0067_batch_disclosure_intents'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('scene_resume_intents',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),sa.ForeignKey('literature_projects.id'),nullable=False),
        sa.Column('run_id',sa.String(36),sa.ForeignKey('editorial_runs.id'),nullable=False),
        sa.Column('origin_run_id',sa.String(36),sa.ForeignKey('editorial_runs.id'),nullable=False),
        sa.Column('target_stage',sa.Integer,nullable=False),
        sa.Column('intent',sa.JSON,nullable=False),sa.Column('intent_hash',sa.String(64),nullable=False),
        sa.UniqueConstraint('run_id',name='uq_scene_resume_run'))
    op.create_index('ix_scene_resume_intents_project_id','scene_resume_intents',['project_id'])
    op.create_index('ix_scene_resume_intents_run_id','scene_resume_intents',['run_id'])
    bind=op.get_bind()
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema')
        quoted=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'''CREATE FUNCTION {quoted}.protect_scene_resume_intents() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION 'Scene resume intent is immutable'; END; $$ LANGUAGE plpgsql''')
        op.execute(f'''CREATE TRIGGER scene_resume_intents_immutable BEFORE UPDATE OR DELETE
            ON {quoted}.scene_resume_intents FOR EACH ROW EXECUTE FUNCTION {quoted}.protect_scene_resume_intents()''')
    elif bind.dialect.name=='sqlite':
        for action in ('UPDATE','DELETE'):
            op.execute(f'''CREATE TRIGGER scene_resume_intents_no_{action.lower()} BEFORE {action} ON scene_resume_intents
                BEGIN SELECT RAISE(ABORT, 'Scene resume intent is immutable'); END''')


def downgrade():
    bind=op.get_bind(); schema=quoted=None
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema')
        quoted=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'LOCK TABLE {quoted}.scene_resume_intents IN ACCESS EXCLUSIVE MODE')
    table=sa.table('scene_resume_intents',sa.column('id',sa.String),schema=schema)
    if bind.execute(sa.select(table.c.id).limit(1)).first():
        raise RuntimeError('Cannot discard scene resume intents')
    op.drop_table('scene_resume_intents',schema=schema)
    if quoted: op.execute(f'DROP FUNCTION IF EXISTS {quoted}.protect_scene_resume_intents()')
