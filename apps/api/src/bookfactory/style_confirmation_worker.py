"""Disabled at-most-once worker for explicit independent style confirmation."""
import copy
from sqlalchemy import select
from . import jobs, literature, providers, specialist_source_guard
from . import style_confirmation_journal as journal, style_confirmation_runner as runner, style_confirmation_task as tasks
from .db import SessionLocal


def _lock(db,task_id,*,states=('running',),current=True):
    # Project -> Run -> task; never wait on rows held by editorial work.
    project_id=db.scalar(select(journal.StyleConfirmationTask.project_id).where(journal.StyleConfirmationTask.id==task_id))
    run_id=db.scalar(select(journal.StyleConfirmationTask.run_id).where(journal.StyleConfirmationTask.id==task_id))
    if not project_id or not run_id: raise ValueError('Confirmation task is missing')
    project=db.scalar(select(literature.Project).where(literature.Project.id==project_id)
                      .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    run=db.scalar(select(jobs.Run).where(jobs.Run.id==run_id)
                  .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    task=db.scalar(select(journal.StyleConfirmationTask).where(journal.StyleConfirmationTask.id==task_id)
                   .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if (not project or project.status!='active' or not run or not task or task.status not in states
        or task.project_id!=project.id or task.run_id!=run.id or not journal.installed(db)
        or not specialist_source_guard.lock(db,project.id) or (current and not tasks.current(db,task,run))):
        raise ValueError('Confirmation source is stale or busy')
    return task,run


def _row(db,task_id,kind):
    row=db.scalar(select(journal.StyleConfirmationEvidence).where(
        journal.StyleConfirmationEvidence.task_id==task_id,journal.StyleConfirmationEvidence.kind==kind))
    if not row or not isinstance(row.data,dict) or row.data_hash!=literature.manifest_hash(row.data):
        raise ValueError('Confirmation evidence is missing or damaged')
    return row


def _append(db,task,kind,data):
    from .archive_evidence import check_sensitive
    check_sensitive(data)
    if db.scalar(select(journal.StyleConfirmationEvidence.id).where(
        journal.StyleConfirmationEvidence.task_id==task.id,journal.StyleConfirmationEvidence.kind==kind)):
        raise ValueError('Confirmation evidence was already recorded')
    row=journal.StyleConfirmationEvidence(id=literature.uid(),task_id=task.id,kind=kind,
        data=copy.deepcopy(data),data_hash=literature.manifest_hash(data))
    db.add(row); db.flush(); return row


def _portable(row):
    return {'kind':row.kind,'data':copy.deepcopy(row.data),'data_hash':row.data_hash}


@jobs.celery.task(name='bookfactory.confirm_style',acks_late=True)
def execute(task_id):
    if not journal.ENABLED or not runner.ENABLED: return
    try:
        with SessionLocal.begin() as db:
            task,run=_lock(db,task_id,states=('queued',))
            task.status='running'; task.fence+=1; task.lease=providers.now()+1800; db.flush()
            frozen=copy.deepcopy(task.input)
            connection=providers.get_binding(db,frozen['binding'])[0]
        expected=frozen['plan']
        def verify_current(plan):
            try:
                with SessionLocal.begin() as db:
                    task,_=_lock(db,task_id)
                    return task.fence==1 and plan==expected and task.input==frozen
            except Exception:
                return False
        def reserve(plan):
            return verify_current(plan)
        def prepare(plan,payload,prompt,schema):
            with SessionLocal.begin() as db:
                task,_=_lock(db,task_id)
                if plan!=expected or task.fence!=1: raise ValueError('Style plan changed')
                _append(db,task,'plan',plan)
            return True
        def dispatch(plan,payload,prompt,schema):
            with SessionLocal.begin() as db:
                task,_=_lock(db,task_id); saved=_row(db,task_id,'plan')
                if plan!=expected or saved.data!=plan: raise ValueError('Style dispatch changed')
                _append(db,task,'dispatch',{'method':'style-confirmation-dispatch-v1','plan_hash':saved.data_hash,
                    **{key:plan[key] for key in ('source_hash','prompt_sha256','schema_sha256')}})
            return True
        def capture_wire(plan,value):
            with SessionLocal.begin() as db:
                task,_=_lock(db,task_id)
                if plan!=expected: raise ValueError('Style wire changed')
                _row(db,task_id,'dispatch'); _append(db,task,'wire',value)
            return True
        def capture_raw(plan,value):
            # Preserve a late response without waiting on the project or Run.
            with SessionLocal.begin() as db:
                from .scene_stage_evidence import archive_receipt_lock
                project_id=db.scalar(select(journal.StyleConfirmationTask.project_id).where(
                    journal.StyleConfirmationTask.id==task_id))
                if not project_id or not archive_receipt_lock(db,project_id,wait=True):
                    raise ValueError('Style receipt history is busy')
                task=db.scalar(select(journal.StyleConfirmationTask).where(journal.StyleConfirmationTask.id==task_id)
                               .with_for_update(skip_locked=True).execution_options(populate_existing=True))
                if (not task or task.status not in {'running','unknown_remote_outcome'} or task.fence!=1
                    or task.input!=frozen or plan!=expected): raise ValueError('Style receipt owner changed')
                _row(db,task_id,'wire'); _append(db,task,'raw',value)
            return True
        def finish(plan,record,assessment):
            from .style_confirmation_evidence import verify
            with SessionLocal.begin() as db:
                task,_=_lock(db,task_id)
                if plan!=expected: raise ValueError('Style result source changed')
                rows=[_portable(_row(db,task_id,kind)) for kind in ('plan','dispatch','wire','raw')]
                verified=verify(frozen['challenge'],frozen['producer_steps'],*rows,record)
                if verified['assessment']!=assessment: raise ValueError('Style response was not reproduced')
                _append(db,task,'result',{'method':'style-confirmation-result-v1',
                    'record':copy.deepcopy(record),'assessment':assessment,'can_accept':False})
                task.status='succeeded'; task.lease=0; db.flush()
            return True
        runner.run(frozen['challenge'],frozen['binding'],connection,frozen['producer_steps'],frozen['configuration'],
            current=verify_current,reserve=reserve,prepare=prepare,dispatch=dispatch,
            capture_wire=capture_wire,capture_raw=capture_raw,finish=finish)
    except Exception:
        # A committed wire with no durable raw response is never retried.
        try:
            with SessionLocal.begin() as db:
                task=db.scalar(select(journal.StyleConfirmationTask).where(journal.StyleConfirmationTask.id==task_id)
                               .with_for_update(skip_locked=True).execution_options(populate_existing=True))
                if task and task.status=='running':
                    kinds=set(db.scalars(select(journal.StyleConfirmationEvidence.kind).where(
                        journal.StyleConfirmationEvidence.task_id==task_id)))
                    task.status='unknown_remote_outcome' if 'wire' in kinds and 'raw' not in kinds else 'failed'
                    task.error='unknown_remote_outcome' if task.status=='unknown_remote_outcome' else 'confirmation_failed'
                    task.lease=0
        except Exception:
            pass  # An unmodified running fence stays fail-closed for recovery.


def expire(db,now):
    """Keep old in-flight deliveries fenced even after the feature is disabled."""
    if not journal.installed(db,require_enabled=False): return
    for task in db.scalars(select(journal.StyleConfirmationTask).where(
        journal.StyleConfirmationTask.status=='running',journal.StyleConfirmationTask.lease<now)
        .with_for_update(skip_locked=True)):
        task.status='unknown_remote_outcome'; task.error='unknown_remote_outcome'; task.lease=0
