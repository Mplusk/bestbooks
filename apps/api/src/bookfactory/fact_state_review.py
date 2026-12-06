"""Evidence for a narrowly scoped, explicitly narrated state assertion.

This module validates evidence only. It never writes a fact or grants acceptance.
"""
import hashlib

from .literature import distinct_scene_reviewers, manifest_hash, scene_step_identity
from .semantic import entity_name_key

METHOD='independent-fact-state-v1'
FIELDS=('subject','predicate','value','quote','modality','holder','basis_event_id')
STATE_PREDICATES=frozenset({'status','health','location','owner','holder','lost','opened','ability'})
ALLOWED_PROVIDERS=frozenset({'openai','deepseek','gigachat','ollama'})
INSTRUCTION=(
    'Для каждого элемента проверяемые_состояния независимо сверь исходный текст, '
    'участника, значение и время. Верни ровно одну fact_state_assessments с item_hash '
    'и дословной quote из элемента, status PASS, FAIL или INCONCLUSIVE и непустыми '
    'identity_reason, entailment_reason, temporal_reason. PASS допустим только если '
    'все поля явно подтверждены текстом и сценой, без догадки, без переноса чужого '
    'знания или намерения в действительность и без неподтверждённой длительности. '
    'При неоднозначности ставь INCONCLUSIVE, при противоречии FAIL. Если элементов '
    'нет, верни пустой список.'
)


def item(raw):
    if not isinstance(raw,dict) or any(key not in raw for key in FIELDS):
        raise ValueError('Неполное предложение состояния')
    values={key:raw[key] for key in FIELDS}
    if (any(not isinstance(values[key],str) or not values[key].strip()
            for key in ('subject','predicate','value','quote','modality'))
        or values['holder'] is not None or values['basis_event_id'] is not None
        or values['modality']!='narrated_observation'
        or values['predicate'].strip().casefold() not in STATE_PREDICATES):
        raise ValueError('Неподдерживаемое предложение состояния')
    return {'item_hash':manifest_hash(values),'quote':values['quote'],'data':values}


def candidates(output):
    if not isinstance(output,dict) or not isinstance(output.get('facts'),list):
        raise ValueError('Нет полного извлечения состояний')
    result=[]
    for raw in output['facts']:
        if not isinstance(raw,dict): raise ValueError('Повреждено извлечение состояний')
        if (isinstance(raw.get('predicate'),str) and raw['predicate'].strip().casefold() in STATE_PREDICATES
            and raw.get('modality')=='narrated_observation'):
            result.append(item(raw))
    if len({row['item_hash'] for row in result})!=len(result):
        raise ValueError('Дублируется предложение состояния')
    return result


def _entity(world, name, kinds, project_id):
    wanted=entity_name_key(name)
    matches=[]
    for candidate in world.get('entities',[]):
        if not isinstance(candidate,dict) or candidate.get('project_id')!=project_id:
            raise ValueError('Повреждён снимок сущностей')
        aliases=candidate.get('aliases') or []
        if not isinstance(aliases,list): raise ValueError('Повреждены имена сущности')
        if wanted in {entity_name_key(value) for value in [candidate.get('name'),*aliases] if isinstance(value,str)}:
            matches.append(candidate)
    if len(matches)!=1 or matches[0].get('kind') not in kinds or not matches[0].get('id'):
        raise ValueError('Сущность состояния неоднозначна')
    return matches[0]


def assess(fact, source, selected, run, world):
    """Return reproducible evidence, or raise without changing source/canon."""
    raw={key:getattr(fact,key,None) for key in FIELDS}; candidate=item(raw)
    text=source.get('text'); quote=raw['quote']; project_id=source.get('project_id')
    frame=source.get('world',{}).get('frame')
    if (not isinstance(world,dict) or not isinstance(world.get('entities'),list)
        or manifest_hash(world)!=source.get('world',{}).get('source_hash')
        or not isinstance(frame,dict) or frame.get('layer')!='reality'
        or frame.get('at') is None or frame.get('reading_order') is None
        or any(isinstance(e,dict) and e.get('kind')=='rule' for e in world['entities'])
        or any(isinstance(a,dict) and a.get('scene_id')==source.get('scene_id')
               for a in world.get('assertion_time_anchors',[]))
        or fact.project_id!=project_id or fact.source_revision_id!=source.get('scene_revision_id')
        or not isinstance(text,str) or text.count(quote)!=1
        or fact.quote_sha256!=hashlib.sha256(quote.encode('utf-8')).hexdigest()
        or type(fact.start_offset) is not int or type(fact.end_offset) is not int
        or fact.start_offset<0 or fact.end_offset!=fact.start_offset+len(quote)
        or text[fact.start_offset:fact.end_offset]!=quote
        or not run or run.project_id!=project_id or run.scene_id!=source.get('scene_id') or run.source!=source):
        raise ValueError('Состояние не связано с актуальным текстом и временем')
    subject=_entity(world,raw['subject'],{'character','place','item','organization','other'},project_id)
    relation=raw['predicate'].strip().casefold()
    target=None
    if relation=='location': target=_entity(world,raw['value'],{'place'},project_id)
    if relation in {'owner','holder'}: target=_entity(world,raw['value'],{'character','organization'},project_id)
    extracted=candidates((selected.get('extractor') or {}).get('output'))
    if extracted.count(candidate)!=1: raise ValueError('Состояние не совпадает с исходным извлечением')
    extracted_hash=manifest_hash(extracted)
    digest=manifest_hash(source); identities=[]; reviews={}
    for role in ('continuity_reviewer','style_reviewer'):
        step=selected.get(role) or {}; identity=scene_step_identity(run,role,step)
        output=step.get('output') if isinstance(step,dict) else None
        rows=output.get('fact_state_assessments') if isinstance(output,dict) else None
        if not isinstance(rows,list): raise ValueError('Нет независимого подтверждения состояния')
        matches=[row for row in rows if isinstance(row,dict) and row.get('item_hash')==candidate['item_hash']]
        if (len(matches)!=1 or not identity or identity.get('provider') not in ALLOWED_PROVIDERS
            or step.get('fact_state_review_method')!=METHOD
            or step.get('fact_state_items_hash')!=extracted_hash
            or step.get('target_revision_id')!=fact.source_revision_id or step.get('source_manifest_hash')!=digest):
            raise ValueError('Нет независимого подтверждения состояния')
        review=matches[0]
        if (review.get('quote')!=quote or review.get('status')!='PASS'
            or any(not isinstance(review.get(k),str) or not review[k].strip() or len(review[k])>4000
                   for k in ('identity_reason','entailment_reason','temporal_reason'))):
            raise ValueError('Состояние требует рассмотрения')
        identities.append(identity)
        reviews[role]={'assessment':review,'provider':identity['provider'],
                       'model':identity['actual_model'],'response_id':step.get('response_id')}
    if not distinct_scene_reviewers(*identities):
        raise ValueError('Проверяющие состояния не независимы')
    return {'method':METHOD,'fact_id':fact.id,'item_hash':candidate['item_hash'],
            'subject_entity_id':subject['id'],'target_entity_id':target['id'] if target else None,
            'quote_sha256':fact.quote_sha256,'source_hash':digest,'scene_id':source['scene_id'],
            'revision_id':fact.source_revision_id,'at':frame['at'],'reading_order':frame['reading_order'],
            'scope':'scene_only','reviews':reviews}
