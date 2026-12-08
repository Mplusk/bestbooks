"""Portable inert experimental scene-stage evidence, never a resume permit."""
import copy
import re

from . import literature, scene_stage_evidence, writer_text_context
from .archive_evidence import check_sensitive
from .semantic_raw_receipt import MAX_RAW_RESPONSE_BYTES, verify_wire


def same_bundle(first,second):
    """Evidence entries are a unique keyed set; SQL row order is not authority."""
    if not isinstance(first,dict) or not isinstance(second,dict) or set(first)!=set(second):
        return False
    if any(first[key]!=second[key] for key in first if key!='entries'):
        return False
    def sorted_entries(bundle):
        entries=bundle.get('entries')
        if not isinstance(entries,list) or any(not isinstance(item,dict)
            or not isinstance(item.get('id'),str) or not isinstance(item.get('kind'),str) for item in entries):
            return None
        keys=[(item['kind'],item['id']) for item in entries]
        if len(set(keys))!=len(keys): return None
        return sorted(entries,key=lambda item:(item['kind'],item['id']))
    left=sorted_entries(first); right=sorted_entries(second)
    return left is not None and right is not None and left==right


def capture(rows,intent,revision,after_revision=None,editor_entry=None,accepted_revision=None,*,verified_author=None):
    entries=[{'id':row.id,'project_id':row.project_id,'run_id':row.run_id,'fence':row.fence,
              'kind':row.kind,'data':copy.deepcopy(row.data),'data_hash':row.data_hash} for row in rows]
    start=next((x for x in entries if x['kind']=='start'),None)
    if not start: raise ValueError('Не найден старт попытки')
    bundle={'method':'scene-stage-evidence-history-v1','id':start['id'],'project_id':start['project_id'],
            'run_id':start['run_id'],'fence':start['fence'],'entries':entries}
    verify(bundle,intent,revision,after_revision,editor_entry,accepted_revision,verified_author=verified_author)
    return bundle


def capture_extractor_after_writer(rows,intent,revision,writer,original_revision,accepted_revision=None):
    entries=[{'id':row.id,'project_id':row.project_id,'run_id':row.run_id,'fence':row.fence,
              'kind':row.kind,'data':copy.deepcopy(row.data),'data_hash':row.data_hash} for row in rows]
    start=next((x for x in entries if x['kind']=='start'),None)
    if not start: raise ValueError('Не найден старт извлечения')
    bundle={'method':'scene-stage-evidence-history-v1','id':start['id'],'project_id':start['project_id'],
            'run_id':start['run_id'],'fence':start['fence'],'entries':entries}
    verify_extractor_after_writer(bundle,intent,revision,writer,original_revision,accepted_revision)
    return bundle


def capture_continuity_after_writer(rows,intent,revision,extractor,writer,original_revision,accepted_revision=None):
    entries=[{'id':row.id,'project_id':row.project_id,'run_id':row.run_id,'fence':row.fence,
              'kind':row.kind,'data':copy.deepcopy(row.data),'data_hash':row.data_hash} for row in rows]
    start=next((x for x in entries if x['kind']=='start'),None)
    if not start: raise ValueError('Не найден старт проверки')
    bundle={'method':'scene-stage-evidence-history-v1','id':start['id'],'project_id':start['project_id'],
            'run_id':start['run_id'],'fence':start['fence'],'entries':entries}
    verify_continuity_after_writer(bundle,intent,revision,extractor,writer,original_revision,accepted_revision)
    return bundle


def capture_style_after_writer(rows,intent,revision,continuity,extractor,writer,original_revision,accepted_revision=None):
    entries=[{'id':row.id,'project_id':row.project_id,'run_id':row.run_id,'fence':row.fence,
              'kind':row.kind,'data':copy.deepcopy(row.data),'data_hash':row.data_hash} for row in rows]
    start=next((x for x in entries if x['kind']=='start'),None)
    if not start: raise ValueError('Не найден старт проверки стиля')
    bundle={'method':'scene-stage-evidence-history-v1','id':start['id'],'project_id':start['project_id'],
            'run_id':start['run_id'],'fence':start['fence'],'entries':entries}
    verify_style_after_writer(bundle,intent,revision,continuity,extractor,writer,original_revision,accepted_revision)
    return bundle


def verify(bundle,intent,revision,after_revision=None,editor_entry=None,accepted_revision=None,*,verified_author=None):
    return _verify(bundle,intent,revision,after_revision,editor_entry,accepted_revision,verified_author=verified_author)


def verify_extractor_after_writer(bundle,intent,revision,writer,original_revision,accepted_revision=None):
    """Verify one extractor against its fully checked writer predecessor."""
    if not isinstance(writer,dict) or not isinstance(writer.get('entries'),list):
        raise ValueError('Не найдена история написания сцены')
    transitions=[x.get('data') for x in writer['entries'] if isinstance(x,dict) and x.get('kind')=='transition']
    starts=[x.get('data') for x in writer['entries'] if isinstance(x,dict) and x.get('kind')=='start']
    receipts=[x.get('data') for x in writer['entries'] if isinstance(x,dict) and x.get('kind')=='receipt']
    new_starts=[x.get('data') for x in bundle.get('entries',[]) if isinstance(x,dict) and x.get('kind')=='start'] if isinstance(bundle,dict) else []
    if (len(transitions)!=1 or len(starts)!=1 or len(receipts)!=1 or len(new_starts)!=1
        or not all(isinstance(x,dict) for x in (transitions[0],starts[0],receipts[0],new_starts[0]))):
        raise ValueError('Неполная цепочка написания и извлечения')
    prior,first,last=transitions[0],starts[0],new_starts[0]
    raw=receipts[0].get('response')
    if (prior.get('method') not in {'scene-writer-transition-candidate-v1','scene-branch-writer-transition-candidate-v1'}
        or writer.get('run_id')!=bundle.get('run_id') or writer.get('project_id')!=bundle.get('project_id')
        or type(writer.get('fence')) is not int or type(bundle.get('fence')) is not int
        or writer['fence']>=bundle['fence'] or last.get('role')!='extractor'
        or type(first.get('stage_index')) is not int or type(last.get('stage_index')) is not int
        or first['stage_index']>=last['stage_index'] or last.get('source')!=prior.get('after_source')
        or first.get('accepted_revision_id')!=last.get('accepted_revision_id')
        or not isinstance(raw,dict) or not isinstance(last.get('predecessor_snapshot'),list)):
        raise ValueError('Извлечение не связано с написанным черновиком')
    matching=[x for x in last['predecessor_snapshot'] if isinstance(x,dict) and x.get('role')=='writer'
              and x.get('status')=='succeeded' and x.get('output')==raw.get('raw_response')
              and x.get('result_revision_id')==prior.get('after_revision_id')]
    if len(matching)!=1:
        raise ValueError('Не найден результат написания в предыдущих этапах')
    verify(writer,intent,original_revision,revision,accepted_revision=accepted_revision)
    return _verify(bundle,intent,revision,accepted_revision=accepted_revision,authorized_source=prior['after_source'])


def verify_extractor_after_edit(bundle,intent,revision,regression,editor,original_revision,accepted_revision=None):
    """Verify post-edit extraction against the independently checked edit."""
    if not all(isinstance(x,dict) and isinstance(x.get('entries'),list) for x in (bundle,regression,editor)):
        raise ValueError('Неполная история правки')
    edits=[e for e in editor['entries'] if e.get('kind')=='edit_candidate']
    transitions=[e.get('data') for e in regression['entries'] if e.get('kind')=='transition']
    results=[e.get('data') for e in regression['entries'] if e.get('kind')=='regression']
    starts=[e.get('data') for e in bundle['entries'] if e.get('kind')=='start']
    if (len(edits)!=1 or len(transitions)!=1 or len(results)!=1 or len(starts)!=1
        or not all(isinstance(x,dict) for x in (transitions[0],results[0],starts[0]))):
        raise ValueError('Не найдены зависимости извлечения после правки')
    transition,result,start=transitions[0],results[0],starts[0]
    recorded_result={**result.get('record',{}),'result_revision_id':transition.get('after_revision_id')}
    if (transition.get('method')!='scene-editor-transition-candidate-v1'
        or any(group.get('run_id')!=bundle.get('run_id') or group.get('project_id')!=bundle.get('project_id')
               for group in (regression,editor))
        or type(editor.get('fence')) is not int or type(regression.get('fence')) is not int
        or type(bundle.get('fence')) is not int or not editor['fence']<regression['fence']<bundle['fence']
        or start.get('role')!='extractor' or start.get('source')!=transition.get('after_source')
        or not isinstance(start.get('predecessor_snapshot'),list)
        or sum(step==recorded_result for step in start['predecessor_snapshot'])!=1):
        raise ValueError('Извлечение не связано с проверенной правкой')
    verify(editor,intent,original_revision,accepted_revision=accepted_revision)
    verify(regression,intent,original_revision,revision,edits[0],accepted_revision)
    return _verify(bundle,intent,revision,accepted_revision=accepted_revision,authorized_source=transition['after_source'])


def capture_extractor_after_edit(rows,intent,revision,regression,editor,original_revision,accepted_revision=None):
    entries=[{'id':row.id,'project_id':row.project_id,'run_id':row.run_id,'fence':row.fence,
              'kind':row.kind,'data':copy.deepcopy(row.data),'data_hash':row.data_hash} for row in rows]
    start=next((x for x in entries if x['kind']=='start'),None)
    if not start: raise ValueError('Не найден старт извлечения')
    bundle={'method':'scene-stage-evidence-history-v1','id':start['id'],'project_id':start['project_id'],
            'run_id':start['run_id'],'fence':start['fence'],'entries':entries}
    verify_extractor_after_edit(bundle,intent,revision,regression,editor,original_revision,accepted_revision)
    return bundle


def verify_continuity_after_edit(bundle,intent,revision,extractor,regression,editor,original_revision,accepted_revision=None):
    verify_extractor_after_edit(extractor,intent,revision,regression,editor,original_revision,accepted_revision)
    results=[e.get('data') for e in extractor['entries'] if e.get('kind')=='extract_result']
    extract_starts=[e.get('data') for e in extractor['entries'] if e.get('kind')=='start']
    starts=[e.get('data') for e in bundle.get('entries',[]) if isinstance(e,dict) and e.get('kind')=='start']
    if len(results)!=1 or len(extract_starts)!=1 or len(starts)!=1 or not all(isinstance(x,dict) for x in (results[0],extract_starts[0],starts[0])):
        raise ValueError('Не найдены зависимости проверки')
    record=results[0].get('record'); extraction=record.get('extraction') if isinstance(record,dict) else None
    start=starts[0]
    if (bundle.get('run_id')!=extractor.get('run_id') or bundle.get('project_id')!=extractor.get('project_id')
        or type(bundle.get('fence')) is not int or extractor['fence']>=bundle['fence']
        or start.get('role')!='continuity_reviewer' or start.get('source')!=extract_starts[0].get('source')
        or type(start.get('stage_index')) is not int or type(extract_starts[0].get('stage_index')) is not int
        or extract_starts[0]['stage_index']>=start['stage_index']
        or start.get('accepted_revision_id')!=extract_starts[0].get('accepted_revision_id')
        or not isinstance(extraction,dict) or extraction.get('status')!='PROPOSED' or extraction.get('rejected')
        or not isinstance(start.get('predecessor_snapshot'),list)
        or sum(step==record for step in start['predecessor_snapshot'])!=1):
        raise ValueError('Проверка не связана с извлечением после правки')
    editor_receipts=[e['data'].get('response') for e in editor['entries'] if e.get('kind')=='receipt']
    reviewer_receipts=[e['data'].get('response') for e in bundle['entries'] if e.get('kind')=='receipt']
    if reviewer_receipts:
        from .jobs import quality_identity_overlap
        if (len(editor_receipts)!=1 or len(reviewer_receipts)!=1
            or not isinstance(editor_receipts[0],dict) or not isinstance(reviewer_receipts[0],dict)
            or not editor_receipts[0].get('actual_model') or not reviewer_receipts[0].get('actual_model')
            or quality_identity_overlap({'model':editor_receipts[0]['actual_model']},
                                        {'model':reviewer_receipts[0]['actual_model']})):
            raise ValueError('Проверку выполнила модель редактора')
    return _verify(bundle,intent,revision,accepted_revision=accepted_revision,authorized_source=start['source'])


def capture_continuity_after_edit(rows,intent,revision,extractor,regression,editor,original_revision,accepted_revision=None):
    entries=[{'id':row.id,'project_id':row.project_id,'run_id':row.run_id,'fence':row.fence,
              'kind':row.kind,'data':copy.deepcopy(row.data),'data_hash':row.data_hash} for row in rows]
    start=next((x for x in entries if x['kind']=='start'),None)
    if not start: raise ValueError('Не найден старт проверки')
    bundle={'method':'scene-stage-evidence-history-v1','id':start['id'],'project_id':start['project_id'],
            'run_id':start['run_id'],'fence':start['fence'],'entries':entries}
    verify_continuity_after_edit(bundle,intent,revision,extractor,regression,editor,original_revision,accepted_revision)
    return bundle


def verify_style_after_edit(bundle,intent,revision,continuity,extractor,regression,editor,original_revision,accepted_revision=None):
    verify_continuity_after_edit(continuity,intent,revision,extractor,regression,editor,original_revision,accepted_revision)
    reviews=[e.get('data') for e in continuity['entries'] if e.get('kind')=='review_result']
    previous=[e.get('data') for e in continuity['entries'] if e.get('kind')=='start']
    starts=[e.get('data') for e in bundle.get('entries',[]) if isinstance(e,dict) and e.get('kind')=='start']
    if len(reviews)!=1 or len(previous)!=1 or len(starts)!=1 or not all(isinstance(x,dict) for x in (reviews[0],previous[0],starts[0])):
        raise ValueError('Не найдены зависимости проверки стиля')
    start=starts[0]; record=reviews[0].get('record')
    if (bundle.get('run_id')!=continuity.get('run_id') or bundle.get('project_id')!=continuity.get('project_id')
        or type(bundle.get('fence')) is not int or continuity['fence']>=bundle['fence']
        or start.get('role')!='style_reviewer' or start.get('source')!=previous[0].get('source')
        or type(start.get('stage_index')) is not int or type(previous[0].get('stage_index')) is not int
        or previous[0]['stage_index']>=start['stage_index']
        or start.get('accepted_revision_id')!=previous[0].get('accepted_revision_id')
        or not isinstance(start.get('predecessor_snapshot'),list)
        or sum(step==record for step in start['predecessor_snapshot'])!=1):
        raise ValueError('Проверка стиля не связана с проверкой канона')
    editor_receipts=[e['data'].get('response') for e in editor['entries'] if e.get('kind')=='receipt']
    reviewer_receipts=[e['data'].get('response') for e in bundle['entries'] if e.get('kind')=='receipt']
    if reviewer_receipts:
        from .jobs import quality_identity_overlap
        if (len(editor_receipts)!=1 or len(reviewer_receipts)!=1
            or not isinstance(editor_receipts[0],dict) or not isinstance(reviewer_receipts[0],dict)
            or not editor_receipts[0].get('actual_model') or not reviewer_receipts[0].get('actual_model')
            or quality_identity_overlap({'model':editor_receipts[0]['actual_model']},
                                        {'model':reviewer_receipts[0]['actual_model']})):
            raise ValueError('Проверку стиля выполнила модель редактора')
    return _verify(bundle,intent,revision,accepted_revision=accepted_revision,authorized_source=start['source'])


def capture_style_after_edit(rows,intent,revision,continuity,extractor,regression,editor,original_revision,accepted_revision=None):
    entries=[{'id':row.id,'project_id':row.project_id,'run_id':row.run_id,'fence':row.fence,
              'kind':row.kind,'data':copy.deepcopy(row.data),'data_hash':row.data_hash} for row in rows]
    start=next((x for x in entries if x['kind']=='start'),None)
    if not start: raise ValueError('Не найден старт проверки стиля')
    bundle={'method':'scene-stage-evidence-history-v1','id':start['id'],'project_id':start['project_id'],
            'run_id':start['run_id'],'fence':start['fence'],'entries':entries}
    verify_style_after_edit(bundle,intent,revision,continuity,extractor,regression,editor,original_revision,accepted_revision)
    return bundle


def verify_quality_after_edit(bundle,intent,revision,style,continuity,extractor,regression,editor,original_revision,accepted_revision=None):
    verify_style_after_edit(style,intent,revision,continuity,extractor,regression,editor,original_revision,accepted_revision)
    reviews=[e.get('data') for e in style['entries'] if e.get('kind')=='review_result']
    previous=[e.get('data') for e in style['entries'] if e.get('kind')=='start']
    starts=[e.get('data') for e in bundle.get('entries',[]) if isinstance(e,dict) and e.get('kind')=='start']
    if len(reviews)!=1 or len(previous)!=1 or len(starts)!=1 or not all(isinstance(x,dict) for x in (reviews[0],previous[0],starts[0])):
        raise ValueError('Не найдены зависимости литературной оценки')
    start=starts[0]; record=reviews[0].get('record')
    if (bundle.get('run_id')!=style.get('run_id') or bundle.get('project_id')!=style.get('project_id')
        or type(bundle.get('fence')) is not int or style['fence']>=bundle['fence']
        or start.get('role')!='quality' or start.get('source')!=previous[0].get('source')
        or type(start.get('stage_index')) is not int or type(previous[0].get('stage_index')) is not int
        or previous[0]['stage_index']>=start['stage_index']
        or start.get('accepted_revision_id')!=previous[0].get('accepted_revision_id')
        or not isinstance(start.get('predecessor_snapshot'),list)
        or sum(step==record for step in start['predecessor_snapshot'])!=1):
        raise ValueError('Литературная оценка не связана с проверкой стиля')
    editors=[e['data'].get('response') for e in editor['entries'] if e.get('kind')=='receipt']
    critics=[e['data'].get('response') for e in bundle['entries'] if e.get('kind')=='receipt']
    if critics:
        from .jobs import quality_identity_overlap
        if (len(editors)!=1 or len(critics)!=1 or not isinstance(editors[0],dict) or not isinstance(critics[0],dict)
            or not editors[0].get('actual_model') or not critics[0].get('actual_model')
            or quality_identity_overlap({'model':editors[0]['actual_model']},{'model':critics[0]['actual_model']})):
            raise ValueError('Литературную оценку выполнила модель редактора')
    return _verify(bundle,intent,revision,accepted_revision=accepted_revision,authorized_source=start['source'])


def capture_quality_after_edit(rows,intent,revision,style,continuity,extractor,regression,editor,original_revision,accepted_revision=None):
    entries=[{'id':row.id,'project_id':row.project_id,'run_id':row.run_id,'fence':row.fence,
              'kind':row.kind,'data':copy.deepcopy(row.data),'data_hash':row.data_hash} for row in rows]
    start=next((x for x in entries if x['kind']=='start'),None)
    if not start: raise ValueError('Не найден старт литературной оценки')
    bundle={'method':'scene-stage-evidence-history-v1','id':start['id'],'project_id':start['project_id'],
            'run_id':start['run_id'],'fence':start['fence'],'entries':entries}
    verify_quality_after_edit(bundle,intent,revision,style,continuity,extractor,regression,editor,original_revision,accepted_revision)
    return bundle


def verify_continuity_after_writer(bundle,intent,revision,extractor,writer,original_revision,accepted_revision=None):
    verify_extractor_after_writer(extractor,intent,revision,writer,original_revision,accepted_revision)
    extracted=[e.get('data') for e in extractor['entries'] if e.get('kind')=='extract_result']
    extract_start=[e.get('data') for e in extractor['entries'] if e.get('kind')=='start']
    starts=[e.get('data') for e in bundle.get('entries',[]) if isinstance(e,dict) and e.get('kind')=='start']
    if (len(extracted)!=1 or len(extract_start)!=1 or len(starts)!=1
        or not all(isinstance(x,dict) for x in (extracted[0],extract_start[0],starts[0]))):
        raise ValueError('Не найдены зависимости проверки')
    result,first,last=extracted[0],extract_start[0],starts[0]
    record=result.get('record'); extraction=record.get('extraction') if isinstance(record,dict) else None
    if (bundle.get('run_id')!=extractor.get('run_id') or bundle.get('project_id')!=extractor.get('project_id')
        or type(bundle.get('fence')) is not int or extractor['fence']>=bundle['fence']
        or last.get('role')!='continuity_reviewer' or last.get('source')!=first.get('source')
        or type(last.get('stage_index')) is not int or type(first.get('stage_index')) is not int
        or first['stage_index']>=last['stage_index'] or last.get('accepted_revision_id')!=first.get('accepted_revision_id')
        or not isinstance(extraction,dict) or extraction.get('status')!='PROPOSED' or extraction.get('rejected')
        or not isinstance(last.get('predecessor_snapshot'),list)
        or sum(step==record for step in last['predecessor_snapshot'])!=1):
        raise ValueError('Проверка не связана с подтверждённым извлечением')
    writer_responses=[e['data'].get('response') for e in writer['entries'] if e.get('kind')=='receipt']
    review_responses=[e['data'].get('response') for e in bundle['entries'] if e.get('kind')=='receipt']
    if review_responses:
        from .jobs import quality_identity_overlap
        if (len(writer_responses)!=1 or len(review_responses)!=1
            or not isinstance(writer_responses[0],dict) or not isinstance(review_responses[0],dict)
            or not writer_responses[0].get('actual_model') or not review_responses[0].get('actual_model')
            or quality_identity_overlap({'model':writer_responses[0]['actual_model']},
                                        {'model':review_responses[0]['actual_model']})):
            raise ValueError('Проверку выполнила модель автора')
    return _verify(bundle,intent,revision,accepted_revision=accepted_revision,authorized_source=first['source'])


def verify_style_after_writer(bundle,intent,revision,continuity,extractor,writer,original_revision,accepted_revision=None):
    """Verify style against the complete, independently checked predecessor chain."""
    verify_continuity_after_writer(continuity,intent,revision,extractor,writer,original_revision,accepted_revision)
    def entries(group,kind):
        return [e.get('data') for e in group.get('entries',[]) if isinstance(e,dict) and e.get('kind')==kind]
    prior,first,last=entries(continuity,'review_result'),entries(continuity,'start'),entries(bundle,'start')
    if (len(prior)!=1 or len(first)!=1 or len(last)!=1
        or not all(isinstance(x,dict) for x in (prior[0],first[0],last[0]))):
        raise ValueError('Не найдены зависимости проверки стиля')
    record=prior[0].get('record')
    if (bundle.get('run_id')!=continuity.get('run_id') or bundle.get('project_id')!=continuity.get('project_id')
        or type(bundle.get('fence')) is not int or type(continuity.get('fence')) is not int
        or continuity['fence']>=bundle['fence'] or last[0].get('role')!='style_reviewer'
        or last[0].get('source')!=first[0].get('source')
        or type(last[0].get('stage_index')) is not int or type(first[0].get('stage_index')) is not int
        or first[0]['stage_index']>=last[0]['stage_index']
        or first[0].get('accepted_revision_id')!=last[0].get('accepted_revision_id')
        or not isinstance(record,dict) or record.get('status')!='succeeded'
        or not isinstance(last[0].get('predecessor_snapshot'),list)
        or sum(step==record for step in last[0]['predecessor_snapshot'])!=1):
        raise ValueError('Проверка стиля не связана с проверкой канона')
    writer_responses=entries(writer,'receipt'); style_responses=entries(bundle,'receipt')
    if style_responses:
        from .jobs import quality_identity_overlap
        author=writer_responses[0].get('response') if len(writer_responses)==1 else None
        style=style_responses[0].get('response') if len(style_responses)==1 else None
        candidate=entries(bundle,'style_candidate')
        same=(isinstance(author,dict) and isinstance(style,dict) and author.get('actual_model') and style.get('actual_model')
              and quality_identity_overlap({'model':author['actual_model']},{'model':style['actual_model']}))
        if (not isinstance(author,dict) or not isinstance(style,dict)
            or not author.get('actual_model') or not style.get('actual_model')
            or (same and (len(candidate)!=1
                          or any(x.get('method')!='scene-style-confirmed-result-v2' for x in entries(bundle,'review_result'))
                          or intent.get('intent',{}).get('self_style_candidate_method')!='style-self-candidate-v1'))
            or (not same and candidate)):
            raise ValueError('Проверку стиля выполнила модель автора')
        confirmed=entries(bundle,'review_result')
        if same and confirmed:
            from .style_confirmation_producer_links import verify as verify_producer_links
            verification=confirmed[0].get('confirmation',{})
            verify_producer_links(writer['entries']+extractor['entries']+bundle['entries'],
                                  verification.get('input',{}).get('producer_steps'),bundle['run_id'])
    return _verify(bundle,intent,revision,accepted_revision=accepted_revision,authorized_source=first[0]['source'])


def verify_specialists_after_writer(bundles,intent,revision,style,continuity,extractor,writer,
                                    original_revision,accepted_revision=None,*,allow_unfinished=False):
    """Replay the ordered specialist prefix; this grants no execution authority."""
    from . import lqe_specialists, jobs, branch_observations
    from .specialist_source_guard import verify_archive as verify_fence

    verify_style_after_writer(style,intent,revision,continuity,extractor,writer,original_revision,accepted_revision)
    if not isinstance(bundles,list) or not bundles:
        raise ValueError('Не найдена история специалистов')
    routing=intent.get('intent',{}).get('initial_routing',{}) if isinstance(intent,dict) else {}
    passes=lqe_specialists.passes(routing.get('bindings',{})) if isinstance(routing,dict) else []
    sequence=routing.get('sequence')
    prefix=['writer','scene_local_preflight','extractor','continuity_reviewer','style_reviewer']
    if (not passes or len(bundles)>len(passes) or sequence!=prefix+passes+['quality','quality_verifier']
        or not routing.get('scene_branch_pipeline') or not routing.get('specialists')):
        raise ValueError('Не подтверждён маршрут специалистов ветки')
    def entries(group,kind):
        return [entry for entry in group.get('entries',[]) if isinstance(entry,dict) and entry.get('kind')==kind]
    style_starts=entries(style,'start'); style_results=entries(style,'review_result')
    authors=entries(writer,'receipt')
    if len(style_starts)!=1 or len(style_results)!=1 or len(authors)!=1:
        raise ValueError('Не подтверждены автор и проверка стиля')
    source=style_starts[0]['data'].get('source'); style_record=style_results[0]['data'].get('record')
    author=authors[0]['data'].get('response',{}); prior_fence=style.get('fence'); prior=[]
    for offset,bundle in enumerate(bundles):
        starts=entries(bundle,'start'); results=entries(bundle,'special_result'); receipts=entries(bundle,'receipt')
        unfinished=allow_unfinished and offset==len(bundles)-1 and not results
        if (len(starts)!=1 or (not unfinished and (len(results)!=1 or len(receipts)!=1))
            or (unfinished and (len(results)!=0 or len(receipts)>1)) or type(prior_fence) is not int
            or type(bundle.get('fence')) is not int or bundle['fence']<=prior_fence
            or bundle.get('project_id')!=writer.get('project_id') or bundle.get('run_id')!=writer.get('run_id')):
            raise ValueError('Неполная последовательность специалистов')
        start=starts[0]['data']; record=results[0]['data'].get('record') if results else None
        raw=receipts[0]['data'].get('response') if receipts else None
        position=len(prefix)+offset; snapshot=start.get('predecessor_snapshot')
        if (start.get('role')!=passes[offset] or start.get('stage_index')!=position or start.get('source')!=source
            or not isinstance(snapshot,list) or len(snapshot)!=position
            or [item.get('role') if isinstance(item,dict) else None for item in snapshot]!=sequence[:position]
            or snapshot[4]!=style_record or any(snapshot[len(prefix)+i]!=item for i,item in enumerate(prior))
            or (not unfinished and (not isinstance(record,dict) or record.get('role')!=passes[offset]
                or record.get('stage_index')!=position or record.get('status')!='succeeded'
                or not isinstance(raw,dict) or not raw.get('actual_model') or not author.get('actual_model')
                or (not branch_observations.valid(routing)
                    and jobs.quality_identity_overlap({'model':raw['actual_model']},{'model':author['actual_model']}))))):
            raise ValueError('Специалист не связан с независимым источником и предыдущими этапами')
        verify_fence(bundle)
        _verify(bundle,intent,revision,accepted_revision=accepted_revision,authorized_source=source)
        if record is not None: prior.append(record)
        prior_fence=bundle['fence']
    return True


def capture_specialist_after_writer(db,rows,intent,revision,style,continuity,extractor,writer,
                                    original_revision,prior,accepted_revision=None):
    from .specialist_source_guard import archive_snapshot
    entries=[{'id':row.id,'project_id':row.project_id,'run_id':row.run_id,'fence':row.fence,
              'kind':row.kind,'data':copy.deepcopy(row.data),'data_hash':row.data_hash} for row in rows]
    start=next((x for x in entries if x['kind']=='start'),None)
    if not start: raise ValueError('Не найден старт специалиста')
    bundle={'method':'scene-stage-evidence-history-v1','id':start['id'],'project_id':start['project_id'],
            'run_id':start['run_id'],'fence':start['fence'],'entries':entries}
    guard=archive_snapshot(db,bundle)
    if guard is not None: bundle['source_fence_history']=guard
    verify_specialists_after_writer([*prior,bundle],intent,revision,style,continuity,extractor,writer,
                                    original_revision,accepted_revision,allow_unfinished=True)
    return bundle


def verify_specialists_before_quality(bundle,specialists,intent,revision,style,continuity,extractor,writer,
                                      original_revision,accepted_revision=None):
    from . import lqe_specialists
    verify_specialists_after_writer(specialists,intent,revision,style,continuity,extractor,writer,
                                    original_revision,accepted_revision)
    passes=lqe_specialists.passes(intent['intent']['initial_routing']['bindings'])
    starts=[entry['data'] for entry in bundle.get('entries',[]) if entry.get('kind')=='start']
    if (len(specialists)!=len(passes) or len(starts)!=1 or starts[0].get('role') not in {'quality','quality_verifier'}
        or not isinstance(starts[0].get('predecessor_snapshot'),list)):
        raise ValueError('Не найдены все специалисты перед литературной оценкой')
    snapshot=starts[0]['predecessor_snapshot']
    for role,prior in zip(passes,specialists,strict=True):
        records=[e['data'].get('record') for e in prior['entries'] if e.get('kind')=='special_result']
        if (len(records)!=1 or not isinstance(records[0],dict) or records[0].get('role')!=role
            or sum(step==records[0] for step in snapshot)!=1 or prior.get('fence',0)>=bundle.get('fence',0)):
            raise ValueError('Литературная оценка не связана с ответами специалистов')
    return True


def _writer_quality_predecessor(bundle,previous,writer,role,result_kind):
    def entries(group,kind):
        return [e.get('data') for e in group.get('entries',[]) if isinstance(e,dict) and e.get('kind')==kind]
    prior,first,last=entries(previous,result_kind),entries(previous,'start'),entries(bundle,'start')
    if (len(prior)!=1 or len(first)!=1 or len(last)!=1
        or not all(isinstance(x,dict) for x in (prior[0],first[0],last[0]))):
        raise ValueError('Не найдены зависимости литературной проверки')
    record=prior[0].get('record'); start=last[0]
    if (bundle.get('run_id')!=previous.get('run_id') or bundle.get('project_id')!=previous.get('project_id')
        or type(bundle.get('fence')) is not int or type(previous.get('fence')) is not int
        or previous['fence']>=bundle['fence'] or start.get('role')!=role
        or start.get('source')!=first[0].get('source')
        or type(start.get('stage_index')) is not int or type(first[0].get('stage_index')) is not int
        or first[0]['stage_index']>=start['stage_index']
        or start.get('accepted_revision_id')!=first[0].get('accepted_revision_id')
        or not isinstance(record,dict) or record.get('status')!='succeeded'
        or not isinstance(start.get('predecessor_snapshot'),list)
        or sum(step==record for step in start['predecessor_snapshot'])!=1):
        raise ValueError('Литературная проверка не связана с предыдущим этапом')
    authors=entries(writer,'receipt'); reviewers=entries(bundle,'receipt')
    if reviewers:
        from .jobs import quality_identity_overlap
        author=authors[0].get('response') if len(authors)==1 else None
        reviewer=reviewers[0].get('response') if len(reviewers)==1 else None
        if (not isinstance(author,dict) or not isinstance(reviewer,dict)
            or not author.get('actual_model') or not reviewer.get('actual_model')
            or quality_identity_overlap({'model':author['actual_model']},{'model':reviewer['actual_model']})):
            raise ValueError('Литературную проверку выполнила модель автора')
    return start['source']


def verify_quality_after_writer(bundle,intent,revision,style,continuity,extractor,writer,original_revision,accepted_revision=None):
    verify_style_after_writer(style,intent,revision,continuity,extractor,writer,original_revision,accepted_revision)
    source=_writer_quality_predecessor(bundle,style,writer,'quality','review_result')
    return _verify(bundle,intent,revision,accepted_revision=accepted_revision,authorized_source=source)


def verify_quality_verifier_after_writer(bundle,intent,revision,quality,style,continuity,extractor,writer,original_revision,accepted_revision=None):
    verify_quality_after_writer(quality,intent,revision,style,continuity,extractor,writer,original_revision,accepted_revision)
    source=_writer_quality_predecessor(bundle,quality,writer,'quality_verifier','quality_result')
    return _verify(bundle,intent,revision,accepted_revision=accepted_revision,authorized_source=source)


def capture_quality_after_writer(rows,intent,revision,style,continuity,extractor,writer,original_revision,accepted_revision=None):
    bundle=_capture_writer_quality_bundle(rows)
    verify_quality_after_writer(bundle,intent,revision,style,continuity,extractor,writer,original_revision,accepted_revision)
    return bundle


def capture_quality_verifier_after_writer(rows,intent,revision,quality,style,continuity,extractor,writer,original_revision,accepted_revision=None):
    bundle=_capture_writer_quality_bundle(rows)
    verify_quality_verifier_after_writer(bundle,intent,revision,quality,style,continuity,extractor,writer,original_revision,accepted_revision)
    return bundle


def _capture_writer_quality_bundle(rows):
    entries=[{'id':row.id,'project_id':row.project_id,'run_id':row.run_id,'fence':row.fence,
              'kind':row.kind,'data':copy.deepcopy(row.data),'data_hash':row.data_hash} for row in rows]
    start=next((x for x in entries if x['kind']=='start'),None)
    if not start: raise ValueError('Не найден старт литературной проверки')
    return {'method':'scene-stage-evidence-history-v1','id':start['id'],'project_id':start['project_id'],
            'run_id':start['run_id'],'fence':start['fence'],'entries':entries}


def _verify(bundle,intent,revision,after_revision=None,editor_entry=None,accepted_revision=None,*,authorized_source=None,verified_author=None,verified_editor_ancestry=None,verified_previous_bundle=None):
    if (not isinstance(bundle,dict) or set(bundle) not in ({'method','id','project_id','run_id','fence','entries'},
           {'method','id','project_id','run_id','fence','entries','source_fence_history'})
        or bundle['method']!='scene-stage-evidence-history-v1' or not isinstance(bundle['entries'],list)
        or type(bundle['fence']) is not int or bundle['fence']<1 or not isinstance(intent,dict)):
        raise ValueError('Повреждена история вызова')
    check_sensitive(bundle)
    entries=bundle['entries']; kinds={}; ids=set()
    for row in entries:
        if (not isinstance(row,dict) or set(row)!={'id','project_id','run_id','fence','kind','data','data_hash'}
            or not isinstance(row['id'],str) or row['id'] in ids or row['kind'] in kinds
            or row['kind'] not in scene_stage_evidence.KINDS or not isinstance(row['data'],dict)
            or row['project_id']!=bundle['project_id'] or row['run_id']!=bundle['run_id'] or row['fence']!=bundle['fence']
            or literature.manifest_hash(row['data'])!=row['data_hash']):
            raise ValueError('Повреждена запись истории вызова')
        ids.add(row['id']); kinds[row['kind']]=row
    if 'start' not in kinds or kinds['start']['id']!=bundle['id']:
        raise ValueError('Не найден старт попытки')
    start=kinds['start']['data']; initial=intent.get('intent'); initial_routing=initial.get('initial_routing') if isinstance(initial,dict) else None
    if 'quote_retry' in kinds or 'quote_reject' in kinds:
        scope_source, scope_routing = start.get('source'), start.get('routing')
        if (not isinstance(scope_source,dict) or scope_source.get('branch_id')
            or not isinstance(scope_routing,dict) or scope_routing.get('scene_branch_pipeline')
            or scope_routing.get('specialists')):
            raise ValueError('Повторная проверка цитаты не поддерживается для этой ветки')
    retry=kinds.get('quote_retry')
    if retry:
        v=retry['data']
        if (set(v)!={'method','reject_id','reject_hash','reject_fence','start_id','start_hash'}
            or v.get('method')!='scene-quote-retry-v1' or not isinstance(v.get('reject_id'),str)
            or not re.fullmatch('[0-9a-f]{64}',v.get('reject_hash',''))
            or type(v.get('reject_fence')) is not int or v['reject_fence']>=bundle['fence']
            or v.get('start_id')!=kinds['start']['id'] or v.get('start_hash')!=kinds['start']['data_hash']
            or start.get('role') not in {'quality','quality_verifier'}):
            raise ValueError('Повреждена запись повторной проверки цитаты')
    source=start.get('source'); routing=start.get('routing'); binding=start.get('binding'); sequence=routing.get('sequence') if isinstance(routing,dict) else None
    if (set(start)!={'method','project_id','run_id','scene_id','fence','stage_index','role','intent_id','intent_hash',
                    'body_hash','accepted_revision_id','source','routing','binding','predecessor_snapshot'}
        or start.get('method')!='scene-stage-start-v1' or start.get('project_id')!=bundle['project_id']
        or start.get('run_id')!=bundle['run_id'] or start.get('fence')!=bundle['fence']
        or start.get('intent_id')!=intent.get('id') or start.get('intent_hash')!=intent.get('intent_hash')
        or intent.get('project_id')!=bundle['project_id'] or intent.get('run_id')!=bundle['run_id']
        or not isinstance(initial,dict) or initial.get('project_id')!=bundle['project_id']
        or initial.get('run_id')!=bundle['run_id'] or initial.get('scene_id')!=start.get('scene_id')
        or start.get('body_hash')!=initial.get('body_hash')
        or not isinstance(source,dict) or source!=(authorized_source if authorized_source is not None else initial.get('initial_source'))
        or not revision or revision.id!=source.get('scene_revision_id') or revision.scene_id!=start.get('scene_id')
        or revision.text!=source.get('text') or revision.sha256!=literature.digest(revision.text)
        or not isinstance(initial_routing,dict) or not isinstance(initial_routing.get('sequence'),list)
        or not isinstance(sequence,list) or type(start.get('stage_index')) is not int
        or start['stage_index']<0 or start['stage_index']>=len(sequence)
        or sequence[start['stage_index']]!=start.get('role') or start.get('role') not in scene_stage_evidence.ROLES
        or sequence[:len(initial_routing['sequence'])]!=initial_routing['sequence']
        or any(routing.get(k)!=initial_routing.get(k) for k in ('bindings','configuration','preset','sources','software_version','local_checkpoint_method','specialist_guard_method','lqe_resume_guard_method','review_extractor_guard_method','branch_defer_final_method','editor_regression_guard_method','editor_next_cycle_method','scene_branch_pipeline','branch_writer_guard_method','batch_draft'))
        or not scene_stage_evidence.scene_pipeline_intent.non_google_routes(routing)
        or not isinstance(binding,dict) or not isinstance(start.get('predecessor_snapshot'),list)):
        raise ValueError('Старт попытки не соответствует исходному запуску')
    accepted=start['accepted_revision_id']
    if accepted is not None and (not isinstance(accepted,str) or not accepted_revision
        or accepted_revision.id!=accepted or accepted_revision.scene_id!=revision.scene_id
        or accepted_revision.sha256!=literature.digest(accepted_revision.text)):
        raise ValueError('Не найдена зафиксированная принятая ревизия')
    primary=routing['bindings'].get(start['role']); choices=[primary,*primary.get('fallbacks',[])] if isinstance(primary,dict) else []
    if binding not in choices: raise ValueError('Старт попытки не соответствует маршруту')
    if 'plan' not in kinds:
        if set(kinds) not in ({'start'}, {'start','quote_retry'}): raise ValueError('Неполная история попытки')
        return True
    if ('wire' in kinds or 'receipt' in kinds or 'edit_candidate' in kinds or 'regression' in kinds or 'transition' in kinds or 'extract_result' in kinds or 'review_result' in kinds or 'quality_result' in kinds or 'final_result' in kinds or 'special_result' in kinds or 'style_candidate' in kinds or 'quote_reject' in kinds) and 'dispatch' not in kinds:
        raise ValueError('Нет подтверждения отправки')
    if ('transition' in kinds or 'edit_candidate' in kinds or 'regression' in kinds or 'extract_result' in kinds or 'review_result' in kinds or 'quality_result' in kinds or 'final_result' in kinds or 'special_result' in kinds or 'style_candidate' in kinds or 'quote_reject' in kinds) and 'receipt' not in kinds:
        raise ValueError('Нет исходного ответа для истории перехода')
    plan=kinds['plan']; p=plan['data']; source=p.get('source'); routing=p.get('routing'); binding=p.get('binding')
    if any(p.get(key)!=start.get(key) for key in ('project_id','run_id','scene_id','fence','stage_index','role',
        'intent_id','intent_hash','accepted_revision_id','source','routing','binding','predecessor_snapshot')):
        raise ValueError('План не соответствует старту попытки')
    if (set(p)!={'method','project_id','run_id','scene_id','revision_id','stage_index','fence','role','intent_id',
                 'intent_hash','source','routing','binding','predecessor_snapshot','request_hash','prompt_hash','schema_hash',
                 'payload','prompt','schema','request_builder_sha256','accepted_revision_id'}
        or p['method']!='scene-stage-plan-v1' or p['project_id']!=bundle['project_id'] or p['run_id']!=bundle['run_id']
        or p['fence']!=bundle['fence'] or p['role'] not in scene_stage_evidence.ROLES
        or p['intent_id']!=intent.get('id') or p['intent_hash']!=intent.get('intent_hash')
        or intent.get('run_id')!=bundle['run_id'] or intent.get('project_id')!=bundle['project_id']
        or not isinstance(intent.get('intent'),dict) or source!=(authorized_source if authorized_source is not None else intent['intent'].get('initial_source'))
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
    if p['role'] in {'quality','quality_verifier'}:
        from .lqe_quality import QUOTE_RETRY
        if p['prompt'].endswith('\n'+QUOTE_RETRY) != bool(retry):
            raise ValueError('Инструкция повтора не соответствует доказательству')
    if 'dispatch' not in kinds: return True
    dispatch=kinds['dispatch']; d=dispatch['data']
    if d!={'method':'scene-stage-dispatch-v1','plan_id':plan['id'],'plan_hash':plan['data_hash'],
           'request_hash':p['request_hash'],'prompt_hash':p['prompt_hash'],'schema_hash':p['schema_hash']}:
        raise ValueError('Отправка не совпадает с планом')
    wire=kinds.get('wire')
    if wire:
        w=wire['data']
        if (set(w) not in ({'method','plan_id','plan_hash','dispatch_id','dispatch_hash','verification','wire'},
                           {'method','plan_id','plan_hash','dispatch_id','dispatch_hash','verification','wire','source_fence'})
            or w['method']!='scene-stage-wire-v1' or w['plan_id']!=plan['id'] or w['plan_hash']!=plan['data_hash']
            or w['dispatch_id']!=dispatch['id'] or w['dispatch_hash']!=dispatch['data_hash']
            or w['verification']!='unverified_adapter_metadata' or not isinstance(w.get('wire'),dict)):
            raise ValueError('Повреждена информация о запросе провайдера')
        from .specialist_source_guard import required as guard_required
        if (routing.get('specialist_guard_method')=='specialist-source-fence-v1'
            and guard_required(routing,start['role']) and w['wire'].get('within_limit') and 'source_fence' not in w):
            raise ValueError('Не найдена защита отправленного источника')
        if 'source_fence' in w:
            f=w['source_fence']
            if (not isinstance(f,dict) or set(f)!={'method','id','run_id','fence'}
                or f.get('method')!='specialist-source-fence-v1' or not isinstance(f.get('id'),str)
                or not f['id'] or f.get('run_id')!=bundle['run_id'] or f.get('fence')!=bundle['fence']):
                raise ValueError('Повреждена история защиты источника')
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
    rejected=kinds.get('quote_reject')
    if rejected:
        value=rejected['data']
        if (set(value)!={'method','plan_id','plan_hash','receipt_id','receipt_hash','record'}
            or value.get('method')!='scene-quote-reject-v1' or value.get('plan_id')!=plan['id']
            or value.get('plan_hash')!=plan['data_hash'] or value.get('receipt_id')!=kinds['receipt']['id']
            or value.get('receipt_hash')!=kinds['receipt']['data_hash']
            or 'quality_result' in kinds or 'final_result' in kinds):
            raise ValueError('Отклонение цитаты не соответствует попытке')
        from .scene_quote_retry import verify_rejection
        verify_rejection(p,raw,value.get('record'),revision)
    extracted=kinds.get('extract_result')
    if extracted:
        value=extracted['data']
        if (set(value)!={'method','plan_id','plan_hash','receipt_id','receipt_hash','record','facts'}
            or value.get('method')!='scene-extractor-result-v1' or value.get('plan_id')!=plan['id']
            or value.get('plan_hash')!=plan['data_hash'] or value.get('receipt_id')!=kinds['receipt']['id']
            or value.get('receipt_hash')!=kinds['receipt']['data_hash']):
            raise ValueError('Результат извлечения не соответствует ответу')
        scene_stage_evidence.verify_extractor_result(p,raw,value['record'],value['facts'],revision)
    reviewed=kinds.get('review_result')
    if reviewed:
        value=reviewed['data']
        confirmed=value.get('method')=='scene-style-confirmed-result-v2'
        fields={'method','plan_id','plan_hash','receipt_id','receipt_hash','record','validation'}
        if confirmed: fields.add('confirmation')
        if (set(value)!=fields
            or value.get('method') not in {'scene-continuity-result-v1','scene-style-result-v1','scene-style-confirmed-result-v2'} or value.get('plan_id')!=plan['id']
            or value.get('plan_hash')!=plan['data_hash'] or value.get('receipt_id')!=kinds['receipt']['id']
            or value.get('receipt_hash')!=kinds['receipt']['data_hash']):
            raise ValueError('Результат проверки не соответствует ответу')
        if value['method']=='scene-continuity-result-v1':
            scene_stage_evidence.verify_continuity_result(p,raw,value['record'],value['validation'],revision)
        else:
            scene_stage_evidence.verify_style_result(p,raw,value['record'],value['validation'],revision)
        if confirmed:
            from .portable_style_confirmation import verify as verify_confirmation
            confirmation=value['confirmation']; candidate=kinds.get('style_candidate')
            verify_confirmation(confirmation,source['project_id'],revision)
            rows={e['kind']:e['data'] for e in confirmation['entries']}
            challenge=confirmation['input']['challenge']
            expected={**candidate['data']['record'],'status':'succeeded','validation_id':value['validation']['id']} if candidate else None
            if (not candidate or confirmation.get('status')!='succeeded' or confirmation.get('run_id')!=bundle['run_id']
                or confirmation['input'].get('run_fence')!=bundle['fence'] or confirmation['input'].get('source')!=source
                or challenge.get('candidate_id')!=candidate['id'] or challenge.get('candidate_hash')!=candidate['data_hash']
                or value['record']!=expected or rows.get('raw',{}).get('transport')!='provider'
                or rows.get('result',{}).get('assessment')!='CONSISTENT'):
                raise ValueError('Независимое подтверждение стиля не связано с кандидатом')
    provisional=kinds.get('style_candidate')
    if provisional:
        value=provisional['data']
        if (set(value)!={'method','plan_id','plan_hash','receipt_id','receipt_hash','record'}
            or value.get('method')!='style-self-candidate-v1' or value.get('plan_id')!=plan['id']
            or value.get('plan_hash')!=plan['data_hash'] or value.get('receipt_id')!=kinds['receipt']['id']
            or value.get('receipt_hash')!=kinds['receipt']['data_hash']
            or (reviewed and reviewed['data'].get('method')!='scene-style-confirmed-result-v2')
            or intent.get('intent',{}).get('self_style_candidate_method')!='style-self-candidate-v1'):
            raise ValueError('Кандидат стиля не соответствует исходному ответу')
        scene_stage_evidence.verify_style_candidate(p,raw,value['record'],revision)
    specialist=kinds.get('special_result')
    if specialist:
        value=specialist['data']
        if (set(value)!={'method','plan_id','plan_hash','receipt_id','receipt_hash','record'}
            or value.get('method')!='scene-specialist-result-v1' or value.get('plan_id')!=plan['id']
            or value.get('plan_hash')!=plan['data_hash'] or value.get('receipt_id')!=kinds['receipt']['id']
            or value.get('receipt_hash')!=kinds['receipt']['data_hash']):
            raise ValueError('Результат специалиста не соответствует ответу')
        from .scene_lqe_evidence import verify_specialist
        verify_specialist(p,raw,value['record'],revision)
    quality=kinds.get('quality_result')
    if quality:
        value=quality['data']
        if (set(value)!={'method','plan_id','plan_hash','receipt_id','receipt_hash','record'}
            or value.get('method') not in {'scene-quality-result-v1','scene-quality-verifier-result-v1'} or value.get('plan_id')!=plan['id']
            or value.get('plan_hash')!=plan['data_hash'] or value.get('receipt_id')!=kinds['receipt']['id']
            or value.get('receipt_hash')!=kinds['receipt']['data_hash']):
            raise ValueError('Литературная оценка не соответствует ответу')
        from .scene_lqe_evidence import verify_primary, verify_independent
        if value.get('method')=='scene-quality-result-v1':
            verify_primary(p,raw,value['record'],revision)
        else:
            verify_independent(p,raw,value['record'],revision,verified_author=verified_author)
    final=kinds.get('final_result')
    if final:
        value=final['data']; validation=value.get('validation')
        if (not quality or quality['data'].get('method')!='scene-quality-verifier-result-v1'
            or set(value)!={'method','quality_id','quality_hash','source_hash','validation'}
            or value.get('method')!='scene-final-result-v1' or value.get('quality_id')!=quality['id']
            or value.get('quality_hash')!=quality['data_hash'] or value.get('source_hash')!=literature.manifest_hash(source)
            or not isinstance(validation,dict) or set(validation)!={'id','project_id','scene_id','revision_id','status','coverage','issues'}
            or validation.get('project_id')!=source.get('project_id') or validation.get('scene_id')!=source.get('scene_id')
            or validation.get('revision_id')!=revision.id or validation.get('status') not in {'PASS','FAIL','INCONCLUSIVE'}
            or not isinstance(validation.get('id'),str) or not validation['id']
            or not isinstance(validation.get('coverage'),dict) or not isinstance(validation.get('issues'),list)):
            raise ValueError('Итоговая проверка не связана с литературной оценкой')
    candidate=kinds.get('edit_candidate')
    if candidate:
        value=candidate['data']
        if (set(value)!={'method','status','plan_id','plan_hash','receipt_id','receipt_hash','record'}
            or value['method']!='scene-editor-candidate-v1' or value['status']!='unverified_candidate'
            or value['plan_id']!=plan['id'] or value['plan_hash']!=plan['data_hash']
            or value['receipt_id']!=kinds['receipt']['id'] or value['receipt_hash']!=kinds['receipt']['data_hash']):
            raise ValueError('История правки не соответствует ответу')
        scene_stage_evidence.verify_edit_candidate(p,raw,value['record'],ancestry=(verified_editor_ancestry
            if verified_editor_ancestry is not None else intent['intent'].get('editor_ancestry')))
    regression=kinds.get('regression')
    if regression:
        value=regression['data']
        original=value.get('method')=='scene-regression-original-candidate-v1'
        fields={'method','status','plan_id','plan_hash','receipt_id','receipt_hash',
                'editor_id','editor_hash','editor_fence','editor_data','record'}
        if (set(value)!=(fields|{'previous_bundle'} if original else fields)
            or value['method'] not in {'scene-regression-candidate-v1','scene-regression-original-candidate-v1'}
            or value['status']!='unverified_candidate'
            or value['plan_id']!=plan['id'] or value['plan_hash']!=plan['data_hash']
            or value['receipt_id']!=kinds['receipt']['id'] or value['receipt_hash']!=kinds['receipt']['data_hash']
            or not isinstance(editor_entry,dict) or editor_entry.get('kind')!='edit_candidate'
            or editor_entry.get('project_id')!=bundle['project_id'] or editor_entry.get('run_id')!=bundle['run_id']
            or editor_entry.get('id')!=value['editor_id'] or editor_entry.get('fence')!=value['editor_fence']
            or editor_entry.get('data_hash')!=value['editor_hash'] or editor_entry.get('data')!=value['editor_data']
            or literature.manifest_hash(editor_entry['data'])!=editor_entry['data_hash']
            or value['editor_data'].get('record') not in p['predecessor_snapshot']):
            raise ValueError('История проверки правки не связана с исходной правкой')
        if original:
            previous=value.get('previous_bundle')
            if (not isinstance(previous,dict) or previous.get('run_id')!=bundle['run_id']
                or previous.get('project_id')!=bundle['project_id'] or type(previous.get('fence')) is not int
                or previous['fence']>=bundle['fence']):
                raise ValueError('Не найдена предыдущая проверка правки')
            from .specialist_source_guard import verify_archive as verify_fence
            verify_fence(previous)
            if (not isinstance(previous.get('source_fence_history'),dict)
                or previous['source_fence_history'].get('status')!='completed'):
                raise ValueError('Не подтверждён исход предыдущего сравнения')
            prior=[item for item in previous.get('entries',[]) if isinstance(item,dict) and item.get('kind')=='regression']
            if (len(prior)!=1 or not isinstance(prior[0].get('data'),dict)
                or prior[0]['data'].get('method')!='scene-regression-candidate-v1'):
                raise ValueError('Не найдена первая оценка правки')
            if verified_previous_bundle is None:
                _verify(previous,intent,revision,editor_entry=editor_entry,accepted_revision=accepted_revision)
            elif not same_bundle(previous,verified_previous_bundle):
                raise ValueError('История предыдущего сравнения не совпадает')
            scene_stage_evidence.verify_original_regression(p,raw,value['editor_data'],prior[0]['data'],value['record'],
                ancestry=(verified_editor_ancestry if verified_editor_ancestry is not None else intent['intent'].get('editor_ancestry')))
        else:
            scene_stage_evidence.verify_first_regression(p,raw,value['editor_data'],value['record'],
                ancestry=intent['intent'].get('editor_ancestry'))
    transition=kinds.get('transition')
    if transition:
        t=transition['data']; after=t.get('after_source')
        if t.get('method') in {'scene-writer-transition-candidate-v1','scene-branch-writer-transition-candidate-v1'}:
            branch_transition=t.get('method')=='scene-branch-writer-transition-candidate-v1'
            branch_intent=intent['intent'].get('branch_ancestry')
            if (branch_transition and (not isinstance(branch_intent,dict)
                or branch_intent.get('method')!='scene-branch-ancestry-v1'
                or branch_intent.get('branch_id')!=p['source'].get('branch_id')
                or branch_intent.get('initial_revision_id')!=revision.id
                or branch_intent.get('accepted_revision_id')!=t.get('accepted_revision_id'))
                or not branch_transition and p['source'].get('branch_id') is not None):
                raise ValueError('История черновика не соответствует версии контракта ветки')
            fields={'method','status','project_id','scene_id','run_id','fence','plan_id','plan_hash',
                      'receipt_id','receipt_hash','before_revision_id','after_revision_id','before_source',
                      'after_source','accepted_revision_id'}
            has_proof=writer_text_context.FIELD in t
            if (set(t)!=(fields|{writer_text_context.FIELD} if has_proof else fields)
            or t['status']!='unverified_candidate'
            or p['role']!='writer' or not scene_stage_evidence.matching_actual_model(p,raw)
            or t['project_id']!=bundle['project_id'] or t['scene_id']!=p['scene_id']
            or t['run_id']!=bundle['run_id'] or t['fence']!=bundle['fence'] or t['plan_id']!=plan['id']
            or t['plan_hash']!=plan['data_hash'] or t['receipt_id']!=kinds['receipt']['id']
            or t['receipt_hash']!=kinds['receipt']['data_hash'] or t['before_revision_id']!=revision.id
            or t['before_source']!=p['source'] or not after_revision or after_revision.id!=t['after_revision_id']
            or t['accepted_revision_id']!=p['accepted_revision_id']
            or after_revision.scene_id!=revision.scene_id or after_revision.parent_id!=revision.id
            or after_revision.sha256!=literature.digest(after_revision.text)
            or after_revision.text!=raw['raw_response'] or not isinstance(after,dict)
            or after.get('scene_revision_id')!=after_revision.id or after.get('text')!=after_revision.text
            or not scene_stage_evidence.verified_writer_fields(p['source'],after,revision,after_revision,raw)):
                raise ValueError('История черновика не соответствует ответу и ревизии')
            unchanged=scene_stage_evidence.stable_writer_context(after)==scene_stage_evidence.stable_writer_context(p['source'])
            if has_proof:
                context_verified=not unchanged and writer_text_context.verify(p['source'],after,p,t[writer_text_context.FIELD])
            else:
                context_verified=unchanged
            if not context_verified:
                raise ValueError('Контекст черновика не подтверждён исходным снимком')
        elif t.get('method')=='scene-editor-transition-candidate-v1':
            if (set(t)!={'method','status','project_id','scene_id','run_id','fence','regression_id','regression_hash',
                        'before_revision_id','after_revision_id','before_source','after_source','accepted_revision_id'}
                or t['status']!='unverified_candidate' or not regression
                or t['project_id']!=bundle['project_id'] or t['scene_id']!=p['scene_id']
                or t['run_id']!=bundle['run_id'] or t['fence']!=bundle['fence']
                or t['regression_id']!=regression['id'] or t['regression_hash']!=regression['data_hash']
                or regression['data']['record'].get('regression',{}).get('status')!='PASS'
                or t['before_revision_id']!=revision.id or t['before_source']!=p['source']
                or t['accepted_revision_id']!=p['accepted_revision_id']
                or not after_revision or after_revision.id!=t['after_revision_id']
                or after_revision.scene_id!=revision.scene_id or after_revision.parent_id!=revision.id
                or after_revision.sha256!=literature.digest(after_revision.text)
                or after_revision.text!=regression['data']['editor_data']['record'].get('candidate')
                or not isinstance(after,dict) or after.get('scene_revision_id')!=after_revision.id
                or after.get('text')!=after_revision.text
                or not scene_stage_evidence.verified_writer_fields(p['source'],after,revision,after_revision,
                       regression['data']['editor_data']['record'])
                or scene_stage_evidence.stable_writer_context(after)!=
                   scene_stage_evidence.stable_writer_context(p['source'])):
                raise ValueError('История правки не соответствует проверке и ревизии')
        else:
            raise ValueError('Неизвестный тип перехода')
    return True


def verify_quality_verifier_after_edit(bundle,intent,revision,quality,style,continuity,extractor,regression,editor,original_revision,accepted_revision=None):
    verify_quality_after_edit(quality,intent,revision,style,continuity,extractor,regression,editor,original_revision,accepted_revision)
    results=[e.get('data') for e in quality['entries'] if e.get('kind')=='quality_result']
    previous=[e.get('data') for e in quality['entries'] if e.get('kind')=='start']
    starts=[e.get('data') for e in bundle.get('entries',[]) if isinstance(e,dict) and e.get('kind')=='start']
    if len(results)!=1 or len(previous)!=1 or len(starts)!=1 or not all(isinstance(x,dict) for x in (results[0],previous[0],starts[0])):
        raise ValueError('Не найдены зависимости независимой оценки')
    start=starts[0]; record=results[0].get('record')
    if (bundle.get('run_id')!=quality.get('run_id') or bundle.get('project_id')!=quality.get('project_id')
        or type(bundle.get('fence')) is not int or quality['fence']>=bundle['fence']
        or start.get('role')!='quality_verifier' or start.get('source')!=previous[0].get('source')
        or type(start.get('stage_index')) is not int or type(previous[0].get('stage_index')) is not int
        or previous[0]['stage_index']>=start['stage_index']
        or start.get('accepted_revision_id')!=previous[0].get('accepted_revision_id')
        or not isinstance(start.get('predecessor_snapshot'),list)
        or sum(step==record for step in start['predecessor_snapshot'])!=1):
        raise ValueError('Независимая оценка не связана с первичной оценкой')
    editors=[e['data'].get('response') for e in editor['entries'] if e.get('kind')=='receipt']
    critics=[e['data'].get('response') for e in bundle['entries'] if e.get('kind')=='receipt']
    if critics:
        from .jobs import quality_identity_overlap
        if (len(editors)!=1 or len(critics)!=1 or not isinstance(editors[0],dict) or not isinstance(critics[0],dict)
            or not editors[0].get('actual_model') or not critics[0].get('actual_model')
            or quality_identity_overlap({'model':editors[0]['actual_model']},{'model':critics[0]['actual_model']})):
            raise ValueError('Независимую оценку выполнила модель редактора')
    return _verify(bundle,intent,revision,accepted_revision=accepted_revision,authorized_source=start['source'])


def capture_quality_verifier_after_edit(rows,intent,revision,quality,style,continuity,extractor,regression,editor,original_revision,accepted_revision=None):
    entries=[{'id':row.id,'project_id':row.project_id,'run_id':row.run_id,'fence':row.fence,
              'kind':row.kind,'data':copy.deepcopy(row.data),'data_hash':row.data_hash} for row in rows]
    start=next((x for x in entries if x['kind']=='start'),None)
    if not start: raise ValueError('Не найден старт независимой литературной оценки')
    bundle={'method':'scene-stage-evidence-history-v1','id':start['id'],'project_id':start['project_id'],
            'run_id':start['run_id'],'fence':start['fence'],'entries':entries}
    verify_quality_verifier_after_edit(bundle,intent,revision,quality,style,continuity,extractor,regression,editor,original_revision,accepted_revision)
    return bundle


def verify_editor_after_verifier(bundle,intent,revision,verifier,quality,style,continuity,extractor,
                                 regression,editor,original_revision,accepted_revision=None):
    """Verify inert next-editor evidence after the entire first edit cycle.

    This is archive/provenance validation only; it is not a dispatch permit.
    """
    verify_quality_verifier_after_edit(verifier,intent,revision,quality,style,continuity,extractor,
                                       regression,editor,original_revision,accepted_revision)
    from .specialist_source_guard import verify_archive as verify_fence
    verify_fence(verifier)
    if not isinstance(verifier.get('source_fence_history'),dict) or verifier['source_fence_history'].get('status')!='completed':
        raise ValueError('Не подтверждён исход независимой проверки')
    def one(group,kind):
        found=[row.get('data') for row in group.get('entries',[]) if isinstance(row,dict) and row.get('kind')==kind]
        if len(found)!=1 or not isinstance(found[0],dict): raise ValueError('Недостаточно данных предыдущего этапа')
        return found[0]
    previous=one(verifier,'start'); result=one(verifier,'quality_result'); start=one(bundle,'start')
    record=result.get('record'); prefix=previous.get('predecessor_snapshot')
    if (not isinstance(prefix,list) or not isinstance(record,dict) or record.get('role')!='quality_verifier'
        or record.get('status')!='succeeded' or start.get('role')!='editor'
        or type(start.get('stage_index')) is not int or type(previous.get('stage_index')) is not int
        or start['stage_index']!=previous['stage_index']+1
        or start.get('predecessor_snapshot')!=[*prefix,record]
        or start.get('source')!=previous.get('source')
        or start.get('accepted_revision_id')!=previous.get('accepted_revision_id')
        or bundle.get('run_id')!=verifier.get('run_id') or bundle.get('project_id')!=verifier.get('project_id')
        or type(bundle.get('fence')) is not int or bundle['fence']<=verifier.get('fence',bundle['fence'])):
        raise ValueError('Редактор не связан с проверенным предыдущим этапом')
    ancestry=intent.get('intent',{}).get('editor_ancestry')
    if not isinstance(ancestry,dict) or ancestry.get('head_id')!=original_revision.id:
        raise ValueError('Не подтверждён исходник редакторской истории')
    # The earlier, recursively verified regression transition establishes the
    # candidate revision and its parent. Never alter the frozen intent/hash.
    derived=copy.deepcopy(ancestry); derived['head_id']=revision.id
    return _verify(bundle,intent,revision,accepted_revision=accepted_revision,
                   authorized_source=previous['source'],verified_editor_ancestry=derived)


def capture_editor_after_verifier(rows,intent,revision,verifier,quality,style,continuity,extractor,
                                  regression,editor,original_revision,accepted_revision=None):
    bundle=_capture_writer_quality_bundle(rows)
    verify_editor_after_verifier(bundle,intent,revision,verifier,quality,style,continuity,extractor,
                                 regression,editor,original_revision,accepted_revision)
    return bundle


def verify_regression_after_next_editor(bundle,intent,revision,next_editor,verifier,quality,style,
                                        continuity,extractor,regression,editor,original_revision,accepted_revision=None):
    """Verify a comparison against the protected second editor candidate."""
    verify_editor_after_verifier(next_editor,intent,revision,verifier,quality,style,continuity,extractor,
                                 regression,editor,original_revision,accepted_revision)
    from .specialist_source_guard import verify_archive as verify_fence
    verify_fence(next_editor)
    if not isinstance(next_editor.get('source_fence_history'),dict) or next_editor['source_fence_history'].get('status')!='completed':
        raise ValueError('Не подтверждён исход повторной правки')
    def one(group,kind):
        found=[row for row in group.get('entries',[]) if isinstance(row,dict) and row.get('kind')==kind]
        if len(found)!=1 or not isinstance(found[0].get('data'),dict): raise ValueError('Недостаточно данных сравнения')
        return found[0]
    before=one(next_editor,'start')['data']; edited=one(next_editor,'edit_candidate'); start=one(bundle,'start')['data']
    record=edited['data'].get('record'); prefix=before.get('predecessor_snapshot')
    if (not isinstance(prefix,list) or not isinstance(record,dict) or record.get('role')!='editor'
        or record.get('status')!='succeeded' or start.get('role')!='regression_previous'
        or type(start.get('stage_index')) is not int or type(before.get('stage_index')) is not int
        or start['stage_index']!=before['stage_index']+1 or start.get('predecessor_snapshot')!=[*prefix,record]
        or start.get('source')!=before.get('source') or start.get('accepted_revision_id')!=before.get('accepted_revision_id')
        or bundle.get('run_id')!=next_editor.get('run_id') or bundle.get('project_id')!=next_editor.get('project_id')
        or type(bundle.get('fence')) is not int or bundle['fence']<=next_editor.get('fence',bundle['fence'])):
        raise ValueError('Сравнение не связано со второй правкой')
    return _verify(bundle,intent,revision,editor_entry=edited,accepted_revision=accepted_revision,authorized_source=before['source'])


def capture_regression_after_next_editor(rows,intent,revision,next_editor,verifier,quality,style,
                                         continuity,extractor,regression,editor,original_revision,accepted_revision=None):
    bundle=_capture_writer_quality_bundle(rows)
    verify_regression_after_next_editor(bundle,intent,revision,next_editor,verifier,quality,style,
                                        continuity,extractor,regression,editor,original_revision,accepted_revision)
    return bundle


def verify_original_after_next_regression(bundle,intent,revision,next_regression,next_editor,verifier,quality,style,
                                          continuity,extractor,regression,editor,original_revision,accepted_revision=None,
                                          after_revision=None):
    """Verify the second baseline check and optional unpromoted transition."""
    verify_regression_after_next_editor(next_regression,intent,revision,next_editor,verifier,quality,style,
                                        continuity,extractor,regression,editor,original_revision,accepted_revision)
    from .specialist_source_guard import verify_archive as verify_fence
    verify_fence(next_regression)
    if not isinstance(next_regression.get('source_fence_history'),dict) or next_regression['source_fence_history'].get('status')!='completed':
        raise ValueError('Не подтверждён исход предыдущего сравнения')
    def one(group,kind):
        found=[row for row in group.get('entries',[]) if isinstance(row,dict) and row.get('kind')==kind]
        if len(found)!=1 or not isinstance(found[0].get('data'),dict): raise ValueError('Недостаточно данных сравнения с исходником')
        return found[0]
    prior=one(next_regression,'start')['data']; result=one(next_regression,'regression')['data'].get('record')
    edit=one(next_editor,'edit_candidate'); start=one(bundle,'start')['data']; prefix=prior.get('predecessor_snapshot')
    if (not isinstance(prefix,list) or not isinstance(result,dict) or result.get('role')!='regression_previous'
        or result.get('status')!='succeeded' or result.get('regression',{}).get('status')!='PENDING'
        or start.get('role')!='regression_original' or type(start.get('stage_index')) is not int
        or type(prior.get('stage_index')) is not int or start['stage_index']!=prior['stage_index']+1
        or start.get('predecessor_snapshot')!=[*prefix,result] or start.get('source')!=prior.get('source')
        or start.get('accepted_revision_id')!=prior.get('accepted_revision_id')
        or bundle.get('run_id')!=next_regression.get('run_id') or bundle.get('project_id')!=next_regression.get('project_id')
        or type(bundle.get('fence')) is not int or bundle['fence']<=next_regression.get('fence',bundle['fence'])):
        raise ValueError('Сравнение с исходником не связано с предыдущим результатом')
    ancestry=intent.get('intent',{}).get('editor_ancestry')
    if not isinstance(ancestry,dict) or ancestry.get('head_id')!=original_revision.id:
        raise ValueError('Не подтверждена исходная редакторская история')
    derived=copy.deepcopy(ancestry); derived['head_id']=revision.id
    return _verify(bundle,intent,revision,after_revision=after_revision,editor_entry=edit,accepted_revision=accepted_revision,
                   authorized_source=prior['source'],verified_editor_ancestry=derived,verified_previous_bundle=next_regression)


def capture_original_after_next_regression(rows,intent,revision,next_regression,next_editor,verifier,quality,style,
                                           continuity,extractor,regression,editor,original_revision,accepted_revision=None,
                                           after_revision=None):
    bundle=_capture_writer_quality_bundle(rows)
    verify_original_after_next_regression(bundle,intent,revision,next_regression,next_editor,verifier,quality,style,
                                          continuity,extractor,regression,editor,original_revision,accepted_revision,after_revision)
    return bundle


def verify_extractor_after_second_edit(bundle,second_revision,original_bundle,prior):
    """Verify facts extracted from an unpromoted second edited revision."""
    from . import scene_pipeline_preflight
    from .specialist_source_guard import verify_archive as verify_fence
    if not isinstance(prior,dict) or not isinstance(prior.get('previous'),dict):
        raise ValueError('Не найдена история второй правки')
    second=prior['previous']; first=second.get('previous')
    if not isinstance(first,dict): raise ValueError('Не найдена история первой правки')
    verify_original_after_next_regression(original_bundle,next_regression=prior['regression'],next_editor=second['editor'],
                                          after_revision=second_revision,**first)
    verify_fence(original_bundle)
    if not isinstance(original_bundle.get('source_fence_history'),dict) or original_bundle['source_fence_history'].get('status')!='completed':
        raise ValueError('Не подтверждён исход сравнения с исходником')
    def one(group,kind):
        rows=[row for row in group.get('entries',[]) if isinstance(row,dict) and row.get('kind')==kind]
        if len(rows)!=1 or not isinstance(rows[0].get('data'),dict): raise ValueError('Недостаточно данных извлечения')
        return rows[0]['data']
    previous=one(original_bundle,'start'); result=one(original_bundle,'regression'); transition=one(original_bundle,'transition')
    start=one(bundle,'start'); record=result.get('record'); prefix=previous.get('predecessor_snapshot')
    snapshot=start.get('predecessor_snapshot'); after=transition.get('after_source')
    if (not isinstance(prefix,list) or not isinstance(record,dict) or not isinstance(snapshot,list)
        or len(snapshot)<2 or snapshot[:-2]!=prefix or snapshot[-2]!={**record,'result_revision_id':transition.get('after_revision_id')}
        or start.get('role')!='extractor' or start.get('source')!=after
        or start.get('accepted_revision_id')!=previous.get('accepted_revision_id')
        or type(start.get('stage_index')) is not int or type(previous.get('stage_index')) is not int
        or start['stage_index']!=previous['stage_index']+2
        or not scene_pipeline_preflight.verify(snapshot[-1],after,start.get('project_id'),start.get('scene_id'),
                                               start['stage_index']-1,second_revision)
        or bundle.get('run_id')!=original_bundle.get('run_id') or bundle.get('project_id')!=original_bundle.get('project_id')
        or type(bundle.get('fence')) is not int or bundle['fence']<=original_bundle.get('fence',bundle['fence'])):
        raise ValueError('Извлечение не связано со второй проверенной ревизией')
    return _verify(bundle,first['intent'],second_revision,accepted_revision=first['accepted_revision'],authorized_source=after)


def capture_extractor_after_second_edit(rows,second_revision,original_bundle,prior):
    bundle=_capture_writer_quality_bundle(rows)
    verify_extractor_after_second_edit(bundle,second_revision,original_bundle,prior)
    return bundle


def verify_continuity_after_second_edit(bundle,second_revision,extractor,original_bundle,prior):
    """Verify a continuity review and both editorial identities recursively."""
    from .specialist_source_guard import verify_archive as verify_fence
    from .jobs import quality_identity_overlap
    verify_extractor_after_second_edit(extractor,second_revision,original_bundle,prior)
    verify_fence(extractor)
    if not isinstance(extractor.get('source_fence_history'),dict) or extractor['source_fence_history'].get('status')!='completed':
        raise ValueError('Не подтверждён исход извлечения')
    def one(group,kind):
        rows=[row.get('data') for row in group.get('entries',[]) if isinstance(row,dict) and row.get('kind')==kind]
        if len(rows)!=1 or not isinstance(rows[0],dict): raise ValueError('Не найдены зависимости проверки')
        return rows[0]
    previous=one(extractor,'start'); result=one(extractor,'extract_result').get('record'); start=one(bundle,'start')
    prefix=previous.get('predecessor_snapshot')
    if (not isinstance(prefix,list) or not isinstance(result,dict) or result.get('role')!='extractor'
        or result.get('status')!='succeeded' or result.get('extraction',{}).get('status')!='PROPOSED'
        or result.get('extraction',{}).get('rejected') or start.get('role')!='continuity_reviewer'
        or start.get('source')!=previous.get('source') or start.get('accepted_revision_id')!=previous.get('accepted_revision_id')
        or type(start.get('stage_index')) is not int or type(previous.get('stage_index')) is not int
        or start['stage_index']!=previous['stage_index']+1 or start.get('predecessor_snapshot')!=[*prefix,result]
        or bundle.get('run_id')!=extractor.get('run_id') or bundle.get('project_id')!=extractor.get('project_id')
        or type(bundle.get('fence')) is not int or bundle['fence']<=extractor.get('fence',bundle['fence'])):
        raise ValueError('Проверка не связана со вторым извлечением')
    second=prior['previous']; first=second['previous']
    receipts=[one(first['editor'],'receipt').get('response'),one(second['editor'],'receipt').get('response')]
    reviews=[e.get('data',{}).get('response') for e in bundle.get('entries',[]) if isinstance(e,dict) and e.get('kind')=='receipt']
    if reviews:
        if (len(reviews)!=1 or not isinstance(reviews[0],dict) or not reviews[0].get('actual_model')
            or any(not isinstance(r,dict) or not r.get('actual_model') or quality_identity_overlap(
                {'model':r['actual_model']},{'model':reviews[0]['actual_model']}) for r in receipts)):
            raise ValueError('Проверку выполнила модель редактора')
    return _verify(bundle,first['intent'],second_revision,accepted_revision=first['accepted_revision'],authorized_source=start['source'])


def capture_continuity_after_second_edit(rows,second_revision,extractor,original_bundle,prior):
    bundle=_capture_writer_quality_bundle(rows)
    verify_continuity_after_second_edit(bundle,second_revision,extractor,original_bundle,prior)
    return bundle
