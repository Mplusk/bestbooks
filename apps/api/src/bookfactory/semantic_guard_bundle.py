"""Inert extraction provenance captured only at a completed live review.

This is not a completeness certificate and never authorizes reuse. Legacy
reviews are not reconstructed. Unsupported dependencies fail closed.
"""
import copy
import hashlib
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import select

from . import archive_evidence, literature

METHOD = 'semantic-guard-review-evidence-v1'
# Enable only after PostgreSQL lock-order and portable provenance verification.
# This flag does not affect ordinary review finalization.
RECORDING_ENABLED = False
FACT_FIELDS = ('id','project_id','source_revision_id','subject','predicate','value','quote',
               'quote_sha256','start_offset','end_offset','modality','holder','basis_event_id')


def verified_report_coverage(saved, report, revision):
    """Normalize an archive wrapper only after independently replaying it.

    This verifies internal historical consistency; it does not certify the
    origin of an imported model response or authorize a carried fact.
    """
    if not isinstance(saved, dict) or not isinstance(report.coverage, dict):
        raise ValueError('Повреждён отчёт о проверке')
    actual = dict(report.coverage)
    bundle = actual.pop('archived_fact_state_bundle', None)
    if actual != saved:
        raise ValueError('Исходное покрытие проверки изменилось')
    if bundle is not None:
        from .portable_fact_state import verify as verify_states
        markers = saved.get('fact_states')
        if (not isinstance(bundle, dict) or not isinstance(markers, list) or not markers
            or bundle.get('report_id') != report.id
            or bundle.get('run_id') != saved.get('fact_state_run_id')
            or literature.manifest_hash(bundle.get('source')) != saved.get('source_manifest_hash')):
            raise ValueError('Нет связанного пакета проверки состояний')
        verify_states(bundle, revision.text, markers, require_author=revision.source == 'ai')
        finals = [step for step in bundle['steps'] if isinstance(step,dict) and step.get('role') == 'final_validate']
        output = finals[0].get('output') if len(finals) == 1 else None
        if (not isinstance(output,dict) or finals[0].get('status') != report.status
            or output.get('id') != report.id or output.get('status') != report.status
            or output.get('revision_id') != report.revision_id or output.get('scene_id') != report.scene_id
            or output.get('issues') != report.issues or output.get('coverage') != saved):
            raise ValueError('Итоговый отчёт состояний изменился')
    return True


def verify(bundle, project_id, revision, report=None):
    """Verify bounded self-contained evidence, never resurrect executable jobs."""
    from .semantic_diff_guard import _selected
    from .fact_span_coverage import METHOD as SPAN_METHOD, assess, manifest
    def reject(): raise ValueError('Повреждены доказательства извлечения')
    if not isinstance(bundle,dict) or set(bundle) != {'method','project_id','scene_id','revision_id','run_id',
        'run_kind','run_status','report','source','routing','instructions','steps','proposals','revision_sha256','revision_raw_sha256','evidence_hash'}: reject()
    data={k:v for k,v in bundle.items() if k != 'evidence_hash'}
    if (bundle['method'] != METHOD or bundle['evidence_hash'] != literature.manifest_hash(data)
        or bundle['project_id'] != project_id or bundle['scene_id'] != revision.scene_id
        or bundle['revision_id'] != revision.id or bundle['revision_sha256'] != revision.sha256
        or bundle['revision_raw_sha256'] != hashlib.sha256(revision.text.encode()).hexdigest()
        or not isinstance(bundle['run_id'],str) or not bundle['run_id']
        or bundle['run_kind'] not in {'review','write'} or bundle['run_status'] != 'succeeded'
        or not isinstance(bundle['instructions'],str) or len(bundle['instructions'])>8000): reject()
    source,routing,steps,saved,proposals=(bundle[k] for k in ('source','routing','steps','report','proposals'))
    if (not isinstance(source,dict) or not isinstance(routing,dict) or not isinstance(steps,list)
        or not isinstance(saved,dict) or not isinstance(proposals,list)
        or source.get('project_id') != project_id or source.get('scene_id') != revision.scene_id
        or source.get('scene_revision_id') != revision.id or source.get('text') != revision.text
        or source.get('branch_id') is not None or source.get('extraction_decisions')
        or source.get('accepted_scene_anchor_evidence') or routing.get('extraction_span_method') != SPAN_METHOD
        or saved.get('project_id') != project_id or saved.get('scene_id') != revision.scene_id
        or saved.get('revision_id') != revision.id or saved.get('status') != 'PASS'
        or saved.get('issues') != [] or not isinstance(saved.get('coverage'),dict)
        or saved['coverage'].get('not_run') != [] or saved['coverage'].get('independent_review') != 'PASS'
        or saved['coverage'].get('scene_review_method') != 'two-actual-reviewers-v1'
        or saved['coverage'].get('story_events') or saved['coverage'].get('branch_id') is not None
        or saved['coverage'].get('source_manifest_hash') != literature.manifest_hash(source)): reject()
    if any(key in saved['coverage'] for key in ('fact_states','fact_state_run_id','archived_fact_state_bundle')):
        raise ValueError('Перенос проверенных состояний пока не поддерживает архив доказательств')
    if report is not None:
        if any(saved.get(key) != getattr(report,key,project_id if key == 'project_id' else None)
               for key in ('id','project_id','scene_id','revision_id','status','issues')): reject()
        verified_report_coverage(saved['coverage'],report,revision)
    run=SimpleNamespace(id=bundle['run_id'],source=source,routing=routing,steps=steps,instructions=bundle['instructions'])
    selected=_selected(run,revision.id)
    if not literature.distinct_scene_reviewers(selected['continuity_reviewer'],selected['style_reviewer']): reject()
    if not any(literature.distinct_scene_reviewers(selected['extractor'],selected[role])
               for role in ('continuity_reviewer','style_reviewer')): reject()
    from .review_triage import reviewer_issues_match, verified_warnings
    if not reviewer_issues_match(saved['issues'],selected,revision.text): reject()
    if saved['coverage'].get('triage') is not None:
        verified_warnings(saved['coverage'],saved['issues'],revision.text)
    elif routing.get('triage_method') == 'triage-v1':
        reject()
    endings=[s for s in steps if isinstance(s,dict) and s.get('role') == 'final_validate']
    if (len(endings)!=1 or endings[0].get('status')!='PASS'
        or not isinstance(endings[0].get('output'),dict)
        or any(endings[0]['output'].get(k)!=saved[k] for k in ('id','scene_id','revision_id','status','coverage','issues'))): reject()
    if any(not isinstance(p,dict) or set(p)!=set(FACT_FIELDS) for p in proposals): reject()
    rows={p['id']:SimpleNamespace(**p) for p in proposals}
    if len(rows)!=len(proposals): reject()
    class EvidenceDB:
        def get(self, cls, identifier): return rows.get(identifier) if cls is literature.Fact else None
    try:
        from .extraction_quotes import verify as verify_quotes, verify_input
        if not verify_quotes(revision.text,selected['extractor']) or not verify_input(run,selected['extractor']): reject()
        literature.verify_reviewed_proposals(EvidenceDB(),project_id,revision,selected['extractor'],saved['coverage'].get('canon_fact_ids'))
        ids=selected['extractor']['extraction']['ids']
        if set(ids)!=set(rows): reject()
        incomplete,omissions,summary=assess(revision.text,selected['extractor']['output']['facts'],selected,manifest(revision.text),[])
        if incomplete or omissions or saved['coverage'].get('extraction_span_coverage')!=summary: reject()
        archive_evidence.check_sensitive(bundle)
    except (HTTPException,KeyError,AttributeError,TypeError) as exc:
        raise ValueError('Повреждены доказательства извлечения') from exc
    # Hashes validate internal consistency, not the historical source or a
    # provider response. Legacy extractor v1 does not bind the exact payload.
    return {'status':'stale','reason':'completeness_and_origin_not_proven',
            'context_verified':False,'provider_response_verified':False,'can_reuse_checks':False}


def compare(before_bundle, after_bundle, project_id, before, after):
    """Recompute an inert comparison from two portable snapshots.

    It does not assert current context or promote restored evidence. Equal
    extracted facts do not prove that either extraction is complete.
    """
    from .revision_impact import analyze
    from .semantic_diff_guard import _facts, _selected
    verify(before_bundle,project_id,before)
    verify(after_bundle,project_id,after)
    if before_bundle['run_id'] == after_bundle['run_id']:
        raise ValueError('Одна проверка не может подтверждать обе ревизии')
    impact=analyze(before,after)
    if before.id == after.id: raise ValueError('Нужны соседние ревизии')
    changed=0 if impact['change'] is None else impact['change']['enclosing_changed_characters']
    old_context={k:v for k,v in before_bundle['source'].items() if k not in {'text','scene_revision_id'}}
    new_context={k:v for k,v in after_bundle['source'].items() if k not in {'text','scene_revision_id'}}
    def extraction(bundle):
        run=SimpleNamespace(source=bundle['source'],routing=bundle['routing'],steps=bundle['steps'])
        return _selected(run,bundle['revision_id'])['extractor']
    equal_facts=_facts(extraction(before_bundle)) == _facts(extraction(after_bundle))
    return {'method':'semantic-guard-portable-comparison-v1','status':'stale','can_reuse_checks':False,
            'before_revision_id':before.id,'after_revision_id':after.id,
            'before_evidence_hash':before_bundle['evidence_hash'],'after_evidence_hash':after_bundle['evidence_hash'],
            'context_matches':None,'context_bytes_match':old_context==new_context,
            'context_verified':False,'provider_response_verified':False,'reviewed_facts_match':None,
            'extracted_fact_values_match':equal_facts,
            'within_five_percent':bool(before.text and changed*20<len(before.text)),
            'reason':'completeness_and_historical_context_not_proven',
            'limitations':['Исторический контекст и ответы не подтверждены независимым неизменяемым источником.',
                           'Совпадение отпечатков проверяет согласованность копий, но не их происхождение.']}


def capture(db, run, report):
    """Capture at validation time only; reject unsupported or unverified inputs."""
    from .semantic_diff_guard import _review
    revision=db.get(literature.Revision,report.revision_id)
    if not revision: raise ValueError('Ревизия отсутствует')
    checked,extractor=_review(db,run.project_id,run.scene_id,revision,report.id)
    if checked.id != run.id: raise ValueError('Запуск изменился')
    ids=extractor['extraction']['ids']
    facts=[db.get(literature.Fact,identifier) for identifier in ids]
    if any(fact is None for fact in facts): raise ValueError('Предложения отсутствуют')
    data={'method':METHOD,'project_id':run.project_id,'scene_id':run.scene_id,'revision_id':revision.id,
          'run_id':run.id,'run_kind':run.kind,'run_status':run.status,
          'report':{k:copy.deepcopy(getattr(report,k)) for k in ('id','project_id','scene_id','revision_id','status','coverage','issues')},
          'source':copy.deepcopy(run.source),'routing':copy.deepcopy(run.routing),'instructions':run.instructions,'steps':copy.deepcopy(run.steps),
          'proposals':[{k:copy.deepcopy(getattr(fact,k)) for k in FACT_FIELDS} for fact in facts],
          'revision_sha256':revision.sha256,'revision_raw_sha256':hashlib.sha256(revision.text.encode()).hexdigest()}
    data['evidence_hash']=literature.manifest_hash(data)
    verify(data,run.project_id,revision,report)
    return data


def record_current(db, run, report_id):
    """Record only during the original worker transaction; no backfill path."""
    from . import jobs
    from .history import ArchiveHistory
    if run.status != 'succeeded' or run.kind not in {'review','write'}:
        return False
    project=db.scalar(select(literature.Project).where(literature.Project.id==run.project_id)
                      .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if not project or project.status != 'active' or project.restored_unverified:
        return False
    report=db.get(literature.Validation,report_id)
    if not report or jobs.current_run_source(db,run) != run.source:
        return False
    bundle=capture(db,run,report)
    db.add(ArchiveHistory(id=literature.uid(),project_id=run.project_id,kind='semantic_guard',
                          data={'archived_semantic_guard':bundle}))
    db.flush()
    return True


def record_if_available(db, run, report_id):
    """Best-effort capture: no autoflush before no-wait Run/Project locks.

    The caller owns the surrounding transaction and handles errors. This helper
    never waits for a busy source or sends model requests.
    """
    if not RECORDING_ENABLED:
        return False
    from . import jobs
    with db.no_autoflush:
        locked_run = db.scalar(select(jobs.Run).where(jobs.Run.id == run.id)
                               .with_for_update(skip_locked=True))
        if locked_run is not run:
            return False
        project = db.scalar(select(literature.Project).where(literature.Project.id == run.project_id)
                            .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if not project or project.status != 'active' or project.restored_unverified:
            return False
    # begin_nested() always flushes, so do not enter until both locks are held.
    with db.begin_nested():
        return record_current(db, run, report_id)
