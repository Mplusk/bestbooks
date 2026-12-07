"""Deterministic, non-authorizing input hashes for protected scene attempts.

A hash is only an index. Live provenance, source locks, actual model identity,
and safe effect materialization are checked by the existing reuse protocol.
Archived inputs never grant execution authority.
"""
import json
import re

from . import literature, scene_pipeline_intent

METHOD = 'scene-stage-input-v1'
_DIGEST = re.compile(r'^[0-9a-f]{64}$')


def scene_input_hash(plan, intent):
    """Hash the exact protected input, excluding only attempt-local IDs/fence."""
    from . import scene_stage_evidence
    if not isinstance(plan,dict) or not isinstance(intent,dict):
        raise ValueError('Не подтверждён снимок этапа')
    expected={'method','project_id','run_id','scene_id','revision_id','stage_index','fence','role',
              'intent_id','intent_hash','source','routing','binding','accepted_revision_id',
              'predecessor_snapshot','payload','prompt','schema','request_builder_sha256',
              'request_hash','prompt_hash','schema_hash'}
    source=plan.get('source'); routing=plan.get('routing'); binding=plan.get('binding')
    stage=plan.get('stage_index'); role=plan.get('role')
    if (set(plan)!=expected or plan.get('method')!='scene-stage-plan-v1'
        or any(not isinstance(plan.get(k),str) or not plan[k] for k in ('project_id','scene_id','revision_id','role'))
        or not isinstance(source,dict) or source.get('project_id')!=plan['project_id']
        or source.get('scene_id')!=plan['scene_id'] or source.get('scene_revision_id')!=plan['revision_id']
        or intent.get('project_id')!=plan['project_id'] or intent.get('scene_id')!=plan['scene_id']
        or not isinstance(routing,dict) or not isinstance(binding,dict)
        or not isinstance(routing.get('sequence'),list) or type(stage) is not int or not 0<=stage<len(routing['sequence'])
        or routing['sequence'][stage]!=role or role not in scene_stage_evidence.ROLES
        or not isinstance(plan.get('predecessor_snapshot'),list)
        or not isinstance(plan.get('payload'),str) or not isinstance(plan.get('prompt'),str)
        or (plan.get('schema') is not None and not isinstance(plan['schema'],dict))
        or not scene_pipeline_intent.non_google_routes(routing)):
        raise ValueError('Повреждён исходный снимок этапа')
    choices=routing.get('bindings',{}).get(role)
    if not isinstance(choices,dict) or not isinstance(choices.get('fallbacks',[]),list):
        raise ValueError('Не подтверждено назначение модели')
    if binding not in [choices,*choices.get('fallbacks',[])]:
        raise ValueError('Модель не принадлежит маршруту')
    for key in ('request_hash','prompt_hash','request_builder_sha256'):
        if not isinstance(plan.get(key),str) or not _DIGEST.fullmatch(plan[key]):
            raise ValueError('Повреждён отпечаток запроса')
    if plan['schema_hash'] is not None and (not isinstance(plan['schema_hash'],str) or not _DIGEST.fullmatch(plan['schema_hash'])):
        raise ValueError('Повреждён отпечаток схемы')
    if scene_stage_evidence._hashes(plan['payload'],plan['prompt'],plan['schema']) != {
        k:plan[k] for k in ('request_hash','prompt_hash','schema_hash')}:
        raise ValueError('Запрос не соответствует отпечатку')
    ancestry=intent.get('branch_ancestry')
    if source.get('branch_id') is not None:
        if not isinstance(ancestry,dict) or ancestry.get('branch_id')!=source['branch_id']:
            raise ValueError('Не подтверждена история ветки')
    elif ancestry is not None:
        raise ValueError('История ветки не соответствует источнику')
    value={'method':METHOD,'plan_contract':plan['method'],
        'project_id':plan['project_id'],'scene_id':plan['scene_id'],'revision_id':plan['revision_id'],
        'stage_index':stage,'role':role,'source':source,'routing':routing,'binding':binding,
        'accepted_revision_id':plan['accepted_revision_id'],'branch_ancestry':ancestry,
        'predecessor_snapshot':plan['predecessor_snapshot'],'request_hash':plan['request_hash'],
        'prompt_hash':plan['prompt_hash'],'schema_hash':plan['schema_hash'],
        'request_builder_sha256':plan['request_builder_sha256']}
    try: json.dumps(value,ensure_ascii=False,sort_keys=True,allow_nan=False)
    except (ValueError,TypeError) as exc: raise ValueError('Некорректный снимок этапа') from exc
    return literature.manifest_hash(value)


def review_input_hash(plan):
    """Domain-separated index of the established, guarded review key."""
    from .stage_checkpoints import review_content_key
    return literature.manifest_hash({'method':METHOD,'plan_contract':'review-stage-plan-v1',
                                     'review_content_key':review_content_key(plan)})
