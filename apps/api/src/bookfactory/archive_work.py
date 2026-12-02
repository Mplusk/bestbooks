"""Withdraw queued/active work when an owner archives a project."""

from sqlalchemy import select
from .book_audits import BookAudit
from .campaigns import Campaign
from .chapter_audits import ChapterAudit
from .jobs import Run, log
from .retrieval import IndexBuild


def withdraw(db, project_id):
    for model, terminal in [
        (Run, ("succeeded", "failed", "cancelled", "unknown_remote_outcome")),
        (Campaign, ("succeeded", "accepted", "cancelled")),
        (BookAudit, ("PASS", "FAIL", "INCONCLUSIVE", "cancelled", "unknown_remote_outcome")),
        (ChapterAudit, ("PASS", "FAIL", "INCONCLUSIVE", "cancelled", "unknown_remote_outcome")),
        (IndexBuild, ("ready", "failed", "cancelled")),
    ]:
        query = (
            select(model)
            .where(model.project_id == project_id, model.status.not_in(terminal))
            .with_for_update(skip_locked=True)
        )
        for task in db.scalars(query):
            task.status = "cancelled"
            if hasattr(task, "fence"):
                task.fence += 1
                task.lease = 0
            if model is Run:
                log(db, task)
