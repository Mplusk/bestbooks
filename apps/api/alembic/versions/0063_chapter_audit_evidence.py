"""Append-only evidence for chapter auditor calls.

This isolated branch descends from 0059; integration must rebase down_revision
to the merged 0062 before production migration.
"""
from alembic import op
import sqlalchemy as sa

revision = '0063_chapter_audit_evidence'
down_revision = '0059_semantic_pair_tasks'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('chapter_audit_evidence',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),sa.ForeignKey('literature_projects.id'),nullable=False),
        sa.Column('audit_id',sa.String(36),sa.ForeignKey('literature_chapter_audits.id'),nullable=False),
        sa.Column('fence',sa.Integer,nullable=False), sa.Column('kind',sa.String(16),nullable=False),
        sa.Column('evidence',sa.JSON,nullable=False),sa.Column('evidence_sha256',sa.String(64),nullable=False),
        sa.UniqueConstraint('audit_id','fence','kind',name='uq_chapter_audit_evidence_attempt_kind'))
    op.create_index('ix_chapter_audit_evidence_project_id','chapter_audit_evidence',['project_id'])
    op.create_index('ix_chapter_audit_evidence_audit_id','chapter_audit_evidence',['audit_id'])
    bind=op.get_bind()
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema for audit evidence')
        quoted=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'''CREATE FUNCTION {quoted}.protect_chapter_audit_evidence() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION 'Chapter audit evidence is immutable'; END;
            $$ LANGUAGE plpgsql''')
        op.execute(f'''CREATE TRIGGER chapter_audit_evidence_immutable BEFORE UPDATE OR DELETE
            ON {quoted}.chapter_audit_evidence FOR EACH ROW
            EXECUTE FUNCTION {quoted}.protect_chapter_audit_evidence()''')
    elif bind.dialect.name=='sqlite':
        for action in ('UPDATE','DELETE'):
            op.execute(f'''CREATE TRIGGER chapter_audit_evidence_no_{action.lower()}
                BEFORE {action} ON chapter_audit_evidence
                BEGIN SELECT RAISE(ABORT, 'Chapter audit evidence is immutable'); END''')


def downgrade():
    bind=op.get_bind(); schema=None; quoted=None
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema for audit evidence')
        quoted=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'LOCK TABLE {quoted}.chapter_audit_evidence IN ACCESS EXCLUSIVE MODE')
    table=sa.table('chapter_audit_evidence',sa.column('id',sa.String),schema=schema)
    if bind.execute(sa.select(table.c.id).limit(1)).first():
        raise RuntimeError('Cannot discard chapter audit evidence')
    op.drop_table('chapter_audit_evidence',schema=schema)
    if quoted: op.execute(f'DROP FUNCTION IF EXISTS {quoted}.protect_chapter_audit_evidence()')
