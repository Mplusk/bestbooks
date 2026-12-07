"""Fail-closed readiness and exclusive source fence for batch disclosure."""
import importlib.util
import re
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
        # A disclosure proof is only trustworthy while its original intent,
        # results, wire receipts and operator releases remain append-only.
        old_definitions=(
            ('0067_batch_disclosure_intents.py','protect_batch_disclosure_intent','batch_disclosure_intent_immutable','batch_disclosure_intents'),
            ('0069_batch_disclosure_results.py','protect_batch_disclosure_result','batch_disclosure_result_immutable','batch_disclosure_results'),
            ('0070_batch_disclosure_dispatch.py','protect_batch_disclosure_wire','batch_disclosure_wire_immutable','batch_disclosure_wires'),
            ('0071_batch_disclosure_releases.py','protect_batch_disclosure_release','batch_disclosure_release_immutable','batch_disclosure_releases'),
        )
        old_expected={}
        for filename,function,trigger,table in old_definitions:
            content=(path.parent/filename).read_text(encoding='utf-8')
            match=re.search(re.escape(function)+r'\(\) RETURNS trigger AS \$\$(.*?)\$\$',content,re.DOTALL)
            if not match: return False
            old_expected[trigger]=(table,function,match.group(1).strip())
        old_rows=db.execute(text('''SELECT c.relname,t.tgname,p.proname,p.prosrc,t.tgtype,t.tgargs,p.prosecdef,p.proconfig
            FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid
            JOIN pg_catalog.pg_namespace pn ON pn.oid=p.pronamespace
            WHERE n.nspname=current_schema() AND pn.nspname=current_schema() AND NOT t.tgisinternal
              AND t.tgenabled IN ('O','A') AND t.tgqual IS NULL AND p.pronargs=0
              AND t.tgname IN ('batch_disclosure_intent_immutable','batch_disclosure_result_immutable',
                               'batch_disclosure_wire_immutable','batch_disclosure_release_immutable')''')).all()
        if len(old_rows)!=len(old_expected): return False
        for table,trigger,function,body,event,args,security,config in old_rows:
            if (trigger not in old_expected or (table,function,body.strip())!=old_expected[trigger]
                or event!=27 or bytes(args)!=b'' or security or config is not None): return False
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


def lock(db, project_id, *, completing_task_id=None, completing_specialist_fence=None):
    """Fence configuration and project writes for a short database transaction."""
    if not installed(db) or not isinstance(project_id,str) or not project_id:
        return False
    from . import providers
    if not providers.try_lock_model_configuration(db, completing_batch_task=completing_task_id,
                                                   completing_specialist_fence=completing_specialist_fence):
        return False
    return bool(db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtextextended('bookfactory:semantic-source:'||:project,0))"),
                          {'project':project_id}))
