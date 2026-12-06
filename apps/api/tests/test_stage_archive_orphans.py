"""Corrupt or cross-scoped ledger rows must never disappear from an export."""

import pytest
from sqlalchemy import select

from bookfactory import jobs, literature
from bookfactory.stage_checkpoints import StageAttemptPlan, StageAttemptDispatch, StageCheckpoint
from test_private_workspace import site, P  # noqa: F401
from test_stage_checkpoints import prepared


@pytest.mark.parametrize('damage', ['orphan_checkpoint', 'checkpoint_wrong_project', 'checkpoint_wrong_stage',
                                    'plan_wrong_project', 'dispatch_wrong_fence', 'dispatch_other_run_and_project'])
def test_export_rejects_unmatched_or_cross_project_stage_evidence(site, monkeypatch, damage):
    factory, run_id, source, _ = prepared(site, monkeypatch)
    client, _, _ = site
    project = source['project_id']
    path = P + f'/projects/{project}/archive-export?include_evidence=true'
    baseline = client.get(path)
    assert baseline.status_code == 200, baseline.text
    other_project = client.post(P + '/projects', json={'title': 'Другой проект'}).json()['id']
    with factory.begin() as db:
        plan = db.scalar(select(StageAttemptPlan).where(StageAttemptPlan.run_id == run_id))
        assert plan
        if damage == 'orphan_checkpoint':
            orphan_run = jobs.Run(id=literature.uid(), project_id=project, scene_id=source['scene_id'],
                                  kind='review', body_hash='synthetic', status='queued', source=source,
                                  routing={}, steps=[])
            db.add(orphan_run)
            db.flush()
            db.add(StageCheckpoint(project_id=project, run_id=orphan_run.id, stage_index=0,
                                   commitment={}, commitment_hash='0' * 64))
        elif damage == 'checkpoint_wrong_project':
            db.add(StageCheckpoint(project_id=other_project, run_id=run_id, stage_index=plan.stage_index,
                                   commitment={'plan_id': plan.id}, commitment_hash='0' * 64))
        elif damage == 'checkpoint_wrong_stage':
            db.add(StageCheckpoint(project_id=project, run_id=run_id, stage_index=99,
                                   commitment={'plan_id': plan.id}, commitment_hash='0' * 64))
        elif damage == 'plan_wrong_project':
            db.add(StageAttemptPlan(project_id=other_project, run_id=run_id, fence=99, stage_index=plan.stage_index,
                                    plan={}, plan_hash='0' * 64))
        elif damage == 'dispatch_wrong_fence':
            db.add(StageAttemptDispatch(project_id=project, run_id=run_id, fence=99, plan_id=plan.id,
                                        dispatch={}, dispatch_hash='0' * 64))
        else:
            foreign = jobs.Run(id=literature.uid(), project_id=other_project, scene_id=None, kind='review',
                               body_hash='synthetic', status='queued', source={}, routing={}, steps=[])
            db.add(foreign)
            db.flush()
            # The FK points to this project's plan, but the other fields belong
            # to another project and run. Export must not silently omit it.
            db.add(StageAttemptDispatch(project_id=other_project, run_id=foreign.id, fence=99,
                                        plan_id=plan.id, dispatch={}, dispatch_hash='0' * 64))
    result = client.get(path)
    assert result.status_code == 409, result.text
