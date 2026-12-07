"""Synthetic local checkpoint integrity checks; no remote model calls."""
import copy
from uuid import uuid4
import pytest
from sqlalchemy import select
from fastapi.encoders import jsonable_encoder
from bookfactory import jobs, literature, scene_final_checkpoint as final, scene_pipeline_preflight as local
from test_private_workspace import site  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401


def make_report(db,run,status):
    row=literature.Validation(id=str(uuid4()),project_id=run.project_id,scene_id=run.scene_id,
        revision_id=run.source['scene_revision_id'],status=status,coverage={},issues=[])
    db.add(row); db.flush()
    return jsonable_encoder(literature.validation_json(row))


def test_final_checkpoint_is_idempotent_and_rejects_conflicting_result(trace_job):
    _,factory,_,_,run_id,_=trace_job
    with factory.begin() as db:
        run=db.get(jobs.Run,run_id); run.stage=len(run.routing['sequence'])
        report=make_report(db,run,'INCONCLUSIVE')
        point=final.capture(db,run,report)
        assert final.capture(db,run,report).id==point.id
        other=make_report(db,run,'PASS')
        with pytest.raises(ValueError,match='different result'):
            final.capture(db,run,other)
        bad=copy.deepcopy(report); bad['revision_id']='not-the-revision'
        with pytest.raises(ValueError,match='current revision'):
            final.capture(db,run,bad)
        bad=copy.deepcopy(report); bad['created_at']='2000-01-01T00:00:00+00:00'
        with pytest.raises(ValueError,match='current revision'):
            final.capture(db,run,bad)
    with factory() as db:
        assert len(db.scalars(select(local.SceneLocalCheckpoint).where(local.SceneLocalCheckpoint.run_id==run_id)).all())==1


def test_timestamp_contract_normalizes_utc_but_rejects_other_instants():
    assert final.same_timestamp('2026-01-01T00:00:00','2026-01-01T03:00:00+03:00')
    assert not final.same_timestamp('2026-01-01T00:00:00+00:00','2026-01-01T00:00:01+00:00')
    with pytest.raises(ValueError): final.same_timestamp('not-a-time','2026-01-01T00:00:00+00:00')


def test_rollback_removes_both_validation_and_checkpoint(trace_job):
    _,factory,_,_,run_id,_=trace_job
    with factory.begin() as db:
        run=db.get(jobs.Run,run_id); run.stage=len(run.routing['sequence'])
        with pytest.raises(RuntimeError,match='injected'):
            with db.begin_nested():
                report=make_report(db,run,'INCONCLUSIVE')
                final.capture(db,run,report)
                raise RuntimeError('injected')
        assert db.get(literature.Validation,report['id']) is None
        assert not db.scalars(select(local.SceneLocalCheckpoint).where(local.SceneLocalCheckpoint.run_id==run_id)).all()
