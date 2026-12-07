"""Append-only ownership and evidence for a prospective literary resume."""
from alembic import op
import sqlalchemy as sa

revision='0080_lqe_resume_links'
down_revision='0079_specialist_source_guard'
branch_labels=None
depends_on=None


def upgrade():
    op.create_table('lqe_resume_links',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),sa.ForeignKey('literature_projects.id'),nullable=False),
        sa.Column('scene_id',sa.String(36),sa.ForeignKey('literature_scenes.id'),nullable=False),
        sa.Column('origin_run_id',sa.String(36),sa.ForeignKey('editorial_runs.id'),nullable=False),
        sa.Column('run_id',sa.String(36),sa.ForeignKey('editorial_runs.id'),nullable=False),
        sa.Column('target_stage',sa.Integer,nullable=False),
        sa.Column('snapshot',sa.JSON,nullable=False),sa.Column('snapshot_hash',sa.String(64),nullable=False),
        sa.UniqueConstraint('run_id',name='uq_lqe_resume_link_run'),
        sa.UniqueConstraint('origin_run_id','target_stage',name='uq_lqe_resume_link_origin_stage'),
        sa.CheckConstraint('target_stage=5',name='ck_lqe_resume_link_target'),
        sa.CheckConstraint('origin_run_id<>run_id',name='ck_lqe_resume_link_distinct'))
    op.create_index('ix_lqe_resume_links_project_id','lqe_resume_links',['project_id'])
    bind=op.get_bind()
    if bind.dialect.name=='postgresql':
        q=bind.dialect.identifier_preparer.quote_schema(bind.exec_driver_sql('SELECT current_schema()').scalar_one())
        op.execute(f'''CREATE FUNCTION {q}.prevent_lqe_resume_link_mutation() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION 'lqe resume link is immutable'; END;
            $$ LANGUAGE plpgsql SET search_path = pg_catalog''')
        op.execute(f'''CREATE TRIGGER lqe_resume_links_immutable BEFORE UPDATE OR DELETE
            ON {q}.lqe_resume_links FOR EACH ROW EXECUTE FUNCTION {q}.prevent_lqe_resume_link_mutation()''')
    elif bind.dialect.name=='sqlite':
        for action in ('UPDATE','DELETE'):
            op.execute(f'''CREATE TRIGGER lqe_resume_links_no_{action.lower()} BEFORE {action} ON lqe_resume_links
                BEGIN SELECT RAISE(ABORT, 'lqe resume link is immutable'); END''')


def downgrade():
    bind=op.get_bind(); schema=None; q=None
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        q=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'LOCK TABLE {q}.lqe_resume_links IN ACCESS EXCLUSIVE MODE NOWAIT')
    table=sa.table('lqe_resume_links',sa.column('id',sa.String),schema=schema)
    if bind.execute(sa.select(table.c.id).limit(1)).first():
        raise RuntimeError('Cannot discard literary resume link history')
    op.drop_index('ix_lqe_resume_links_project_id',table_name='lqe_resume_links',schema=schema)
    op.drop_table('lqe_resume_links',schema=schema)
    if q: op.execute(f'DROP FUNCTION {q}.prevent_lqe_resume_link_mutation()')
