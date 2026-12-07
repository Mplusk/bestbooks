"""Verify historical cross-run LQE links; never authorize execution."""
from . import archive_evidence, literature, portable_inplace_resume, portable_scene_pipeline_intent
from . import portable_scene_preflight, portable_scene_stage, scene_initial_provenance
from .scene_writer_provenance import provider_receipt


def unique_links(history):
    """One origin can transfer its prefix once; one target has one origin."""
    sources=set(); targets=set(); ids=set()
    for row in history:
        if row.kind!='lqe_resume_link': continue
        data=row.data.get('archived_lqe_resume_link') if isinstance(row.data,dict) else None
        if (not isinstance(data,dict) or not isinstance(data.get('id'),str)
            or not isinstance(data.get('origin_run_id'),str) or not isinstance(data.get('run_id'),str)
            or data['id'] in ids or data['origin_run_id'] in sources or data['run_id'] in targets):
            raise ValueError('Повторная или повреждённая связь литературного продолжения')
        ids.add(data['id']); sources.add(data['origin_run_id']); targets.add(data['run_id'])


def same_accepted_revision(starts):
    """All five independently verified calls must pin the same accepted head."""
    if not isinstance(starts,list) or len(starts)!=5:
        raise ValueError('Не найдены все привязки принятой версии')
    values=[]
    for start in starts:
        if not isinstance(start,dict) or 'accepted_revision_id' not in start:
            raise ValueError('Не найдена привязка принятой версии')
        value=start['accepted_revision_id']
        if value is not None and (not isinstance(value,str) or not value):
            raise ValueError('Повреждена привязка принятой версии')
        values.append(value)
    if any(value!=values[0] for value in values[1:]):
        raise ValueError('Принятая версия изменилась между проверками')


def verify(value, project_id, revisions, history):
    """Validate complete origin and continuation evidence, with original IDs."""
    if not isinstance(value, dict) or set(value) != {'id','project_id','scene_id','origin_run_id','run_id','target_stage','snapshot','snapshot_hash'}:
        raise ValueError('Повреждена связь литературного продолжения')
    s=value['snapshot']
    required={'method','project_id','scene_id','origin_run_id','run_id','target_stage','source','routing','prefix','origin_fence','evidence','origin_intent','local_checkpoint'}
    if (not isinstance(s,dict) or set(s)!=required or s['method']!='lqe-quality-prefix-link-v1'
        or value['project_id']!=project_id or any(value[k]!=s[k] for k in ('project_id','scene_id','origin_run_id','run_id','target_stage'))
        or value['origin_run_id']==value['run_id'] or value['target_stage']!=5
        or not all(isinstance(value[k],str) and value[k] for k in ('id','scene_id','origin_run_id','run_id'))
        or type(s['origin_fence']) is not int or s['origin_fence']<0
        or literature.manifest_hash(s)!=value['snapshot_hash']):
        raise ValueError('Повреждён снимок литературного продолжения')
    archive_evidence.check_sensitive(value)
    unique_links(history)
    source=s['source']; route=s['routing']; prefix=s['prefix']
    if not isinstance(source,dict) or not isinstance(route,dict) or not isinstance(prefix,list):
        raise ValueError('Повреждены исходные данные')
    revision=revisions.get(source.get('scene_revision_id'))
    if not revision: raise ValueError('Не найдена версия сцены')
    def items(kind,field,run):
        return [h.data[field] for h in history if h.kind==kind and isinstance(h.data,dict)
                and isinstance(h.data.get(field),dict) and h.data[field].get('run_id')==run]
    intents=items('scene_pipeline_intent','archived_scene_pipeline_intent',value['origin_run_id'])
    next_intents=items('scene_pipeline_intent','archived_scene_pipeline_intent',value['run_id'])
    if len(intents)!=1 or len(next_intents)!=1: raise ValueError('Не найдены оба намерения')
    old,new=intents[0],next_intents[0]
    portable_scene_pipeline_intent.verify(old,project_id,revision,revisions=revisions)
    portable_scene_pipeline_intent.verify(new,project_id,revision,revisions=revisions)
    expected=s['origin_intent']
    if (not isinstance(expected,dict) or set(expected)!={'id','data','hash'} or old['id']!=expected['id']
        or old['intent']!=expected['data'] or old['intent_hash']!=expected['hash']
        or old['intent'].get('initial_source')!=source or old['intent'].get('initial_routing')!=route
        or new['intent'].get('initial_source')!=source):
        raise ValueError('Не совпадает исходное намерение')
    new_route=new['intent'].get('initial_routing')
    if (not isinstance(new_route,dict) or new_route.get('lqe_resume_guard_method')!='lqe-resume-source-fence-v1'
        or new_route.get('specialist_guard_method')!='specialist-source-fence-v1'
        or {k:v for k,v in new_route.items() if k not in ('lqe_resume_guard_method','specialist_guard_method')}
           != {k:v for k,v in route.items() if k not in ('lqe_resume_guard_method','specialist_guard_method')}):
        raise ValueError('Маршрут продолжения не совпадает')
    # Reuse the full original-prefix validation. The synthetic key identifies
    # this archive check only; it is never persisted as a resume decision.
    key='0'*64
    decision={'method':'inplace-resume-v1','project_id':project_id,'run_id':value['origin_run_id'],
        'scene_id':value['scene_id'],'stage':5,'fence':s['origin_fence'],
        'source_hash':literature.manifest_hash(source),'routing_hash':literature.manifest_hash(route),
        'steps_hash':literature.manifest_hash(prefix),'key_hash':key,'source':source,'routing':route,'steps':prefix}
    portable_inplace_resume.verify({'format':'inplace-resume-history-v1','id':value['id'],'project_id':project_id,
        'run_id':value['origin_run_id'],'stage':5,'fence':s['origin_fence'],'key_hash':key,'snapshot':decision,
        'snapshot_hash':literature.manifest_hash(decision)},project_id,revisions,history)
    groups=items('scene_stage_evidence','archived_scene_stage_evidence',value['origin_run_id'])
    if len(groups)!=4 or any(not isinstance(group.get('entries'),list) for group in groups):
        raise ValueError('Повреждены записи вызова')
    records=[entry for group in groups for entry in group['entries']]
    if (not isinstance(s['evidence'],list) or any(not isinstance(e,dict) or type(e.get('fence')) is not int
        or not isinstance(e.get('kind'),str) for e in records)
        or sorted(records,key=lambda e:(e['fence'],e['kind']))!=s['evidence']):
        raise ValueError('История исходных вызовов неполна')
    previous=-1; prefix_starts=[]
    for index, role in enumerate(scene_initial_provenance.SEQUENCE[1:5],1):
        matched=[g for g in groups if any(e.get('kind')=='start' and e.get('data',{}).get('role')==role
                                              for e in g.get('entries',[]))]
        if len(matched)!=1: raise ValueError('Не найден исходный этап')
        group=matched[0]; starts=[e['data'] for e in group['entries'] if e.get('kind')=='start']
        receipts=[e['data'].get('response') for e in group['entries'] if e.get('kind')=='receipt']
        if (len(starts)!=1 or len(receipts)!=1 or not provider_receipt(receipts[0])
            or type(group.get('fence')) is not int or not previous<group['fence']<=s['origin_fence']
            or starts[0].get('predecessor_snapshot')!=prefix[:index]):
            raise ValueError('Не подтверждён исходный ответ')
        accepted=revisions.get(starts[0].get('accepted_revision_id'))
        if starts[0].get('accepted_revision_id') and not accepted: raise ValueError('Не найдена принятая версия')
        portable_scene_stage.verify(group,old,revision,accepted_revision=accepted)
        prefix_starts.append(starts[0])
        previous=group['fence']
    checkpoints=items('scene_preflight','archived_scene_preflight',value['origin_run_id'])
    point=s['local_checkpoint']
    if len(checkpoints)!=1 or not isinstance(point,dict): raise ValueError('Не найдена контрольная точка')
    portable_scene_preflight.verify(checkpoints[0],project_id,revision)
    if (checkpoints[0].get('record')!=prefix[0] or checkpoints[0].get('intent_id')!=old['id']
        or checkpoints[0].get('checkpoint')!={'id':point.get('id'),'stage_index':point.get('stage_index'),'record_hash':point.get('hash')}
        or point.get('record')!=prefix[0] or point.get('hash')!=literature.manifest_hash(prefix[0])):
        raise ValueError('Контрольная точка не совпадает')
    runs=[h.data for h in history if h.kind=='run' and h.data.get('origin_ref')==value['run_id']]
    brief=[{k:step.get(k) for k in ('role','status','target_revision_id')} for step in prefix]
    if len(runs)!=1 or not isinstance(runs[0].get('steps'),list) or runs[0]['steps'][:5]!=brief:
        raise ValueError('Не найдена история нового запуска')
    origins=[h.data for h in history if h.kind=='run' and h.data.get('origin_ref')==value['origin_run_id']]
    if (len(origins)!=1 or origins[0].get('status')!='cancelled'
        or runs[0].get('status') in {'running','queued','waiting_retry','pause_requested',
                                      'cancel_requested','unknown_remote_outcome'}):
        raise ValueError('Исход литературного продолжения не установлен')
    next_groups=items('scene_stage_evidence','archived_scene_stage_evidence',value['run_id'])
    matched=[g for g in next_groups if any(e.get('kind')=='start' and e.get('data',{}).get('role')=='quality_verifier'
                                            for e in g.get('entries',[]))]
    if len(matched)!=1 or len(next_groups)!=1: raise ValueError('Не найдена независимая литературная проверка')
    group=matched[0]; starts=[e['data'] for e in group['entries'] if e.get('kind')=='start']
    if len(starts)!=1 or starts[0].get('predecessor_snapshot')!=prefix:
        raise ValueError('Проверка не связана с исходными этапами')
    same_accepted_revision([*prefix_starts,starts[0]])
    receipts=[e.get('data',{}).get('response') for e in group['entries'] if e.get('kind')=='receipt']
    wires=[e.get('data',{}) for e in group['entries'] if e.get('kind')=='wire']
    results=[e for e in group['entries'] if e.get('kind')=='quality_result']
    from .specialist_source_guard import verify_archive
    if (len(receipts)!=1 or not provider_receipt(receipts[0]) or len(wires)!=1
        or not isinstance(wires[0].get('source_fence'),dict) or len(results)!=1):
        raise ValueError('Нет подтверждённого защищённого ответа')
    verify_archive(group)
    accepted=revisions.get(starts[0].get('accepted_revision_id'))
    if starts[0].get('accepted_revision_id') and not accepted: raise ValueError('Не найдена принятая версия')
    portable_scene_stage.verify(group,new,revision,accepted_revision=accepted)
    return True
