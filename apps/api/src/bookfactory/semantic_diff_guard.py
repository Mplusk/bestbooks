"""Read-only evidence assessment for adjacent revisions.

This is deliberately not an invalidation exemption: a checked extraction is
not proof that no fact was omitted, and historical context has no portable
attestation yet. It never writes canon or carries over a validation.
"""

from collections import Counter
import json

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import jobs, literature
from .db import get_db
from .lqe_independent import model_name
from .revision_impact import analyze

router = APIRouter(tags=["semantic-diff-guard"])
METHOD = "semantic-diff-guard-preview-v1"
NON_GOOGLE = {"openai", "deepseek", "gigachat", "ollama"}
ROLES = ("extractor", "continuity_reviewer", "style_reviewer")
FACT_FIELDS = ("subject", "predicate", "value", "modality", "holder", "basis_event_id")


def _reason(code):
    return {"method": METHOD, "status": "stale", "reason": code,
            "can_reuse_checks": False, "canon_changed": False}


def _facts(extractor):
    facts = extractor.get("output", {}).get("facts")
    if not isinstance(facts, list):
        raise ValueError("missing_facts")
    result = []
    for fact in facts:
        if not isinstance(fact, dict):
            raise ValueError("invalid_fact")
        if any(not isinstance(fact.get(key), str) or not fact[key].strip()
               for key in ("subject", "predicate", "value", "modality")):
            raise ValueError("unclassified_fact")
        if fact["predicate"].strip().casefold() in {"unclassified", "scene_occurrence"}:
            raise ValueError("unclassified_fact")
        if any(fact.get(key) is not None and not isinstance(fact[key], str)
               for key in ("holder", "basis_event_id")):
            raise ValueError("invalid_fact")
        result.append(json.dumps([fact.get(key) for key in FACT_FIELDS], ensure_ascii=False,
                                 separators=(",", ":")))
    if len(set(result)) != len(result):
        raise ValueError("duplicate_facts")
    return Counter(result)


def _fact_difference(before, after):
    """Explain differences in already-verified extractions, including evidence.

    This compares the extracted assertions, not the meaning of arbitrary prose.
    In particular, a missing assertion may also be an extraction omission.
    """
    old, new = _facts(before), _facts(after)

    def items(extractor, wanted):
        result = []
        for fact in extractor["output"]["facts"]:
            key = json.dumps([fact.get(field) for field in FACT_FIELDS], ensure_ascii=False,
                             separators=(",", ":"))
            if key in wanted:
                result.append({**{field: fact.get(field) for field in FACT_FIELDS},
                               "quote": fact.get("quote")})
        return result

    removed = items(before, old.keys() - new.keys())
    added = items(after, new.keys() - old.keys())
    old_items=items(before,old.keys() & new.keys())
    new_items=items(after,old.keys() & new.keys())
    def assertion_key(item):
        return json.dumps([item.get(field) for field in FACT_FIELDS],ensure_ascii=False,separators=(',',':'))
    new_by_key={assertion_key(item):item for item in new_items}
    changed_quotes=[{'assertion':{field:item.get(field) for field in FACT_FIELDS},
                     'before_quote':item.get('quote'),'after_quote':new_by_key[assertion_key(item)].get('quote')}
                    for item in old_items if item.get('quote')!=new_by_key[assertion_key(item)].get('quote')]
    # Keep responses bounded while still returning the total and acknowledging
    # truncation. The underlying reviews remain the authoritative evidence.
    limit = 50
    return {"method": "reviewed-fact-diff-v1",
            "observation": "changed" if removed or added else "no_difference_detected",
            "before_count": sum(old.values()), "after_count": sum(new.values()),
            "removed_count": len(removed), "added_count": len(added),
            "removed": removed[:limit], "added": added[:limit],
            "interpretation": _interpret_changes(removed, added, limit),
            "changed_evidence_count":len(changed_quotes),"changed_evidence":changed_quotes[:limit],
            "truncated": len(removed) > limit or len(added) > limit or len(changed_quotes)>limit,
            "limitations": ["Различие извлечений может быть связано с пропущенным фактом.",
                            "Совпадение извлечений не доказывает неизменность смысла."]}


def _interpret_changes(removed, added, limit=50):
    """Pair only unambiguous exact keys; report observations, never equivalence."""
    def key(item, fields):
        return tuple(item.get(field) for field in fields)

    def group(items, fields):
        result={}
        for item in items:
            result.setdefault(key(item,fields),[]).append(item)
        return result

    remaining_old=list(removed); remaining_new=list(added); observations=[]; ambiguous=0
    # First match the same assertion, exposing modality/holder changes.
    # Then match a unique subject/predicate pair to surface a changed value.
    for fields in (('subject','predicate','value'),('subject','predicate')):
        old_groups=group(remaining_old,fields); new_groups=group(remaining_new,fields)
        for identity in old_groups.keys() & new_groups.keys():
            olds,news=old_groups[identity],new_groups[identity]
            if len(olds)!=1 or len(news)!=1:
                ambiguous+=1
                continue
            old,new=olds[0],news[0]
            changed=[field for field in ('value','modality','holder','basis_event_id') if old.get(field)!=new.get(field)]
            if not changed: continue
            observations.append({'kind':'matched_assertion_changed','changed_fields':changed,
                'before':old,'after':new,
                'reason':'В проверенных извлечениях изменились: '+', '.join(changed)+'.',
                'limitation':'Сопоставление по одинаковым полям не подтверждает тождество событий.'})
            remaining_old.remove(old); remaining_new.remove(new)
    observations.sort(key=lambda item: json.dumps(item,ensure_ascii=False,sort_keys=True))
    return {'method':'reviewed-assertion-changes-v1',
            'observation':'differences_detected' if removed or added else 'no_difference_detected',
            'paired_change_count':len(observations),'paired_changes':observations[:limit],
            'unpaired_removed_count':len(remaining_old),'unpaired_added_count':len(remaining_new),
            'ambiguous_group_count':ambiguous,'truncated':len(observations)>limit,
            'can_reuse_checks':False,
            'limitations':['Пары построены по полям извлечений и могут обозначать разные события.',
                           'Совпадение извлечений не доказывает полноту или неизменность смысла.']}


def _selected(run, revision_id):
    if not isinstance(run.steps, list) or not isinstance(run.source, dict):
        raise ValueError("invalid_run")
    source_hash = literature.manifest_hash(run.source)
    result = {}
    for role in ROLES:
        candidates = [s for s in run.steps if isinstance(s, dict) and s.get("role") == role
                      and s.get("status") in {"succeeded", "reused"}
                      and s.get("target_revision_id") == revision_id]
        if not candidates:
            raise ValueError("fresh_review_missing")
        step = candidates[-1]
        if step.get("status") != "succeeded" or step.get("source_manifest_hash") != source_hash:
            raise ValueError("fresh_review_missing")
        identity = literature.scene_step_identity(run, role, step)
        if not identity or identity.get("provider") not in NON_GOOGLE:
            raise ValueError("unverified_model")
        # A requested alias alone does not establish which model answered.
        expected = identity.get("resolved_model") or identity.get("model")
        if not model_name(expected) or model_name(expected) != model_name(identity.get("actual_model")):
            raise ValueError("unverified_model")
        result[role] = step
    return result


def _review(db, project_id, scene_id, revision, report_id):
    report = db.get(literature.Validation, report_id)
    if (not report or report.project_id != project_id or report.scene_id != scene_id
        or report.revision_id != revision.id or report.status != "PASS"
        or not isinstance(report.coverage, dict) or not isinstance(report.issues, list)
        or report.coverage.get("branch_id") is not None or report.issues):
        raise ValueError("review_missing_or_not_passed")
    runs = db.scalars(select(jobs.Run).where(jobs.Run.project_id == project_id,
                                              jobs.Run.scene_id == scene_id)).all()
    matches = [run for run in runs if isinstance(run.steps, list)
               and any(isinstance(s, dict) and s.get("role") == "final_validate"
                       and isinstance(s.get("output"), dict) and s["output"].get("id") == report.id
                       for s in run.steps)]
    if len(matches) != 1:
        raise ValueError("review_run_missing_or_ambiguous")
    run = matches[0]
    if (run.status != "succeeded" or run.error is not None or run.kind not in {"review", "write"}
        or not isinstance(run.source, dict) or run.source.get("project_id") != project_id
        or run.source.get("scene_id") != scene_id or run.source.get("scene_revision_id") != revision.id
        or run.source.get("text") != revision.text or run.source.get("branch_id") is not None):
        raise ValueError("review_source_mismatch")
    selected = _selected(run, revision.id)
    from .fact_span_coverage import METHOD as SPAN_METHOD
    if (not isinstance(run.routing, dict) or run.routing.get("extraction_span_method") != SPAN_METHOD
        or not isinstance(report.coverage.get("extraction_span_coverage"), dict)):
        raise ValueError("unverified_extraction_or_review")
    # Also reconstructs each database proposal and verifies exact unique quotes,
    # independent reviewers, input commitments and reviewed scene coverage.
    try:
        literature.require_current_scene_review_method(db, project_id, scene_id, report)
    except HTTPException as exc:
        raise ValueError("unverified_extraction_or_review") from exc
    # require_span=True also requires nonempty author decisions, which ordinary
    # scenes need not have. Verify them only when present while still requiring
    # and checking span coverage above for every scene.
    decisions = run.source.get("extraction_decisions", [])
    if not isinstance(decisions, list):
        raise ValueError("unverified_extraction_or_review")
    if decisions:
        from .decision_review import decision_review_provenance
        if not decision_review_provenance(run.source, run.steps, selected, run.id, report.coverage):
            raise ValueError("unverified_extraction_or_review")
    return run, selected["extractor"]


def assess(db, project_id, scene_id, before, after, before_report_id, after_report_id):
    """Assess existing evidence; never contacts a model and never mutates state."""
    try:
        project = literature.project(db, project_id)
        scene = literature.scene(db, project_id, scene_id)
        if project.status != "active" or scene.revision_id != after.id:
            return _reason("project_or_revision_not_current")
        impact = analyze(before, after)
        if before.id == after.id or before.scene_id != scene_id or after.scene_id != scene_id:
            return _reason("revision_scope_mismatch")
        change = impact["change"]
        changed = 0 if change is None else change["enclosing_changed_characters"]
        # Integer arithmetic prevents floating-point rounding at the strict 5% boundary.
        if not before.text or changed * 20 >= len(before.text):
            return _reason("change_at_least_five_percent")
        old_run, old_extractor = _review(db, project_id, scene_id, before, before_report_id)
        new_run, new_extractor = _review(db, project_id, scene_id, after, after_report_id)
        if old_run.id == new_run.id:
            return _reason("fresh_extraction_required")
        if jobs.current_run_source(db, new_run) != new_run.source:
            return _reason("current_context_changed")
        old_context = {k: v for k, v in old_run.source.items() if k not in {"text", "scene_revision_id"}}
        new_context = {k: v for k, v in new_run.source.items() if k not in {"text", "scene_revision_id"}}
        if old_context != new_context:
            return _reason("context_changed")
        fact_difference = _fact_difference(old_extractor, new_extractor)
        if fact_difference["observation"] == "changed":
            return {**_reason("facts_changed"), "fact_difference": fact_difference,
                    "before_revision_id": before.id, "after_revision_id": after.id,
                    "before_report_id": before_report_id, "after_report_id": after_report_id}
        # A checked extraction can still miss a fact, and historical review
        # runs/proposals cannot yet be fully revalidated after archive import.
        # Keep the actual invalidation decision stale, while exposing a bounded
        # fingerprint of the compared evidence for diagnosis only.
        return {"method": METHOD, "status": "stale", "reason": "portable_complete_evidence_unavailable",
                "observation": "matching_reviewed_extractions",
                "fact_difference": fact_difference,
                "before_revision_id": before.id, "after_revision_id": after.id,
                "before_report_id": before_report_id, "after_report_id": after_report_id,
                "before_run_id": old_run.id, "after_run_id": new_run.id,
                "before_revision_hash": before.sha256, "after_revision_hash": after.sha256,
                "before_raw_sha256": impact["before_raw_sha256"], "after_raw_sha256": impact["after_raw_sha256"],
                "before_source_hash": literature.manifest_hash(old_run.source),
                "after_source_hash": literature.manifest_hash(new_run.source),
                "before_extraction_hash": literature.manifest_hash(old_extractor),
                "after_extraction_hash": literature.manifest_hash(new_extractor),
                "shared_context_hash": literature.manifest_hash(old_context),
                "changed_characters": changed, "before_characters": len(before.text),
                "can_reuse_checks": False, "canon_changed": False,
                "missing_evidence": ["portable_original_runs_and_frozen_routes", "portable_original_proposals_and_quotes",
                                     "portable_independent_review_outputs", "provable_complete_extraction"],
                "limitations": ["Совпадение извлечений не доказывает отсутствие пропущенных фактов.",
                                "Отпечатки не заменяют исходные доказательства и не сохраняются в архиве.",
                                "Проверки остаются неактуальными до повторного подтверждения."]}
    except (ValueError, UnicodeEncodeError, TypeError, KeyError, AttributeError, HTTPException) as exc:
        known = {"missing_facts", "invalid_fact", "unclassified_fact", "duplicate_facts", "invalid_run",
                 "fresh_review_missing", "unverified_model", "review_missing_or_not_passed",
                 "review_run_missing_or_ambiguous", "review_source_mismatch", "unverified_extraction_or_review"}
        code = str(exc) if isinstance(exc, ValueError) else ""
        return _reason(code if code in known else "invalid_evidence")


def assess_semantic_changes(db, project_id, scene_id, before, after, before_report_id, after_report_id):
    """Explain differences in independently reviewed facts, without authorizing reuse."""
    try:
        project=literature.project(db,project_id)
        scene=literature.scene(db,project_id,scene_id)
        if project.status!='active' or scene.revision_id!=after.id:
            return _reason('project_or_revision_not_current')
        impact=analyze(before,after)
        if before.id==after.id or before.scene_id!=scene_id or after.scene_id!=scene_id:
            return _reason('revision_scope_mismatch')
        old_run,old_extractor=_review(db,project_id,scene_id,before,before_report_id)
        new_run,new_extractor=_review(db,project_id,scene_id,after,after_report_id)
        if old_run.id==new_run.id:
            return _reason('fresh_extraction_required')
        if jobs.current_run_source(db,new_run)!=new_run.source:
            return _reason('current_context_changed')
        old_context={k:v for k,v in old_run.source.items() if k not in {'text','scene_revision_id'}}
        new_context={k:v for k,v in new_run.source.items() if k not in {'text','scene_revision_id'}}
        if old_context!=new_context:
            return _reason('context_changed')
        diff=_fact_difference(old_extractor,new_extractor)
        # A reviewed candidate supplies fresh evidence for these stages only;
        # it does not prove that the manuscript or book may be published.
        stage_impact=[{'stage':name,'state':'fresh_evidence_on_after_revision',
                       'basis':'Независимая проверка текущей ревизии и её извлечений подтверждена.',
                       'reuse_from_before':False}
                      for name in ('extractor','continuity_reviewer','style_reviewer','final_validate')]
        stage_impact.extend({'stage':name,'state':'not_established',
                             'basis':'Сравнение извлечений не подтверждает литературный этап.',
                             'reuse_from_before':False}
                            for name in ('quality','quality_verifier','publication_gate'))
        return {'method':'reviewed-semantic-impact-v1','status':'observed',
                'before_revision_id':before.id,'after_revision_id':after.id,
                'before_revision_hash':before.sha256,'after_revision_hash':after.sha256,
                'before_report_id':before_report_id,'after_report_id':after_report_id,
                'before_run_id':old_run.id,'after_run_id':new_run.id,
                'before_extraction_hash':literature.manifest_hash(old_extractor),
                'after_extraction_hash':literature.manifest_hash(new_extractor),
                'change':impact['change'],'fact_difference':diff,'stage_impact':stage_impact,
                'can_reuse_checks':False,'canon_changed':False,
                'limitations':['Результат объясняет только проверенные извлечения, а не весь смысл текста.',
                               'Сопоставление может пропустить события и не заменяет проверку изменённой ревизии.',
                               'Никакие проверки или факты в канон автоматически не переносятся.']}
    except (ValueError,UnicodeEncodeError,TypeError,KeyError,AttributeError,HTTPException):
        return _reason('invalid_or_unverified_evidence')


@router.get('/projects/{project_id}/scenes/{scene_id}/reviewed-semantic-impact')
def reviewed_semantic_impact(project_id: str, scene_id: str,
                            before_revision_id: str = Query(min_length=1,max_length=36),
                            after_revision_id: str = Query(min_length=1,max_length=36),
                            before_report_id: str = Query(min_length=1,max_length=36),
                            after_report_id: str = Query(min_length=1,max_length=36),
                            db: Session = Depends(get_db)):
    literature.project(db,project_id)
    literature.scene(db,project_id,scene_id)
    before=db.get(literature.Revision,before_revision_id)
    after=db.get(literature.Revision,after_revision_id)
    if not before or not after or before.scene_id!=scene_id or after.scene_id!=scene_id:
        raise HTTPException(404,'Ревизия этой сцены не найдена')
    return assess_semantic_changes(db,project_id,scene_id,before,after,before_report_id,after_report_id)


@router.get("/projects/{project_id}/scenes/{scene_id}/semantic-diff-guard")
def preview(project_id: str, scene_id: str,
            before_revision_id: str = Query(min_length=1, max_length=36),
            after_revision_id: str = Query(min_length=1, max_length=36),
            before_report_id: str = Query(min_length=1, max_length=36),
            after_report_id: str = Query(min_length=1, max_length=36),
            db: Session = Depends(get_db)):
    literature.project(db, project_id)
    literature.scene(db, project_id, scene_id)
    before = db.get(literature.Revision, before_revision_id)
    after = db.get(literature.Revision, after_revision_id)
    if not before or not after or before.scene_id != scene_id or after.scene_id != scene_id:
        raise HTTPException(404, "Ревизия этой сцены не найдена")
    return assess(db, project_id, scene_id, before, after, before_report_id, after_report_id)


@router.get('/projects/{project_id}/scenes/{scene_id}/canon-fact-correspondence')
def fact_correspondence(project_id: str, scene_id: str,
                        before_revision_id: str = Query(min_length=1, max_length=36),
                        after_revision_id: str = Query(min_length=1, max_length=36),
                        before_report_id: str = Query(min_length=1, max_length=36),
                        after_report_id: str = Query(min_length=1, max_length=36),
                        db: Session = Depends(get_db)):
    """Explain exact reviewed fact/quote matches without changing accepted canon."""
    from .canon_fact_correspondence import match, match_carried
    from .canon_fact_link import CanonFactLink, checked_facts
    scene = literature.scene(db, project_id, scene_id)
    before = db.get(literature.Revision, before_revision_id)
    after = db.get(literature.Revision, after_revision_id)
    if not before or not after or before.scene_id != scene_id or after.scene_id != scene_id:
        raise HTTPException(404, 'Ревизия этой сцены не найдена')
    if scene.accepted_revision_id != before.id:
        raise HTTPException(409, 'Исходная ревизия больше не принята')
    compared = assess(db, project_id, scene_id, before, after, before_report_id, after_report_id)
    if compared.get('observation') != 'matching_reviewed_extractions':
        raise HTTPException(409, {'message': 'Не подтверждены проверки обеих ревизий',
                                  'reason': compared.get('reason')})
    old_report = db.get(literature.Validation, before_report_id)
    new_report = db.get(literature.Validation, after_report_id)
    # State assertions carry a separate two-reviewer evidence bundle. Its
    # archive replay must be integrated before a revision link may use it.
    if any(any(key in report.coverage for key in ('fact_states','fact_state_run_id','archived_fact_state_bundle'))
           for report in (old_report, new_report)):
        raise HTTPException(409, 'Перенос проверенных состояний пока не поддерживает архив доказательств')
    old_ids, new_ids = old_report.coverage.get('canon_fact_ids'), new_report.coverage.get('canon_fact_ids')
    if not isinstance(old_ids, list) or not isinstance(new_ids, list):
        raise HTTPException(409, 'В проверке отсутствует перечень фактов')
    directly_accepted = db.scalars(select(literature.Fact).where(literature.Fact.project_id == project_id,
        literature.Fact.source_revision_id == before.id, literature.Fact.status == 'accepted')).all()
    new = db.scalars(select(literature.Fact).where(literature.Fact.project_id == project_id,
        literature.Fact.id.in_(new_ids))).all()
    if len(set(old_ids)) != len(old_ids) or len(set(new_ids)) != len(new_ids) or {fact.id for fact in new} != set(new_ids):
        raise HTTPException(409, 'Предложения не совпадают с проверкой')
    try:
        predecessors = db.scalars(select(CanonFactLink).where(CanonFactLink.project_id == project_id,
            CanonFactLink.scene_id == scene_id, CanonFactLink.after_revision_id == before.id,
            CanonFactLink.after_report_id == old_report.id)).all()
        if predecessors:
            if len(predecessors) != 1 or directly_accepted:
                raise ValueError('Неподдерживаемые факты текущей ревизии')
            predecessor = predecessors[0]
            old = checked_facts(db, predecessor)
            prior = db.scalars(select(literature.Fact).where(literature.Fact.project_id == project_id,
                literature.Fact.id.in_(old_ids))).all()
            if {fact.id for fact in prior} != set(old_ids):
                raise ValueError('Предложения предшествующей ревизии изменились')
            pairs = match_carried(project_id, before, after, old, prior, new, predecessor.evidence['pairs'])
        else:
            predecessor = None
            if {fact.id for fact in directly_accepted} != set(old_ids):
                raise ValueError('Принятые факты не совпадают с проверкой')
            pairs = match(project_id, before, after, directly_accepted, new)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise HTTPException(409, 'Не удалось однозначно сопоставить факты и цитаты') from exc
    return {'method': 'exact-fact-correspondence-preview-v1', 'pairs': pairs,
            **({'predecessor_link_id':predecessor.id} if predecessor else {}),
            'can_reuse_checks': False, 'canon_changed': False,
            'limitations': ['Сопоставление не доказывает полноту извлечения и не переносит канон.',
                            'Проверки сцены и главы остаются обязательными.']}


@router.post('/projects/{project_id}/scenes/{scene_id}/canon-fact-correspondence', status_code=201)
def record_fact_correspondence(project_id: str, scene_id: str,
                               before_revision_id: str = Query(min_length=1, max_length=36),
                               after_revision_id: str = Query(min_length=1, max_length=36),
                               before_report_id: str = Query(min_length=1, max_length=36),
                               after_report_id: str = Query(min_length=1, max_length=36),
                               db: Session = Depends(get_db)):
    """Record reviewed correspondence without accepting or changing canon."""
    return record_checked_correspondence(db, project_id, scene_id, before_revision_id,
                                         after_revision_id, before_report_id, after_report_id,
                                         commit=True)


def record_checked_correspondence(db, project_id, scene_id, before_revision_id,
                                  after_revision_id, before_report_id, after_report_id, *, commit):
    """Record evidence in the caller's acceptance transaction, or commit alone."""
    from .branches import BranchHead, CanonCommit, main_branch
    from .canon_fact_link import CanonFactLink
    from .semantic_guard_bundle import capture

    # Do not let autoflush or refresh overwrite a caller's pending changes.
    # A caller may already have loaded a scene before waiting on the project
    # lock, so refresh the clean identity map once the lock has been acquired.
    with db.no_autoflush:
        if db.new or db.dirty or db.deleted:
            raise HTTPException(409, 'Перед сохранением связи завершите текущие изменения')
        project = literature.project(db, project_id, True)
    db.expire_all()
    if project.status != 'active' or project.restored_unverified:
        raise HTTPException(409, 'Для восстановленного проекта нужна новая проверка')
    correspondence = fact_correspondence(project_id, scene_id, before_revision_id,
                                         after_revision_id, before_report_id, after_report_id, db)
    branch = main_branch(db, project_id)
    head = db.get(BranchHead, (branch.id, scene_id))
    if not head or head.accepted_revision_id != before_revision_id or head.draft_revision_id != after_revision_id:
        raise HTTPException(409, 'Ревизии сцены изменились')
    expected_facts = {row['fact_id'] for row in correspondence['pairs']}
    cursor, visited, source_commit = branch.canon_head_id, set(), None
    while cursor:
        if cursor in visited:
            raise HTTPException(409, 'Повреждена история канона')
        visited.add(cursor)
        node = db.get(CanonCommit, cursor)
        if not node or node.project_id != project_id or node.branch_id != branch.id:
            raise HTTPException(409, 'Повреждена история канона')
        if node.scene_id == scene_id:
            source_commit = node
            break
        cursor = node.parent_id
    if (not source_commit or source_commit.revision_id != before_revision_id
        or source_commit.validation_id != before_report_id
        or len(source_commit.fact_ids or []) != len(expected_facts)
        or set(source_commit.fact_ids or []) != expected_facts):
        raise HTTPException(409, 'Принятые факты не совпадают с историей канона')
    before = db.get(literature.Revision, before_revision_id)
    after = db.get(literature.Revision, after_revision_id)
    try:
        old_run, _ = _review(db, project_id, scene_id, before, before_report_id)
        new_run, _ = _review(db, project_id, scene_id, after, after_report_id)
        evidence = {'version': 'canon-fact-correspondence-v1', 'project_id': project_id,
                    'scene_id': scene_id, 'source_commit_id': source_commit.id,
                    'pairs': correspondence['pairs'],
                    'before_review': capture(db, old_run, db.get(literature.Validation, before_report_id)),
                    'after_review': capture(db, new_run, db.get(literature.Validation, after_report_id))}
        if correspondence.get('predecessor_link_id'):
            evidence['version'] = 'canon-fact-correspondence-v2'
            evidence['predecessor_link_id'] = correspondence['predecessor_link_id']
        checksum = literature.manifest_hash(evidence)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise HTTPException(409, 'История проверок не может быть сохранена без потери доказательств') from exc
    existing = db.scalar(select(CanonFactLink).where(CanonFactLink.project_id == project_id,
        CanonFactLink.before_report_id == before_report_id, CanonFactLink.after_report_id == after_report_id))
    if existing:
        if existing.evidence_sha256 != checksum or existing.evidence != evidence:
            raise HTTPException(409, 'Сохранённая связь отличается от текущих доказательств')
        return {'id': existing.id, 'status': 'recorded', 'can_reuse_checks': False}
    row = CanonFactLink(id=literature.uid(), project_id=project_id, scene_id=scene_id,
        before_revision_id=before_revision_id, after_revision_id=after_revision_id,
        before_report_id=before_report_id, after_report_id=after_report_id,
        evidence=evidence, evidence_sha256=checksum)
    db.add(row)
    if commit:
        db.commit()
    else:
        db.flush()
    return {'id': row.id, 'status': 'recorded', 'can_reuse_checks': False}


@router.get('/projects/{project_id}/scenes/{scene_id}/semantic-guard-evidence-compare')
def compare_recorded(project_id: str, scene_id: str,
                     before_evidence_id: str = Query(min_length=1,max_length=36),
                     after_evidence_id: str = Query(min_length=1,max_length=36),
                     db: Session = Depends(get_db)):
    """Recheck inert recorded inputs, never the current validity of a scene."""
    from .history import ArchiveHistory
    from .semantic_guard_bundle import compare, verify
    literature.project(db,project_id)
    literature.scene(db,project_id,scene_id)
    try:
        rows=[db.get(ArchiveHistory,identifier) for identifier in (before_evidence_id,after_evidence_id)]
        if (before_evidence_id == after_evidence_id or any(not row or row.project_id != project_id
            or row.kind != 'semantic_guard' or not isinstance(row.data,dict)
            or set(row.data) != {'archived_semantic_guard'} for row in rows)):
            raise ValueError('История недоступна')
        bundles=[row.data['archived_semantic_guard'] for row in rows]
        if any(not isinstance(bundle,dict) or bundle.get('scene_id') != scene_id for bundle in bundles):
            raise ValueError('История другой сцены')
        revisions=[db.get(literature.Revision,bundle.get('revision_id')) for bundle in bundles]
        reports=[db.get(literature.Validation,bundle.get('report',{}).get('id')) for bundle in bundles]
        if any(item is None for item in [*revisions,*reports]): raise ValueError('История неполная')
        for bundle,revision,report in zip(bundles,revisions,reports):
            verify(bundle,project_id,revision,report)
        return compare(bundles[0],bundles[1],project_id,revisions[0],revisions[1])
    except (ValueError,TypeError,KeyError,AttributeError,HTTPException) as exc:
        raise HTTPException(409,'Не подтверждена история сравнения ревизий') from exc
