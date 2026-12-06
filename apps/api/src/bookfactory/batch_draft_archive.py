"""Prevent portable export from silently dropping live batch evidence."""

from fastapi import HTTPException
from sqlalchemy import or_, select
from sqlalchemy.exc import OperationalError


def require_portable_batch_state(db, project_id, include_evidence=False):
    """Called with the project lock held; fail instead of inverting locks.

    ZIP archives do not preserve active campaigns or their run evidence. Even
    a cancelled batch remains nonportable when a run or pin exists. Full DB
    backups are independent and are not changed here.
    """
    from .branches import Branch
    from .campaigns import Campaign
    from .jobs import Run

    try:
        with db.begin_nested():
            project_branches = set(db.scalars(select(Branch.id).where(Branch.project_id == project_id)).all())
            rows = db.scalars(select(Campaign).where(or_(
                              Campaign.project_id == project_id, Campaign.branch_id.in_(project_branches)))
                              .order_by(Campaign.id).with_for_update(nowait=True)
                              .execution_options(populate_existing=True)).all()
    except OperationalError as exc:
        raise HTTPException(409, "Кампании изменяются; повторите экспорт позже") from exc
    portable = []
    for row in rows:
        snapshot = row.config_snapshot
        if not isinstance(snapshot, dict) or snapshot.get("campaign_workflow_mode") not in (None, "guided", "semi_auto", "batch_draft"):
            raise HTTPException(409, "Экспорт недоступен: состояние кампании не распознано")
        if snapshot.get("campaign_workflow_mode") != "batch_draft":
            continue
        pins = snapshot.get("batch_pins")
        if row.project_id != project_id or row.branch_id not in project_branches:
            raise HTTPException(409, "Экспорт недоступен: история пакетной кампании не переносится в архив")
        if row.status == 'cancelled' and row.job_id is None and row.cursor == 0 and pins == []:
            continue
        if (not include_evidence or row.status not in {'needs_audit', 'cancelled'}
            or not isinstance(row.scene_ids, list) or not row.scene_ids
            or type(row.cursor) is not int or row.cursor < 0 or row.cursor > len(row.scene_ids)
            or not isinstance(pins, list) or len(pins) != row.cursor
            or (row.status == 'needs_audit' and (row.job_id is not None or row.cursor != len(row.scene_ids)))
            or (row.job_id is not None and (not isinstance(row.job_id, str) or row.cursor >= len(row.scene_ids)))):
            raise HTTPException(409, "Экспорт недоступен: история пакетной кампании не переносится в архив")
        try:
            expected = {p['run_id'] for p in pins if isinstance(p,dict)}
            if row.job_id is not None:
                if row.job_id in expected:
                    raise ValueError('Повторная ссылка на запуск')
                expected.add(row.job_id)
            runs = db.scalars(select(Run).where(or_(Run.project_id == project_id,
                Run.request_key.like('campaign:' + row.id + ':%'),
                Run.routing['batch_draft']['campaign_id'].as_string() == row.id))).all()
            associated = {run.id for run in runs if
                          (isinstance(run.request_key,str) and run.request_key.startswith('campaign:' + row.id + ':'))
                          or (isinstance(run.routing,dict) and isinstance(run.routing.get('batch_draft'),dict)
                              and run.routing['batch_draft'].get('campaign_id') == row.id)}
            if (len(expected) != len(pins) + int(row.job_id is not None) or expected != associated
                or any(run.project_id != project_id for run in runs if run.id in associated)):
                raise ValueError('Неполная история запусков')
        except (ValueError,TypeError,KeyError,AttributeError) as exc:
            raise HTTPException(409, 'Экспорт недоступен: история запусков кампании неполна') from exc
        portable.append(row)
    return portable


def require_portable_stage_reuse_state(db, project_id):
    """Stage reuse decisions are not yet represented in portable archives."""
    from .jobs import Run
    from .stage_checkpoints import StageReuseDecision

    project_runs = select(Run.id).where(Run.project_id == project_id)
    if db.scalar(select(StageReuseDecision.id).where(or_(
        StageReuseDecision.project_id == project_id, StageReuseDecision.run_id.in_(project_runs))).limit(1)):
        raise HTTPException(409, "История повторного использования этапов пока не переносится")
