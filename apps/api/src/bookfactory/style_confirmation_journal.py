"""Disabled durable journal for style confirmation; not an acceptance gate."""
import importlib.util
import os
from pathlib import Path
from sqlalchemy import JSON, ForeignKey, Integer, String, UniqueConstraint, event, inspect, text
from sqlalchemy.orm import Mapped, mapped_column
from .db import Base

ENABLED=os.getenv('BOOKFACTORY_STYLE_CONFIRMATION_ENABLED','false').strip().casefold()=='true'


class StyleConfirmationTask(Base):
    __tablename__='style_confirmation_tasks'
    __table_args__=(UniqueConstraint('run_id','style_step_hash',name='uq_style_confirmation_source'),)
    id:Mapped[str]=mapped_column(String(36),primary_key=True)
    project_id:Mapped[str]=mapped_column(ForeignKey('literature_projects.id'))
    scene_id:Mapped[str]=mapped_column(ForeignKey('literature_scenes.id'))
    run_id:Mapped[str]=mapped_column(ForeignKey('editorial_runs.id'))
    style_step_hash:Mapped[str]=mapped_column(String(64))
    input:Mapped[dict]=mapped_column(JSON)
    input_hash:Mapped[str]=mapped_column(String(64))
    status:Mapped[str]=mapped_column(String(32))
    fence:Mapped[int]=mapped_column(Integer)
    error:Mapped[str | None]=mapped_column(String(160),nullable=True)
    lease:Mapped[int]=mapped_column(Integer)


class StyleConfirmationEvidence(Base):
    __tablename__='style_confirmation_evidence'
    __table_args__=(UniqueConstraint('task_id','kind',name='uq_style_confirmation_evidence_kind'),)
    id:Mapped[str]=mapped_column(String(36),primary_key=True)
    task_id:Mapped[str]=mapped_column(ForeignKey('style_confirmation_tasks.id'))
    kind:Mapped[str]=mapped_column(String(16))
    data:Mapped[dict]=mapped_column(JSON)
    data_hash:Mapped[str]=mapped_column(String(64))


class StyleConfirmationRelease(Base):
    __tablename__='style_confirmation_releases'
    id:Mapped[str]=mapped_column(String(36),primary_key=True)
    task_id:Mapped[str]=mapped_column(ForeignKey('style_confirmation_tasks.id'),unique=True)
    attestation:Mapped[str]=mapped_column(String(2000))


@event.listens_for(StyleConfirmationEvidence,'before_update')
@event.listens_for(StyleConfirmationEvidence,'before_delete')
@event.listens_for(StyleConfirmationRelease,'before_update')
@event.listens_for(StyleConfirmationRelease,'before_delete')
@event.listens_for(StyleConfirmationTask,'before_delete')
def _immutable(*_args):
    raise ValueError('Style confirmation history is immutable')


@event.listens_for(StyleConfirmationTask,'before_update')
def _task_input_immutable(_mapper,_connection,target):
    state=inspect(target)
    if any(state.attrs[key].history.has_changes() for key in ('id','project_id','scene_id','run_id','style_step_hash','input','input_hash')):
        raise ValueError('Style confirmation input is immutable')


def installed(db,*,require_enabled=True):
    """Check real PostgreSQL DDL, not just a feature switch or revision."""
    if (require_enabled and not ENABLED) or db.get_bind().dialect.name!='postgresql': return False
    try:
        from . import specialist_source_guard, semantic_source_guard
        if not specialist_source_guard.installed(db,require_enabled=False): return False
        schema=db.scalar(text('SELECT current_schema()'))
        q=db.get_bind().dialect.identifier_preparer.quote_schema(schema)
        path=Path(__file__).parents[2]/'alembic'/'versions'/'0081_style_confirmation_journal.py'
        spec=importlib.util.spec_from_file_location('bf_style_confirmation_81',path)
        if not spec or not spec.loader: return False
        module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        bodies={'style_confirmation_source_guard':module.source_ddl(q).split('$$')[1].strip(),
                'style_confirmation_config_guard':module.config_ddl(q).split('$$')[1].strip(),
                'protect_style_confirmation_task':module.task_ddl(q).split('$$')[1].strip(),
                'protect_style_confirmation_evidence':module.evidence_ddl(q).split('$$')[1].strip(),
                'protect_style_confirmation_archive':module.archive_ddl(q).split('$$')[1].strip()}
        functions=db.execute(text('''SELECT p.proname,p.prosrc,p.proconfig,p.prosecdef FROM pg_catalog.pg_proc p
            JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname=current_schema() AND p.pronargs=0
            AND p.proname IN ('style_confirmation_source_guard','style_confirmation_config_guard',
                              'protect_style_confirmation_task','protect_style_confirmation_evidence','protect_style_confirmation_archive')''')).all()
        if len(functions)!=len(bodies) or {row[0] for row in functions}!=set(bodies): return False
        if any(not isinstance(body,str) or body.strip()!=bodies[name] or cfg!=['search_path=pg_catalog'] or sec
               for name,body,cfg,sec in functions): return False
        rows=db.execute(text('''SELECT c.relname,t.tgname,p.proname,t.tgtype,t.tgargs FROM pg_catalog.pg_trigger t
            JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid JOIN pg_catalog.pg_namespace pn ON pn.oid=p.pronamespace
            WHERE n.nspname=current_schema() AND pn.nspname=current_schema() AND NOT t.tgisinternal
              AND t.tgenabled IN ('O','A') AND t.tgqual IS NULL AND
              (t.tgname=('sc_src_'||c.relname) OR t.tgname=('sc_cfg_'||c.relname)
               OR t.tgname IN ('style_confirmation_task_guard','style_confirmation_evidence_immutable','style_confirmation_releases_immutable','style_confirmation_archive_immutable'))''')).all()
        expected={(table,'sc_src_'+table,'style_confirmation_source_guard',31,
                   b''.join(x.encode()+b'\0' for x in semantic_source_guard.arguments(table)))
                  for table in semantic_source_guard.GUARD_TABLES}
        expected|={(table,'sc_cfg_'+table,'style_confirmation_config_guard',31,b'') for table in module.CONFIG_TABLES}
        expected|={('style_confirmation_tasks','style_confirmation_task_guard','protect_style_confirmation_task',31,b''),
                   ('archive_history','style_confirmation_archive_immutable','protect_style_confirmation_archive',27,b''),
                   ('style_confirmation_evidence','style_confirmation_evidence_immutable','protect_style_confirmation_evidence',31,b''),
                   ('style_confirmation_releases','style_confirmation_releases_immutable','protect_style_confirmation_evidence',31,b'')}
        return len(rows)==len(expected) and {(a,b,c,d,bytes(e)) for a,b,c,d,e in rows}==expected
    except (OSError,ValueError,TypeError,AttributeError,ImportError,IndexError):
        return False
