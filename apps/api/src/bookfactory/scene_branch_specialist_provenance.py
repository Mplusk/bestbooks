"""Read-only branch specialist provenance; does not enable a model call."""
import copy
import os
from sqlalchemy import select
from . import (literature, lqe_specialists, scene_pipeline_intent, scene_review_provenance,
               scene_stage_evidence, scene_writer_provenance, scene_specialist_provenance)

ENABLED=os.getenv('BOOKFACTORY_BRANCH_SPECIALISTS_ENABLED','false').strip().casefold()=='true'


def valid_predecessors(db,run,fence,*,require_current,completing_guard_id=None):
    """Check the complete writer/style and prior specialist chain under its fence."""
    from .portable_scene_pipeline_intent import capture as capture_intent
    from . import portable_scene_stage, specialist_source_guard
    try:
        routing=run.routing; sequence=routing.get('sequence'); stage=run.stage
        passes=lqe_specialists.passes(routing.get('bindings',{}))
        prefix=['writer','scene_local_preflight','extractor','continuity_reviewer','style_reviewer']
        end=len(prefix)+len(passes)
        if (not ENABLED or not scene_specialist_provenance.ENABLED or not scene_stage_evidence.ENABLED
            or not scene_writer_provenance.ENABLED or run.kind!='write' or not passes
            or not run.source.get('branch_id') or not routing.get('scene_branch_pipeline')
            or not routing.get('specialists') or sequence!=prefix+passes+['quality','quality_verifier']
            or type(stage) is not int or not len(prefix)<=stage<=end+1
            or not isinstance(run.steps,list) or len(run.steps) not in {stage,stage+1}
            or (len(run.steps)==stage+1 and (run.status not in {'running','pause_requested'}
                or not isinstance(run.steps[-1],dict) or run.steps[-1].get('stage_index')!=stage))
            or not scene_review_provenance.valid_style_predecessor(db,run,run.source,stage,fence,
                 require_current=require_current,completing_guard_id=completing_guard_id)):
            return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
        original=db.get(literature.Revision,intent.intent['initial_source']['scene_revision_id'])
        revision=db.get(literature.Revision,run.source['scene_revision_id'])
        portable=capture_intent(db,intent,run,original)
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run.id)).all()
        def find(kind,record=None):
            found=[row for row in rows if row.kind==kind and isinstance(row.data,dict)
                   and (record is None or row.data.get('record')==record)]
            if len(found)!=1: raise ValueError('Missing or duplicated predecessor')
            return found[0]
        def group(row):
            members=[entry for entry in rows if entry.fence==row.fence]
            starts=[entry for entry in members if entry.kind=='start']
            if len(starts)!=1: raise ValueError('Missing stage start')
            start=starts[0]
            bundle={'method':'scene-stage-evidence-history-v1','id':start.id,'project_id':start.project_id,
                    'run_id':start.run_id,'fence':start.fence,'entries':[
                        {'id':entry.id,'project_id':entry.project_id,'run_id':entry.run_id,'fence':entry.fence,
                         'kind':entry.kind,'data':copy.deepcopy(entry.data),'data_hash':entry.data_hash}
                        for entry in members]}
            guard=specialist_source_guard.archive_snapshot(db,bundle)
            if guard is not None: bundle['source_fence_history']=guard
            return bundle
        writer=group(find('transition')); extractor=group(find('extract_result',run.steps[2]))
        continuity=group(find('review_result',run.steps[3])); style=group(find('review_result',run.steps[4]))
        starts=[entry for entry in style['entries'] if entry['kind']=='start']
        accepted_id=starts[0]['data'].get('accepted_revision_id')
        accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
        prior=[]
        for index in range(len(prefix),min(stage,end)):
            record=run.steps[index]
            result=find('special_result',record)
            receipt=find_receipt(rows,result.fence)
            if (not scene_writer_provenance.provider_receipt(receipt.data.get('response'))
                or result.fence>=fence): return False
            prior.append(group(result))
        if prior:
            portable_scene_stage.verify_specialists_after_writer(prior,portable,revision,style,continuity,
                                                                extractor,writer,original,accepted)
        if stage==end+1:
            quality=run.steps[end]; result=find('quality_result',quality); receipt=find_receipt(rows,result.fence)
            starts=[entry for entry in rows if entry.fence==result.fence and entry.kind=='start']
            if (len(starts)!=1 or starts[0].data.get('stage_index')!=end
                or starts[0].data.get('predecessor_snapshot')!=run.steps[:end]
                or not scene_writer_provenance.provider_receipt(receipt.data.get('response'))
                or not (prior and prior[-1]['fence']<result.fence<fence)):
                return False
            portable_scene_stage._verify(group(result),portable,revision,accepted_revision=accepted,
                                         authorized_source=run.source)
        return True
    except (ValueError,TypeError,KeyError,AttributeError,IndexError):
        return False


def find_receipt(rows,fence):
    matches=[row for row in rows if row.fence==fence and row.kind=='receipt']
    if len(matches)!=1: raise ValueError('Missing or duplicated receipt')
    return matches[0]
