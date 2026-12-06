"""Append-only provenance for automatically accepted state facts.

Historical copies are inert and do not authorise another acceptance.
"""
import copy
import json
from sqlalchemy import ForeignKey, JSON, String, UniqueConstraint, event
from sqlalchemy.orm import Mapped, mapped_column
from .db import Base
from .literature import manifest_hash, uid


class AutoFactStateOrigin(Base):
    __tablename__ = 'auto_fact_state_origins'
    __table_args__ = (UniqueConstraint('fact_id', name='uq_auto_fact_state_origin_fact'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey('literature_projects.id'), index=True)
    fact_id: Mapped[str] = mapped_column(ForeignKey('literature_facts.id'), index=True)
    commit_id: Mapped[str] = mapped_column(ForeignKey('literature_canon_commits.id'), index=True)
    validation_id: Mapped[str] = mapped_column(ForeignKey('literature_validations.id'))
    audit_id: Mapped[str] = mapped_column(ForeignKey('literature_chapter_audits.id'))
    snapshot: Mapped[dict] = mapped_column(JSON)
    snapshot_sha256: Mapped[str] = mapped_column(String(64))


@event.listens_for(AutoFactStateOrigin, 'before_update')
@event.listens_for(AutoFactStateOrigin, 'before_delete')
def _immutable(*_args):
    raise ValueError('Automatic state origin is immutable')


def create(db, project_id, fact, commit, report, audit):
    if (fact.project_id != project_id or commit.project_id != project_id
        or report.project_id != project_id or audit.project_id != project_id
        or fact.id not in commit.fact_ids or not isinstance(commit.auto_state_fact_ids,list)
        or commit.auto_state_fact_ids.count(fact.id)!=1 or commit.validation_id != report.id
        or commit.scene_id != report.scene_id or commit.revision_id != report.revision_id
        or fact.source_revision_id != report.revision_id):
        raise ValueError('State origin scope mismatch')
    markers=(report.coverage or {}).get('fact_states') or []
    marker=[m for m in markers if isinstance(m,dict) and m.get('fact_id') == fact.id]
    if len(marker) != 1:
        raise ValueError('State origin requires a unique verified marker')
    manifest=audit.manifest
    entries=manifest.get('scenes') if isinstance(manifest,dict) else None
    matching=[entry for entry in entries if isinstance(entry,dict) and entry.get('scene_id')==commit.scene_id] if isinstance(entries,list) else []
    if (audit.status!='PASS' or audit.audit_phase!='complete' or audit.primary_status!='PASS'
        or audit.verification_status!='PASS' or manifest_hash(manifest)!=audit.manifest_sha256
        or manifest.get('project_id')!=project_id or len(matching)!=1
        or matching[0].get('revision_id')!=commit.revision_id
        or matching[0].get('source_hash')!=(report.coverage or {}).get('source_manifest_hash')):
        raise ValueError('State origin audit snapshot mismatch')
    snapshot={'version':1, 'project_id':project_id, 'fact_id':fact.id,
              'commit_id':commit.id, 'validation_id':report.id, 'audit_id':audit.id,
              'scene_id':commit.scene_id, 'revision_id':commit.revision_id,
              'marker_sha256':manifest_hash(marker[0]),
              'report_sha256':manifest_hash({'coverage':report.coverage,'issues':report.issues,'status':report.status}),
              'audit_manifest_sha256':audit.manifest_sha256,
              'audit_phase':audit.audit_phase,'primary_status':audit.primary_status,
              'verification_status':audit.verification_status,
              'primary_binding':copy.deepcopy(audit.binding),
              'verification_binding':copy.deepcopy(audit.verification_binding),
              'primary_report':copy.deepcopy(audit.primary_report),
              'verification_report':copy.deepcopy(audit.verification_report)}
    from .archive_evidence import check_sensitive
    check_sensitive(snapshot)
    if len(json.dumps(snapshot,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode('utf-8'))>2_000_000:
        raise ValueError('Automatic state origin exceeds safe size')
    row=AutoFactStateOrigin(id=uid(),project_id=project_id,fact_id=fact.id,commit_id=commit.id,
        validation_id=report.id,audit_id=audit.id,snapshot=snapshot,snapshot_sha256=manifest_hash(snapshot))
    db.add(row)
    return row


def archive_record(row):
    return {key:getattr(row,key) for key in ('id','project_id','fact_id','commit_id',
        'validation_id','audit_id','snapshot','snapshot_sha256')}


def verify_archived(record, project_id, fact, commit, report, audit_bundles):
    """Replay historical links; this never supplies a live promotion permit."""
    from .archive_evidence import check_sensitive
    from . import chapter_audit_ledger, independent_audits
    from .chapter_audits import ChapterReport, DIMENSIONS, checked_intentions
    from .lqe_independent import model_name
    from .portable_chapter_audit import verify as verify_audit
    keys={'id','project_id','fact_id','commit_id','validation_id','audit_id','snapshot','snapshot_sha256'}
    if not isinstance(record,dict) or set(record)!=keys: raise ValueError('Invalid state origin')
    check_sensitive(record)
    s=record['snapshot']
    if (not isinstance(s,dict) or record['snapshot_sha256']!=manifest_hash(s)
        or record['project_id']!=project_id or record['fact_id']!=fact.id
        or record['commit_id']!=commit.id or record['validation_id']!=report.id
        or s.get('version')!=1 or any(s.get(k)!=record[k] for k in
            ('project_id','fact_id','commit_id','validation_id','audit_id'))
        or s.get('scene_id')!=commit.scene_id or s.get('revision_id')!=commit.revision_id
        or commit.validation_id!=report.id or fact.id not in commit.fact_ids
        or not isinstance(commit.auto_state_fact_ids,list) or commit.auto_state_fact_ids.count(fact.id)!=1
        or report.revision_id!=commit.revision_id or fact.source_revision_id!=commit.revision_id
        or fact.status!='accepted' or report.status!='PASS'):
        raise ValueError('State origin scope mismatch')
    coverage={k:v for k,v in report.coverage.items() if k not in
              {'archived_story_event_bundle','archived_fact_state_bundle'}}
    markers=[m for m in coverage.get('fact_states',[]) if isinstance(m,dict) and m.get('fact_id')==fact.id]
    if (len(markers)!=1 or s.get('marker_sha256')!=manifest_hash(markers[0])
        or s.get('report_sha256')!=manifest_hash({'coverage':coverage,'issues':report.issues,'status':report.status})
        or s.get('audit_phase')!='complete' or s.get('primary_status')!='PASS'
        or s.get('verification_status')!='PASS'):
        raise ValueError('State origin report mismatch')
    primary=s.get('primary_report'); secondary=s.get('verification_report')
    if (not isinstance(s.get('verification_binding'),dict)
        or s['verification_binding'].get('independent_review_method')!=independent_audits.BLIND_AUDIT_METHOD
        or not isinstance(secondary,dict)
        or secondary.get('independent_review_method')!=independent_audits.BLIND_AUDIT_METHOD
        or not independent_audits.different(primary,secondary)
        or not independent_audits.matches_pinned(primary,secondary,s.get('verification_binding'))):
        raise ValueError('Audit models are not independent')
    for phase,binding,review in (('primary',s.get('primary_binding'),primary),
                                 ('verification',s.get('verification_binding'),secondary)):
        if (not isinstance(binding,dict) or binding.get('provider') not in {'ollama','deepseek','gigachat','openai'}
            or not model_name(binding.get('resolved_model') or binding.get('resolved') or binding.get('model'))
            or not isinstance(review,dict) or not chapter_audit_ledger.provider_transport(review.get('transport'))
            or review.get('provider')!=binding.get('provider') or review.get('actual_provider')!=binding.get('provider')
            or review.get('model')!=binding.get('model') or review.get('requested_model')!=binding.get('model')
            or review.get('binding_sha256')!=manifest_hash(binding)
            or review.get('source_manifest_sha256')!=s.get('audit_manifest_sha256')
            or model_name(review.get('actual_model'))!=model_name(binding.get('resolved_model') or binding.get('resolved') or binding.get('model'))):
            raise ValueError('Audit model provenance mismatch')
        matches=[b for b in audit_bundles if b.get('audit_id')==record['audit_id']
                 and b.get('fence')==review.get('ledger_fence')]
        if len(matches)!=1: raise ValueError('Audit attempt missing')
        bundle=matches[0]; verify_audit(bundle,project_id)
        plan=bundle['plan']; receipt=bundle['receipt']; manifest=plan.get('manifest')
        entries=manifest.get('scenes') if isinstance(manifest,dict) else None
        scene=[x for x in entries if isinstance(x,dict) and x.get('scene_id')==commit.scene_id] if isinstance(entries,list) else []
        if (plan.get('phase')!=phase or plan.get('binding')!=binding
            or manifest_hash(manifest)!=s.get('audit_manifest_sha256') or len(scene)!=1
            or scene[0].get('revision_id')!=commit.revision_id
            or scene[0].get('source_hash')!=coverage.get('source_manifest_hash')
            or not receipt or not chapter_audit_ledger.provider_transport(plan.get('transport'))
            or receipt['data'].get('actual_model')!=review.get('actual_model')
            or receipt['data'].get('response_id')!=review.get('response_id')):
            raise ValueError('Audit receipt or source mismatch')
        try: parsed=ChapterReport.model_validate_json(receipt['data']['response_text']).model_dump()
        except Exception as exc: raise ValueError('Invalid audit response') from exc
        texts={entry.get('revision_id'):entry.get('text') for entry in entries if isinstance(entry,dict)}
        if (any(review.get(k)!=v for k,v in parsed.items())
            or review.get('manifest_sha256')!=s.get('audit_manifest_sha256') or review.get('problems')!=[]
            or not checked_intentions(manifest,review)
            or any(parsed[k].get('status')!='PASS' or not parsed[k].get('reason','').strip() for k in DIMENSIONS)
            or any(f.get('severity') not in ('minor','info') or not isinstance(texts.get(f.get('revision_id')),str)
                   or not f.get('quote') or texts[f['revision_id']].count(f['quote'])!=1 for f in parsed['findings'])):
            raise ValueError('Audit response changed or is not sufficient')
    return True
