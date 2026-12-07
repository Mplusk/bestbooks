"""Durable bounded automatic literary carry attempts; never proof of reuse."""
from alembic import op
import sqlalchemy as sa

revision='0082_semantic_auto_carry'
down_revision='0081_style_confirmation_journal'
branch_labels=None
depends_on=None


def pg_guard(q):
    return f'''CREATE FUNCTION {q}.guard_semantic_auto_carry() RETURNS trigger AS $$
    BEGIN
        IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Semantic carry attempt is immutable'; END IF;
        IF OLD.id IS DISTINCT FROM NEW.id OR OLD.project_id IS DISTINCT FROM NEW.project_id OR
           OLD.audit_id IS DISTINCT FROM NEW.audit_id OR OLD.task_id IS DISTINCT FROM NEW.task_id OR
           OLD.canon_head_id IS DISTINCT FROM NEW.canon_head_id OR OLD.status IN ('verified','blocked') OR
           NEW.attempts<OLD.attempts OR NEW.attempts>OLD.attempts+1 OR NEW.attempts>3 OR
           (NEW.attempts=OLD.attempts+1 AND NEW.status<>'checking') OR
           (NEW.attempts=OLD.attempts AND NEW.status='checking') THEN
            RAISE EXCEPTION 'Invalid semantic carry attempt transition';
        END IF;
        RETURN NEW;
    END; $$ LANGUAGE plpgsql SET search_path = pg_catalog'''


def pg_history_guard(q):
    return f'''CREATE FUNCTION {q}.guard_semantic_auto_carry_history() RETURNS trigger AS $$
    BEGIN
        IF OLD.kind='semantic_auto_carry' OR (TG_OP='UPDATE' AND NEW.kind='semantic_auto_carry') THEN
            RAISE EXCEPTION 'Semantic carry history is immutable';
        END IF;
        IF TG_OP='DELETE' THEN RETURN OLD; END IF;
        RETURN NEW;
    END; $$ LANGUAGE plpgsql SET search_path = pg_catalog'''


def upgrade():
    op.create_table('semantic_auto_carry_attempts',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),sa.ForeignKey('literature_projects.id'),nullable=False),
        sa.Column('audit_id',sa.String(36),sa.ForeignKey('literature_chapter_audits.id'),nullable=False),
        sa.Column('task_id',sa.String(36),sa.ForeignKey('semantic_pair_tasks.id'),nullable=False),
        sa.Column('canon_head_id',sa.String(36),sa.ForeignKey('literature_canon_commits.id'),nullable=False),
        sa.Column('carry_id',sa.String(36),sa.ForeignKey('literary_carry_records.id'),nullable=True),
        sa.Column('attempts',sa.Integer,nullable=False),sa.Column('status',sa.String(20),nullable=False),
        sa.Column('reason',sa.String(64),nullable=True),sa.Column('lease',sa.Integer,nullable=False),
        sa.UniqueConstraint('project_id','audit_id','canon_head_id',name='uq_semantic_auto_carry_scope'),
        sa.CheckConstraint('attempts >= 0 AND attempts <= 3',name='ck_semantic_auto_carry_attempts'),
        sa.CheckConstraint("status IN ('checking','waiting','verified','blocked')",name='ck_semantic_auto_carry_status'))
    op.create_index('ix_semantic_auto_carry_project','semantic_auto_carry_attempts',['project_id'])
    bind=op.get_bind()
    if bind.dialect.name=='postgresql':
        q=bind.dialect.identifier_preparer.quote_schema(bind.exec_driver_sql('SELECT current_schema()').scalar_one())
        op.execute(pg_guard(q))
        op.execute(f'''CREATE TRIGGER semantic_auto_carry_immutable BEFORE UPDATE OR DELETE
            ON {q}.semantic_auto_carry_attempts FOR EACH ROW EXECUTE FUNCTION {q}.guard_semantic_auto_carry()''')
        op.execute(pg_history_guard(q))
        op.execute(f'''CREATE TRIGGER semantic_auto_carry_history_immutable BEFORE UPDATE OR DELETE
            ON {q}.archive_history FOR EACH ROW EXECUTE FUNCTION {q}.guard_semantic_auto_carry_history()''')
    elif bind.dialect.name=='sqlite':
        op.execute('''CREATE TRIGGER semantic_auto_carry_delete BEFORE DELETE ON semantic_auto_carry_attempts
            BEGIN SELECT RAISE(ABORT,'Semantic carry attempt is immutable'); END''')
        op.execute('''CREATE TRIGGER semantic_auto_carry_update BEFORE UPDATE ON semantic_auto_carry_attempts
            WHEN OLD.id IS NOT NEW.id OR OLD.project_id IS NOT NEW.project_id OR OLD.audit_id IS NOT NEW.audit_id OR
                 OLD.task_id IS NOT NEW.task_id OR OLD.canon_head_id IS NOT NEW.canon_head_id OR
                 OLD.status IN ('verified','blocked') OR NEW.attempts<OLD.attempts OR
                 NEW.attempts>OLD.attempts+1 OR NEW.attempts>3 OR
                 (NEW.attempts=OLD.attempts+1 AND NEW.status<>'checking') OR
                 (NEW.attempts=OLD.attempts AND NEW.status='checking')
            BEGIN SELECT RAISE(ABORT,'Invalid semantic carry attempt transition'); END''')
        op.execute("""CREATE TRIGGER semantic_auto_carry_history_update BEFORE UPDATE ON archive_history
            WHEN OLD.kind='semantic_auto_carry' OR NEW.kind='semantic_auto_carry'
            BEGIN SELECT RAISE(ABORT,'Semantic carry history is immutable'); END""")
        op.execute("""CREATE TRIGGER semantic_auto_carry_history_delete BEFORE DELETE ON archive_history
            WHEN OLD.kind='semantic_auto_carry'
            BEGIN SELECT RAISE(ABORT,'Semantic carry history is immutable'); END""")


def downgrade():
    bind=op.get_bind();schema=None;q=None
    if bind.dialect.name=='postgresql':
        schema=bind.exec_driver_sql('SELECT current_schema()').scalar_one()
        q=bind.dialect.identifier_preparer.quote_schema(schema)
        op.execute(f'LOCK TABLE {q}.semantic_auto_carry_attempts, {q}.archive_history IN ACCESS EXCLUSIVE MODE NOWAIT')
    table=sa.table('semantic_auto_carry_attempts',sa.column('id',sa.String),schema=schema)
    if bind.execute(sa.select(table.c.id).limit(1)).first():
        raise RuntimeError('Cannot discard semantic carry attempt history')
    history=sa.table('archive_history',sa.column('kind',sa.String),schema=schema)
    if bind.execute(sa.select(history.c.kind).where(history.c.kind=='semantic_auto_carry').limit(1)).first():
        raise RuntimeError('Cannot discard restored semantic carry history')
    if q:
        op.execute(f'DROP TRIGGER semantic_auto_carry_history_immutable ON {q}.archive_history')
        op.execute(f'DROP FUNCTION {q}.guard_semantic_auto_carry_history()')
    elif bind.dialect.name=='sqlite':
        op.execute('DROP TRIGGER semantic_auto_carry_history_update')
        op.execute('DROP TRIGGER semantic_auto_carry_history_delete')
    op.drop_index('ix_semantic_auto_carry_project',table_name='semantic_auto_carry_attempts',schema=schema)
    op.drop_table('semantic_auto_carry_attempts',schema=schema)
    if q: op.execute(f'DROP FUNCTION {q}.guard_semantic_auto_carry()')
