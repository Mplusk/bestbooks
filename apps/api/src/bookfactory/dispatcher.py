import logging
import time
from sqlalchemy import select
from .db import SessionLocal
from .jobs import Run, execute, log
from .retrieval import IndexBuild, index_one
from .providers import Connection, configured, now, sync_one


def _reuse_project_available(db, run):
    # Avoid an implicit flush of another Run before checking its Project.
    from . import jobs, stage_checkpoints
    with db.no_autoflush:
        intent = db.scalar(select(stage_checkpoints.StageReuseIntent.id).where(stage_checkpoints.StageReuseIntent.run_id == run.id))
        if intent is None and not (isinstance(run.routing, dict) and 'review_reuse' in run.routing):
            return True
        return jobs._lock_review_reuse_project(db, run) is not None


def _chapter_audit_project_available(db, audit):
    # Audit is already locked by the dispatch query: never wait for Project or
    # flush pending audits while another transaction may hold Project → Audit.
    from .literature import Project
    with db.no_autoflush:
        return db.scalar(select(Project).where(Project.id == audit.project_id)
                         .with_for_update(skip_locked=True)) is not None


def dispatch_style_confirmation():
    """Schedule at-most-once confirmations without locking a Run before its Project."""
    from . import style_confirmation_journal as journal, style_confirmation_runner as runner
    from . import style_confirmation_task as tasks, style_confirmation_worker as worker, style_confirmation_apply
    from fastapi import HTTPException
    from sqlalchemy.exc import OperationalError
    from sqlalchemy import exists

    with SessionLocal.begin() as db:
        # Recovery is independent of the feature switch: disabling new work
        # must not turn an already dispatched request into a retryable one.
        worker.expire(db,now())
        if not (journal.ENABLED and runner.ENABLED and journal.installed(db)):
            return
        candidate_ids=db.scalars(select(Run.id).where(
            Run.status=='paused_review',
            Run.error=='Ожидается независимое подтверждение проверки стиля',
            ~exists(select(journal.StyleConfirmationTask.id).where(journal.StyleConfirmationTask.run_id==Run.id)),
        ).order_by(Run.created_at).limit(16)).all()
        finished_ids=db.scalars(select(journal.StyleConfirmationTask.id).join(
            Run,Run.id==journal.StyleConfirmationTask.run_id).where(
            journal.StyleConfirmationTask.status=='succeeded',Run.status=='paused_review',
            Run.error=='Ожидается независимое подтверждение проверки стиля').limit(16)).all()
    for task_id in finished_ids:
        try:
            with SessionLocal.begin() as db:
                style_confirmation_apply.apply(db,task_id)
        except (ValueError,HTTPException,OperationalError):
            # Missing provider evidence, disagreement, stale data or a busy
            # source leaves the run paused; no second model call is made.
            continue
    for run_id in candidate_ids:
        try:
            with SessionLocal.begin() as db:
                tasks.create(db,db.get(Run,run_id))
        except ValueError:
            # Busy or stale sources remain paused; never manufacture a task.
            continue
    queued=[]
    with SessionLocal.begin() as db:
        if not (journal.ENABLED and runner.ENABLED and journal.installed(db)):
            return
        for task in db.scalars(select(journal.StyleConfirmationTask).where(
            journal.StyleConfirmationTask.status=='queued',journal.StyleConfirmationTask.lease<=now()
        ).order_by(journal.StyleConfirmationTask.id).limit(4).with_for_update(skip_locked=True)):
            task.lease=now()+30
            queued.append(task.id)
    for task_id in queued:
        worker.execute.apply_async(args=[task_id],retry=False)


def dispatch():
    from .audit_worker import audit_book
    from .book_audits import BookAudit
    from .chapter_audits import ChapterAudit, audit_chapter
    from .chapter_finding_adjudication import FindingReview, run_review
    from .independent_audits import preserve_primary
    from .anchor_disclosure import DisclosureTask
    from .anchor_disclosure_worker import review_anchor_disclosure
    from .scene_disclosure import SceneDisclosure, enabled as scene_disclosure_enabled, run_review as run_scene_disclosure
    from .semantic_pair_tasks import SemanticPairTask, execute as execute_semantic_pair
    from . import batch_disclosure
    from .batch_disclosure_worker import run as run_batch_disclosure

    dispatch_style_confirmation()
    jobs = []
    audits = []
    chapter_audits = []
    finding_reviews = []
    disclosures = []
    scene_disclosures = []
    semantic_pairs = []
    batch_disclosures = []
    with SessionLocal.begin() as db:
        # A previously dispatched request may finish or expire after the
        # setting is disabled. Preserve unknown outcomes regardless of the
        # switch; never requeue a checked writer while context is disabled.
        for task in db.scalars(select(batch_disclosure.BatchDisclosureTask).where(
            batch_disclosure.BatchDisclosureTask.status == 'running',
            batch_disclosure.BatchDisclosureTask.lease <= now()).with_for_update(skip_locked=True)):
            batch_disclosure.expire(task,now())
        for task in db.scalars(select(batch_disclosure.BatchDisclosureTask).where(
            batch_disclosure.BatchDisclosureTask.status.in_(('checked','paused_review','paused_stale','unknown_remote_outcome'))
        ).with_for_update(skip_locked=True)):
            intent = db.get(batch_disclosure.BatchDisclosureIntent,task.intent_id)
            run = (db.scalar(select(Run).where(Run.id == intent.run_id,Run.project_id == task.project_id)
                   .with_for_update(skip_locked=True).execution_options(populate_existing=True)) if intent else None)
            if run and run.status == 'waiting_disclosure':
                if task.status == 'checked' and not (batch_disclosure.WORKER_AVAILABLE and batch_disclosure.CONTEXT_TRANSFER_AVAILABLE):
                    message='Проверка контекста отключена; продолжение ожидает включения'
                    if run.error != message:
                        run.error=message
                        log(db,run)
                    continue
                run.status = {'checked':'queued','paused_review':'paused_review',
                              'paused_stale':'paused_stale','unknown_remote_outcome':'unknown_remote_outcome'}[task.status]
                run.error = None if task.status == 'checked' else (task.error or 'Проверка контекста не подтверждена')
                run.due = 0
                log(db,run)
        if batch_disclosure.WORKER_AVAILABLE and batch_disclosure.CONTEXT_TRANSFER_AVAILABLE:
            for task in db.scalars(select(batch_disclosure.BatchDisclosureTask).where(
                batch_disclosure.BatchDisclosureTask.status == 'queued',
                batch_disclosure.BatchDisclosureTask.lease <= now()).limit(4).with_for_update(skip_locked=True)):
                batch_disclosures.append(task.id)
                task.lease = now() + 30
        for task in db.scalars(select(SemanticPairTask).where(
            SemanticPairTask.status == 'running', SemanticPairTask.lease < now()).with_for_update(skip_locked=True)):
            task.status, task.error, task.fence, task.lease = (
                'unknown_remote_outcome', 'Потеряна связь с исполнителем', task.fence + 1, 0)
        for task in db.scalars(select(SemanticPairTask).where(
            SemanticPairTask.status == 'queued', SemanticPairTask.due <= now()).limit(4).with_for_update(skip_locked=True)):
            semantic_pairs.append(task.id)
            task.due = now() + 30
        for r in db.scalars(
            select(Run)
            .where(Run.status == "waiting_retry", Run.due <= now())
            .order_by(Run.due)
            .limit(16)
            .with_for_update(skip_locked=True)
        ):
            if not _reuse_project_available(db, r):
                continue
            r.status, r.error = "queued", None
            log(db, r)
        for r in db.scalars(
            select(Run)
            .where(
                Run.status.in_(["running", "pause_requested", "cancel_requested"]),
                Run.lease < now(),
            )
            .with_for_update(skip_locked=True)
        ):
            if not _reuse_project_available(db, r):
                continue
            r.status, r.error, r.fence = (
                "unknown_remote_outcome",
                "Прервана связь с исполнителем",
                r.fence + 1,
            )
            log(db, r)
        for r in db.scalars(
            select(Run)
            .where(Run.status == "queued", Run.due <= now())
            .order_by(Run.created_at)
            .limit(16)
            .with_for_update(skip_locked=True)
        ):
            if not _reuse_project_available(db, r):
                continue
            jobs.append(r.id)
            r.due = now() + 30
        for audit in db.scalars(
            select(BookAudit)
            .where(BookAudit.status == "running", BookAudit.lease < now())
            .with_for_update(skip_locked=True)
        ):
            audit.status, audit.error, audit.fence = (
                "unknown_remote_outcome",
                "Потеряна связь с исполнителем",
                audit.fence + 1,
            )
            preserve_primary(audit)
        for audit in db.scalars(
            select(BookAudit)
            .where(BookAudit.status == "queued", BookAudit.due <= now())
            .limit(4)
            .with_for_update(skip_locked=True)
        ):
            audits.append(audit.id)
            audit.due = now() + 30
        for audit in db.scalars(
            select(ChapterAudit)
            .where(ChapterAudit.status == "running", ChapterAudit.lease < now())
            .with_for_update(skip_locked=True)
        ):
            if not _chapter_audit_project_available(db, audit):
                continue
            audit.status, audit.error, audit.fence = (
                "unknown_remote_outcome",
                "Потеряна связь с исполнителем",
                audit.fence + 1,
            )
            preserve_primary(audit)
        for audit in db.scalars(
            select(ChapterAudit)
            .where(ChapterAudit.status == "queued", ChapterAudit.due <= now())
            .limit(4)
            .with_for_update(skip_locked=True)
        ):
            if not _chapter_audit_project_available(db, audit):
                continue
            chapter_audits.append(audit.id)
            audit.due = now() + 30
        for task in db.scalars(select(FindingReview).where(
            FindingReview.status == "running", FindingReview.lease < now()).with_for_update(skip_locked=True)):
            task.status, task.error, task.fence, task.lease = (
                "unknown_remote_outcome", "Потеряна связь с исполнителем", task.fence + 1, 0)
        for task in db.scalars(select(FindingReview).where(
            FindingReview.status == "queued", FindingReview.due <= now()).limit(4).with_for_update(skip_locked=True)):
            finding_reviews.append(task.id)
            task.due = now() + 30
        for task in db.scalars(
            select(DisclosureTask)
            .where(DisclosureTask.status == "running", DisclosureTask.lease < now())
            .with_for_update(skip_locked=True)
        ):
            task.status, task.error, task.fence, task.lease = (
                "unknown_remote_outcome", "Потеряна связь с исполнителем", task.fence + 1, 0
            )
        for task in db.scalars(
            select(DisclosureTask)
            .where(DisclosureTask.status == "queued", DisclosureTask.due <= now())
            .order_by(DisclosureTask.created_at)
            .limit(4)
            .with_for_update(skip_locked=True)
        ):
            disclosures.append(task.id)
            task.due = now() + 30
        if scene_disclosure_enabled():
            for task in db.scalars(select(SceneDisclosure).where(
                SceneDisclosure.status == "running", SceneDisclosure.lease < now()).with_for_update(skip_locked=True)):
                task.status, task.error, task.fence, task.lease = (
                    "unknown_remote_outcome", "Потеряна связь с исполнителем", task.fence + 1, 0)
            for task in db.scalars(select(SceneDisclosure).where(
                SceneDisclosure.status == "queued", SceneDisclosure.due <= now()).limit(4).with_for_update(skip_locked=True)):
                scene_disclosures.append(task.id)
                task.due = now() + 30
    for id in audits:
        audit_book.apply_async(args=[id], retry=False)
    for id in chapter_audits:
        audit_chapter.apply_async(args=[id], retry=False)
    for id in finding_reviews:
        run_review.apply_async(args=[id], retry=False)
    for id in disclosures:
        review_anchor_disclosure.apply_async(args=[id], retry=False)
    for id in scene_disclosures:
        run_scene_disclosure.apply_async(args=[id], retry=False)
    for id in semantic_pairs:
        execute_semantic_pair.apply_async(args=[id], retry=False)
    for id in batch_disclosures:
        run_batch_disclosure.apply_async(args=[id], retry=False)
    for id in jobs:
        execute.apply_async(args=[id], retry=False)


def main():
    from concurrent.futures import ThreadPoolExecutor

    configured()
    with ThreadPoolExecutor(max_workers=2) as pool:
        active = {}
        semantic_cursor = None
        semantic_carry_cursor = None
        while True:
            try:
                from .campaigns import tick_campaigns
                from .book_autopilot import tick_book_autopilots

                with SessionLocal() as db:
                    tick_campaigns(db)
                    tick_book_autopilots(db)
                # This opt-in creates at most one protected comparison; it
                # never calls a model or accepts a revision in this process.
                from . import semantic_auto_compare
                if semantic_auto_compare.ENABLED:
                    with SessionLocal() as db:
                        semantic_cursor=semantic_auto_compare.tick(db,semantic_cursor)
                    from . import semantic_auto_carry
                    semantic_carry_cursor=semantic_auto_carry.tick(SessionLocal,semantic_carry_cursor)
                dispatch()
                active = {id: f for id, f in active.items() if not f.done()}
                with SessionLocal() as db:
                    from .qualification import candidate, evaluate_one
                    from .text_suggestions import candidate as suggestion_candidate, run_one as run_suggestion

                    suggestion_id = suggestion_candidate(db)
                    if suggestion_id and suggestion_id not in active and len(active) < 2:
                        active[suggestion_id] = pool.submit(run_suggestion, suggestion_id)

                    quality_id = candidate(db)
                    if quality_id and quality_id not in active and len(active) < 2:
                        active[quality_id] = pool.submit(evaluate_one, quality_id)
                    expired = db.scalars(
                        select(IndexBuild).where(
                            IndexBuild.status == "running", IndexBuild.updated_at < now() - 600
                        )
                    )
                    for build in expired:
                        build.status, build.error = "failed", "unknown_remote_outcome"
                    db.commit()
                    build_id = db.scalar(
                        select(IndexBuild.id).where(IndexBuild.status == "queued").limit(1)
                    )
                    if build_id and build_id not in active and len(active) < 2:
                        active[build_id] = pool.submit(index_one, build_id)
                    ids = list(
                        db.scalars(
                            select(Connection.id)
                            .where(Connection.enabled, Connection.due <= now())
                            .limit(20)
                        )
                    )
                for id in ids:
                    if id not in active and len(active) < 2:
                        active[id] = pool.submit(sync_one, id)
            except Exception as exc:
                logging.error("Dispatcher iteration failed (%s)", type(exc).__name__)
            time.sleep(3)


if __name__ == "__main__":
    main()
