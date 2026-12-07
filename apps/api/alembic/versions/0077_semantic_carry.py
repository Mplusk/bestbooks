"""Append-only advisory proof; no existing or restored audit is authorized."""
from alembic import op
import sqlalchemy as sa

revision = '0077_semantic_carry'
down_revision = '0076_batch_source_guard'
branch_labels = None
depends_on = None


def function_ddl(q):
    return f'''CREATE FUNCTION {q}.protect_literary_carry_record() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION 'Literary carry record is immutable'; END;
            $$ LANGUAGE plpgsql'''


def upgrade():
    op.create_table('literary_carry_records',
        sa.Column('id', sa.String(36), primary_key=True),
        sa.Column('project_id', sa.String(36), sa.ForeignKey('literature_projects.id'), nullable=False),
        sa.Column('audit_id', sa.String(36), sa.ForeignKey('literature_chapter_audits.id'), nullable=False),
        sa.Column('new_canon_head_id', sa.String(36), sa.ForeignKey('literature_canon_commits.id'), nullable=False),
        sa.Column('proof', sa.JSON(), nullable=False), sa.Column('proof_hash', sa.String(64), nullable=False),
        sa.UniqueConstraint('project_id', 'audit_id', 'new_canon_head_id', name='uq_literary_carry_audit_head'))
    op.create_index('ix_literary_carry_records_project_id', 'literary_carry_records', ['project_id'])
    bind=op.get_bind()
    if bind.dialect.name=='postgresql':
        q=bind.dialect.identifier_preparer.quote_schema(bind.exec_driver_sql('SELECT current_schema()').scalar_one())
        op.execute(function_ddl(q))
        op.execute(f'''CREATE TRIGGER literary_carry_record_immutable BEFORE UPDATE OR DELETE
            ON {q}.literary_carry_records FOR EACH ROW EXECUTE FUNCTION {q}.protect_literary_carry_record()''')


def downgrade():
    bind=op.get_bind()
    if bind.dialect.name=='postgresql':
        q=bind.dialect.identifier_preparer.quote_schema(bind.exec_driver_sql('SELECT current_schema()').scalar_one())
        op.execute(f'LOCK TABLE {q}.literary_carry_records IN ACCESS EXCLUSIVE MODE')
        if bind.exec_driver_sql(f'SELECT 1 FROM {q}.literary_carry_records LIMIT 1').first():
            raise RuntimeError('Cannot discard literary carry evidence')
        op.execute(f'DROP TRIGGER literary_carry_record_immutable ON {q}.literary_carry_records')
        op.execute(f'DROP FUNCTION {q}.protect_literary_carry_record()')
    elif bind.exec_driver_sql('SELECT 1 FROM literary_carry_records LIMIT 1').first():
        raise RuntimeError('Cannot discard literary carry evidence')
    op.drop_index('ix_literary_carry_records_project_id', table_name='literary_carry_records')
    op.drop_table('literary_carry_records')
