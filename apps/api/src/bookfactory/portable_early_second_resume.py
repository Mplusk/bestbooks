"""Inert proof of early second-cycle resume decisions; never a dispatch permit."""
from . import archive_next_cycle, portable_scene_preflight, portable_scene_stage
from . import portable_second_review, specialist_source_guard

STAGES={15:'editor',16:'regression_previous',17:'regression_original',
        18:'scene_local_preflight',19:'extractor',20:'continuity_reviewer'}


def _entry(bundle,kind):
    entries=[entry for entry in bundle.get('entries',[]) if isinstance(entry,dict) and entry.get('kind')==kind]
    if len(entries)!=1 or not isinstance(entries[0].get('data'),dict):
        raise ValueError('Не найдена единственная запись этапа')
    return entries[0]['data']


def _completed(bundle):
    specialist_source_guard.verify_archive(bundle)
    guard=bundle.get('source_fence_history')
    if not isinstance(guard,dict) or guard.get('status')!='completed' or guard.get('release') is not None:
        raise ValueError('Исход предыдущего этапа не подтверждён')


def verify(value,project_id,revisions,history,reports=None):
    """Verify historical stage 15–20 against exact immutable archived evidence."""
    snapshot=value['snapshot']; stage=value['stage']; source=snapshot['source']; run_id=value['run_id']
    if stage not in STAGES or not isinstance(reports,dict):
        raise ValueError('Для раннего продолжения нужны исторические отчёты')
    intents=[h.data.get('archived_scene_pipeline_intent') for h in history if h.kind=='scene_pipeline_intent'
             and isinstance(h.data.get('archived_scene_pipeline_intent'),dict)
             and h.data['archived_scene_pipeline_intent'].get('run_id')==run_id]
    if len(intents)!=1: raise ValueError('Не найдено исходное намерение')
    intent=intents[0]; initial=intent.get('intent',{}).get('initial_source')
    if not isinstance(initial,dict) or snapshot['routing'].get('provisional_base')!=initial.get('scene_revision_id'):
        raise ValueError('Не найдена исходная рабочая ревизия')
    original=revisions.get(initial.get('scene_revision_id')); revision=revisions.get(source.get('scene_revision_id'))
    if not original or not revision: raise ValueError('Не найдены исходные ревизии')
    groups=[h.data.get('archived_scene_stage_evidence') for h in history if h.kind=='scene_stage_evidence'
            and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
            and h.data['archived_scene_stage_evidence'].get('run_id')==run_id]
    def group(index,role):
        found=[]
        for item in groups:
            starts=[e.get('data') for e in item.get('entries',[]) if isinstance(e,dict) and e.get('kind')=='start']
            if len(starts)==1 and isinstance(starts[0],dict) and starts[0].get('stage_index')==index and starts[0].get('role')==role:
                found.append(item)
        if len(found)!=1 or type(found[0].get('fence')) is not int or found[0]['fence']>value['fence']:
            raise ValueError('Не найден единственный предыдущий этап')
        return found[0]
    # Local preflight rows have immutable records but no fence. Never infer
    # their creation order relative to a resume decision from a later archive.
    preflights=[h.data.get('archived_scene_preflight') for h in history if h.kind=='scene_preflight'
                and isinstance(h.data.get('archived_scene_preflight'),dict)
                and h.data['archived_scene_preflight'].get('run_id')==run_id]
    for index in ((0,9,18) if stage>=19 else (0,9)):
        matches=[item for item in preflights if item.get('record')==snapshot['steps'][index]]
        local_revision=revisions.get(snapshot['steps'][index].get('revision_id'))
        if len(matches)!=1 or not local_revision: raise ValueError('Не найдена локальная проверка')
        portable_scene_preflight.verify(matches[0],project_id,local_revision)
    if stage==18:
        later=[item for item in preflights if item.get('record',{}).get('stage_index')==18]
        if len(later)>1: raise ValueError('Найдены повторные локальные проверки')
        if later:
            point=later[0].get('checkpoint',{})
            expected={'method':'scene-local-preflight-inplace-v1','id':value['id'],
                      'snapshot_hash':value['snapshot_hash'],'fence':value['fence']}
            if (not isinstance(point,dict) or point.get('resume_ref')!=expected
                or later[0]['record'].get('source_snapshot')!=source):
                raise ValueError('Не доказан порядок локальной проверки относительно решения')
            portable_scene_preflight.verify(later[0],project_id,revision)
    # These reports belong to the first reviewed candidate, which can differ
    # from the current source after the second original comparison.
    first_continuity=group(11,'continuity_reviewer'); first_style=group(12,'style_reviewer')
    first_source=_entry(first_continuity,'start').get('source')
    if not isinstance(first_source,dict): raise ValueError('Не найден источник первой проверки')
    for item in (first_continuity,first_style):
        portable_second_review._report(_entry(item,'review_result'),reports,first_source)
    prior_index=14 if stage==15 else 15 if stage==16 else 16 if stage==17 else 17 if stage in (18,19) else 19
    prior_role={14:'quality_verifier',15:'editor',16:'regression_previous',17:'regression_original',19:'extractor'}[prior_index]
    prior=group(prior_index,prior_role); start=_entry(prior,'start')
    kind='quality_result' if prior_index==14 else 'edit_candidate' if prior_index==15 else 'regression' if prior_index in (16,17) else 'extract_result'
    result=_entry(prior,kind); record=result.get('record')
    if prior_index==17:
        transition=_entry(prior,'transition')
        expected={**record,'result_revision_id':transition.get('after_revision_id')} if isinstance(record,dict) else None
        if transition.get('after_source')!=source or transition.get('after_revision_id')!=revision.id:
            raise ValueError('Переход не соответствует источнику продолжения')
    else:
        expected=record
        if start.get('source')!=source: raise ValueError('Изменился источник предыдущего этапа')
    if (expected!=snapshot['steps'][prior_index] or start.get('predecessor_snapshot')!=snapshot['steps'][:prior_index]):
        raise ValueError('Префикс не совпадает с исходным ответом')
    accepted_id=start.get('accepted_revision_id'); accepted=revisions.get(accepted_id) if accepted_id else None
    if accepted_id and not accepted: raise ValueError('Не найдена принятая ревизия')
    _completed(prior)
    if stage==15:
        editor=group(6,'editor'); regression=group(8,'regression_original')
        extractor=group(10,'extractor'); continuity=group(11,'continuity_reviewer')
        style=group(12,'style_reviewer'); quality=group(13,'quality')
        for item in (regression,extractor,continuity,style,quality): _completed(item)
        portable_scene_stage.verify_quality_verifier_after_edit(
            prior,intent,revision,quality,style,continuity,extractor,regression,editor,original,accepted)
    elif stage in (16,17):
        archive_next_cycle.verify(prior,intent,revision,None,accepted,history,revisions)
    elif stage in (18,19):
        old_source=start.get('source'); old_revision=revisions.get(old_source.get('scene_revision_id')) if isinstance(old_source,dict) else None
        if not old_revision: raise ValueError('Не найдена версия до второй правки')
        archive_next_cycle.verify(prior,intent,old_revision,revision,accepted,history,revisions)
        if stage==19 and snapshot['steps'][18].get('source_snapshot')!=source:
            raise ValueError('Локальная проверка относится к другому источнику')
    else:
        archive_next_cycle.verify_after_second_edit(prior,intent,revision,accepted,history,revisions,reports)
    for item in groups:
        starts=[e.get('data') for e in item.get('entries',[]) if isinstance(e,dict) and e.get('kind')=='start'
                and isinstance(e.get('data'),dict) and e['data'].get('stage_index')==stage]
        if starts and (type(item.get('fence')) is not int or item['fence']<=value['fence']):
            raise ValueError('Этап начался до решения продолжения')
    runs=[h.data for h in history if h.kind=='run' and h.data.get('origin_ref')==run_id]
    brief=[{key:step.get(key) for key in ('role','status','target_revision_id')} for step in snapshot['steps']]
    if len(runs)!=1 or not isinstance(runs[0].get('steps'),list) or runs[0]['steps'][:stage]!=brief:
        raise ValueError('История запуска не совпадает с решением')
    return True
