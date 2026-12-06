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

def downgrade():
    if op.get_bind().dialect.name == 'postgresql':
        op.execute('LOCK TABLE semantic_pair_tasks IN ACCESS EXCLUSIVE MODE')
    table=sa.table('semantic_pair_tasks',sa.column('id',sa.String))
    if op.get_bind().execute(sa.select(table.c.id).limit(1)).first():
        raise RuntimeError('Cannot discard semantic comparison evidence')
    op.drop_table('semantic_pair_tasks')
