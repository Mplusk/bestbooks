"""Bounded opt-in scheduling of independently checked semantic comparisons.

This never reuses a report or changes canon.  The ordinary semantic-pair
worker owns every model call and the ordinary literary-carry verifier decides
whether any later audit may be reused.
"""
import hashlib
import os
from fastapi import HTTPException
from sqlalchemy import select, text
from . import jobs, literature, revision_impact, semantic_pair_tasks

ENABLED=os.getenv('BOOKFACTORY_SEMANTIC_AUTOCOMPARE_ENABLED','false').strip().casefold()=='true'
KEY_PREFIX='semantic-auto-v1:'
SCAN_LIMIT=32
MAX_CANON_HISTORY=256
INTERVAL_SECONDS=60
LOCK_KEY=18695673560544072


def _previous_commit(db,branch,scene):
    from .branches import CanonCommit
    node_id=branch.canon_head_id
    seen=set()
    while node_id:
        if node_id in seen or len(seen)>=MAX_CANON_HISTORY: return None
        seen.add(node_id)
        node=db.get(CanonCommit,node_id)
        if (not node or node.project_id!=scene.project_id or node.branch_id!=branch.id
            or node.literary_provenance_v!=1): return None
        if node.scene_id==scene.id:
            return node if node.revision_id==scene.accepted_revision_id else None
        node_id=node.parent_id
    return None


def _potential_audit(db,scene,branch):
    """Avoid paying for a comparison when no neighboring audit can benefit."""
    from .chapter_audits import ChapterAudit
    from .lqe_chapters import KIND, current_manifest, ensure_current
    from .chapter_audit_ledger import verify_literary_live
    rows=db.scalars(select(ChapterAudit).where(ChapterAudit.project_id==scene.project_id,
        ChapterAudit.branch_id==branch.id,ChapterAudit.status=='PASS').order_by(
        ChapterAudit.created_at.desc(),ChapterAudit.id.desc()).limit(101)).all()
    if len(rows)>100: return False
    for audit in rows:
        manifest=audit.manifest
        if (isinstance(manifest,dict) and manifest.get('kind')==KIND
            and manifest.get('canon_head_id')==branch.canon_head_id
            and isinstance(manifest.get('scenes'),list) and manifest['scenes']
            and all(isinstance(item,dict) and isinstance(item.get('scene_id'),str)
                    and item['scene_id']!=scene.id for item in manifest['scenes'])):
            try:
                # Status alone is not model provenance. Reconstruct the
                # current manifest and both provider-backed audit receipts.
                if (literature.manifest_hash(current_manifest(db,audit))==audit.manifest_sha256
                    and ensure_current(db,audit) and verify_literary_live(db,audit)):
                    return True
            except (HTTPException,ValueError,TypeError,KeyError,AttributeError):
                continue
    return False


def _candidate(db,scene_id,after_id):
    from .branches import Branch, BranchHead
    scene=db.get(literature.Scene,scene_id)
    if not scene or not scene.accepted_revision_id or scene.revision_id!=after_id: return None
    project=db.scalar(select(literature.Project).where(literature.Project.id==scene.project_id)
                      .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if not project or project.status!='active' or project.restored_unverified: return None
    # Refresh the scene after obtaining the project lock, as in ordinary writes.
    scene=db.scalar(select(literature.Scene).where(literature.Scene.id==scene_id)
                    .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if not scene or scene.revision_id!=after_id or not scene.accepted_revision_id: return None
    before=db.get(literature.Revision,scene.accepted_revision_id)
    after=db.get(literature.Revision,after_id)
    if not before or not after or before.id==after.id or after.parent_id!=before.id: return None
    try: impact=revision_impact.analyze(before,after)
    except (ValueError,TypeError,UnicodeEncodeError): return None
    change=impact['change']
    if not change or not before.text or change['enclosing_changed_characters']*20>=len(before.text): return None
    branch=db.scalar(select(Branch).where(Branch.project_id==project.id,Branch.is_main.is_(True),Branch.archived.is_(False)))
    if not branch or not branch.canon_head_id: return None
    head=db.get(BranchHead,(branch.id,scene.id))
    if not head or head.accepted_revision_id!=before.id or head.draft_revision_id!=after.id: return None
    commit=_previous_commit(db,branch,scene)
    if not commit: return None
    before_report=db.get(literature.Validation,commit.validation_id)
    if (not before_report or before_report.project_id!=project.id or before_report.scene_id!=scene.id
        or before_report.revision_id!=before.id or before_report.status!='PASS'): return None
    reports=db.scalars(select(literature.Validation).where(literature.Validation.project_id==project.id,
        literature.Validation.scene_id==scene.id,literature.Validation.revision_id==after.id,
        literature.Validation.coverage['kind'].as_string()=='final_validation',
        literature.Validation.coverage['branch_id'].as_string().is_(None))
        .order_by(literature.Validation.id).limit(2)).all()
    # Stage reports accompany every final report. Only competing final reports
    # for the same main-branch revision can make its outcome ambiguous.
    if len(reports)!=1 or reports[0].status!='PASS': return None
    # Never automatically reissue any comparison for this revision pair, even
    # when another pair of reports is selected or the former outcome is unknown.
    prior=db.scalar(select(semantic_pair_tasks.SemanticPairTask.id).where(
        semantic_pair_tasks.SemanticPairTask.project_id==project.id,
        semantic_pair_tasks.SemanticPairTask.scene_id==scene.id,
        semantic_pair_tasks.SemanticPairTask.snapshot['before_revision_id'].as_string()==before.id,
        semantic_pair_tasks.SemanticPairTask.snapshot['after_revision_id'].as_string()==after.id).limit(1))
    if prior or not _potential_audit(db,scene,branch): return None
    # Do not pay for automatic semantic comparison if reviewed extractions
    # already show changes. The ordinary source builder checks both reports,
    # quotes and current context again; the queued task repeats these checks.
    from .semantic_fact_review import NO_DIFF_METHOD
    try:
        _,_,_,source=semantic_pair_tasks._source(db,project.id,scene.id,before.id,after.id,None,
                                                (before_report.id,reports[0].id))
        if source.get('fact_review_source',{}).get('method')!=NO_DIFF_METHOD: return None
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError):
        return None
    return project.id,scene.id,semantic_pair_tasks.Start(before_revision_id=before.id,after_revision_id=after.id,
        before_report_id=before_report.id,after_report_id=reports[0].id)


def tick(db,cursor=None):
    """Queue at most one comparison per minute across schedulers; never call a model.

    Return a scan cursor for bounded, fair iteration. All durable idempotency,
    identity and model proof remain owned by semantic_pair_tasks.start/execute.
    """
    if (not ENABLED or not semantic_pair_tasks.SEMANTIC_FACT_REVIEW_ENABLED
        or db.get_bind().dialect.name!='postgresql' or not semantic_pair_tasks.fact_review_barrier_supported(db)):
        return None
    if db.scalar(text('SHOW transaction_isolation'))!='read committed': return None
    if not db.scalar(text('SELECT pg_try_advisory_xact_lock(:key)'),{'key':LOCK_KEY}): return cursor
    recent=db.scalar(select(semantic_pair_tasks.SemanticPairTask.id).where(
        semantic_pair_tasks.SemanticPairTask.request_key.like(KEY_PREFIX+'%'),
        semantic_pair_tasks.SemanticPairTask.created_at>=jobs.now()-INTERVAL_SECONDS).limit(1))
    active=db.scalar(select(semantic_pair_tasks.SemanticPairTask.id).where(
        semantic_pair_tasks.SemanticPairTask.request_key.like(KEY_PREFIX+'%'),
        semantic_pair_tasks.SemanticPairTask.status.in_(('queued','running'))).limit(1))
    if recent or active: return cursor
    stmt=(select(literature.Scene.id,literature.Scene.revision_id).join(literature.Project,
        literature.Project.id==literature.Scene.project_id).where(
        literature.Project.status=='active',literature.Project.restored_unverified.is_(False),
        literature.Scene.revision_id.is_not(None),literature.Scene.accepted_revision_id.is_not(None),
        literature.Scene.revision_id!=literature.Scene.accepted_revision_id)
        .order_by(literature.Scene.id).limit(SCAN_LIMIT))
    if cursor: stmt=stmt.where(literature.Scene.id>cursor)
    rows=db.execute(stmt).all()
    if not rows: return None
    for scene_id,after_id in rows:
        # Release project locks from earlier ineligible scenes; never hold many
        # project rows while starting another candidate.
        savepoint=db.begin_nested()
        try:
            candidate=_candidate(db,scene_id,after_id)
            if not candidate:
                savepoint.rollback(); continue
            savepoint.commit()
        except (HTTPException,ValueError,TypeError,KeyError,AttributeError):
            savepoint.rollback(); continue
        project_id,scene_id,body=candidate
        raw='|'.join((project_id,scene_id,body.before_revision_id,body.after_revision_id,
                      body.before_report_id,body.after_report_id))
        key=KEY_PREFIX+hashlib.sha256(raw.encode()).hexdigest()
        try:
            semantic_pair_tasks.start(project_id,scene_id,body,idempotency_key=key,db=db)
        except (HTTPException,ValueError,TypeError,KeyError,AttributeError):
            db.rollback()
        return scene_id
    return rows[-1][0]
