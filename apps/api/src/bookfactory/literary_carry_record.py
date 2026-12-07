"""Append-only advisory observations; a record alone never authorizes reuse."""
import copy
import importlib.util
import os
from pathlib import Path
from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint, event, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Mapped, mapped_column

from . import literature, literary_carry_proof
from .db import Base

ENABLED = os.getenv('BOOKFACTORY_LITERARY_CARRY_RECORD_ENABLED', 'false').strip().casefold() == 'true'
REUSE_ENABLED = os.getenv('BOOKFACTORY_LITERARY_CARRY_REUSE_ENABLED', 'false').strip().casefold() == 'true'


class LiteraryCarryRecord(Base):
    __tablename__ = 'literary_carry_records'
    __table_args__ = (UniqueConstraint('project_id', 'audit_id', 'new_canon_head_id',
                                       name='uq_literary_carry_audit_head'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=literature.uid)
    project_id: Mapped[str] = mapped_column(ForeignKey('literature_projects.id'), index=True)
    audit_id: Mapped[str] = mapped_column(ForeignKey('literature_chapter_audits.id'))
    new_canon_head_id: Mapped[str] = mapped_column(ForeignKey('literature_canon_commits.id'))
    proof: Mapped[dict] = mapped_column(JSON)
    proof_hash: Mapped[str] = mapped_column(String(64))


@event.listens_for(LiteraryCarryRecord, 'before_update')
@event.listens_for(LiteraryCarryRecord, 'before_delete')
def _immutable(*_args):
    raise ValueError('Literary carry record is immutable')


def prepare(db, project_id, audit_id):
    """Record only a newly rebuilt live proof inside the caller's short transaction.

    The feature remains disabled until its PostgreSQL, provider and archive
    checks are complete. Never start a model call inside this transaction.
    """
    if not ENABLED:
        raise ValueError('Literary carry recording is disabled')
    proof=literary_carry_proof.inspect_locked(db, project_id, audit_id)
    if (not isinstance(proof,dict) or proof.get('version')!='live-neighbor-literary-proof-v1'
        or proof.get('project_id')!=project_id or proof.get('audit_id')!=audit_id
        or proof.get('can_reuse_checks') is not False or not isinstance(proof.get('new_canon_head_id'),str)):
        raise ValueError('Invalid literary observation')
    digest=literature.manifest_hash(proof)
    row=db.scalar(select(LiteraryCarryRecord).where(LiteraryCarryRecord.project_id==project_id,
        LiteraryCarryRecord.audit_id==audit_id,
        LiteraryCarryRecord.new_canon_head_id==proof['new_canon_head_id']))
    if row:
        if row.proof!=proof or row.proof_hash!=digest:
            raise ValueError('Literary observation changed')
        return row
    row=LiteraryCarryRecord(project_id=project_id,audit_id=audit_id,
        new_canon_head_id=proof['new_canon_head_id'],proof=copy.deepcopy(proof),proof_hash=digest)
    db.add(row); db.flush()
    return row


def verify_live(db, record):
    """Rebuild under guards; hashes or imported data cannot authorize reuse."""
    if not ENABLED or not isinstance(record,LiteraryCarryRecord):
        raise ValueError('Literary carry recording is disabled')
    identifier=record.id
    project_id=record.project_id
    audit_id=record.audit_id
    if literature.manifest_hash(record.proof)!=record.proof_hash:
        raise ValueError('Literary observation is damaged')
    proof=literary_carry_proof.inspect_locked(db,project_id,audit_id)
    stored=db.scalar(select(LiteraryCarryRecord).where(LiteraryCarryRecord.id==identifier,
        LiteraryCarryRecord.project_id==project_id,LiteraryCarryRecord.audit_id==audit_id)
        .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if (not stored or literature.manifest_hash(stored.proof)!=stored.proof_hash
        or proof!=stored.proof or proof.get('new_canon_head_id')!=stored.new_canon_head_id):
        raise ValueError('Literary observation is stale')
    return {'verified':True,'can_reuse_checks':False}


def record_guard_installed(db):
    """Reject missing, disabled or altered immutability and uniqueness guards."""
    if db.get_bind().dialect.name!='postgresql': return False
    try:
        schema=db.scalar(text('SELECT current_schema()'))
        q=db.get_bind().dialect.identifier_preparer.quote_schema(schema)
        path=Path(__file__).parents[2]/'alembic'/'versions'/'0077_semantic_carry.py'
        spec=importlib.util.spec_from_file_location('bookfactory_carry_migration_77',path)
        module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
        expected=module.function_ddl(q).split('$$')[1].strip()
        rows=db.execute(text('''SELECT p.prosrc,p.prosecdef,p.proconfig,t.tgtype,t.tgargs
          FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
          JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
          JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid JOIN pg_catalog.pg_namespace pn ON pn.oid=p.pronamespace
          WHERE n.nspname=current_schema() AND pn.nspname=current_schema() AND c.relname='literary_carry_records'
          AND t.tgname='literary_carry_record_immutable' AND p.proname='protect_literary_carry_record'
          AND NOT t.tgisinternal AND t.tgenabled IN ('O','A') AND t.tgqual IS NULL AND p.pronargs=0''')).all()
        if (len(rows)!=1 or rows[0][0].strip()!=expected or rows[0][1] or rows[0][2] is not None
            or rows[0][3]!=27 or bytes(rows[0][4])!=b''): return False
        unique=db.scalar(text('''SELECT count(*) FROM pg_catalog.pg_constraint con
          JOIN pg_catalog.pg_class c ON c.oid=con.conrelid JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
          JOIN pg_catalog.pg_index i ON i.indexrelid=con.conindid
          WHERE n.nspname=current_schema() AND c.relname='literary_carry_records' AND con.contype='u'
          AND con.convalidated AND NOT con.condeferrable AND i.indisvalid AND i.indisready
          AND ARRAY(SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY AS k(attnum,ord)
            JOIN pg_catalog.pg_attribute a ON a.attrelid=c.oid AND a.attnum=k.attnum ORDER BY k.ord)
            =ARRAY['project_id','audit_id','new_canon_head_id']::text[]'''))
        return unique==1
    except (OSError,ValueError,TypeError,AttributeError,ImportError,IndexError):
        return False


def _lock_record_table(db):
    if db.get_bind().dialect.name!='postgresql': return None
    try:
        # Prevent concurrent DDL or direct INSERT/UPDATE between the guard
        # inspection and proof reuse. Never wait while holding other locks.
        with db.begin_nested():
            db.execute(text('LOCK TABLE literary_carry_records IN SHARE MODE NOWAIT'))
    except DBAPIError:
        return False
    return True


def reuse_for_audit(db, audit):
    """Return the record only after complete live re-verification under the fence."""
    if not ENABLED or not REUSE_ENABLED or any((db.new,db.dirty,db.deleted)) or not _lock_record_table(db):
        return None
    if not record_guard_installed(db): return None
    from .branches import main_branch
    branch=main_branch(db,audit.project_id)
    rows=db.scalars(select(LiteraryCarryRecord).where(LiteraryCarryRecord.project_id==audit.project_id,
        LiteraryCarryRecord.audit_id==audit.id,LiteraryCarryRecord.new_canon_head_id==branch.canon_head_id)).all()
    if len(rows)!=1: return None
    try:
        verified=verify_live(db,rows[0])
        return rows[0] if verified=={'verified':True,'can_reuse_checks':False} else None
    except (ValueError,TypeError,KeyError,AttributeError):
        return None
