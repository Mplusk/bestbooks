"""Fence specialist inputs between the wire checkpoint and a captured response."""
import importlib.util
from pathlib import Path
from alembic import op
import sqlalchemy as sa

revision='0079_specialist_source_guard'
down_revision='0078_scene_local_checkpoints'
branch_labels=None
depends_on=None


def previous():
    spec=importlib.util.spec_from_file_location('bf_specialist_prev',Path(__file__).with_name('0073_semantic_source_guard.py'))
    module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module


CONFIG_TABLES=('provider_connections','model_catalog','routing_revisions','workspace_config_revisions','capability_revisions')


def source_ddl(q):
    source=previous().function_ddl(q).replace('semantic_source_write_guard','specialist_source_write_guard')
    position=source.index("        IF current_setting('transaction_isolation')")
    source=source[:position]+f'''        IF TG_TABLE_NAME='editorial_runs' AND TG_OP='UPDATE' THEN
            IF NEW.status IN ('running','pause_requested','cancel_requested','unknown_remote_outcome') AND
               (to_jsonb(OLD)-'status'-'error'-'lease'-'due'-'fence') =
               (to_jsonb(NEW)-'status'-'error'-'lease'-'due'-'fence') AND
               (NEW.fence=OLD.fence OR (NEW.status='unknown_remote_outcome' AND NEW.fence=OLD.fence+1)) AND
               EXISTS (SELECT 1 FROM {q}.specialist_source_fences f WHERE f.run_id=OLD.id AND f.status IN ('running','unknown_remote_outcome')) THEN
                RETURN NEW;
            END IF;
        END IF;
''' + source[position:]
    start=source.index('IF EXISTS (SELECT 1 FROM '+q+'.semantic_pair_tasks task')
    end=source.index("                    RAISE EXCEPTION 'Semantic source guard active'",start)
    source=source[:start]+f'''IF EXISTS (SELECT 1 FROM {q}.specialist_source_fences fence
                    WHERE fence.project_id=project_ref AND fence.status IN ('running','unknown_remote_outcome')
                    AND NOT EXISTS (SELECT 1 FROM {q}.specialist_source_fence_releases release
                                    WHERE release.fence_id=fence.id)) THEN
''' + source[end:]
    return source


def config_ddl(q):
    return f'''CREATE FUNCTION {q}.specialist_config_write_guard() RETURNS trigger AS $$
    BEGIN
        IF current_setting('transaction_isolation') <> 'read committed' THEN
            RAISE EXCEPTION 'Specialist configuration requires READ COMMITTED' USING ERRCODE='40001';
        END IF;
        IF NOT pg_try_advisory_xact_lock(18695673560544068) THEN
            RAISE EXCEPTION 'Specialist configuration busy' USING ERRCODE='40001';
        END IF;
        IF EXISTS (SELECT 1 FROM {q}.specialist_source_fences f
                   WHERE f.status IN ('running','unknown_remote_outcome') AND NOT EXISTS
                   (SELECT 1 FROM {q}.specialist_source_fence_releases r WHERE r.fence_id=f.id)) THEN
            RAISE EXCEPTION 'Specialist disclosure active' USING ERRCODE='55000';
        END IF;
        IF TG_OP='DELETE' THEN RETURN OLD; END IF; RETURN NEW;
    END; $$ LANGUAGE plpgsql SET search_path = pg_catalog'''


def evidence_ddl(q):
    return f'''CREATE FUNCTION {q}.specialist_source_fence_immutable() RETURNS trigger AS $$
    BEGIN
        IF TG_TABLE_NAME='specialist_source_fence_releases' OR TG_OP='DELETE' THEN
            RAISE EXCEPTION 'Specialist source fence is immutable';
        END IF;
        IF OLD.id IS DISTINCT FROM NEW.id OR OLD.project_id IS DISTINCT FROM NEW.project_id OR
           OLD.run_id IS DISTINCT FROM NEW.run_id OR OLD.fence IS DISTINCT FROM NEW.fence OR
           OLD.wire_id IS DISTINCT FROM NEW.wire_id OR OLD.wire_hash IS DISTINCT FROM NEW.wire_hash OR
           OLD.status<>'running' OR NEW.status NOT IN ('completed','unknown_remote_outcome') THEN
            RAISE EXCEPTION 'Specialist source fence is immutable';
        END IF;
        RETURN NEW;
    END; $$ LANGUAGE plpgsql SET search_path = pg_catalog'''


def upgrade():
    op.create_table('specialist_source_fences',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('project_id',sa.String(36),sa.ForeignKey('literature_projects.id'),nullable=False),
        sa.Column('run_id',sa.String(36),sa.ForeignKey('editorial_runs.id'),nullable=False),
        sa.Column('fence',sa.Integer,nullable=False),sa.Column('wire_id',sa.String(36),nullable=False),
        sa.Column('wire_hash',sa.String(64),nullable=False),sa.Column('status',sa.String(32),nullable=False),
        sa.UniqueConstraint('run_id','fence',name='uq_specialist_source_run_fence'))
    op.create_table('specialist_source_fence_releases',
        sa.Column('id',sa.String(36),primary_key=True),
        sa.Column('fence_id',sa.String(36),sa.ForeignKey('specialist_source_fences.id'),unique=True,nullable=False),
        sa.Column('attestation',sa.String(2000),nullable=False))
    bind=op.get_bind()
    if bind.dialect.name!='postgresql': return
    q=bind.dialect.identifier_preparer.quote_schema(bind.exec_driver_sql('SELECT current_schema()').scalar_one())
    op.execute(source_ddl(q)); op.execute(config_ddl(q)); op.execute(evidence_ddl(q))
    for table in previous().GUARD_TABLES:
        args=','.join("'"+arg+"'" for arg in previous()._arguments(table))
        op.execute(f'CREATE TRIGGER sp_src_{table} BEFORE INSERT OR UPDATE OR DELETE ON {q}.{table} FOR EACH ROW EXECUTE FUNCTION {q}.specialist_source_write_guard({args})')
    for table in CONFIG_TABLES:
        op.execute(f'CREATE TRIGGER sp_cfg_{table} BEFORE INSERT OR UPDATE OR DELETE ON {q}.{table} FOR EACH ROW EXECUTE FUNCTION {q}.specialist_config_write_guard()')
    for table in ('specialist_source_fences','specialist_source_fence_releases'):
        op.execute(f'CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {q}.{table} FOR EACH ROW EXECUTE FUNCTION {q}.specialist_source_fence_immutable()')


def downgrade():
    bind=op.get_bind()
    if bind.dialect.name=='postgresql':
        q=bind.dialect.identifier_preparer.quote_schema(bind.exec_driver_sql('SELECT current_schema()').scalar_one())
        tables=sorted(set(previous().GUARD_TABLES+CONFIG_TABLES+('specialist_source_fences','specialist_source_fence_releases')))
        names=', '.join(f'{q}.{bind.dialect.identifier_preparer.quote(table)}' for table in tables)
        op.execute(f'LOCK TABLE {names} IN ACCESS EXCLUSIVE MODE NOWAIT')
        if bind.exec_driver_sql(f'SELECT 1 FROM {q}.specialist_source_fences LIMIT 1').first():
            raise RuntimeError('Cannot discard specialist source fence history')
        for table in previous().GUARD_TABLES: op.execute(f'DROP TRIGGER sp_src_{table} ON {q}.{table}')
        for table in CONFIG_TABLES: op.execute(f'DROP TRIGGER sp_cfg_{table} ON {q}.{table}')
        for table in ('specialist_source_fences','specialist_source_fence_releases'):
            op.execute(f'DROP TRIGGER {table}_immutable ON {q}.{table}')
        for function in ('specialist_source_write_guard','specialist_config_write_guard','specialist_source_fence_immutable'):
            op.execute(f'DROP FUNCTION {q}.{function}()')
    elif bind.exec_driver_sql('SELECT 1 FROM specialist_source_fences LIMIT 1').first():
        raise RuntimeError('Cannot discard specialist source fence history')
    op.drop_table('specialist_source_fence_releases'); op.drop_table('specialist_source_fences')
