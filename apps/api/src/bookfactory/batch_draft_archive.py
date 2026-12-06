"""Prevent portable export from silently dropping live batch evidence."""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import OperationalError


def require_portable_batch_state(db, project_id):
    """Called with the project lock held; fail instead of inverting locks.

    ZIP archives do not preserve active campaigns or their run evidence. Even
    a cancelled batch remains nonportable when a run or pin exists. Full DB
    backups are independent and are not changed here.
    """
    from .campaigns import Campaign

    try:
        with db.begin_nested():
            rows = db.scalars(select(Campaign).where(Campaign.project_id == project_id)
                              .order_by(Campaign.id).with_for_update(nowait=True)
                              .execution_options(populate_existing=True)).all()
    except OperationalError as exc:
        raise HTTPException(409, "Кампании изменяются; повторите экспорт позже") from exc
    for row in rows:
        snapshot = row.config_snapshot
        if not isinstance(snapshot, dict) or snapshot.get("campaign_workflow_mode") not in (None, "guided", "semi_auto", "batch_draft"):
            raise HTTPException(409, "Экспорт недоступен: состояние кампании не распознано")
        if snapshot.get("campaign_workflow_mode") != "batch_draft":
            continue
        pins = snapshot.get("batch_pins")
        if row.status != "cancelled" or row.job_id is not None or row.cursor != 0 or pins != []:
            raise HTTPException(409, "Экспорт недоступен: история пакетной кампании не переносится в архив")


def require_portable_stage_reuse_state(db, project_id):
    """Stage reuse decisions are not yet represented in portable archives."""
    from .stage_checkpoints import StageReuseDecision

    if db.scalar(select(StageReuseDecision.id).where(StageReuseDecision.project_id == project_id).limit(1)):
        raise HTTPException(409, "История повторного использования этапов пока не переносится")
