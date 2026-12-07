"""Fail-closed readiness and exclusive source fence for batch disclosure."""
import importlib.util
from pathlib import Path
from sqlalchemy import text


def installed(db):
    if db.get_bind().dialect.name != 'postgresql':
        return False
    try:
        from . import semantic_source_guard
        if not semantic_source_guard.installed(db):
            return False
        schema = db.scalar(text('SELECT current_schema()'))
        q = db.get_bind().dialect.identifier_preparer.quote_schema(schema)
        path = Path(__file__).parents[2] / 'alembic' / 'versions' / '0076_batch_source_guard.py'
        spec = importlib.util.spec_from_file_location('bf_0076_batch_guard', path)
        if not spec or not spec.loader:
            return False
        module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        bodies = {'batch_source_write_guard': module.source_ddl(q).split('$$')[1].strip(),
                  'batch_config_write_guard': module.config_ddl(q).split('$$')[1].strip(),
                  'batch_writer_evidence_guard': module.evidence_ddl(q).split('$$')[1].strip()}
        rows = db.execute(text('''SELECT p.proname,p.prosrc,p.proconfig,p.prosecdef
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname=current_schema() AND p.pronargs=0
            AND p.proname IN ('batch_source_write_guard','batch_config_write_guard','batch_writer_evidence_guard')''')).all()
        if len(rows) != 3 or {r[0] for r in rows} != set(bodies):
            return False
        if any(not isinstance(body,str) or body.strip()!=bodies[name] or cfg!=['search_path=pg_catalog'] or sec
               for name,body,cfg,sec in rows):
            return False
        guards = db.execute(text('''SELECT c.relname,t.tgname,p.proname,t.tgargs
            FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid
            JOIN pg_catalog.pg_namespace pn ON pn.oid=p.pronamespace
            WHERE n.nspname=current_schema() AND pn.nspname=current_schema()
              AND NOT t.tgisinternal AND t.tgenabled IN ('O','A') AND t.tgtype=31 AND t.tgqual IS NULL
              AND (t.tgname=('batch_source_guard_'||c.relname) OR t.tgname=('batch_config_guard_'||c.relname))''')).all()
        expected = {(table,'batch_source_guard_'+table,'batch_source_write_guard',
                     b''.join(v.encode()+b'\0' for v in semantic_source_guard.arguments(table)))
                    for table in semantic_source_guard.GUARD_TABLES}
        expected |= {(table,'batch_config_guard_'+table,'batch_config_write_guard',b'') for table in module.CONFIG_TABLES}
        if len(guards)!=len(expected) or {(a,b,c,bytes(d)) for a,b,c,d in guards}!=expected:
            return False
        immutable = db.execute(text('''SELECT c.relname,t.tgname,p.proname,t.tgtype,t.tgargs
            FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid
            JOIN pg_catalog.pg_namespace pn ON pn.oid=p.pronamespace
            WHERE n.nspname=current_schema() AND pn.nspname=current_schema() AND NOT t.tgisinternal
              AND t.tgenabled IN ('O','A') AND t.tgqual IS NULL
              AND t.tgname IN ('batch_writer_fences_immutable','batch_writer_fence_releases_immutable')''')).all()
        required={(table,table+'_immutable','batch_writer_evidence_guard',27,b'')
                  for table in ('batch_writer_fences','batch_writer_fence_releases')}
        return len(immutable)==len(required) and {(a,b,c,d,bytes(e)) for a,b,c,d,e in immutable}==required
    except (OSError,ValueError,TypeError,AttributeError,ImportError,IndexError):
        return False


def lock(db, project_id):
    """Fence configuration and project writes for a short database transaction."""
    if not installed(db) or not isinstance(project_id,str) or not project_id:
        return False
    from . import providers
    if not providers.try_lock_model_configuration(db):
        return False
    return bool(db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtextextended('bookfactory:semantic-source:'||:project,0))"),
                          {'project':project_id}))
