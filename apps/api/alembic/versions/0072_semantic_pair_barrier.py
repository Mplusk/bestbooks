"""Persist operator attestations for uncertain semantic fact calls."""
from alembic import op
import sqlalchemy as sa

revision = '0072_semantic_pair_barrier'
down_revision = '0071_batch_disclosure_releases'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('semantic_pair_releases',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),sa.ForeignKey('literature_projects.id'),nullable=False),
        sa.Column('task_id',sa.String(36),sa.ForeignKey('semantic_pair_tasks.id'),nullable=False),
        sa.Column('fence',sa.Integer,nullable=False),sa.Column('attestation',sa.String(2000),nullable=False),
        sa.Column('created_at',sa.Integer,nullable=False),
        sa.UniqueConstraint('task_id',name='uq_semantic_pair_release_task'))
    op.create_index('ix_semantic_pair_releases_project_id','semantic_pair_releases',['project_id'])
    bind=op.get_bind()
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        q=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'''CREATE FUNCTION {q}.protect_semantic_pair_release() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION 'Semantic pair release is immutable'; END;
            $$ LANGUAGE plpgsql''')
        op.execute(f'''CREATE TRIGGER semantic_pair_release_immutable BEFORE UPDATE OR DELETE
            ON {q}.semantic_pair_releases FOR EACH ROW EXECUTE FUNCTION {q}.protect_semantic_pair_release()''')
    elif bind.dialect.name=='sqlite':
        for action in ('UPDATE','DELETE'):
            op.execute(f'''CREATE TRIGGER semantic_pair_release_no_{action.lower()}
                BEFORE {action} ON semantic_pair_releases
                BEGIN SELECT RAISE(ABORT, 'Semantic pair release is immutable'); END''')


def downgrade():
    bind=op.get_bind(); schema=None
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        q=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'LOCK TABLE {q}.semantic_pair_releases IN ACCESS EXCLUSIVE MODE')
    table=sa.table('semantic_pair_releases',sa.column('id',sa.String),schema=schema)
    if bind.execute(sa.select(table.c.id).limit(1)).first():
        raise RuntimeError('Cannot discard semantic pair release history')
    op.drop_table('semantic_pair_releases',schema=schema)
    if schema: op.execute(f'DROP FUNCTION IF EXISTS {q}.protect_semantic_pair_release()')
