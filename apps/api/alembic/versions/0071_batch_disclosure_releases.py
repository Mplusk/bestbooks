"""Persist operator attestations for unknown batch disclosure outcomes."""
from alembic import op
import sqlalchemy as sa

revision = '0071_batch_disclosure_releases'
down_revision = '0070_batch_disclosure_dispatch'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('batch_disclosure_releases',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),sa.ForeignKey('literature_projects.id'),nullable=False),
        sa.Column('task_id',sa.String(36),sa.ForeignKey('batch_disclosure_tasks.id'),nullable=False),
        sa.Column('fence',sa.Integer,nullable=False),sa.Column('attestation',sa.String(2000),nullable=False),
        sa.Column('created_at',sa.Integer,nullable=False),
        sa.UniqueConstraint('task_id',name='uq_batch_disclosure_release_task'))
    op.create_index('ix_batch_disclosure_releases_project_id','batch_disclosure_releases',['project_id'])
    bind=op.get_bind()
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema for batch disclosure release')
        q=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'''CREATE FUNCTION {q}.protect_batch_disclosure_release() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION 'Batch disclosure release is immutable'; END;
            $$ LANGUAGE plpgsql''')
        op.execute(f'''CREATE TRIGGER batch_disclosure_release_immutable BEFORE UPDATE OR DELETE
            ON {q}.batch_disclosure_releases FOR EACH ROW EXECUTE FUNCTION {q}.protect_batch_disclosure_release()''')
    elif bind.dialect.name=='sqlite':
        for action in ('UPDATE','DELETE'):
            op.execute(f'''CREATE TRIGGER batch_disclosure_release_no_{action.lower()}
                BEFORE {action} ON batch_disclosure_releases
                BEGIN SELECT RAISE(ABORT, 'Batch disclosure release is immutable'); END''')


def downgrade():
    bind=op.get_bind(); schema=None
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema for batch disclosure release')
        q=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'LOCK TABLE {q}.batch_disclosure_releases IN ACCESS EXCLUSIVE MODE')
    table=sa.table('batch_disclosure_releases',sa.column('id',sa.String),schema=schema)
    if bind.execute(sa.select(table.c.id).limit(1)).first():
        raise RuntimeError('Cannot discard batch disclosure release history')
    op.drop_table('batch_disclosure_releases',schema=schema)
    if schema: op.execute(f'DROP FUNCTION IF EXISTS {q}.protect_batch_disclosure_release()')
