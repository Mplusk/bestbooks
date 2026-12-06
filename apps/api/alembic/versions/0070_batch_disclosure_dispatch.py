"""Persist batch disclosure task state and append-only dispatch/receipt."""

from alembic import op
import sqlalchemy as sa

revision = '0070_batch_disclosure_dispatch'
down_revision = '0069_batch_disclosure_results'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('batch_disclosure_tasks',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),sa.ForeignKey('literature_projects.id'),nullable=False),
        sa.Column('intent_id',sa.String(36),sa.ForeignKey('batch_disclosure_intents.id'),nullable=False),
        sa.Column('status',sa.String(32),nullable=False),sa.Column('ordinal',sa.Integer,nullable=False),
        sa.Column('fence',sa.Integer,nullable=False),sa.Column('lease',sa.Integer,nullable=False),
        sa.Column('error',sa.String(500),nullable=True),
        sa.UniqueConstraint('intent_id',name='uq_batch_disclosure_task_intent'))
    for column in ('project_id','status'):
        op.create_index('ix_batch_disclosure_tasks_'+column,'batch_disclosure_tasks',[column])
    op.create_table('batch_disclosure_wires',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),sa.ForeignKey('literature_projects.id'),nullable=False),
        sa.Column('task_id',sa.String(36),sa.ForeignKey('batch_disclosure_tasks.id'),nullable=False),
        sa.Column('ordinal',sa.Integer,nullable=False),sa.Column('fence',sa.Integer,nullable=False),
        sa.Column('kind',sa.String(16),nullable=False),sa.Column('data',sa.JSON,nullable=False),
        sa.Column('data_sha256',sa.String(64),nullable=False),
        sa.UniqueConstraint('task_id','ordinal','kind',name='uq_batch_disclosure_wire'),
        sa.CheckConstraint('ordinal IN (1, 2)',name='ck_batch_disclosure_wire_ordinal'),
        sa.CheckConstraint("kind IN ('dispatch', 'receipt')",name='ck_batch_disclosure_wire_kind'))
    for column in ('project_id','task_id'):
        op.create_index('ix_batch_disclosure_wires_'+column,'batch_disclosure_wires',[column])
    bind=op.get_bind()
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema for batch disclosure')
        q=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'''CREATE FUNCTION {q}.protect_batch_disclosure_wire() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION 'Batch disclosure wire is immutable'; END;
            $$ LANGUAGE plpgsql''')
        op.execute(f'''CREATE TRIGGER batch_disclosure_wire_immutable BEFORE UPDATE OR DELETE
            ON {q}.batch_disclosure_wires FOR EACH ROW EXECUTE FUNCTION {q}.protect_batch_disclosure_wire()''')
    elif bind.dialect.name=='sqlite':
        for action in ('UPDATE','DELETE'):
            op.execute(f'''CREATE TRIGGER batch_disclosure_wire_no_{action.lower()}
                BEFORE {action} ON batch_disclosure_wires
                BEGIN SELECT RAISE(ABORT, 'Batch disclosure wire is immutable'); END''')


def downgrade():
    bind=op.get_bind(); schema=None
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema for batch disclosure')
        q=bind.dialect.identifier_preparer.quote_schema(schema)
        for name in ('batch_disclosure_wires','batch_disclosure_tasks'):
            op.execute(f'LOCK TABLE {q}.{name} IN ACCESS EXCLUSIVE MODE')
    for name in ('batch_disclosure_wires','batch_disclosure_tasks'):
        table=sa.table(name,sa.column('id',sa.String),schema=schema)
        if bind.execute(sa.select(table.c.id).limit(1)).first():
            raise RuntimeError('Cannot discard batch disclosure dispatch history')
    op.drop_table('batch_disclosure_wires',schema=schema)
    if schema: op.execute(f'DROP FUNCTION IF EXISTS {q}.protect_batch_disclosure_wire()')
    op.drop_table('batch_disclosure_tasks',schema=schema)
