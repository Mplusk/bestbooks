"""Append-only audit-attempt evidence; it never grants promotion by itself."""
import copy
import json

import httpx
from sqlalchemy import ForeignKey, Integer, JSON, String, UniqueConstraint, event, select
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, SessionLocal
from .literature import manifest_hash, uid


class ChapterAuditEvidence(Base):
    __tablename__ = 'chapter_audit_evidence'
    __table_args__ = (UniqueConstraint('audit_id', 'fence', 'kind', name='uq_chapter_audit_evidence_attempt_kind'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey('literature_projects.id'), index=True)
    audit_id: Mapped[str] = mapped_column(ForeignKey('literature_chapter_audits.id'), index=True)
    fence: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))
    evidence: Mapped[dict] = mapped_column(JSON)
    evidence_sha256: Mapped[str] = mapped_column(String(64))


@event.listens_for(ChapterAuditEvidence, 'before_update')
@event.listens_for(ChapterAuditEvidence, 'before_delete')
def _immutable(*_args):
    raise ValueError('Chapter audit evidence is immutable')


def transport_label(api):
    """Classify only known exact adapters and known HTTP transports; no secrets."""
    from .adapters import GigaChatAdapter, DeepSeekAdapter, OllamaAdapter, OpenAIAdapter
    if type(api) not in {GigaChatAdapter, DeepSeekAdapter, OllamaAdapter, OpenAIAdapter}:
        return 'unknown'
    client = getattr(api, 'client', None)
    if type(api) is OpenAIAdapter:
        client = getattr(client, '_client', None)
    transport = getattr(client, '_transport', None)
    if type(transport) is httpx.MockTransport:
        return 'test'
    if type(transport) is httpx.HTTPTransport:
        return 'provider'
    return 'unknown'


def provider_transport(value):
    """Only a live provider transport may authorise automated application."""
    return value == 'provider'


def _insert(db, audit, fence, kind, evidence):
    # Never silently truncate a receipt; an incomplete journal must fail closed.
    material = json.dumps(evidence, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    if len(material.encode('utf-8')) > 2_000_000:
        raise ValueError('Audit evidence exceeds safe size')
    row = ChapterAuditEvidence(id=uid(), project_id=audit.project_id, audit_id=audit.id,
        fence=fence, kind=kind, evidence=copy.deepcopy(evidence), evidence_sha256=manifest_hash(evidence))
    db.add(row)
    db.flush()
    return row


def reserve(work, instruction, payload, schema, output_limit, transport):
    from .chapter_audits import ChapterAudit, require_automatic_state
    from .literature import Project
    if transport not in {'provider', 'test'}:
        raise ValueError('Unknown audit transport')
    with SessionLocal.begin() as db:
        require_automatic_state(db, work)
        project_id = work['manifest'].get('project_id')
        locked = db.scalar(select(Project).where(Project.id == project_id).with_for_update(skip_locked=True))
        if not locked: raise ValueError('Audit project is unavailable')
        audit = db.scalar(select(ChapterAudit).where(ChapterAudit.id == work['id']).with_for_update())
        if not audit or audit.status != 'running' or audit.fence != work['fence']:
            raise ValueError('Audit attempt changed')
        require_automatic_state(db, work)
        return _insert(db, audit, work['fence'], 'plan', {
            'version': 1, 'audit_id': audit.id, 'project_id': audit.project_id,
            'fence': work['fence'], 'phase': audit.audit_phase,
            'manifest': work['manifest'], 'binding': work['binding'],
            'instruction': instruction, 'payload': payload, 'schema': schema,
            'output_limit': output_limit, 'transport': transport,
        }).id


def receipt(work, plan_id, result, transport):
    from .chapter_audits import ChapterAudit
    from .literature import Project
    with SessionLocal.begin() as db:
        project_id = work['manifest'].get('project_id')
        locked = db.scalar(select(Project).where(Project.id == project_id).with_for_update(skip_locked=True))
        if not locked: raise ValueError('Audit project is unavailable')
        audit = db.get(ChapterAudit, work['id'])
        plan = db.get(ChapterAuditEvidence, plan_id)
        if (not audit or not plan or plan.kind != 'plan' or plan.audit_id != audit.id
            or plan.fence != work['fence'] or plan.evidence_sha256 != manifest_hash(plan.evidence)
            or plan.evidence.get('transport') != transport):
            raise ValueError('Audit receipt plan mismatch')
        _insert(db, audit, work['fence'], 'receipt', {
            'version': 1, 'plan_id': plan.id, 'plan_sha256': plan.evidence_sha256,
            'transport': transport, 'actual_model': result.model,
            'response_id': result.response_id, 'response_text': result.text,
        })


def verify_live(db, audit):
    """Verify live plan/receipt pairs against both completed branch reports.

    The application database and adapters are trusted; this is not a provider signature.
    Restored ArchiveHistory cannot satisfy this check.
    """
    from .chapter_audits import ChapterReport
    rows = db.scalars(select(ChapterAuditEvidence).where(
        ChapterAuditEvidence.audit_id == audit.id).order_by(ChapterAuditEvidence.fence)).all()
    pairs = {}
    for row in rows:
        if (row.project_id != audit.project_id or row.kind not in {'plan', 'receipt'}
            or type(row.fence) is not int or row.fence < 1
            or not isinstance(row.evidence, dict) or row.evidence_sha256 != manifest_hash(row.evidence)):
            raise ValueError('Invalid audit evidence')
        pair = pairs.setdefault(row.fence, {})
        if row.kind in pair: raise ValueError('Duplicate audit evidence')
        pair[row.kind] = row
    if not pairs or any(set(pair) != {'plan', 'receipt'} for pair in pairs.values()):
        raise ValueError('Incomplete audit attempt')
    seen = set()
    for phase, binding, report in (('primary', audit.binding, audit.primary_report),
                                   ('verification', audit.verification_binding, audit.verification_report)):
        if not isinstance(report, dict) or type(report.get('ledger_fence')) is not int:
            raise ValueError('Audit report lacks attempt')
        fence = report['ledger_fence']
        if fence in seen or fence not in pairs: raise ValueError('Wrong audit attempt')
        seen.add(fence)
        plan, receipt = pairs[fence]['plan'], pairs[fence]['receipt']
        p, r = plan.evidence, receipt.evidence
        if (p.get('version') != 1 or p.get('audit_id') != audit.id
            or p.get('project_id') != audit.project_id or p.get('fence') != fence
            or p.get('phase') != phase or p.get('manifest') != audit.manifest
            or p.get('binding') != binding or not provider_transport(p.get('transport'))
            or r.get('version') != 1 or r.get('plan_id') != plan.id
            or r.get('plan_sha256') != plan.evidence_sha256 or not provider_transport(r.get('transport'))
            or r.get('actual_model') != report.get('actual_model')
            or r.get('response_id') != report.get('response_id')):
            raise ValueError('Audit receipt does not match report')
        try:
            parsed = ChapterReport.model_validate_json(r['response_text']).model_dump()
        except Exception as exc:
            raise ValueError('Invalid audit receipt content') from exc
        if any(report.get(key) != value for key, value in parsed.items()):
            raise ValueError('Audit report differs from response')
