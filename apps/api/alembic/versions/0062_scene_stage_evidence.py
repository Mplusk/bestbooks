"""Append-only scene stage request and raw-response evidence."""
from alembic import op
import sqlalchemy as sa

revision='0062_scene_stage_evidence'
down_revision='0061_scene_pipeline_intent'
branch_labels=None
depends_on=None


def upgrade():
    bind=op.get_bind(); schema=None; quoted=None
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema for scene stage evidence')
        quoted=bind.dialect.identifier_preparer.quote_schema(schema)
    op.create_table('scene_stage_evidence',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),nullable=False),sa.Column('run_id',sa.String(36),nullable=False),
        sa.Column('fence',sa.Integer,nullable=False),sa.Column('kind',sa.String(16),nullable=False),
        sa.Column('data',sa.JSON,nullable=False),sa.Column('data_hash',sa.String(64),nullable=False),
        sa.UniqueConstraint('run_id','fence','kind',name='uq_scene_stage_evidence_attempt_kind'),schema=schema)
    op.create_index('ix_scene_stage_evidence_project_id','scene_stage_evidence',['project_id'],schema=schema)
    op.create_index('ix_scene_stage_evidence_run_id','scene_stage_evidence',['run_id'],schema=schema)
    if bind.dialect.name=='postgresql':
        op.execute(f"""CREATE FUNCTION {quoted}.prevent_scene_stage_evidence_mutation() RETURNS trigger AS $$
        BEGIN RAISE EXCEPTION 'scene stage evidence is immutable'; END;
        $$ LANGUAGE plpgsql""")
        op.execute(f"""CREATE TRIGGER scene_stage_evidence_immutable BEFORE UPDATE OR DELETE
        ON {quoted}.scene_stage_evidence FOR EACH ROW EXECUTE FUNCTION {quoted}.prevent_scene_stage_evidence_mutation()""")
    elif bind.dialect.name=='sqlite':
        op.execute("""CREATE TRIGGER scene_stage_evidence_no_update BEFORE UPDATE ON scene_stage_evidence
        BEGIN SELECT RAISE(ABORT, 'scene stage evidence is immutable'); END""")
        op.execute("""CREATE TRIGGER scene_stage_evidence_no_delete BEFORE DELETE ON scene_stage_evidence
        BEGIN SELECT RAISE(ABORT, 'scene stage evidence is immutable'); END""")


def downgrade():
    bind=op.get_bind(); schema=None; quoted=None
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        if not schema: raise RuntimeError('No current schema for scene stage evidence')
        quoted=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'LOCK TABLE {quoted}.scene_stage_evidence IN ACCESS EXCLUSIVE MODE')
    table=sa.table('scene_stage_evidence',sa.column('id',sa.String),schema=schema)
    if bind.execute(sa.select(table.c.id).limit(1)).first():
        raise RuntimeError('Cannot discard scene stage evidence')
    op.drop_index('ix_scene_stage_evidence_run_id',table_name='scene_stage_evidence',schema=schema)
    op.drop_index('ix_scene_stage_evidence_project_id',table_name='scene_stage_evidence',schema=schema)
    op.drop_table('scene_stage_evidence',schema=schema)
    if bind.dialect.name=='postgresql':
        op.execute(f'DROP FUNCTION IF EXISTS {quoted}.prevent_scene_stage_evidence_mutation()')
