"""Append-only advisory observations; a record alone never authorizes reuse."""
import copy
import os
from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint, event, select
from sqlalchemy.orm import Mapped, mapped_column

from . import literature, literary_carry_proof
from .db import Base

ENABLED = os.getenv('BOOKFACTORY_LITERARY_CARRY_RECORD_ENABLED', 'false').strip().casefold() == 'true'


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
