"""Portable inert experimental scene-stage evidence, never a resume permit."""
import copy
import re

from . import literature, scene_stage_evidence
from .archive_evidence import check_sensitive
from .semantic_raw_receipt import MAX_RAW_RESPONSE_BYTES, verify_wire


def capture(rows,intent,revision):
    entries=[{'id':row.id,'project_id':row.project_id,'run_id':row.run_id,'fence':row.fence,
              'kind':row.kind,'data':copy.deepcopy(row.data),'data_hash':row.data_hash} for row in rows]
    plan=next((x for x in entries if x['kind']=='plan'),None)
    if not plan: raise ValueError('Не найден план вызова')
    bundle={'method':'scene-stage-evidence-history-v1','id':plan['id'],'project_id':plan['project_id'],
            'run_id':plan['run_id'],'fence':plan['fence'],'entries':entries}
    verify(bundle,intent,revision)
    return bundle


def verify(bundle,intent,revision):
    if (not isinstance(bundle,dict) or set(bundle)!={'method','id','project_id','run_id','fence','entries'}
        or bundle['method']!='scene-stage-evidence-history-v1' or not isinstance(bundle['entries'],list)
        or type(bundle['fence']) is not int or bundle['fence']<1 or not isinstance(intent,dict)):
        raise ValueError('Повреждена история вызова')
    check_sensitive(bundle)
    entries=bundle['entries']; kinds={}; ids=set()
    for row in entries:
        if (not isinstance(row,dict) or set(row)!={'id','project_id','run_id','fence','kind','data','data_hash'}
            or not isinstance(row['id'],str) or row['id'] in ids or row['kind'] in kinds
            or row['kind'] not in {'plan','dispatch','wire','receipt'} or not isinstance(row['data'],dict)
            or row['project_id']!=bundle['project_id'] or row['run_id']!=bundle['run_id'] or row['fence']!=bundle['fence']
            or literature.manifest_hash(row['data'])!=row['data_hash']):
            raise ValueError('Повреждена запись истории вызова')
        ids.add(row['id']); kinds[row['kind']]=row
    if 'plan' not in kinds or kinds['plan']['id']!=bundle['id']:
        raise ValueError('Не найден план истории вызова')
    if ('wire' in kinds or 'receipt' in kinds) and 'dispatch' not in kinds:
        raise ValueError('Нет подтверждения отправки')
    plan=kinds['plan']; p=plan['data']; source=p.get('source'); routing=p.get('routing'); binding=p.get('binding')
    if (set(p)!={'method','project_id','run_id','scene_id','revision_id','stage_index','fence','role','intent_id',
                 'intent_hash','source','routing','binding','predecessor_snapshot','request_hash','prompt_hash','schema_hash',
                 'payload','prompt','schema','request_builder_sha256'}
        or p['method']!='scene-stage-plan-v1' or p['project_id']!=bundle['project_id'] or p['run_id']!=bundle['run_id']
        or p['fence']!=bundle['fence'] or p['role'] not in scene_stage_evidence.ROLES
        or p['intent_id']!=intent.get('id') or p['intent_hash']!=intent.get('intent_hash')
        or intent.get('run_id')!=bundle['run_id'] or intent.get('project_id')!=bundle['project_id']
        or not isinstance(intent.get('intent'),dict) or source!=intent['intent'].get('initial_source')
        or not isinstance(source,dict) or p['scene_id']!=source.get('scene_id') or p['revision_id']!=source.get('scene_revision_id')
        or not revision or revision.id!=p['revision_id'] or revision.scene_id!=p['scene_id']
        or revision.text!=source.get('text') or revision.sha256!=literature.digest(revision.text)
        or not isinstance(routing,dict) or not isinstance(binding,dict) or not isinstance(p['predecessor_snapshot'],list)
        or type(p['stage_index']) is not int or p['stage_index']<0):
        raise ValueError('План не соответствует исходной сцене')
    initial=intent['intent'].get('initial_routing',{}); sequence=routing.get('sequence'); bindings=routing.get('bindings',{})
    if (not isinstance(sequence,list) or p['stage_index']>=len(sequence) or sequence[p['stage_index']]!=p['role']
        or sequence[:len(initial.get('sequence',[]))]!=initial.get('sequence')
        or any(routing.get(k)!=initial.get(k) for k in ('bindings','configuration','preset','sources','software_version'))
        or not scene_stage_evidence.scene_pipeline_intent.non_google_routes(routing)):
        raise ValueError('План не соответствует маршруту')
    primary=bindings.get(p['role']); choices=[primary,*primary.get('fallbacks',[])] if isinstance(primary,dict) else []
    if binding not in choices: raise ValueError('Не найдено назначение модели')
    for key in ('request_hash','prompt_hash'):
        if not isinstance(p[key],str) or not re.fullmatch('[0-9a-f]{64}',p[key]): raise ValueError('Повреждён хеш запроса')
    if p['schema_hash'] is not None and (not isinstance(p['schema_hash'],str) or not re.fullmatch('[0-9a-f]{64}',p['schema_hash'])):
        raise ValueError('Повреждён хеш схемы')
    if (not isinstance(p['payload'],str) or not isinstance(p['prompt'],str)
        or (p['schema'] is not None and not isinstance(p['schema'],dict))
        or not isinstance(p['request_builder_sha256'],str) or not re.fullmatch('[0-9a-f]{64}',p['request_builder_sha256'])
        or scene_stage_evidence._hashes(p['payload'],p['prompt'],p['schema']) != {
            'request_hash':p['request_hash'],'prompt_hash':p['prompt_hash'],'schema_hash':p['schema_hash']}):
        raise ValueError('Содержимое запроса не соответствует отпечатку')
    if 'dispatch' not in kinds: return True
    dispatch=kinds['dispatch']; d=dispatch['data']
    if d!={'method':'scene-stage-dispatch-v1','plan_id':plan['id'],'plan_hash':plan['data_hash'],
           'request_hash':p['request_hash'],'prompt_hash':p['prompt_hash'],'schema_hash':p['schema_hash']}:
        raise ValueError('Отправка не совпадает с планом')
    wire=kinds.get('wire')
    if wire:
        w=wire['data']
        if (set(w)!={'method','plan_id','plan_hash','dispatch_id','dispatch_hash','verification','wire'}
            or w['method']!='scene-stage-wire-v1' or w['plan_id']!=plan['id'] or w['plan_hash']!=plan['data_hash']
            or w['dispatch_id']!=dispatch['id'] or w['dispatch_hash']!=dispatch['data_hash']
            or w['verification']!='unverified_adapter_metadata'):
            raise ValueError('Повреждена информация о запросе провайдера')
        mapping={'route':binding,'source_hash':p['request_hash'],'prompt_sha256':p['prompt_hash'],'schema_sha256':p['schema_hash']}
        verify_wire(w['wire'],literature.manifest_hash(w['wire']),mapping)
        if w['wire']['request_builder_sha256']!=p['request_builder_sha256']:
            raise ValueError('Не совпадает сборщик запроса')
    if 'receipt' not in kinds: return True
    r=kinds['receipt']['data']
    if (set(r)!={'method','plan_id','plan_hash','dispatch_id','dispatch_hash','wire_id','wire_hash','response'}
        or r['method']!='scene-stage-receipt-v1' or r['plan_id']!=plan['id'] or r['plan_hash']!=plan['data_hash']
        or r['dispatch_id']!=dispatch['id'] or r['dispatch_hash']!=dispatch['data_hash'] or not isinstance(r['response'],dict)):
        raise ValueError('Ответ не соответствует отправке')
    raw=r['response']
    if (set(raw)!={'role','provider','model','actual_model','response_id','transport','raw_response','source_hash','prompt_sha256','schema_sha256'}
        or raw['role']!=p['role'] or raw['provider']!=binding.get('provider') or raw['model']!=binding.get('model')
        or raw['transport'] not in {'provider','test'} or not isinstance(raw['raw_response'],str)
        or len(raw['raw_response'].encode('utf-8'))>MAX_RAW_RESPONSE_BYTES
        or raw['source_hash']!=p['request_hash'] or raw['prompt_sha256']!=p['prompt_hash'] or raw['schema_sha256']!=p['schema_hash']):
        raise ValueError('Повреждён исходный ответ')
    if raw['transport']=='provider':
        if not wire or r['wire_id']!=wire['id'] or r['wire_hash']!=wire['data_hash'] or not wire['data']['wire']['within_limit']:
            raise ValueError('Не найден запрос провайдера')
    elif wire:
        if r['wire_id']!=wire['id'] or r['wire_hash']!=wire['data_hash']:
            raise ValueError('Не найдена связь с тестовым запросом')
    elif r['wire_id'] is not None or r['wire_hash'] is not None:
        raise ValueError('Не найден тестовый запрос')
    return True
