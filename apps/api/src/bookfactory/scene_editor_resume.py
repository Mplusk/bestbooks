"""Read-only evidence check for the editor → regression boundary.

This check is not a permission to call a provider or to apply a candidate.
It proves only the existing main-scene prefix, source and editor evidence.
"""
import os
from types import SimpleNamespace
from sqlalchemy import select
from . import scene_edit_provenance, scene_initial_provenance, scene_pipeline_intent

ENABLED = os.getenv('BOOKFACTORY_EDITOR_PIPELINE_ENABLED','false').strip().casefold()=='true'
GUARD_METHOD = 'editor-regression-source-fence-v1'


def unsupported_cursor(run):
    """Explicitly stop edit branches that lack a durable protected proof."""
    routing=run.routing if isinstance(run.routing,dict) else {}
    sequence=routing.get('sequence')
    if (routing.get('editor_regression_guard_method')!=GUARD_METHOD or not isinstance(sequence,list)
        or type(run.stage) is not int or not 0<=run.stage<len(sequence)):
        return False
    role=sequence[run.stage]
    return role=='regression_original' or role=='editor' and run.stage!=6


def candidate(db, run, *, active_fence=None):
    from . import scene_resume, scene_stage_evidence, scene_writer_provenance
    try:
        initial=list(scene_initial_provenance.SEQUENCE)
        if (not scene_edit_provenance.ENABLED or not scene_stage_evidence.ENABLED
            or not scene_writer_provenance.ENABLED or run.kind!='write'
            or run.status not in ({'running','pause_requested'} if active_fence is not None else {'paused_user','queued'})
            or run.error is not None or not isinstance(run.source,dict) or run.source.get('branch_id') is not None
            or not isinstance(run.routing,dict) or run.routing.get('sequence')!=[*initial,'editor','regression_previous']
            or type(run.stage) is not int or run.stage!=7 or not scene_resume.known_origin_history(run)
            or not isinstance(run.steps,list) or len(run.steps)!=run.stage
            or any(not isinstance(s,dict) or s.get('role')!=([*initial,'editor'][i])
                   or s.get('stage_index')!=i or s.get('status')!='succeeded' or s.get('error') is not None
                   for i,s in enumerate(run.steps))): return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        if not intent or not scene_pipeline_intent.valid(db,run,intent): return False
        source=intent.intent['initial_source']; routing=intent.intent['initial_routing']
        ancestry=intent.intent.get('editor_ancestry')
        if ancestry is not None and (not isinstance(ancestry,dict)
            or ancestry.get('baseline_id')!=source.get('scene_revision_id')):
            # A second baseline comparison is not yet a protected call path.
            return False
        if (run.source!=source or routing.get('sequence')!=initial
            or run.routing.get('provisional_base') is not None
            or {k:v for k,v in run.routing.items() if k!='sequence'}!=
               {k:v for k,v in routing.items() if k!='sequence'}): return False
        original=SimpleNamespace(**{key:getattr(run,key) for key in ('id','kind','project_id','scene_id','body_hash','status','error')},
            source=source,routing=routing,steps=run.steps[:6])
        if not scene_initial_provenance.valid(db,original,6,run.fence+1,require_current=True): return False
        if not scene_edit_provenance.valid_editor_before_regression(db,run): return False
        # A previous sent request at this boundary may have incurred a cost or
        # changed remote state even if Run.steps has no corresponding record.
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        editors=[row for row in rows if row.kind=='edit_candidate' and isinstance(row.data,dict)]
        if len(editors)!=1 or editors[0].data.get('record')!=run.steps[6]: return False
        starts=[row for row in rows if isinstance(row.data,dict) and row.kind=='start'
                and row.data.get('role')=='regression_previous']
        if active_fence is None:
            if starts: return False
        elif (type(active_fence) is not int or len(starts)!=1 or starts[0].fence!=active_fence): return False
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False
