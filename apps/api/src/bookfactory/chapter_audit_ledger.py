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


def reserve(work, instruction, payload, schema, output_limit, transport, *, session_factory=None):
    from .chapter_audits import ChapterAudit, require_automatic_state
    from . import lqe_chapters
    from .literature import Project
    literary = work['manifest'].get('kind') == lqe_chapters.KIND
    if transport not in ({'provider', 'test', 'unknown'} if literary else {'provider', 'test'}):
        raise ValueError('Unknown audit transport')
    with (session_factory or SessionLocal).begin() as db:
        if work.get('automatic_campaign_id'):
            require_automatic_state(db, work)
        project_id = work['manifest'].get('project_id')
        locked = db.scalar(select(Project).where(Project.id == project_id).with_for_update(skip_locked=True))
        if not locked: raise ValueError('Audit project is unavailable')
        audit = db.scalar(select(ChapterAudit).where(ChapterAudit.id == work['id']).with_for_update())
        if not audit or audit.status != 'running' or audit.fence != work['fence']:
            raise ValueError('Audit attempt changed')
        if work.get('automatic_campaign_id'):
            require_automatic_state(db, work)
        elif literary:
            # Pin the entire current input and route while holding the same
            # project/audit locks as claim. Never hold this transaction over a
            # network call. The receipt is evidence, not permission to reuse.
            from .literature import manifest_hash
            from .independent_audits import current
            from .campaigns import chapter
            from .providers import get_binding, require_operation
            from fastapi import HTTPException
            try:
                ch = chapter(db, audit.project_id, audit.chapter_id)
                selected = audit.verification_binding if audit.audit_phase == 'verification' else audit.binding
                conn, model, family = get_binding(db, selected)
                if (audit.manifest != work['manifest'] or selected != work['binding']
                    or manifest_hash(audit.manifest) != audit.manifest_sha256
                    or manifest_hash(lqe_chapters.current_manifest(db, audit)) != audit.manifest_sha256
                    or conn.provider != selected.get('provider') or conn.generation != selected.get('credential_generation')
                    or family != selected.get('family')
                    or not current(db, audit.project_id, ch.book_id, audit.verification_binding, audit.binding)):
                    raise ValueError('Literary audit input or route changed')
                require_operation(conn, model, family, selected.get('reviewer_role') or selected.get('role') or 'style_reviewer')
            except HTTPException as exc:
                raise ValueError('Literary audit input or route changed') from exc
        else:
            raise ValueError('Audit journal requires a supported workflow')
        return _insert(db, audit, work['fence'], 'plan', {
            'version': 1, 'audit_id': audit.id, 'project_id': audit.project_id,
            'fence': work['fence'], 'phase': audit.audit_phase,
            'manifest': work['manifest'], 'binding': work['binding'],
            'instruction': instruction, 'payload': payload, 'schema': schema,
            'output_limit': output_limit, 'transport': transport,
        }).id


def receipt(work, plan_id, result, transport, *, session_factory=None):
    from .chapter_audits import ChapterAudit
    from .literature import Project
    with (session_factory or SessionLocal).begin() as db:
        project_id = work['manifest'].get('project_id')
        locked = db.scalar(select(Project).where(Project.id == project_id).with_for_update(skip_locked=True))
        if not locked: raise ValueError('Audit project is unavailable')
        audit = db.get(ChapterAudit, work['id'])
        plan = db.get(ChapterAuditEvidence, plan_id)
        if (not audit or not plan or plan.kind != 'plan' or plan.audit_id != audit.id
            or plan.fence != work['fence'] or plan.evidence_sha256 != manifest_hash(plan.evidence)
            or plan.evidence.get('transport') != transport):
            raise ValueError('Audit receipt plan mismatch')
        evidence = {
            'version': 1, 'plan_id': plan.id, 'plan_sha256': plan.evidence_sha256,
            'transport': transport, 'actual_model': result.model,
            'response_id': result.response_id, 'response_text': result.text,
        }
        # A provider-confirmed incomplete response is known to have arrived,
        # but cannot serve as a successful literary assessment. No response
        # body or provider-controlled diagnostics are required here.
        if getattr(result, 'outcome', None) == 'incomplete':
            evidence['outcome'] = 'incomplete'
        _insert(db, audit, work['fence'], 'receipt', evidence)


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


def verify_literary_live(db, audit):
    """Verify a narrow live LQE journal; never grants reuse.

    Old reports, mocked or unknown transports and unresolved aliases fail
    closed. Passage identifiers, segments and bounded quote retries
    are reconstructed in order. Archived journals cannot satisfy this check.
    """
    from . import chapter_quotes, independent_audits, lqe_chapters, lqe_quality, lqe_segments
    from .campaigns import chapter
    from .lqe_quality import InvalidQuote

    manifest = audit.manifest
    if (not isinstance(manifest, dict) or manifest.get('kind') != lqe_chapters.KIND
        or audit.manifest_sha256 != manifest_hash(manifest)
        or not independent_audits.verified(db, audit, chapter(db, audit.project_id, audit.chapter_id).book_id)):
        raise ValueError('Literary audit is not a verified two-model PASS')
    binding = audit.verification_binding
    primary = independent_audits.canonical(binding.get('primary_resolved_model'))
    secondary = independent_audits.canonical(binding.get('resolved_model'))
    if not primary or not secondary or primary == secondary:
        raise ValueError('Literary model identities are not pinned')
    expected_body = {'chapter_title': manifest['chapter_title'], 'scenes': [
        {'revision_id': scene['revision_id'], 'title': scene['title'], **scene['source']}
        for scene in manifest['scenes']]}
    expected_payload = json.dumps(expected_body, ensure_ascii=False, separators=(',', ':'))
    expected_schema = lqe_chapters.provider_schema(manifest['schema'], len(manifest['scenes']))
    seen = set()
    def verify_step(phase, route, raw, expected_model, instruction, payload, schema):
        fence = raw.get('_ledger_fence') if isinstance(raw, dict) else None
        if type(fence) is not int or fence in seen:
            raise ValueError('Missing literary audit attempt')
        seen.add(fence)
        rows = db.scalars(select(ChapterAuditEvidence).where(
            ChapterAuditEvidence.audit_id == audit.id, ChapterAuditEvidence.fence == fence)).all()
        pairs = {row.kind: row for row in rows}
        if len(rows) != 2 or set(pairs) != {'plan', 'receipt'}:
            raise ValueError('Incomplete literary audit attempt')
        plan, receipt = pairs['plan'], pairs['receipt']
        p, r = plan.evidence, receipt.evidence
        if (any(row.project_id != audit.project_id or row.evidence_sha256 != manifest_hash(row.evidence)
                for row in rows)
            or p.get('version') != 1 or p.get('audit_id') != audit.id or p.get('project_id') != audit.project_id
            or p.get('fence') != fence or p.get('phase') != phase or p.get('manifest') != manifest
            or p.get('binding') != route or p.get('instruction') != instruction
            or p.get('payload') != payload or p.get('schema') != schema
            or type(p.get('output_limit')) is not int or p['output_limit'] <= 0
            or not provider_transport(p.get('transport'))
            or r.get('version') != 1 or r.get('plan_id') != plan.id
            or r.get('plan_sha256') != plan.evidence_sha256 or not provider_transport(r.get('transport'))
            or independent_audits.canonical(r.get('actual_model')) != expected_model
            or r.get('actual_model') != raw.get('_actual_model')
            or r.get('response_id') != raw.get('_response_id')):
            raise ValueError('Literary receipt or request does not match')
        try:
            parsed = lqe_chapters.ChapterQuality.model_validate_json(r['response_text']).model_dump()
            if raw.get('_passage_method'):
                if route.get('quote_protocol') != chapter_quotes.METHOD:
                    raise ValueError('Unexpected literary passage protocol')
                chapter_quotes.validate_resolved(manifest, raw)
                response = raw.get('_passage_response')
            else:
                response = {key: value for key, value in raw.items() if not key.startswith('_')}
            if parsed != response:
                raise ValueError('Literary output differs from receipt')
        except (KeyError, TypeError, InvalidQuote) as exc:
            raise ValueError('Invalid literary audit receipt') from exc

    for phase, route, report, expected_model in (
        ('primary', audit.binding, audit.primary_report, primary),
        ('verification', audit.verification_binding, audit.verification_report, secondary),
    ):
        if (route.get('provider') not in {'openai', 'ollama', 'deepseek', 'gigachat'}
            or route.get('quote_protocol') not in (None, chapter_quotes.METHOD) or not isinstance(report, dict)):
            raise ValueError('Unsupported literary audit evidence')
        saved = {key: value for key, value in report.items()
                 if key not in ('independent_review_method', 'first_invalid', 'retry_instruction')}
        try:
            if 'segments' not in report:
                raw = report.get('output')
                instruction, payload = manifest['system'], expected_payload
                first_invalid = report.get('first_invalid')
                retry = first_invalid is not None
                if retry:
                    if (route.get('quote_protocol') or report.get('retry_instruction') != lqe_quality.QUOTE_RETRY):
                        raise ValueError('Unsupported literary retry')
                    verify_step(phase, route, first_invalid, expected_model, instruction, payload, expected_schema)
                    try:
                        lqe_chapters.assess(manifest, first_invalid)
                    except InvalidQuote:
                        pass
                    else:
                        raise ValueError('Literary retry has no invalid quote')
                    instruction += '\n' + lqe_quality.QUOTE_RETRY
                elif 'retry_instruction' in report:
                    raise ValueError('Missing literary retry evidence')
                if route.get('quote_protocol') == chapter_quotes.METHOD:
                    passages = chapter_quotes.catalog(manifest['scenes'])
                    if not passages or not isinstance(raw, dict) or raw.get('_passage_method') != chapter_quotes.METHOD:
                        raise ValueError('Missing literary passage evidence')
                    instruction += chapter_quotes.INSTRUCTION
                    payload = json.dumps({**expected_body, 'passage_catalog': passages}, ensure_ascii=False, separators=(',', ':'))
                elif isinstance(raw, dict) and raw.get('_passage_method'):
                    raise ValueError('Unexpected literary passage evidence')
                verify_step(phase, route, raw, expected_model, instruction, payload, expected_schema)
                recomputed = lqe_chapters.assess(manifest, raw)
            else:
                segments, synthesis = report['segments'], report.get('synthesis')
                if (not isinstance(segments, list) or len(segments) != len(manifest['scenes'])
                    or not isinstance(synthesis, dict) or len(segments) < 2):
                    raise ValueError('Incomplete literary segments')
                previous = []
                for step in [*segments, synthesis]:
                    if not isinstance(step, dict):
                        raise ValueError('Invalid literary segment')
                    instruction, body = lqe_segments.request(manifest, previous)
                    payload = json.dumps(body, ensure_ascii=False, separators=(',', ':'))
                    first_invalid = step.get('first_invalid')
                    if first_invalid is not None:
                        verify_step(phase, route, first_invalid, expected_model,
                                    instruction, payload, manifest['schema'])
                        try:
                            if len(previous) < len(segments):
                                lqe_segments.part_report(manifest, len(previous), first_invalid)
                            else:
                                lqe_segments.combine(manifest, segments, {
                                    'output': first_invalid,
                                    'request_hash': lqe_segments.digest(manifest, segments, False)},
                                    audit.primary_report if phase == 'verification' else None)
                        except InvalidQuote:
                            pass
                        else:
                            raise ValueError('Literary retry has no invalid quote')
                        instruction += '\n' + lqe_quality.QUOTE_RETRY
                    verify_step(phase, route, step.get('output'), expected_model,
                                instruction, payload, manifest['schema'])
                    if len(previous) < len(segments):
                        previous.append(step)
                recomputed = lqe_segments.combine(manifest, segments, synthesis,
                    audit.primary_report if phase == 'verification' else None)
            if recomputed != saved or recomputed['quality']['blockers']:
                raise ValueError('Literary assessment changed')
        except (KeyError, TypeError, AttributeError, InvalidQuote) as exc:
            raise ValueError('Invalid literary assessment') from exc
    return {'method': 'live-literary-ledger-v1', 'audit_id': audit.id,
            'manifest_sha256': audit.manifest_sha256, 'fences': sorted(seen),
            'can_reuse_checks': False}
