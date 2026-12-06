"""Append-only correspondence of canon facts with revision evidence."""

from alembic import op
import sqlalchemy as sa

revision = '0065_canon_fact_revision_links'
down_revision = '0064_review_reuse_chain'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('canon_fact_revision_links',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('project_id', sa.String(36), sa.ForeignKey('literature_projects.id'), nullable=False),
        sa.Column('scene_id', sa.String(36), sa.ForeignKey('literature_scenes.id'), nullable=False),
        sa.Column('before_revision_id', sa.String(36), sa.ForeignKey('literature_revisions.id'), nullable=False),
        sa.Column('after_revision_id', sa.String(36), sa.ForeignKey('literature_revisions.id'), nullable=False),
        sa.Column('before_report_id', sa.String(36), sa.ForeignKey('literature_validations.id'), nullable=False),
        sa.Column('after_report_id', sa.String(36), sa.ForeignKey('literature_validations.id'), nullable=False),
        sa.Column('evidence', sa.JSON, nullable=False),
        sa.Column('evidence_sha256', sa.String(64), nullable=False),
        sa.UniqueConstraint('project_id', 'before_report_id', 'after_report_id', name='uq_canon_fact_revision_reports'))
    op.create_index('ix_canon_fact_revision_links_project_id', 'canon_fact_revision_links', ['project_id'])
    op.create_index('ix_canon_fact_revision_links_scene_id', 'canon_fact_revision_links', ['scene_id'])
    bind = op.get_bind()
    if bind.dialect.name == 'postgresql':
        schema = bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema:
            raise RuntimeError('No current schema for canon fact evidence')
        quoted = bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'''CREATE FUNCTION {quoted}.protect_canon_fact_revision_links() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION 'Canon fact revision evidence is immutable'; END;
            $$ LANGUAGE plpgsql''')
        op.execute(f'''CREATE TRIGGER canon_fact_revision_links_immutable BEFORE UPDATE OR DELETE
            ON {quoted}.canon_fact_revision_links FOR EACH ROW
            EXECUTE FUNCTION {quoted}.protect_canon_fact_revision_links()''')
    elif bind.dialect.name == 'sqlite':
        for action in ('UPDATE', 'DELETE'):
            op.execute(f'''CREATE TRIGGER canon_fact_revision_links_no_{action.lower()}
                BEFORE {action} ON canon_fact_revision_links
                BEGIN SELECT RAISE(ABORT, 'Canon fact revision evidence is immutable'); END''')


def downgrade():
    bind = op.get_bind()
    schema = quoted = None
    if bind.dialect.name == 'postgresql':
        schema = bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema:
            raise RuntimeError('No current schema for canon fact evidence')
        quoted = bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'LOCK TABLE {quoted}.canon_fact_revision_links IN ACCESS EXCLUSIVE MODE')
    table = sa.table('canon_fact_revision_links', sa.column('id', sa.String), schema=schema)
    if bind.execute(sa.select(table.c.id).limit(1)).first():
        raise RuntimeError('Cannot discard canon fact revision evidence')
    op.drop_table('canon_fact_revision_links', schema=schema)
    if quoted:
        op.execute(f'DROP FUNCTION IF EXISTS {quoted}.protect_canon_fact_revision_links()')
