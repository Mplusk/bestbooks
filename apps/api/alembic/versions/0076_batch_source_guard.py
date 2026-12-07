"""Fence batch disclosure source/config writes during uncertain network I/O."""
import importlib.util
from pathlib import Path
from alembic import op
import sqlalchemy as sa

revision = '0076_batch_source_guard'
down_revision = '0075_literary_commit_guard'
branch_labels = None
depends_on = None

CONFIG_TABLES = ('provider_connections', 'model_catalog', 'routing_revisions',
                 'workspace_config_revisions', 'capability_revisions')


def previous():
    path = Path(__file__).with_name('0073_semantic_source_guard.py')
    spec = importlib.util.spec_from_file_location('bf_0073_batch_source', path)
    if not spec or not spec.loader:
        raise RuntimeError('Missing source guard migration')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def source_ddl(q):
    source = previous().function_ddl(q).replace('semantic_source_write_guard', 'batch_source_write_guard')
    position = source.index("        IF current_setting('transaction_isolation')")
    source = source[:position] + f'''        -- Permit only control-state transitions of the fenced Run. Text,
        -- routing and provenance must stay unchanged, even on cancellation.
        IF TG_TABLE_NAME='editorial_runs' AND TG_OP='UPDATE' THEN
          IF NEW.status IN ('running','pause_requested','cancel_requested','unknown_remote_outcome')
           AND (to_jsonb(OLD)-'status'-'error'-'lease'-'due'-'fence') =
               (to_jsonb(NEW)-'status'-'error'-'lease'-'due'-'fence')
           AND (NEW.fence=OLD.fence OR (NEW.status='unknown_remote_outcome' AND NEW.fence=OLD.fence+1))
           AND (EXISTS (SELECT 1 FROM {q}.batch_writer_fences f WHERE f.run_id=OLD.id
                        AND f.status IN ('running','unknown_remote_outcome'))
                OR EXISTS (SELECT 1 FROM {q}.batch_disclosure_tasks t
                           JOIN {q}.batch_disclosure_intents i ON i.id=t.intent_id
                           WHERE i.run_id=OLD.id AND t.status IN ('running','unknown_remote_outcome'))) THEN
            RETURN NEW;
          END IF;
        END IF;
''' + source[position:]
    start = source.index('IF EXISTS (SELECT 1 FROM ' + q + '.semantic_pair_tasks task')
    end = source.index("                    RAISE EXCEPTION 'Semantic source guard active'", start)
    source = source[:start] + f'''IF EXISTS (SELECT 1 FROM {q}.batch_disclosure_tasks task
                    WHERE task.project_id=project_ref AND (task.status='running' OR
                        (task.status='unknown_remote_outcome' AND NOT EXISTS
                            (SELECT 1 FROM {q}.batch_disclosure_releases release
                             WHERE release.task_id=task.id AND release.fence=task.fence))))
                OR EXISTS (SELECT 1 FROM {q}.batch_writer_fences fence
                    WHERE fence.project_id=project_ref AND fence.status IN ('running','unknown_remote_outcome')
                      AND NOT EXISTS (SELECT 1 FROM {q}.batch_writer_fence_releases release
                                      WHERE release.fence_id=fence.id)) THEN
''' + source[end:]
    return source


def config_ddl(q):
    return f'''CREATE FUNCTION {q}.batch_config_write_guard() RETURNS trigger AS $$
    BEGIN
        IF current_setting('transaction_isolation') <> 'read committed' THEN
            RAISE EXCEPTION 'Batch configuration requires READ COMMITTED' USING ERRCODE='40001';
        END IF;
        IF NOT pg_try_advisory_xact_lock(18695673560544068) THEN
            RAISE EXCEPTION 'Batch configuration busy' USING ERRCODE='40001';
        END IF;
        IF EXISTS (SELECT 1 FROM {q}.batch_disclosure_tasks task
                   WHERE task.status='running' OR (task.status='unknown_remote_outcome' AND NOT EXISTS
                       (SELECT 1 FROM {q}.batch_disclosure_releases release
                        WHERE release.task_id=task.id AND release.fence=task.fence)))
           OR EXISTS (SELECT 1 FROM {q}.batch_writer_fences fence
                      WHERE fence.status IN ('running','unknown_remote_outcome') AND NOT EXISTS
                          (SELECT 1 FROM {q}.batch_writer_fence_releases release WHERE release.fence_id=fence.id)) THEN
            RAISE EXCEPTION 'Batch disclosure active' USING ERRCODE='55000';
        END IF;
        IF TG_OP='DELETE' THEN RETURN OLD; END IF;
        RETURN NEW;
    END; $$ LANGUAGE plpgsql SET search_path = pg_catalog'''


def evidence_ddl(q):
    return f'''CREATE FUNCTION {q}.batch_writer_evidence_guard() RETURNS trigger AS $$
    BEGIN
        IF TG_TABLE_NAME='batch_writer_fence_releases' THEN
            RAISE EXCEPTION 'Batch writer release is immutable';
        END IF;
        IF TG_OP='DELETE' OR OLD.id IS DISTINCT FROM NEW.id OR
           OLD.project_id IS DISTINCT FROM NEW.project_id OR OLD.run_id IS DISTINCT FROM NEW.run_id OR
           OLD.fence IS DISTINCT FROM NEW.fence OR OLD.status<>'running' OR
           NEW.status NOT IN ('completed','unknown_remote_outcome') THEN
            RAISE EXCEPTION 'Batch writer fence is immutable';
        END IF;
        RETURN NEW;
    END; $$ LANGUAGE plpgsql SET search_path = pg_catalog'''


def upgrade():
    bind = op.get_bind()
    op.create_table('batch_writer_fences',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),sa.ForeignKey('literature_projects.id'),nullable=False),
        sa.Column('run_id',sa.String(36),sa.ForeignKey('editorial_runs.id'),nullable=False),
        sa.Column('fence',sa.Integer,nullable=False),sa.Column('status',sa.String(32),nullable=False),
        sa.UniqueConstraint('run_id','fence',name='uq_batch_writer_run_fence'))
    op.create_table('batch_writer_fence_releases',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('fence_id',sa.String(36),sa.ForeignKey('batch_writer_fences.id'),nullable=False,unique=True),
        sa.Column('attestation',sa.String(2000),nullable=False))
    if bind.dialect.name != 'postgresql':
        return
    schema = bind.exec_driver_sql('SELECT current_schema()').scalar_one()
    q = bind.dialect.identifier_preparer.quote_schema(schema)
    op.execute(source_ddl(q)); op.execute(config_ddl(q)); op.execute(evidence_ddl(q))
    for table in ('batch_writer_fences','batch_writer_fence_releases'):
        op.execute(f'CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {q}.{table} '
                   f'FOR EACH ROW EXECUTE FUNCTION {q}.batch_writer_evidence_guard()')
    old = previous()
    for table in old.GUARD_TABLES:
        args = ','.join("'" + arg + "'" for arg in old._arguments(table))
        op.execute(f'CREATE TRIGGER batch_source_guard_{table} BEFORE INSERT OR UPDATE OR DELETE ON {q}.{table} '
                   f'FOR EACH ROW EXECUTE FUNCTION {q}.batch_source_write_guard({args})')
    for table in CONFIG_TABLES:
        op.execute(f'CREATE TRIGGER batch_config_guard_{table} BEFORE INSERT OR UPDATE OR DELETE ON {q}.{table} '
                   f'FOR EACH ROW EXECUTE FUNCTION {q}.batch_config_write_guard()')


def downgrade():
    bind = op.get_bind()
    if bind.dialect.name != 'postgresql':
        if bind.exec_driver_sql('SELECT 1 FROM batch_writer_fences LIMIT 1').first():
            raise RuntimeError('Cannot discard batch writer fence history')
        op.drop_table('batch_writer_fence_releases'); op.drop_table('batch_writer_fences')
        return
    schema = bind.exec_driver_sql('SELECT current_schema()').scalar_one()
    q = bind.dialect.identifier_preparer.quote_schema(schema)
    # Prevent a task/fence from being created between the emptiness check and
    # removal of its guards. Lock all affected tables together before reading;
    # NOWAIT makes concurrent work abort the rollback rather than risk a deadlock.
    tables = sorted(set(previous().GUARD_TABLES + CONFIG_TABLES + (
        'batch_disclosure_tasks', 'batch_writer_fences', 'batch_writer_fence_releases')))
    quoted = ', '.join(f'{q}.{bind.dialect.identifier_preparer.quote(table)}' for table in tables)
    op.execute(f'LOCK TABLE {quoted} IN ACCESS EXCLUSIVE MODE NOWAIT')
    if (bind.exec_driver_sql(f"SELECT 1 FROM {q}.batch_disclosure_tasks WHERE status IN ('running','unknown_remote_outcome') LIMIT 1").first()
        or bind.exec_driver_sql(f"SELECT 1 FROM {q}.batch_writer_fences LIMIT 1").first()):
        raise RuntimeError('Cannot remove active batch disclosure guard')
    for table in previous().GUARD_TABLES:
        op.execute(f'DROP TRIGGER IF EXISTS batch_source_guard_{table} ON {q}.{table}')
    for table in CONFIG_TABLES:
        op.execute(f'DROP TRIGGER IF EXISTS batch_config_guard_{table} ON {q}.{table}')
    for table in ('batch_writer_fences','batch_writer_fence_releases'):
        op.execute(f'DROP TRIGGER IF EXISTS {table}_immutable ON {q}.{table}')
    op.execute(f'DROP FUNCTION {q}.batch_writer_evidence_guard()')
    op.execute(f'DROP FUNCTION {q}.batch_source_write_guard()')
    op.execute(f'DROP FUNCTION {q}.batch_config_write_guard()')
    op.drop_table('batch_writer_fence_releases',schema=schema); op.drop_table('batch_writer_fences',schema=schema)
