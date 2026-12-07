"""Inert history of a confirmation task. Restore never creates a live task."""
import copy
from . import literature, style_confirmation_contract as contract, style_confirmation_runner as runner
from . import style_confirmation_evidence as evidence
from .archive_evidence import check_sensitive
from .semantic_raw_receipt import verify_wire

ORDER=('plan','dispatch','wire','raw','result')
FIELDS={'method','id','project_id','scene_id','run_id','style_step_hash','input','input_hash','status','fence','error','entries','release'}


def capture(task,rows,release,revision):
    if task.status=='running': raise ValueError('Style confirmation is still running')
    by_kind={row.kind:row for row in rows}
    if len(by_kind)!=len(rows): raise ValueError('Duplicate confirmation entries')
    entries=[{'id':row.id,'kind':kind,'data':copy.deepcopy(row.data),'data_hash':row.data_hash}
             for kind in ORDER if (row:=by_kind.get(kind)) is not None]
    if len(entries)!=len(rows): raise ValueError('Unknown confirmation entry')
    result={'method':'style-confirmation-history-v1','id':task.id,'project_id':task.project_id,
            'scene_id':task.scene_id,'run_id':task.run_id,'style_step_hash':task.style_step_hash,
            'input':copy.deepcopy(task.input),'input_hash':task.input_hash,'status':task.status,
            'fence':task.fence,'error':task.error,'entries':entries,
            'release':None if not release else {'id':release.id,'attestation':release.attestation}}
    verify(result,task.project_id,revision)
    return result


def verify(bundle,project_id,revision):
    if (not isinstance(bundle,dict) or set(bundle)!=FIELDS or bundle.get('method')!='style-confirmation-history-v1'
        or bundle.get('project_id')!=project_id or any(not isinstance(bundle.get(k),str) or not bundle[k]
            for k in ('id','scene_id','run_id','style_step_hash','input_hash'))
        or bundle.get('status') not in {'queued','succeeded','failed','stale','unknown_remote_outcome'}
        or bundle.get('fence')!=(0 if bundle['status']=='queued' else 1)
        or (bundle.get('error') is not None and not isinstance(bundle['error'],str))):
        raise ValueError('Invalid confirmation task history')
    check_sensitive(bundle)
    value=bundle.get('input')
    fields={'method','project_id','scene_id','run_id','run_fence','source','accepted_revision_id',
            'challenge','producer_steps','route_role','binding','configuration','plan'}
    if (not isinstance(value,dict) or set(value)!=fields or value.get('method')!='style-confirmation-task-v1'
        or literature.manifest_hash(value)!=bundle['input_hash'] or value.get('project_id')!=project_id
        or value.get('scene_id')!=bundle['scene_id'] or value.get('run_id')!=bundle['run_id']
        or type(value.get('run_fence')) is not int or value['run_fence']<0
        or not isinstance(value.get('producer_steps'),list) or not isinstance(value.get('plan'),dict)):
        raise ValueError('Frozen confirmation source is invalid')
    styles=[step for step in value['producer_steps'] if isinstance(step,dict) and step.get('role')=='style_reviewer']
    challenge=value.get('challenge')
    if not isinstance(challenge,dict) or len(styles)!=1: raise ValueError('Missing style candidate')
    if challenge.get('method')==contract.PROVISIONAL_METHOD:
        reconstructed=contract.build_provisional_input(value.get('source'),revision,styles[0],
            challenge.get('candidate_id'),challenge.get('candidate_hash'))
    else:
        reconstructed=contract.build_input(value.get('source'),revision,styles[0])
    if (reconstructed!=challenge
        or literature.manifest_hash(styles[0])!=bundle['style_step_hash']
        or value['plan']!=runner.plan_for(value['challenge'],value.get('binding'),value['producer_steps'],
            request_builder_sha256=value['plan'].get('request_builder_sha256'))):
        raise ValueError('Frozen style review does not match the scene')
    release=bundle.get('release')
    if release is not None and (bundle['status']!='unknown_remote_outcome' or not isinstance(release,dict)
        or set(release)!={'id','attestation'} or not isinstance(release.get('id'),str) or not release['id']
        or not isinstance(release.get('attestation'),str) or len(release['attestation'].strip())<30):
        raise ValueError('Invalid recovery attestation')
    entries=bundle.get('entries')
    if not isinstance(entries,list): raise ValueError('Invalid confirmation journal')
    kinds=[e.get('kind') if isinstance(e,dict) else None for e in entries]
    if kinds!=list(ORDER[:len(kinds)]) or len(kinds)>len(ORDER): raise ValueError('Incomplete journal ordering')
    if ((bundle['status']=='queued' and entries) or (bundle['status']=='succeeded' and kinds!=list(ORDER))
        or (bundle['status']!='succeeded' and 'result' in kinds)):
        raise ValueError('Journal contradicts task status')
    converted=[]
    for row in entries:
        if (set(row)!={'id','kind','data','data_hash'} or not isinstance(row.get('id'),str) or not row['id']
            or not isinstance(row.get('data'),dict) or literature.manifest_hash(row['data'])!=row.get('data_hash')):
            raise ValueError('Corrupt confirmation journal entry')
        converted.append({k:row[k] for k in ('kind','data','data_hash')})
    if len({row['id'] for row in entries})!=len(entries): raise ValueError('Duplicate journal entry')
    if entries and entries[0]['data']!=value['plan']: raise ValueError('Journal plan changed')
    if len(entries)>=2:
        expected={'method':'style-confirmation-dispatch-v1','plan_hash':entries[0]['data_hash'],
                  **{k:value['plan'][k] for k in ('source_hash','prompt_sha256','schema_sha256')}}
        if entries[1]['data']!=expected: raise ValueError('Journal dispatch changed')
    if len(entries)>=3:
        wire=entries[2]['data']; verify_wire(wire,entries[2]['data_hash'],value['plan'])
        if wire.get('request_builder_sha256')!=value['plan']['request_builder_sha256']:
            raise ValueError('Journal wire builder changed')
    if len(entries)>=4: evidence.verify_raw(entries[3]['data'],value['plan'])
    if len(entries)==5:
        result=entries[4]['data']
        if (set(result)!={'method','record','assessment','can_accept'}
            or result.get('method')!='style-confirmation-result-v1' or result.get('can_accept') is not False):
            raise ValueError('Invalid historical confirmation result')
        replay=evidence.verify(value['challenge'],value['producer_steps'],*converted[:4],result['record'])
        if replay['assessment']!=result['assessment']: raise ValueError('Historical confirmation does not replay')
    return True
