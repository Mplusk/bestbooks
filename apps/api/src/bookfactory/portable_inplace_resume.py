"""Inert archive replay of an in-place continuation decision."""
import copy
import re

from . import archive_evidence, literature, scene_pipeline_intent
from .inplace_resume import METHOD
from .scene_specialist_provenance import guarded_sequence as main_specialist_sequence


def capture(row,run):
    value={'format':'inplace-resume-history-v1','id':row.id,'project_id':row.project_id,
           'run_id':row.run_id,'stage':row.stage,'fence':row.fence,'key_hash':row.key_hash,
           'snapshot':copy.deepcopy(row.snapshot),'snapshot_hash':row.snapshot_hash}
    if (not run or run.project_id!=row.project_id or run.id!=row.run_id
        or not isinstance(run.steps,list) or run.steps[:row.stage]!=row.snapshot.get('steps')):
        raise ValueError('История запуска не совпадает с решением о продолжении')
    shape(value,row.project_id)
    return value


def shape(value,project_id):
    fields={'format','id','project_id','run_id','stage','fence','key_hash','snapshot','snapshot_hash'}
    if not isinstance(value,dict) or set(value)!=fields or value.get('format')!='inplace-resume-history-v1':
        raise ValueError('Повреждена история продолжения')
    archive_evidence.check_sensitive(value)
    s=value.get('snapshot'); expected={'method','project_id','run_id','scene_id','stage','fence',
        'source_hash','routing_hash','steps_hash','key_hash','source','routing','steps'}
    if (value.get('project_id')!=project_id or not isinstance(s,dict) or set(s)!=expected
        or s.get('method')!=METHOD or s.get('project_id')!=project_id or s.get('run_id')!=value.get('run_id')
        or type(value.get('stage')) is not int or value['stage'] not in range(24)
        or type(value.get('fence')) is not int or value['fence']<0
        or s.get('stage')!=value['stage'] or s.get('fence')!=value['fence'] or s.get('key_hash')!=value.get('key_hash')
        or not isinstance(value.get('id'),str) or not value['id'] or not isinstance(value.get('run_id'),str)
        or not isinstance(value.get('key_hash'),str) or not re.fullmatch('[0-9a-f]{64}',value['key_hash'])
        or literature.manifest_hash(s)!=value.get('snapshot_hash')
        or not isinstance(s.get('source'),dict) or not isinstance(s.get('routing'),dict) or not isinstance(s.get('steps'),list)
        or s['source'].get('project_id')!=project_id or s['source'].get('scene_id')!=s.get('scene_id')
        or s['source_hash']!=literature.manifest_hash(s['source'])
        or s['routing_hash']!=literature.manifest_hash(s['routing'])
        or s['steps_hash']!=literature.manifest_hash(s['steps'])
        or not scene_pipeline_intent.non_google_routes(s['routing'])):
        raise ValueError('Снимок продолжения повреждён')
    sequence=s['routing'].get('sequence')
    stage=value['stage']
    unstarted=(stage==0 and value['fence']==0 and s['routing'].get('scene_pipeline')==scene_pipeline_intent.METHOD
               and s['routing'].get('local_checkpoint_method')=='scene-local-checkpoint-v1'
               and s['routing'].get('batch_draft') is None)
    writer_sequence=['writer','scene_local_preflight','extractor','continuity_reviewer','style_reviewer','quality','quality_verifier']
    writer=sequence==writer_sequence and value['stage']<=6
    if (sequence==writer_sequence and value['stage']==len(writer_sequence)
        and s['source'].get('branch_id')):
        from .branch_final_stage import METHOD as BRANCH_FINAL_METHOD
        writer=s['routing'].get('branch_defer_final_method')==BRANCH_FINAL_METHOD
    from .scene_branch_inplace_resume import specialist_sequence
    expert_sequence=specialist_sequence(s['routing'])
    expert_writer=bool(s['source'].get('branch_id') and expert_sequence and value['stage']<len(expert_sequence))
    expert_main=main_specialist_sequence(s['routing'], s['source'])
    specialist=bool(expert_main and 1<=stage<len(expert_main))
    initial=sequence==['scene_local_preflight','extractor','continuity_reviewer','style_reviewer','quality','quality_verifier'] and value['stage']<=5
    review=(sequence==['scene_local_preflight','extractor','continuity_reviewer','style_reviewer']
            and value['stage'] in (1,2,3,4) and s['source'].get('branch_id') is None
            and (value['stage']!=4 or s['routing'].get('review_defer_final_method')=='review-final-local-v1'))
    from .scene_edit_resume import SEQUENCE as EDIT_SEQUENCE, ORIGINAL_SEQUENCE, NEXT_SEQUENCE, NEXT_RESUME_STAGES
    edited=(sequence==EDIT_SEQUENCE and value['stage']>=8 or sequence==ORIGINAL_SEQUENCE and value['stage']>=9)
    second_review=(sequence==NEXT_SEQUENCE and value['stage'] in NEXT_RESUME_STAGES and s['source'].get('branch_id') is None
                   and s['routing'].get('provisional_base') is not None
                   and s['routing'].get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1')
    from .portable_early_second_resume import STAGES as EARLY_STAGES
    stage=value['stage']
    early_sequence=NEXT_SEQUENCE[:stage+1] if stage in (15,16,17) else NEXT_SEQUENCE
    early_review=(stage in EARLY_STAGES and sequence==early_sequence and sequence[stage]==EARLY_STAGES[stage]
                  and s['source'].get('branch_id') is None and s['routing'].get('provisional_base') is not None
                  and s['routing'].get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1')
    if second_review or early_review or specialist:
        from types import SimpleNamespace
        from .scene_resume import delivery_problem
        if delivery_problem(SimpleNamespace(status='paused_user',error=None,steps=s['steps'])) is not None:
            raise ValueError('История доставки продолжения не подтверждена')
    pending_first_editor=(sequence==EDIT_SEQUENCE[:7] and stage==6 and s['source'].get('branch_id') is None
                          and s['routing'].get('editor_regression_guard_method')=='editor-regression-source-fence-v1')
    pending_editor=sequence==EDIT_SEQUENCE[:8] and value['stage']==7
    pending_original=sequence==ORIGINAL_SEQUENCE[:9] and value['stage']==8
    if (not isinstance(sequence,list) or (stage==0 and not unstarted)
        or not (unstarted or writer or expert_writer or specialist or initial or review or edited
                or pending_first_editor or pending_editor or pending_original or second_review or early_review)
        or len(s['steps'])!=value['stage'] or any(not isinstance(step,dict) or step.get('role')!=sequence[i]
            or step.get('stage_index')!=i or step.get('status')!='succeeded' or step.get('error') is not None
            for i,step in enumerate(s['steps']))):
        raise ValueError('Префикс продолжения повреждён')
    return True


def _verify_main_specialist(value, revision, intent, groups, history, revisions):
    from .portable_scene_preflight import verify as verify_preflight
    from .portable_scene_stage import verify as verify_stage
    from .specialist_source_guard import verify_archive as verify_fence

    snapshot=value['snapshot']; run_id=value['run_id']; stage=value['stage']
    source=snapshot['source']; routing=snapshot['routing']; steps=snapshot['steps']
    if intent['intent'].get('initial_source')!=source:
        raise ValueError('Исходная сцена продолжения не совпадает')
    preflights=[item for h in history if h.kind=='scene_preflight'
                and isinstance(item:=h.data.get('archived_scene_preflight'),dict)
                and item.get('run_id')==run_id and item.get('record')==steps[0]]
    if (len(preflights)!=1 or preflights[0].get('intent_id')!=intent['id']
        or not isinstance(preflights[0].get('checkpoint'),dict) or steps[0].get('source_snapshot')!=source):
        raise ValueError('Не найдена локальная проверка продолжения')
    verify_preflight(preflights[0],value['project_id'],revision)

    completed={}
    for group in groups:
        attempts=group.get('entries')
        if not isinstance(attempts,list) or any(not isinstance(item,dict) or not isinstance(item.get('data'),dict)
                                                for item in attempts):
            raise ValueError('Повреждена запись этапа продолжения')
        starts=[item['data'] for item in attempts if item.get('kind')=='start']
        if len(starts)!=1 or not isinstance(starts[0],dict) or type(group.get('fence')) is not int:
            raise ValueError('Не найден старт этапа продолжения')
        start=starts[0]; index=start.get('stage_index'); fence=group['fence']
        if type(index) is not int or index<1 or fence<1 or (index>=stage)!=(fence>value['fence']):
            raise ValueError('Этап не совпадает с границей продолжения')
        if index>=stage:
            continue  # Later dispatches remain historical.
        if index in completed or start.get('role')!=routing['sequence'][index] or start.get('source')!=source:
            raise ValueError('Не подтверждён источник этапа продолжения')
        completed[index]=(group,start)
    if set(completed)!=set(range(1,stage)):
        raise ValueError('Не найдены все выполненные этапы продолжения')

    previous_fence=0
    for index,(group,start) in sorted(completed.items()):
        kind={1:'extract_result',2:'review_result',3:'review_result'}.get(index)
        if kind is None:
            kind='quality_result' if start['role']=='quality' else 'special_result'
        records=[item.get('data',{}).get('record') for item in group['entries'] if item.get('kind')==kind]
        if (records!=[steps[index]] or start.get('predecessor_snapshot')!=steps[:index]
            or group['fence']<=previous_fence):
            raise ValueError('Выполненный этап не связан с предыдущими результатами')
        accepted_id=start.get('accepted_revision_id')
        accepted=revisions.get(accepted_id) if accepted_id else None
        if accepted_id and not accepted:
            raise ValueError('Не найдена принятая ревизия продолжения')
        verify_stage(group,intent,revision,accepted_revision=accepted)
        if index>=4:
            verify_fence(group)
            guard=group.get('source_fence_history')
            if not isinstance(guard,dict) or guard.get('status')!='completed' or guard.get('release') is not None:
                raise ValueError('Не подтверждён исход этапа специалиста')
        previous_fence=group['fence']
    runs=[h.data for h in history if h.kind=='run' and h.data.get('origin_ref')==run_id]
    brief=[{key:step.get(key) for key in ('role','status','target_revision_id')} for step in steps]
    if len(runs)!=1 or not isinstance(runs[0].get('steps'),list) or runs[0]['steps'][:stage]!=brief:
        raise ValueError('История запуска не соответствует решению продолжения')
    return True


def verify(value,project_id,revisions,history,reports=None):
    """Require all originating attempts and their exact saved effects."""
    shape(value,project_id); s=value['snapshot']; run_id=value['run_id']; stage=value['stage']
    revision=revisions.get(s['source'].get('scene_revision_id'))
    if (not revision or revision.scene_id!=s['scene_id'] or revision.text!=s['source'].get('text')
        or revision.sha256!=literature.digest(revision.text)):
        raise ValueError('Не найдена версия продолжения')
    intents=[h.data.get('archived_scene_pipeline_intent') for h in history if h.kind=='scene_pipeline_intent'
             and isinstance(h.data.get('archived_scene_pipeline_intent'),dict)
             and h.data['archived_scene_pipeline_intent'].get('run_id')==run_id]
    initial_route=intents[0].get('intent',{}).get('initial_routing') if len(intents)==1 else None
    edited='provisional_base' in s['routing']
    pending_first_editor=stage==6 and s['routing'].get('sequence',[])[-1:]==['editor']
    pending_editor=stage==7 and s['routing'].get('sequence',[])[-2:]==['editor','regression_previous']
    pending_original=stage==8 and s['routing'].get('sequence',[])[-3:]==['editor','regression_previous','regression_original']
    expanded=edited or pending_first_editor or pending_editor or pending_original
    expected_route=({k:v for k,v in s['routing'].items() if k not in {'sequence','provisional_base'}}
                    if expanded else s['routing'])
    actual_route=({k:v for k,v in initial_route.items() if k!='sequence'} if expanded and isinstance(initial_route,dict) else initial_route)
    if len(intents)!=1 or actual_route!=expected_route:
        raise ValueError('Не найден исходный маршрут продолжения')
    groups=[h.data.get('archived_scene_stage_evidence') for h in history if h.kind=='scene_stage_evidence'
            and isinstance(h.data.get('archived_scene_stage_evidence'),dict)
            and h.data['archived_scene_stage_evidence'].get('run_id')==run_id]
    def entries(kind):
        return [entry for group in groups for entry in group.get('entries',[])
                if isinstance(entry,dict) and entry.get('kind')==kind]
    if stage==0:
        from .scene_execution_dag import valid_frozen_graph
        initial = intents[0].get('intent', {})
        graph = initial.get('execution_graph')
        if (initial.get('initial_source')!=s['source'] or not isinstance(graph,dict)
            or not valid_frozen_graph(graph,graph.get('kind'),s['routing'])
            or any(type(group.get('fence')) is not int or group['fence']<=value['fence'] for group in groups)
            or sum(h.kind=='run' and h.data.get('origin_ref')==run_id for h in history)!=1):
            raise ValueError('Начальный снимок продолжения повреждён')
        return True
    if main_specialist_sequence(s['routing'], s['source']):
        return _verify_main_specialist(value,revision,intents[0],groups,history,revisions)
    from .portable_early_second_resume import STAGES as EARLY_STAGES, verify as verify_early
    if stage in EARLY_STAGES:
        return verify_early(value,project_id,revisions,history,reports)
    from .scene_edit_resume import NEXT_SEQUENCE, NEXT_RESUME_STAGES
    if s['routing'].get('sequence')==NEXT_SEQUENCE and stage in NEXT_RESUME_STAGES:
        from .archive_next_cycle import verify_after_second_edit
        from .portable_scene_preflight import verify as verify_preflight
        from .specialist_source_guard import verify_archive as verify_fence
        initial_source=intents[0].get('intent',{}).get('initial_source')
        if (not isinstance(initial_source,dict)
            or s['routing'].get('provisional_base')!=initial_source.get('scene_revision_id')):
            raise ValueError('Не найдена исходная рабочая ревизия')
        preflights=[h.data.get('archived_scene_preflight') for h in history if h.kind=='scene_preflight'
                    and isinstance(h.data.get('archived_scene_preflight'),dict)
                    and h.data['archived_scene_preflight'].get('run_id')==run_id]
        for index in (0,9,18):
            found=[item for item in preflights if item.get('record')==s['steps'][index]]
            local_revision=revisions.get(s['steps'][index].get('revision_id'))
            if len(found)!=1 or not local_revision: raise ValueError('Не найдена локальная проверка второй правки')
            verify_preflight(found[0],project_id,local_revision)
        index=stage-1; previous_role=NEXT_SEQUENCE[index]
        kind='quality_result' if previous_role=='quality' else 'review_result'
        matches=[group for group in groups if any(isinstance(entry,dict) and entry.get('kind')==kind
            and isinstance(entry.get('data'),dict) and entry['data'].get('record')==s['steps'][index]
            for entry in group.get('entries',[]))]
        if len(matches)!=1: raise ValueError('Не найдена проверка второй правки')
        prior=matches[0]; starts=[entry.get('data') for entry in prior.get('entries',[]) if entry.get('kind')=='start']
        if (len(starts)!=1 or starts[0].get('stage_index')!=index or starts[0].get('role')!=previous_role
            or starts[0].get('predecessor_snapshot')!=s['steps'][:index] or starts[0].get('source')!=s['source']
            or type(prior.get('fence')) is not int or prior['fence']>value['fence']):
            raise ValueError('Проверка не совпадает с решением продолжения')
        accepted_id=starts[0].get('accepted_revision_id')
        accepted=revisions.get(accepted_id) if accepted_id else None
        if accepted_id and not accepted: raise ValueError('Не найдена принятая ревизия')
        verify_after_second_edit(prior,intents[0],revision,accepted,history,revisions,reports)
        verify_fence(prior)
        if prior.get('source_fence_history',{}).get('status')!='completed': raise ValueError('Исход проверки не подтверждён')
        for group in groups:
            later=[entry.get('data') for entry in group.get('entries',[]) if isinstance(entry,dict)
                   and entry.get('kind')=='start' and isinstance(entry.get('data'),dict)
                   and entry['data'].get('stage_index')==stage]
            if later and (type(group.get('fence')) is not int or group['fence']<=value['fence']):
                raise ValueError('Этап начался до решения продолжения')
        runs=[h.data for h in history if h.kind=='run' and h.data.get('origin_ref')==run_id]
        brief=[{key:step.get(key) for key in ('role','status','target_revision_id')} for step in s['steps']]
        if len(runs)!=1 or not isinstance(runs[0].get('steps'),list) or runs[0]['steps'][:stage]!=brief:
            raise ValueError('История запуска не совпадает с решением продолжения')
        return True
    if pending_first_editor or pending_editor or pending_original:
        if edited or intents[0].get('intent',{}).get('initial_source')!=s['source']:
            raise ValueError('Исходная сцена правки не подтверждена')
        preflights=[h.data.get('archived_scene_preflight') for h in history if h.kind=='scene_preflight'
                    and isinstance(h.data.get('archived_scene_preflight'),dict)
                    and h.data['archived_scene_preflight'].get('run_id')==run_id]
        if sum(item.get('record')==s['steps'][0] for item in preflights)!=1:
            raise ValueError('Не найдена локальная проверка правки')
        prefix_checks=[(1,'extract_result'),(2,'review_result'),(3,'review_result'),
                       (4,'quality_result'),(5,'quality_result')]
        if not pending_first_editor: prefix_checks.append((6,'edit_candidate'))
        if pending_original: prefix_checks.append((7,'regression'))
        for index,kind in prefix_checks:
            matches=[group for group in groups if any(isinstance(entry,dict) and entry.get('kind')==kind
                and entry.get('data',{}).get('record')==s['steps'][index] for entry in group.get('entries',[]))]
            if len(matches)!=1: raise ValueError('Не найден выполненный этап правки')
            starts=[entry.get('data') for entry in matches[0]['entries'] if entry.get('kind')=='start']
            if len(starts)!=1 or starts[0].get('predecessor_snapshot')!=s['steps'][:index]:
                raise ValueError('Этап правки не связан с предыдущими результатами')
        # A later archive may also contain the continuation's own attempt.
        # It is historical and cannot make an earlier delivery retryable.
        pending_role=s['routing']['sequence'][stage]
        for group in groups:
            starts=[entry for entry in group.get('entries',[]) if isinstance(entry,dict)
                    and entry.get('kind')=='start' and isinstance(entry.get('data'),dict)
                   and entry['data'].get('role')==pending_role]
            if starts and (type(group.get('fence')) is not int or group['fence']<=value['fence']):
                raise ValueError('Сравнение правки начиналось до решения')
        runs=[h.data for h in history if h.kind=='run' and h.data.get('origin_ref')==run_id]
        brief=[{key:step.get(key) for key in ('role','status','target_revision_id')} for step in s['steps']]
        if len(runs)!=1 or not isinstance(runs[0].get('steps'),list) or runs[0]['steps'][:stage]!=brief:
            raise ValueError('История запуска не соответствует правке')
        return True
    if edited:
        from .scene_edit_resume import ORIGINAL_SEQUENCE
        has_original=s['routing'].get('sequence')==ORIGINAL_SEQUENCE
        local_index=9 if has_original else 8
        transitions=[e.get('data') for e in entries('transition') if isinstance(e.get('data'),dict)
                     and e['data'].get('method')=='scene-editor-transition-candidate-v1']
        if (len(transitions)!=1 or transitions[0].get('after_source')!=s['source']
            or transitions[0].get('before_source')!=intents[0].get('intent',{}).get('initial_source')
            or transitions[0].get('before_revision_id')!=s['routing'].get('provisional_base')):
            raise ValueError('Не найдена подтверждённая правка продолжения')
        preflights=[h.data.get('archived_scene_preflight') for h in history if h.kind=='scene_preflight'
                    and isinstance(h.data.get('archived_scene_preflight'),dict)
                    and h.data['archived_scene_preflight'].get('run_id')==run_id]
        if any(sum(item.get('record')==s['steps'][index] for item in preflights)!=1
               for index in (0,local_index) if stage>index): raise ValueError('Не найдена локальная проверка')
        checks=[(1,'extract_result'),(2,'review_result'),(3,'review_result'),
                (4,'quality_result'),(5,'quality_result'),(6,'edit_candidate'),(7,'regression')]
        if has_original: checks.append((8,'regression'))
        checks.extend([(local_index+1,'extract_result'),(local_index+2,'review_result'),
                       (local_index+3,'review_result'),(local_index+4,'quality_result')])
        for index,kind in checks:
            if stage<=index: continue
            expected=s['steps'][index]
            if index==(8 if has_original else 7):
                if expected.get('result_revision_id')!=revision.id: raise ValueError('Изменена редакция после сравнения')
                expected={k:v for k,v in expected.items() if k!='result_revision_id'}
            matches=[group for group in groups if any(isinstance(entry,dict) and entry.get('kind')==kind
                and entry.get('data',{}).get('record')==expected for entry in group.get('entries',[]))]
            if len(matches)!=1: raise ValueError('Не найден выполненный этап редакторского цикла')
            starts=[entry.get('data') for entry in matches[0]['entries'] if entry.get('kind')=='start']
            if len(starts)!=1 or starts[0].get('predecessor_snapshot')!=s['steps'][:index]:
                raise ValueError('Этап не связан с предыдущими результатами')
        runs=[h.data for h in history if h.kind=='run' and h.data.get('origin_ref')==run_id]
        brief=[{key:step.get(key) for key in ('role','status','target_revision_id')} for step in s['steps']]
        if len(runs)!=1 or not isinstance(runs[0].get('steps'),list) or runs[0]['steps'][:stage]!=brief:
            raise ValueError('История запуска не соответствует решению')
        return True
    if s['routing']['sequence'][0]=='scene_local_preflight':
        if intents[0].get('intent',{}).get('initial_source')!=s['source']:
            raise ValueError('Исходная сцена продолжения не совпадает')
        preflights=[h.data.get('archived_scene_preflight') for h in history if h.kind=='scene_preflight'
                    and isinstance(h.data.get('archived_scene_preflight'),dict)
                    and h.data['archived_scene_preflight'].get('run_id')==run_id]
        if sum(item.get('record')==s['steps'][0] for item in preflights)!=1:
            raise ValueError('Не найдена локальная проверка продолжения')
        for index,kind in ((1,'extract_result'),(2,'review_result'),(3,'review_result'),(4,'quality_result')):
            if stage>index:
                matches=[group for group in groups if any(entry.get('kind')==kind and entry.get('data',{}).get('record')==s['steps'][index]
                    for entry in group.get('entries',[]) if isinstance(entry,dict))]
                if len(matches)!=1: raise ValueError('Не найден выполненный этап продолжения')
                starts=[entry.get('data') for entry in matches[0]['entries'] if entry.get('kind')=='start']
                if len(starts)!=1 or starts[0].get('predecessor_snapshot')!=s['steps'][:index]:
                    raise ValueError('Этап не связан с предыдущими результатами')
        if s['routing']['sequence']==['scene_local_preflight','extractor','continuity_reviewer','style_reviewer']:
            from .specialist_source_guard import verify_archive as verify_fence
            for index,kind in ((1,'extract_result'),(2,'review_result'),(3,'review_result')):
                if stage<=index: continue
                matches=[group for group in groups if any(isinstance(entry,dict) and entry.get('kind')==kind
                         and entry.get('data',{}).get('record')==s['steps'][index] for entry in group.get('entries',[]))]
                if len(matches)!=1: raise ValueError('Не найдена защита этапа')
                verify_fence(matches[0])
                if (not isinstance(matches[0].get('source_fence_history'),dict)
                    or matches[0]['source_fence_history'].get('status')!='completed'
                    or matches[0]['source_fence_history'].get('release') is not None
                    or type(matches[0].get('fence')) is not int or matches[0]['fence']>value['fence']):
                    raise ValueError('Исход этапа не подтверждён')
            if stage==4:
                points=[h.data.get('archived_scene_final_checkpoint') for h in history
                        if h.kind=='scene_final_checkpoint' and isinstance(h.data.get('archived_scene_final_checkpoint'),dict)
                        and h.data['archived_scene_final_checkpoint'].get('record',{}).get('run_id')==run_id]
                expected_ref={'method':'review-final-inplace-v1','id':value['id'],
                              'snapshot_hash':value['snapshot_hash'],'fence':value['fence']}
                if len(points)>1 or any(point.get('record',{}).get('resume_ref')!=expected_ref for point in points):
                    raise ValueError('Итог не связан с решением о продолжении')
            for group in groups:
                starts=[entry.get('data') for entry in group.get('entries',[]) if isinstance(entry,dict)
                        and entry.get('kind')=='start' and isinstance(entry.get('data'),dict)]
                if (len(starts)!=1 or type(starts[0].get('stage_index')) is not int
                    or (starts[0]['stage_index']>=stage and group['fence']<=value['fence'])):
                    raise ValueError('Проверка начиналась до решения о продолжении')
        runs=[h.data for h in history if h.kind=='run' and h.data.get('origin_ref')==run_id]
        brief=[{key:step.get(key) for key in ('role','status','target_revision_id')} for step in s['steps']]
        if len(runs)!=1 or not isinstance(runs[0].get('steps'),list) or runs[0]['steps'][:stage]!=brief:
            raise ValueError('История запуска не соответствует решению')
        return True
    transitions=entries('transition')
    if len(transitions)!=1 or not isinstance(transitions[0].get('data'),dict):
        raise ValueError('Не найден переход автора')
    transition=transitions[0]['data']; writer_group=next((group for group in groups
        if any(isinstance(entry,dict) and entry.get('id')==transitions[0]['id'] for entry in group.get('entries',[]))),None)
    branch=s['source'].get('branch_id')
    if branch:
        from . import scene_branch_contract
        ancestry=intents[0].get('intent',{}).get('branch_ancestry')
        if (not isinstance(ancestry,dict) or ancestry.get('branch_id')!=branch
            or s['routing'].get('scene_branch_pipeline')!=scene_branch_contract.METHOD
            or s['routing'].get('branch_writer_guard_method')!=scene_branch_contract.WRITER_FENCE_METHOD):
            raise ValueError('История ветки продолжения повреждена')
    expected_method='scene-branch-writer-transition-candidate-v1' if branch else 'scene-writer-transition-candidate-v1'
    if not writer_group or transition.get('method')!=expected_method or transition.get('after_source')!=s['source']:
        raise ValueError('Переход автора не соответствует источнику')
    receipts=[entry.get('data',{}).get('response') for entry in writer_group['entries'] if entry.get('kind')=='receipt']
    plans=[entry.get('data') for entry in writer_group['entries'] if entry.get('kind')=='plan']
    writer=s['steps'][0]
    if (len(receipts)!=1 or len(plans)!=1 or not isinstance(receipts[0],dict) or not isinstance(plans[0],dict)
        or writer.get('result_revision_id')!=revision.id or writer.get('output')!=receipts[0].get('raw_response')
        or any(writer.get(k)!=receipts[0].get(k) for k in ('provider','model','actual_model','transport','response_id'))
        or writer.get('source_hash')!=plans[0].get('request_hash') or writer.get('prompt_sha256')!=plans[0].get('prompt_hash')):
        raise ValueError('Ответ автора не соответствует сохранённому результату')
    if stage>=2:
        preflights=[h.data.get('archived_scene_preflight') for h in history if h.kind=='scene_preflight'
                    and isinstance(h.data.get('archived_scene_preflight'),dict)
                    and h.data['archived_scene_preflight'].get('run_id')==run_id]
        if sum(item.get('record')==s['steps'][1] for item in preflights)!=1:
            raise ValueError('Не найдена локальная проверка продолжения')
    from .scene_branch_inplace_resume import specialist_sequence
    sequence=specialist_sequence(s['routing'])
    prior_results = [(2,'extract_result'),(3,'review_result'),(4,'review_result')]
    if sequence:
        prior_results.extend((i, 'special_result') for i in range(5, len(sequence) - 2))
        prior_results.append((len(sequence) - 2, 'quality_result'))
        for start in entries('start'):
            data = start.get('data', {})
            index = data.get('stage_index')
            fence = start.get('fence')
            if (type(index) is not int or type(fence) is not int
                or (index >= stage and fence <= value['fence'])):
                raise ValueError('Специалист запускался до решения о продолжении')
    else:
        prior_results.append((5, 'quality_result'))
        if branch and stage==len(s['routing']['sequence']):
            prior_results.append((6, 'quality_result'))
    for index,kind in prior_results:
        if stage>index:
            matches=[entry for entry in entries(kind) if entry.get('data',{}).get('record')==s['steps'][index]]
            if len(matches)!=1:
                raise ValueError('Не найден выполненный этап продолжения')
            if sequence or (branch and stage==len(s['routing']['sequence'])):
                fence=matches[0].get('fence')
                starts=[entry['data'] for entry in entries('start') if entry.get('fence')==fence]
                if (type(fence) is not int or fence>value['fence'] or len(starts)!=1
                    or starts[0].get('predecessor_snapshot')!=s['steps'][:index]):
                    raise ValueError('Этап специалиста не связан с префиксом продолжения')
    runs=[h.data for h in history if h.kind=='run' and h.data.get('origin_ref')==run_id]
    if len(runs)!=1 or not isinstance(runs[0].get('steps'),list): raise ValueError('Не найдена история запуска')
    brief=[{key:step.get(key) for key in ('role','status','target_revision_id')} for step in s['steps']]
    if runs[0]['steps'][:stage]!=brief: raise ValueError('История запуска не соответствует решению')
    return True
