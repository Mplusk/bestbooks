"""Private semantic comparison attempts; never authorise reuse."""
from alembic import op
import sqlalchemy as sa

revision = '0059_semantic_pair_tasks'
down_revision = '0058_stage_checkpoints'
branch_labels = None
depends_on = None

def upgrade():
    op.create_table('semantic_pair_tasks',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('project_id', sa.String(36), sa.ForeignKey('literature_projects.id'), nullable=False),
        sa.Column('scene_id', sa.String(36), sa.ForeignKey('literature_scenes.id'), nullable=False),
        sa.Column('request_key', sa.String(128), nullable=False),
        sa.Column('body_hash', sa.String(64), nullable=False),
        sa.Column('snapshot_hash', sa.String(64), nullable=False),
        sa.Column('status', sa.String(32), nullable=False),
        sa.Column('snapshot', sa.JSON, nullable=False),
        sa.Column('routes', sa.JSON, nullable=False),
        sa.Column('configuration', sa.JSON, nullable=False),
        sa.Column('attempts', sa.JSON, nullable=False),
        sa.Column('result', sa.JSON, nullable=True),
        sa.Column('error', sa.String(160), nullable=True),
        sa.Column('created_at', sa.Integer, nullable=False),
        sa.Column('due', sa.Integer, nullable=False),
        sa.Column('lease', sa.Integer, nullable=False),
        sa.Column('fence', sa.Integer, nullable=False),
        sa.UniqueConstraint('project_id', 'request_key', name='uq_semantic_pair_key'))
    for column in ('project_id','scene_id','status','due'):
        op.create_index('ix_semantic_pair_tasks_'+column, 'semantic_pair_tasks', [column])
    if op.get_bind().dialect.name == 'postgresql':
        op.execute('''CREATE FUNCTION protect_semantic_pair_frozen_input() RETURNS trigger AS $$
        BEGIN
          IF NEW.id IS DISTINCT FROM OLD.id OR NEW.project_id IS DISTINCT FROM OLD.project_id
            OR NEW.scene_id IS DISTINCT FROM OLD.scene_id OR NEW.request_key IS DISTINCT FROM OLD.request_key
            OR NEW.body_hash IS DISTINCT FROM OLD.body_hash OR NEW.snapshot_hash IS DISTINCT FROM OLD.snapshot_hash
            OR NEW.created_at IS DISTINCT FROM OLD.created_at
            OR NEW.snapshot::jsonb IS DISTINCT FROM OLD.snapshot::jsonb
            OR NEW.routes::jsonb IS DISTINCT FROM OLD.routes::jsonb
            OR NEW.configuration::jsonb IS DISTINCT FROM OLD.configuration::jsonb THEN
            RAISE EXCEPTION 'Cannot modify frozen semantic comparison input';
          END IF;
          RETURN NEW;
        END;
        $$ LANGUAGE plpgsql''')
        op.execute('''CREATE TRIGGER semantic_pair_frozen_input BEFORE UPDATE ON semantic_pair_tasks
                      FOR EACH ROW EXECUTE FUNCTION protect_semantic_pair_frozen_input()''')
    elif op.get_bind().dialect.name == 'sqlite':
        op.execute('''CREATE TRIGGER semantic_pair_frozen_input BEFORE UPDATE ON semantic_pair_tasks
        WHEN NEW.id IS NOT OLD.id OR NEW.project_id IS NOT OLD.project_id OR NEW.scene_id IS NOT OLD.scene_id
          OR NEW.request_key IS NOT OLD.request_key OR NEW.body_hash IS NOT OLD.body_hash
          OR NEW.snapshot_hash IS NOT OLD.snapshot_hash OR NEW.created_at IS NOT OLD.created_at OR NEW.snapshot IS NOT OLD.snapshot
          OR NEW.routes IS NOT OLD.routes OR NEW.configuration IS NOT OLD.configuration
        BEGIN SELECT RAISE(ABORT, 'Cannot modify frozen semantic comparison input'); END''')

def downgrade():
    bind = op.get_bind()
    schema = None
    quoted = None
    if bind.dialect.name == 'postgresql':
        # Pin every operation to the current schema. An unqualified name could
        # otherwise resolve through search_path to another tenant's table.
        schema = bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema:
            raise RuntimeError('No current schema for semantic comparison downgrade')
        quoted = bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'LOCK TABLE {quoted}.semantic_pair_tasks IN ACCESS EXCLUSIVE MODE')
    table=sa.table('semantic_pair_tasks',sa.column('id',sa.String),schema=schema)
    if op.get_bind().execute(sa.select(table.c.id).limit(1)).first():
        raise RuntimeError('Cannot discard semantic comparison evidence')
    op.drop_table('semantic_pair_tasks',schema=schema)
    if bind.dialect.name == 'postgresql':
        # A test or tenant schema may contain the table without its trigger.
        # Never resolve an unqualified function name through search_path: that
        # could target a function belonging to another schema (e.g. public).
        op.execute(f'DROP FUNCTION IF EXISTS {quoted}.protect_semantic_pair_frozen_input()')
