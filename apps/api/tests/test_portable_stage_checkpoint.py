"""Synthetic proof fixtures. No provider, archive import or replay is exercised."""
import copy
import pytest
from sqlalchemy import select
from bookfactory import jobs, literature, portable_stage_checkpoint as portable
from bookfactory.stage_checkpoints import StageAttemptPlan, StageAttemptDispatch, StageCheckpoint, finish_review_attempt
from test_stage_checkpoints import prepared
from test_private_workspace import site  # noqa: F401


def test_snapshot_detects_tampering_and_is_inert(site, monkeypatch):
    factory, run_id, source, record = prepared(site, monkeypatch)
    record['stage_index'] = 1
    record['attempt_fence'] = 4
    with factory.begin() as s:
        run = s.get(jobs.Run, run_id)
        record['validation_id'] = literature.save_ai_review(s, run.project_id, run.scene_id, source['scene_revision_id'], record['role'], record['output'])
        run.steps = [dict(record)]
        assert finish_review_attempt(s, run, 4, record)
    with factory() as s:
        run = s.get(jobs.Run, run_id)
        plan = s.scalar(select(StageAttemptPlan).where(StageAttemptPlan.run_id == run_id))
        dispatch = s.scalar(select(StageAttemptDispatch).where(StageAttemptDispatch.run_id == run_id))
        checkpoint = s.scalar(select(StageCheckpoint).where(StageCheckpoint.run_id == run_id))
        validation = s.get(literature.Validation, record['validation_id'])
        bundle = portable.build(run, plan, dispatch, checkpoint, validation)
        attempt = portable.build_attempt(run, plan, dispatch, checkpoint, validation)
        assert portable.verify_attempt(attempt, run.project_id, s.get(literature.Revision, source['scene_revision_id']))
        assert portable.verify(bundle, run.project_id, s.get(literature.Revision, source['scene_revision_id']))
        assert bundle['checkpoint']['reusable'] is False
    for path in [('source', 'text'), ('record', 'role'), ('plan', 'request_hash'), ('checkpoint', 'record_hash')]:
        changed = copy.deepcopy(bundle)
        changed[path[0]][path[1]] = 'corrupt'
        with pytest.raises(ValueError):
            portable.verify(changed)
    changed = copy.deepcopy(bundle)
    changed['routing']['api_key'] = 'secret'
    with pytest.raises(ValueError):
        portable.verify(changed)
