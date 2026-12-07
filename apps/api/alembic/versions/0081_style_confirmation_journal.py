"""Freeze independent style confirmation and fence its disclosed source."""
import importlib.util
from pathlib import Path
from alembic import op
import sqlalchemy as sa

revision='0081_style_confirmation_journal'
down_revision='0080_lqe_resume_links'
branch_labels=None
depends_on=None
CONFIG_TABLES=('provider_connections','model_catalog','routing_revisions','workspace_config_revisions','capability_revisions')


def previous():
    spec=importlib.util.spec_from_file_location('bf_style_guard_previous',Path(__file__).with_name('0073_semantic_source_guard.py'))
    if not spec or not spec.loader: raise RuntimeError('Missing source guard migration')
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


def source_ddl(q):
    source=previous().function_ddl(q).replace('semantic_source_write_guard','style_confirmation_source_guard')
    start=source.index('IF EXISTS (SELECT 1 FROM '+q+'.semantic_pair_tasks task')
    end=source.index("                    RAISE EXCEPTION 'Semantic source guard active'",start)
    return source[:start]+f'''IF EXISTS (SELECT 1 FROM {q}.style_confirmation_tasks task
                    WHERE task.project_id=project_ref AND task.status IN ('running','unknown_remote_outcome')
                    AND NOT EXISTS (SELECT 1 FROM {q}.style_confirmation_releases release
                                    WHERE release.task_id=task.id)) THEN
'''+source[end:]


def config_ddl(q):
    return f'''CREATE FUNCTION {q}.style_confirmation_config_guard() RETURNS trigger AS $$
    BEGIN
        IF current_setting('transaction_isolation') <> 'read committed' THEN
            RAISE EXCEPTION 'Style configuration requires READ COMMITTED' USING ERRCODE='40001';
        END IF;
        IF NOT pg_try_advisory_xact_lock(18695673560544068) THEN
            RAISE EXCEPTION 'Style configuration busy' USING ERRCODE='40001';
        END IF;
        IF EXISTS (SELECT 1 FROM {q}.style_confirmation_tasks t
                   WHERE t.status IN ('running','unknown_remote_outcome') AND NOT EXISTS
                   (SELECT 1 FROM {q}.style_confirmation_releases r WHERE r.task_id=t.id)) THEN
            RAISE EXCEPTION 'Style confirmation active' USING ERRCODE='55000';
        END IF;
        IF TG_OP='DELETE' THEN RETURN OLD; END IF; RETURN NEW;
    END; $$ LANGUAGE plpgsql SET search_path = pg_catalog'''


def task_ddl(q):
    return f'''CREATE FUNCTION {q}.protect_style_confirmation_task() RETURNS trigger AS $$
    BEGIN
        IF TG_OP='DELETE' THEN RAISE EXCEPTION 'Style task is immutable'; END IF;
        IF TG_OP='INSERT' THEN
            IF NEW.status<>'queued' OR NEW.fence<>0 THEN RAISE EXCEPTION 'Invalid style task creation'; END IF;
            RETURN NEW;
        END IF;
        IF (to_jsonb(OLD)-'status'-'fence'-'error'-'lease') IS DISTINCT FROM (to_jsonb(NEW)-'status'-'fence'-'error'-'lease') THEN
            RAISE EXCEPTION 'Style task input is immutable';
        END IF;
        IF OLD.status='queued' AND NEW.status='running' THEN
            IF current_setting('transaction_isolation') <> 'read committed'
               OR NOT pg_try_advisory_xact_lock(18695673560544068)
               OR NOT pg_try_advisory_xact_lock(hashtextextended('bookfactory:semantic-source:'||NEW.project_id,0)) THEN
                RAISE EXCEPTION 'Style source is busy' USING ERRCODE='40001';
            END IF;
            IF EXISTS (SELECT 1 FROM {q}.style_confirmation_tasks other
                       WHERE other.id<>NEW.id AND other.status IN ('running','unknown_remote_outcome')
                       AND NOT EXISTS (SELECT 1 FROM {q}.style_confirmation_releases r WHERE r.task_id=other.id)) THEN
                RAISE EXCEPTION 'Another style confirmation is active' USING ERRCODE='55000';
            END IF;
        END IF;
        IF NOT ((OLD.status='queued' AND NEW.status='queued' AND NEW.fence=OLD.fence
                 AND NEW.error IS NOT DISTINCT FROM OLD.error AND NEW.lease>OLD.lease)
             OR (OLD.status='queued' AND NEW.status='running' AND NEW.fence=OLD.fence+1)
             OR (OLD.status='running' AND NEW.status IN ('succeeded','failed','stale','unknown_remote_outcome') AND NEW.fence=OLD.fence)) THEN
            RAISE EXCEPTION 'Invalid style task transition';
        END IF;
        IF NEW.status='succeeded' AND NOT EXISTS
           (SELECT 1 FROM {q}.style_confirmation_evidence e WHERE e.task_id=NEW.id AND e.kind='result') THEN
            RAISE EXCEPTION 'Missing style confirmation result';
        END IF;
        RETURN NEW;
    END; $$ LANGUAGE plpgsql SET search_path = pg_catalog'''


def evidence_ddl(q):
    return f'''CREATE FUNCTION {q}.protect_style_confirmation_evidence() RETURNS trigger AS $$
    DECLARE task_status text; required_kind text;
    BEGIN
        IF TG_OP<>'INSERT' THEN RAISE EXCEPTION 'Style confirmation evidence is immutable'; END IF;
        SELECT status INTO task_status FROM {q}.style_confirmation_tasks WHERE id=NEW.task_id;
        IF TG_TABLE_NAME='style_confirmation_releases' THEN
            IF task_status<>'unknown_remote_outcome' OR length(trim(NEW.attestation))<30 THEN
                RAISE EXCEPTION 'Style release requires an unknown delivery and attestation';
            END IF;
            RETURN NEW;
        END IF;
        IF (task_status<>'running' AND NOT (task_status='unknown_remote_outcome' AND NEW.kind='raw'))
           OR NEW.kind NOT IN ('plan','dispatch','wire','raw','result') THEN
            RAISE EXCEPTION 'Invalid style confirmation evidence';
        END IF;
        required_kind := CASE NEW.kind WHEN 'dispatch' THEN 'plan' WHEN 'wire' THEN 'dispatch'
                         WHEN 'raw' THEN 'wire' WHEN 'result' THEN 'raw' ELSE NULL END;
        IF required_kind IS NOT NULL AND NOT EXISTS
           (SELECT 1 FROM {q}.style_confirmation_evidence e WHERE e.task_id=NEW.task_id AND e.kind=required_kind) THEN
            RAISE EXCEPTION 'Missing predecessor style evidence';
        END IF;
        RETURN NEW;
    END;
    $$ LANGUAGE plpgsql SET search_path = pg_catalog'''


def archive_ddl(q):
    return f'''CREATE FUNCTION {q}.protect_style_confirmation_archive() RETURNS trigger AS $$
    BEGIN
        IF OLD.kind='style_confirmation' OR (TG_OP='UPDATE' AND NEW.kind='style_confirmation') THEN
            RAISE EXCEPTION 'Archived style confirmation is immutable';
        END IF;
        IF TG_OP='DELETE' THEN RETURN OLD; END IF; RETURN NEW;
    END; $$ LANGUAGE plpgsql SET search_path = pg_catalog'''


def upgrade():
    op.create_table('style_confirmation_tasks',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),sa.ForeignKey('literature_projects.id'),nullable=False),
        sa.Column('scene_id',sa.String(36),sa.ForeignKey('literature_scenes.id'),nullable=False),
        sa.Column('run_id',sa.String(36),sa.ForeignKey('editorial_runs.id'),nullable=False),
        sa.Column('style_step_hash',sa.String(64),nullable=False),
        sa.Column('input',sa.JSON(),nullable=False),sa.Column('input_hash',sa.String(64),nullable=False),
        sa.Column('status',sa.String(32),nullable=False),sa.Column('fence',sa.Integer(),nullable=False),
        sa.Column('error',sa.String(160),nullable=True),sa.Column('lease',sa.Integer(),nullable=False),
        sa.UniqueConstraint('run_id','style_step_hash',name='uq_style_confirmation_source'))
    op.create_table('style_confirmation_evidence',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('task_id',sa.String(36),sa.ForeignKey('style_confirmation_tasks.id'),nullable=False),
        sa.Column('kind',sa.String(16),nullable=False),sa.Column('data',sa.JSON(),nullable=False),
        sa.Column('data_hash',sa.String(64),nullable=False),
        sa.UniqueConstraint('task_id','kind',name='uq_style_confirmation_evidence_kind'))
    op.create_table('style_confirmation_releases',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('task_id',sa.String(36),sa.ForeignKey('style_confirmation_tasks.id'),nullable=False,unique=True),
        sa.Column('attestation',sa.String(2000),nullable=False))
    bind=op.get_bind()
    if bind.dialect.name!='postgresql': return
    q=bind.dialect.identifier_preparer.quote_schema(bind.exec_driver_sql('SELECT current_schema()').scalar_one())
    for ddl in (source_ddl(q),config_ddl(q),task_ddl(q),evidence_ddl(q),archive_ddl(q)): op.execute(ddl)
    for table in previous().GUARD_TABLES:
        args=','.join("'"+arg+"'" for arg in previous()._arguments(table))
        op.execute(f'CREATE TRIGGER sc_src_{table} BEFORE INSERT OR UPDATE OR DELETE ON {q}.{table} FOR EACH ROW EXECUTE FUNCTION {q}.style_confirmation_source_guard({args})')
    for table in CONFIG_TABLES:
        op.execute(f'CREATE TRIGGER sc_cfg_{table} BEFORE INSERT OR UPDATE OR DELETE ON {q}.{table} FOR EACH ROW EXECUTE FUNCTION {q}.style_confirmation_config_guard()')
    op.execute(f'CREATE TRIGGER style_confirmation_task_guard BEFORE INSERT OR UPDATE OR DELETE ON {q}.style_confirmation_tasks FOR EACH ROW EXECUTE FUNCTION {q}.protect_style_confirmation_task()')
    op.execute(f'CREATE TRIGGER style_confirmation_archive_immutable BEFORE UPDATE OR DELETE ON {q}.archive_history FOR EACH ROW EXECUTE FUNCTION {q}.protect_style_confirmation_archive()')
    for table in ('style_confirmation_evidence','style_confirmation_releases'):
        op.execute(f'CREATE TRIGGER {table}_immutable BEFORE INSERT OR UPDATE OR DELETE ON {q}.{table} FOR EACH ROW EXECUTE FUNCTION {q}.protect_style_confirmation_evidence()')


def downgrade():
    bind=op.get_bind()
    if bind.dialect.name=='postgresql':
        q=bind.dialect.identifier_preparer.quote_schema(bind.exec_driver_sql('SELECT current_schema()').scalar_one())
        tables=sorted(set(previous().GUARD_TABLES+CONFIG_TABLES+('style_confirmation_tasks','style_confirmation_evidence','style_confirmation_releases')))
        names=', '.join(f'{q}.{bind.dialect.identifier_preparer.quote(table)}' for table in tables)
        op.execute(f'LOCK TABLE {names} IN ACCESS EXCLUSIVE MODE NOWAIT')
        if bind.exec_driver_sql(f'SELECT 1 FROM {q}.style_confirmation_tasks LIMIT 1').first():
            raise RuntimeError('Cannot discard style confirmation history')
        for table in previous().GUARD_TABLES: op.execute(f'DROP TRIGGER sc_src_{table} ON {q}.{table}')
        for table in CONFIG_TABLES: op.execute(f'DROP TRIGGER sc_cfg_{table} ON {q}.{table}')
        op.execute(f'DROP TRIGGER style_confirmation_task_guard ON {q}.style_confirmation_tasks')
        op.execute(f'DROP TRIGGER style_confirmation_archive_immutable ON {q}.archive_history')
        for table in ('style_confirmation_evidence','style_confirmation_releases'):
            op.execute(f'DROP TRIGGER {table}_immutable ON {q}.{table}')
        for fn in ('style_confirmation_source_guard','style_confirmation_config_guard','protect_style_confirmation_task','protect_style_confirmation_evidence','protect_style_confirmation_archive'):
            op.execute(f'DROP FUNCTION {q}.{fn}()')
    elif bind.exec_driver_sql('SELECT 1 FROM style_confirmation_tasks LIMIT 1').first():
        raise RuntimeError('Cannot discard style confirmation history')
    op.drop_table('style_confirmation_releases'); op.drop_table('style_confirmation_evidence'); op.drop_table('style_confirmation_tasks')
