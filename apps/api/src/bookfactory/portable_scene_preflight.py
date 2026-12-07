"""Inert portable history of a local preflight; never restores a task."""
import copy
from . import literature, scene_pipeline_preflight as local


def capture(run,record,revision,intent,checkpoint=None):
    if (not isinstance(run.routing,dict) or run.routing.get('scene_pipeline') != 'local-preflight-v1'
        or not isinstance(run.routing.get('sequence'),list) or not isinstance(record,dict)):
        raise ValueError('Не найден исходный локальный этап')
    index = record.get('stage_index')
    if (type(index) is not int or index < 0 or index + 1 >= len(run.routing['sequence'])
        or run.routing['sequence'][index:index+2] != [local.ROLE,'extractor']
        or not local.verify(record,record.get('source_snapshot'),run.project_id,run.scene_id,index,revision)):
        raise ValueError('Повреждена локальная проверка')
    if not intent or intent.project_id != run.project_id or intent.run_id != run.id:
        raise ValueError('Не найдено исходное намерение конвейера')
    bundle={'method':'local-preflight-history-v1','project_id':run.project_id,'scene_id':run.scene_id,
            'run_id':run.id,'intent_id':intent.id,'record':copy.deepcopy(record),'record_hash':literature.manifest_hash(record)}
    if checkpoint is not None:
        if (checkpoint.project_id!=run.project_id or checkpoint.run_id!=run.id or checkpoint.stage_index!=index
            or checkpoint.record_hash!=literature.manifest_hash(checkpoint.record)):
            raise ValueError('Повреждена контрольная точка локального этапа')
        point={'id':checkpoint.id,'stage_index':index,'record_hash':checkpoint.record_hash}
        if checkpoint.record!=record:
            if not local.valid_resume_envelope(checkpoint.record,record):
                raise ValueError('Повреждена связь локального продолжения')
            point['resume_ref']=copy.deepcopy(checkpoint.record['resume_ref'])
        bundle['checkpoint']=point
    return bundle


def verify(bundle, project_id, revision):
    if (not isinstance(bundle,dict) or set(bundle) not in ({'method','project_id','scene_id','run_id','intent_id','record','record_hash'},
            {'method','project_id','scene_id','run_id','intent_id','record','record_hash','checkpoint'})
        or bundle.get('method') != 'local-preflight-history-v1' or bundle.get('project_id') != project_id
        or not isinstance(bundle.get('run_id'),str) or not bundle['run_id'] or not isinstance(bundle.get('intent_id'),str)
        or not bundle['intent_id'] or not isinstance(bundle.get('record'),dict)):
        raise ValueError('Повреждена история локальной проверки')
    record=bundle['record']
    point=bundle.get('checkpoint')
    if 'checkpoint' in bundle:
        if (not isinstance(point,dict) or set(point) not in ({'id','stage_index','record_hash'},
                {'id','stage_index','record_hash','resume_ref'}) or not isinstance(point.get('id'),str)
            or not point['id'] or point.get('stage_index')!=record.get('stage_index')):
            raise ValueError('Повреждена контрольная точка локальной проверки')
        if 'resume_ref' in point:
            envelope={'method':local.RESUME_ENVELOPE,'record':record,'resume_ref':point['resume_ref']}
            if not local.valid_resume_envelope(envelope,record) or point['record_hash']!=literature.manifest_hash(envelope):
                raise ValueError('Повреждена связь локального продолжения')
        elif point.get('record_hash')!=bundle.get('record_hash'):
            raise ValueError('Повреждена контрольная точка локальной проверки')
    if (literature.manifest_hash(record) != bundle.get('record_hash')
        or not local.verify(record,record.get('source_snapshot'),project_id,bundle.get('scene_id'),record.get('stage_index'),revision)):
        raise ValueError('История локальной проверки не соответствует версии сцены')
    return True
