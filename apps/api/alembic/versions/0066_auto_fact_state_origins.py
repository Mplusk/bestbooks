"""Append-only automatic state origin. Rebase after 0065 at integration."""
from alembic import op
import sqlalchemy as sa

revision = '0066_auto_fact_state_origins'
down_revision = '0065_canon_fact_revision_links'
branch_labels = None
depends_on = None


def upgrade():
    bind=op.get_bind()
    schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one() if bind.dialect.name=='postgresql' else None
    if bind.dialect.name=='postgresql' and not schema: raise RuntimeError('No current schema for automatic state origin')
    op.add_column('literature_canon_commits',sa.Column('auto_state_fact_ids',sa.JSON(none_as_null=True),nullable=True),schema=schema)
    op.create_table('auto_fact_state_origins',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),sa.ForeignKey('literature_projects.id'),nullable=False),
        sa.Column('fact_id',sa.String(36),sa.ForeignKey('literature_facts.id'),nullable=False),
        sa.Column('commit_id',sa.String(36),sa.ForeignKey('literature_canon_commits.id'),nullable=False),
        sa.Column('validation_id',sa.String(36),sa.ForeignKey('literature_validations.id'),nullable=False),
        sa.Column('audit_id',sa.String(36),sa.ForeignKey('literature_chapter_audits.id'),nullable=False),
        sa.Column('snapshot',sa.JSON,nullable=False),sa.Column('snapshot_sha256',sa.String(64),nullable=False),
        sa.UniqueConstraint('fact_id',name='uq_auto_fact_state_origin_fact'))
    for column in ('project_id','fact_id','commit_id'):
        op.create_index('ix_auto_fact_state_origins_'+column,'auto_fact_state_origins',[column])
    bind=op.get_bind()
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema for automatic state origin')
        q=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'''CREATE FUNCTION {q}.protect_auto_fact_state_origin() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION 'Automatic state origin is immutable'; END;
            $$ LANGUAGE plpgsql''')
        op.execute(f'''CREATE TRIGGER auto_fact_state_origin_immutable BEFORE UPDATE OR DELETE
            ON {q}.auto_fact_state_origins FOR EACH ROW
            EXECUTE FUNCTION {q}.protect_auto_fact_state_origin()''')
        op.execute(f'''CREATE FUNCTION {q}.protect_commit_auto_state() RETURNS trigger AS $$
            BEGIN IF OLD.auto_state_fact_ids::jsonb IS DISTINCT FROM NEW.auto_state_fact_ids::jsonb THEN
                RAISE EXCEPTION 'Automatic state commit marker is immutable'; END IF; RETURN NEW; END;
            $$ LANGUAGE plpgsql''')
        op.execute(f'''CREATE TRIGGER commit_auto_state_immutable BEFORE UPDATE
            ON {q}.literature_canon_commits FOR EACH ROW EXECUTE FUNCTION {q}.protect_commit_auto_state()''')
    elif bind.dialect.name=='sqlite':
        for action in ('UPDATE','DELETE'):
            op.execute(f'''CREATE TRIGGER auto_fact_state_origin_no_{action.lower()}
                BEFORE {action} ON auto_fact_state_origins
                BEGIN SELECT RAISE(ABORT, 'Automatic state origin is immutable'); END''')
        op.execute('''CREATE TRIGGER commit_auto_state_immutable BEFORE UPDATE ON literature_canon_commits
            WHEN OLD.auto_state_fact_ids IS NOT NEW.auto_state_fact_ids
            BEGIN SELECT RAISE(ABORT, 'Automatic state commit marker is immutable'); END''')


def downgrade():
    bind=op.get_bind(); schema=None; q=None
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema for automatic state origin')
        q=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'LOCK TABLE {q}.auto_fact_state_origins IN ACCESS EXCLUSIVE MODE')
        op.execute(f'LOCK TABLE {q}.literature_canon_commits IN ACCESS EXCLUSIVE MODE')
    table=sa.table('auto_fact_state_origins',sa.column('id',sa.String),schema=schema)
    if bind.execute(sa.select(table.c.id).limit(1)).first():
        raise RuntimeError('Cannot discard automatic state origins')
    commits=sa.table('literature_canon_commits',sa.column('auto_state_fact_ids',sa.JSON),schema=schema)
    if bind.execute(sa.select(commits.c.auto_state_fact_ids).where(
        commits.c.auto_state_fact_ids.is_not(None)).limit(1)).first():
        raise RuntimeError('Cannot discard automatic state commit markers')
    op.drop_table('auto_fact_state_origins',schema=schema)
    if q:
        op.execute(f'DROP TRIGGER IF EXISTS commit_auto_state_immutable ON {q}.literature_canon_commits')
        op.execute(f'DROP FUNCTION IF EXISTS {q}.protect_auto_fact_state_origin()')
        op.execute(f'DROP FUNCTION IF EXISTS {q}.protect_commit_auto_state()')
    elif bind.dialect.name=='sqlite':
        op.execute('DROP TRIGGER IF EXISTS commit_auto_state_immutable')
    op.drop_column('literature_canon_commits','auto_state_fact_ids',schema=schema)
