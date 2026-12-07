"""Durable, bounded local attempts to prove neighboring audit carry.

The journal never grants reuse. Only literary_carry_record's complete live
verification may create a carry record. Restored journal entries stay inert.
"""
import importlib.util
from pathlib import Path
from fastapi import APIRouter,Depends,HTTPException
from sqlalchemy import ForeignKey,Integer,String,UniqueConstraint,CheckConstraint,Index,select,text,or_
from sqlalchemy.orm import Mapped,mapped_column
from sqlalchemy.exc import DBAPIError
from . import literature,semantic_pair_tasks,semantic_auto_compare,jobs
from .db import Base,SessionLocal,get_db

router=APIRouter(tags=['semantic-auto-carry'])
MAX_ATTEMPTS=3
LEASE_SECONDS=120
LOCK_KEY=18695673560544073
REASONS={
    'Model configuration is busy':'source_busy', 'Literary source is busy':'source_busy',
    'Semantic model route changed':'route_changed', 'Scene review route or captured evidence changed':'route_changed',
    'Semantic comparison is unavailable':'semantic_unconfirmed',
    'A unique independent semantic comparison is required':'semantic_unconfirmed',
    'Semantic comparison lacks provider evidence':'semantic_unconfirmed',
    'Semantic reviewers did not confirm unchanged facts':'semantic_unconfirmed',
    'Scene reviews are no longer current':'review_stale',
    'Changed scene is not the current accepted revision':'source_changed',
    'Changed scene is not a direct revision':'source_changed',
    'Canon transition is not the immediate main-branch successor':'source_changed',
    'Literary input changed':'source_changed',
    'No unique reviewed fact correspondence':'facts_unconfirmed',
    'Accepted canonical facts changed':'facts_unconfirmed',
    'Accepted fact evidence changed':'facts_unconfirmed',
}


class SemanticAutoCarryAttempt(Base):
    __tablename__='semantic_auto_carry_attempts'
    __table_args__=(UniqueConstraint('project_id','audit_id','canon_head_id',name='uq_semantic_auto_carry_scope'),
        CheckConstraint('attempts >= 0 AND attempts <= 3',name='ck_semantic_auto_carry_attempts'),
        CheckConstraint("status IN ('checking','waiting','verified','blocked')",name='ck_semantic_auto_carry_status'),
        Index('ix_semantic_auto_carry_project','project_id'))
    id:Mapped[str]=mapped_column(String(36),primary_key=True,default=literature.uid)
    project_id:Mapped[str]=mapped_column(ForeignKey('literature_projects.id'))
    audit_id:Mapped[str]=mapped_column(ForeignKey('literature_chapter_audits.id'))
    task_id:Mapped[str]=mapped_column(ForeignKey('semantic_pair_tasks.id'))
    canon_head_id:Mapped[str]=mapped_column(ForeignKey('literature_canon_commits.id'))
    carry_id:Mapped[str|None]=mapped_column(ForeignKey('literary_carry_records.id'),nullable=True)
    attempts:Mapped[int]=mapped_column(Integer)
    status:Mapped[str]=mapped_column(String(20))
    reason:Mapped[str|None]=mapped_column(String(64),nullable=True)
    lease:Mapped[int]=mapped_column(Integer)


def guard_installed(db):
    if db.get_bind().dialect.name!='postgresql': return False
    try:
        schema=db.scalar(text('SELECT current_schema()'))
        q=db.get_bind().dialect.identifier_preparer.quote_schema(schema)
        path=Path(__file__).parents[2]/'alembic'/'versions'/'0082_semantic_auto_carry.py'
        spec=importlib.util.spec_from_file_location('bf_semantic_auto_carry_82',path)
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        expected=module.pg_guard(q).split('$$')[1].strip()
        rows=db.execute(text('''SELECT p.prosrc,p.proconfig,p.prosecdef,t.tgtype,t.tgargs
            FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid
            JOIN pg_catalog.pg_namespace pn ON pn.oid=p.pronamespace
            WHERE n.nspname=current_schema() AND pn.nspname=current_schema()
              AND c.relname='semantic_auto_carry_attempts' AND t.tgname='semantic_auto_carry_immutable'
              AND p.proname='guard_semantic_auto_carry' AND p.pronargs=0 AND NOT t.tgisinternal
              AND t.tgenabled IN ('O','A') AND t.tgqual IS NULL''')).all()
        if (len(rows)!=1 or rows[0][0].strip()!=expected or rows[0][1]!=['search_path=pg_catalog']
            or rows[0][2] or rows[0][3]!=27 or bytes(rows[0][4])!=b''): return False
        history_expected=module.pg_history_guard(q).split('$$')[1].strip()
        history_rows=db.execute(text('''SELECT p.prosrc,p.proconfig,p.prosecdef,t.tgtype,t.tgargs
            FROM pg_catalog.pg_trigger t JOIN pg_catalog.pg_class c ON c.oid=t.tgrelid
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace JOIN pg_catalog.pg_proc p ON p.oid=t.tgfoid
            JOIN pg_catalog.pg_namespace pn ON pn.oid=p.pronamespace
            WHERE n.nspname=current_schema() AND pn.nspname=current_schema()
              AND c.relname='archive_history' AND t.tgname='semantic_auto_carry_history_immutable'
              AND p.proname='guard_semantic_auto_carry_history' AND p.pronargs=0 AND NOT t.tgisinternal
              AND t.tgenabled IN ('O','A') AND t.tgqual IS NULL''')).all()
        if (len(history_rows)!=1 or history_rows[0][0].strip()!=history_expected
            or history_rows[0][1]!=['search_path=pg_catalog'] or history_rows[0][2]
            or history_rows[0][3]!=27 or bytes(history_rows[0][4])!=b''):return False
        unique=db.scalar(text('''SELECT count(*) FROM pg_catalog.pg_constraint con
          JOIN pg_catalog.pg_class c ON c.oid=con.conrelid JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
          JOIN pg_catalog.pg_index i ON i.indexrelid=con.conindid
          WHERE n.nspname=current_schema() AND c.relname='semantic_auto_carry_attempts' AND con.contype='u'
            AND con.convalidated AND NOT con.condeferrable AND i.indisvalid AND i.indisready
            AND ARRAY(SELECT a.attname::text FROM unnest(con.conkey) WITH ORDINALITY AS k(attnum,ord)
              JOIN pg_catalog.pg_attribute a ON a.attrelid=c.oid AND a.attnum=k.attnum ORDER BY k.ord)
              =ARRAY['project_id','audit_id','canon_head_id']::text[]'''))
        return unique==1
    except (OSError,ValueError,TypeError,AttributeError,ImportError,IndexError):
        return False


def _next(db,cursor):
    from .branches import Branch,CanonCommit
    from .chapter_audits import ChapterAudit
    from .lqe_chapters import KIND
    stmt=(select(semantic_pair_tasks.SemanticPairTask).where(
        semantic_pair_tasks.SemanticPairTask.status=='succeeded',
        semantic_pair_tasks.SemanticPairTask.request_key.like(semantic_auto_compare.KEY_PREFIX+'%'))
        .order_by(semantic_pair_tasks.SemanticPairTask.id).limit(32))
    if cursor: stmt=stmt.where(semantic_pair_tasks.SemanticPairTask.id>cursor)
    tasks=db.scalars(stmt).all()
    if not tasks:return None,None
    for task in tasks:
        snapshot=task.snapshot if isinstance(task.snapshot,dict) else {}
        scene=db.get(literature.Scene,task.scene_id)
        # Serialize first journal reservation with archive export. Export locks
        # the same project before observing the journal; skip, never wait here.
        project=db.scalar(select(literature.Project).where(literature.Project.id==task.project_id)
                          .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if (not scene or not project or project.status!='active' or project.restored_unverified
            or scene.project_id!=project.id or scene.revision_id!=snapshot.get('after_revision_id')
            or scene.accepted_revision_id!=snapshot.get('after_revision_id')): continue
        # Restored observations cannot grant reuse or reset the retry budget.
        # A validated v2 marker blocks the whole scene/chapter pair, across all
        # audit IDs and canon heads. Legacy or damaged markers block the project.
        from .history import ArchiveHistory
        from .portable_semantic_auto_carry import verify,SCOPED_METHOD
        from .campaigns import Chapter
        markers=db.scalars(select(ArchiveHistory).where(ArchiveHistory.project_id==project.id,
                            ArchiveHistory.kind=='semantic_auto_carry').limit(1001)).all()
        blocked=set();invalid=len(markers)>1000
        for marker in markers[:1000]:
            try:
                bundle=marker.data['archived_semantic_auto_carry']
                verify(bundle,project.id)
                if bundle['method']!=SCOPED_METHOD:invalid=True;break
                scoped_scene=db.get(literature.Scene,bundle['scene_id'])
                scoped_chapter=db.get(Chapter,bundle['chapter_id'])
                if (not scoped_scene or not scoped_chapter or scoped_scene.project_id!=project.id
                    or scoped_chapter.project_id!=project.id):invalid=True;break
                blocked.add((bundle['scene_id'],bundle['chapter_id']))
            except (TypeError,KeyError,ValueError,AttributeError):
                invalid=True;break
        if invalid:continue
        branch=db.scalar(select(Branch).where(Branch.project_id==project.id,Branch.is_main.is_(True),Branch.archived.is_(False)))
        head=db.get(CanonCommit,branch.canon_head_id) if branch and branch.canon_head_id else None
        if (not head or head.scene_id!=scene.id or head.revision_id!=scene.revision_id
            or head.project_id!=project.id or head.branch_id!=branch.id or not head.parent_id): continue
        audits=db.scalars(select(ChapterAudit).where(ChapterAudit.project_id==project.id,
            ChapterAudit.branch_id==branch.id,ChapterAudit.status=='PASS').order_by(ChapterAudit.id).limit(101)).all()
        if len(audits)>100:continue
        for audit in audits:
            if (scene.id,audit.chapter_id) in blocked:continue
            manifest=audit.manifest
            if (not isinstance(manifest,dict) or manifest.get('kind')!=KIND
                or manifest.get('canon_head_id')!=head.parent_id or not isinstance(manifest.get('scenes'),list)
                or not manifest['scenes'] or any(not isinstance(s,dict) or s.get('scene_id')==scene.id
                                                  or not isinstance(s.get('scene_id'),str) for s in manifest['scenes'])): continue
            # A new audit or head is not a fresh allowance for the same
            # scene/chapter issue. Keep the existing journal authoritative;
            # it may be too stale to retry, which deliberately requires review.
            prior=db.scalar(select(SemanticAutoCarryAttempt.id)
                .join(semantic_pair_tasks.SemanticPairTask,
                      semantic_pair_tasks.SemanticPairTask.id==SemanticAutoCarryAttempt.task_id)
                .join(ChapterAudit,ChapterAudit.id==SemanticAutoCarryAttempt.audit_id)
                .where(SemanticAutoCarryAttempt.project_id==project.id,
                       semantic_pair_tasks.SemanticPairTask.project_id==project.id,
                       semantic_pair_tasks.SemanticPairTask.scene_id==scene.id,
                       ChapterAudit.project_id==project.id,ChapterAudit.chapter_id==audit.chapter_id,
                       or_(SemanticAutoCarryAttempt.audit_id!=audit.id,
                           SemanticAutoCarryAttempt.canon_head_id!=head.id)).limit(1))
            if prior:continue
            scope=select(SemanticAutoCarryAttempt).where(
                SemanticAutoCarryAttempt.project_id==project.id,SemanticAutoCarryAttempt.audit_id==audit.id,
                SemanticAutoCarryAttempt.canon_head_id==head.id)
            # A row hidden by SKIP LOCKED is not evidence that no row exists.
            # Otherwise a concurrent owner of the row could trigger a duplicate
            # insert or make the scheduler miss a durable attempt counter.
            exists=db.scalar(select(SemanticAutoCarryAttempt.id).where(
                SemanticAutoCarryAttempt.project_id==project.id,SemanticAutoCarryAttempt.audit_id==audit.id,
                SemanticAutoCarryAttempt.canon_head_id==head.id))
            attempt=db.scalar(scope.with_for_update(skip_locked=True))
            if exists and attempt is None:continue
            if attempt and (attempt.task_id!=task.id or attempt.status in ('verified','blocked')
                            or attempt.status=='checking' and attempt.lease>jobs.now()):continue
            if attempt is None:
                attempt=SemanticAutoCarryAttempt(project_id=project.id,audit_id=audit.id,task_id=task.id,
                    canon_head_id=head.id,attempts=0,status='waiting',lease=0)
                db.add(attempt);db.flush()
            if attempt.attempts>=MAX_ATTEMPTS:
                attempt.status='blocked';attempt.reason='attempt_limit';attempt.lease=0
                return task.id,None
            attempt.attempts+=1;attempt.status='checking';attempt.reason=None
            attempt.lease=jobs.now()+LEASE_SECONDS;db.flush()
            return task.id,{'id':attempt.id,'project_id':project.id,'audit_id':audit.id,
                            'task_id':task.id,'attempt':attempt.attempts}
    return tasks[-1].id,None


def tick(factory=SessionLocal,cursor=None):
    """Reserve durably before local proof; a crash consumes one of three tries."""
    from . import literary_carry_record
    if not (semantic_auto_compare.ENABLED and semantic_pair_tasks.SEMANTIC_FACT_REVIEW_ENABLED
            and literary_carry_record.ENABLED and literary_carry_record.REUSE_ENABLED):return None
    reserved=None
    with factory.begin() as db:
        if db.get_bind().dialect.name!='postgresql' or not guard_installed(db):return None
        if db.scalar(text('SHOW transaction_isolation'))!='read committed':return None
        if not db.scalar(text('SELECT pg_try_advisory_xact_lock(:key)'),{'key':LOCK_KEY}):return cursor
        cursor,reserved=_next(db,cursor)
    if not reserved:return cursor
    carry_id=None
    failure='proof_unconfirmed'
    try:
        from .chapter_audits import ChapterAudit
        with factory.begin() as db:
            record=literary_carry_record.prepare(db,reserved['project_id'],reserved['audit_id'])
            audit=db.get(ChapterAudit,reserved['audit_id'])
            confirmed=literary_carry_record.reuse_for_audit(db,audit)
            if (not confirmed or confirmed.id!=record.id or
                record.proof.get('semantic_pair',{}).get('task_id')!=reserved['task_id']):
                raise ValueError('Literary carry proof was not confirmed')
            carry_id=record.id
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError,DBAPIError) as exc:
        # Only known, non-sensitive reason codes are retained; an unexpected
        # exception is explicitly unspecified, never fabricated as a diagnosis.
        failure='source_busy' if isinstance(exc,DBAPIError) else REASONS.get(str(exc),'proof_unconfirmed')
    # Stale/late workers cannot overwrite a later reservation.
    with factory.begin() as db:
        row=db.scalar(select(SemanticAutoCarryAttempt).where(SemanticAutoCarryAttempt.id==reserved['id'])
                      .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if row and row.status=='checking' and row.attempts==reserved['attempt']:
            row.lease=0
            if carry_id:
                row.status='verified';row.reason=None;row.carry_id=carry_id
            else:
                row.status='blocked' if row.attempts>=MAX_ATTEMPTS else 'waiting'
                row.reason=failure
    return cursor


@router.get('/projects/{project_id}/semantic-auto-carry-attempts')
def list_attempts(project_id:str,db=Depends(get_db)):
    """A bounded history of automation; not a current validity check."""
    literature.project(db,project_id)
    rows=db.scalars(select(SemanticAutoCarryAttempt).where(SemanticAutoCarryAttempt.project_id==project_id)
        .order_by(SemanticAutoCarryAttempt.id).limit(101)).all()
    from .chapter_audits import ChapterAudit
    from .campaigns import Chapter
    titles={}
    for row in rows[:100]:
        audit=db.get(ChapterAudit,row.audit_id)
        chapter=db.get(Chapter,audit.chapter_id) if audit and audit.project_id==project_id else None
        task=db.get(semantic_pair_tasks.SemanticPairTask,row.task_id)
        scene=db.get(literature.Scene,task.scene_id) if task and task.project_id==project_id else None
        titles[row.id]=(chapter if chapter and chapter.project_id==project_id else None,
                        scene if scene and scene.project_id==project_id else None)
    from .history import ArchiveHistory
    from .portable_semantic_auto_carry import verify,SCOPED_METHOD
    markers=db.scalars(select(ArchiveHistory).where(ArchiveHistory.project_id==project_id,
                        ArchiveHistory.kind=='semantic_auto_carry').order_by(ArchiveHistory.id).limit(101)).all()
    blocks=[]
    for marker in markers[:100]:
        scoped=False;chapter=None;scene=None
        try:
            bundle=marker.data['archived_semantic_auto_carry'];verify(bundle,project_id)
            if bundle['method']==SCOPED_METHOD:
                scene=db.get(literature.Scene,bundle['scene_id']);chapter=db.get(Chapter,bundle['chapter_id'])
                scoped=bool(scene and chapter and scene.project_id==project_id and chapter.project_id==project_id)
        except (ValueError,TypeError,KeyError,AttributeError):pass
        blocks.append({'id':marker.id,'scope':'scene_chapter' if scoped else 'project',
                       'book_id':chapter.book_id if scoped else None,
                       'chapter_title':chapter.title if scoped else None,'scene_title':scene.title if scoped else None})
    return {'items':[{'id':r.id,'audit_id':r.audit_id,'task_id':r.task_id,'canon_head_id':r.canon_head_id,
        'attempts':r.attempts,'status':r.status,'reason':r.reason,'carry_id':r.carry_id,
        'chapter_title':titles[r.id][0].title if titles[r.id][0] else None,
        'book_id':titles[r.id][0].book_id if titles[r.id][0] else None,
        'scene_title':titles[r.id][1].title if titles[r.id][1] else None} for r in rows[:100]],
        'restored_blocks':blocks,'truncated':len(rows)>100 or len(markers)>100,
        'current_proof_checked':False,'can_reuse_checks':False}
