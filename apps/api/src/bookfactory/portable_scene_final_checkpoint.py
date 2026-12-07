"""Portable informational final checkpoint; import never recreates authority."""
import copy
from . import literature, scene_final_checkpoint


def capture(point,run,intent,revision,validation):
    from types import SimpleNamespace
    report=point.record.get('result') if isinstance(point.record,dict) else None
    sequence=run.routing.get('sequence') if isinstance(run.routing,dict) else None
    if not isinstance(sequence,list) or type(point.stage_index) is not int or not 1<=point.stage_index<=len(sequence):
        raise ValueError('Final checkpoint points outside the route')
    historic=SimpleNamespace(project_id=run.project_id,scene_id=run.scene_id,id=run.id,
        stage=point.stage_index,routing={'sequence':sequence[:point.stage_index]},
        source=point.record.get('source_snapshot') if isinstance(point.record,dict) else None)
    expected=scene_final_checkpoint.build(historic,report,revision,validation,point.record.get('resume_ref'))
    if (point.project_id!=run.project_id or point.run_id!=run.id
        or point.record!=expected or point.record_hash!=literature.manifest_hash(expected)
        or not intent or intent.project_id!=run.project_id or intent.run_id!=run.id
        or intent.intent.get('final_checkpoint_method')!=scene_final_checkpoint.METHOD
        or sum(isinstance(step,dict) and step.get('role')=='final_validate' and step.get('output')==report
               for step in run.steps)!=1):
        raise ValueError('Final checkpoint does not match the run')
    return {'method':'scene-final-checkpoint-history-v1','id':point.id,'intent_id':intent.id,
            'record':copy.deepcopy(point.record),'record_hash':point.record_hash}


def verify(bundle,project_id,revision,validation):
    if (not isinstance(bundle,dict) or set(bundle)!={'method','id','intent_id','record','record_hash'}
        or bundle.get('method')!='scene-final-checkpoint-history-v1'
        or not isinstance(bundle.get('id'),str) or not bundle['id']
        or not isinstance(bundle.get('intent_id'),str) or not bundle['intent_id']
        or not isinstance(bundle.get('record'),dict)):
        raise ValueError('Invalid final checkpoint history')
    r=bundle['record']; source=r.get('source_snapshot'); result=r.get('result')
    fields={'method','stage_index','project_id','scene_id','run_id','revision_id','source_snapshot','source_hash','result','transport'}
    if 'resume_ref' in r:
        fields.add('resume_ref')
        ref=r['resume_ref']
        if (not isinstance(ref,dict) or set(ref)!={'method','id','snapshot_hash','fence'}
            or ref.get('method')!='review-final-inplace-v1' or not isinstance(ref.get('id'),str) or not ref['id']
            or not isinstance(ref.get('snapshot_hash'),str) or len(ref['snapshot_hash'])!=64
            or type(ref.get('fence')) is not int or ref['fence']<0):
            raise ValueError('Invalid final continuation reference')
    if (set(r)!=fields or r.get('method')!=scene_final_checkpoint.METHOD or r.get('transport')!='local'
        or r.get('project_id')!=project_id or not isinstance(r.get('run_id'),str) or not r['run_id']
        or type(r.get('stage_index')) is not int or r['stage_index']<1
        or literature.manifest_hash(r)!=bundle['record_hash'] or not isinstance(source,dict)
        or literature.manifest_hash(source)!=r.get('source_hash') or not isinstance(result,dict)
        or not revision or revision.id!=r.get('revision_id') or revision.scene_id!=r.get('scene_id')
        or source.get('scene_revision_id')!=revision.id or source.get('scene_id')!=revision.scene_id
        or source.get('project_id')!=project_id or source.get('text')!=revision.text
        or revision.sha256!=literature.digest(revision.text) or not validation
        or any(getattr(validation,k)!=result.get(k) for k in ('id','scene_id','revision_id','status','coverage','issues'))
        or not scene_final_checkpoint.same_timestamp(validation.created_at,result.get('created_at'))):
        raise ValueError('Final checkpoint history does not match its saved revision and report')
    return True
