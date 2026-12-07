"""Portable verification for a second editorial attempt; never grants execution."""
from .portable_scene_stage import (verify_editor_after_verifier, verify_regression_after_next_editor,
                                   verify_original_after_next_regression)

def verify(bundle,intent,revision,after_revision,accepted_revision,history,revisions):
    def attr(h,key): return h.get(key) if isinstance(h,dict) else getattr(h,key,None)
    groups=[attr(h,'data').get('archived_scene_stage_evidence') for h in history
            if attr(h,'kind')=='scene_stage_evidence' and isinstance(attr(h,'data'),dict)
            and isinstance(attr(h,'data').get('archived_scene_stage_evidence'),dict)
            and attr(h,'data')['archived_scene_stage_evidence'].get('run_id')==bundle['run_id']]
    def start(group):
        found=[e.get('data') for e in group.get('entries',[]) if isinstance(e,dict) and e.get('kind')=='start']
        if len(found)!=1 or not isinstance(found[0],dict): raise ValueError('Не найден старт этапа')
        return found[0]
    current=start(bundle); role=current.get('role'); index=current.get('stage_index')
    if type(index) is not int or role not in {'editor','regression_previous','regression_original'}: raise ValueError('Неизвестный второй этап')
    editor_index=index-{'editor':0,'regression_previous':1,'regression_original':2}[role]
    def stage(idx,expected):
        found=[g for g in groups if start(g).get('stage_index')==idx and start(g).get('role')==expected]
        if expected in {'quality','quality_verifier'}:
            found=[g for g in found if any(isinstance(e,dict) and e.get('kind')=='quality_result' for e in g.get('entries',[]))]
        if len(found)!=1 or found[0]['fence']>=bundle['fence']: raise ValueError('Не найдена зависимость второго этапа')
        return found[0]
    verifier=stage(editor_index-1,'quality_verifier'); quality=stage(editor_index-2,'quality')
    style=stage(editor_index-3,'style_reviewer'); continuity=stage(editor_index-4,'continuity_reviewer')
    extractor=stage(editor_index-5,'extractor')
    transitions=[g for g in groups if g['fence']<bundle['fence'] and any(isinstance(e,dict) and e.get('kind')=='transition'
        and isinstance(e.get('data'),dict) and e['data'].get('after_revision_id')==revision.id for e in g.get('entries',[]))]
    if len(transitions)!=1: raise ValueError('Не найден переход к исходнику второй правки')
    regression=transitions[0]
    records=[e for e in regression['entries'] if e.get('kind')=='regression']
    if len(records)!=1: raise ValueError('Не найдено сравнение первой правки')
    editor_id=records[0].get('data',{}).get('editor_id')
    editors=[g for g in groups if any(isinstance(e,dict) and e.get('id')==editor_id and e.get('kind')=='edit_candidate' for e in g.get('entries',[]))]
    if len(editors)!=1: raise ValueError('Не найдена первая правка')
    original_id=intent.get('intent',{}).get('initial_source',{}).get('scene_revision_id')
    original=revisions.get(original_id)
    if not original: raise ValueError('Не найдена исходная ревизия')
    args=(intent,revision,verifier,quality,style,continuity,extractor,regression,editors[0],original,accepted_revision)
    if role=='editor': return verify_editor_after_verifier(bundle,*args)
    second_editor=stage(editor_index,'editor')
    if role=='regression_previous': return verify_regression_after_next_editor(bundle,intent,revision,second_editor,*args[2:])
    second_regression=stage(editor_index+1,'regression_previous')
    return verify_original_after_next_regression(bundle,intent,revision,second_regression,second_editor,*args[2:],after_revision=after_revision)


def verify_after_second_edit(bundle,intent,revision,accepted_revision,history,revisions,reports=None):
    """Rebuild the archived prefix for a completed stage after edit two."""
    from .portable_scene_stage import verify_extractor_after_second_edit, verify_continuity_after_second_edit
    def attr(h,key): return h.get(key) if isinstance(h,dict) else getattr(h,key,None)
    groups=[attr(h,'data').get('archived_scene_stage_evidence') for h in history
            if attr(h,'kind')=='scene_stage_evidence' and isinstance(attr(h,'data'),dict)
            and isinstance(attr(h,'data').get('archived_scene_stage_evidence'),dict)
            and attr(h,'data')['archived_scene_stage_evidence'].get('run_id')==bundle['run_id']]
    def start(group):
        found=[e.get('data') for e in group.get('entries',[]) if isinstance(e,dict) and e.get('kind')=='start']
        if len(found)!=1 or not isinstance(found[0],dict): raise ValueError('Не найден старт этапа')
        return found[0]
    current=start(bundle); role=current.get('role'); index=current.get('stage_index')
    if type(index) is not int or role not in {'extractor','continuity_reviewer','style_reviewer','quality','quality_verifier'}: raise ValueError('Неизвестный этап второй правки')
    original_index=index-{'extractor':2,'continuity_reviewer':3,'style_reviewer':4,'quality':5,'quality_verifier':6}[role]
    def stage(idx,expected):
        found=[g for g in groups if start(g).get('stage_index')==idx and start(g).get('role')==expected]
        if expected in {'quality','quality_verifier'}:
            found=[g for g in found if any(isinstance(e,dict) and e.get('kind')=='quality_result' for e in g.get('entries',[]))]
        if len(found)!=1 or type(found[0].get('fence')) is not int or found[0]['fence']>=bundle['fence']:
            raise ValueError('Не найдена зависимость второй правки')
        return found[0]
    original=stage(original_index,'regression_original'); old_source=start(original).get('source')
    old_revision=revisions.get(old_source.get('scene_revision_id')) if isinstance(old_source,dict) else None
    initial_id=intent.get('intent',{}).get('initial_source',{}).get('scene_revision_id')
    initial=revisions.get(initial_id)
    if not old_revision or not initial: raise ValueError('Не найдены исходные ревизии')
    verify(original,intent,old_revision,revision,accepted_revision,history,revisions)
    editor_index=original_index-2
    verifier=stage(editor_index-1,'quality_verifier'); quality=stage(editor_index-2,'quality')
    style=stage(editor_index-3,'style_reviewer'); continuity=stage(editor_index-4,'continuity_reviewer')
    extractor=stage(editor_index-5,'extractor')
    transitions=[g for g in groups if g['fence']<original['fence'] and any(isinstance(e,dict) and e.get('kind')=='transition'
        and isinstance(e.get('data'),dict) and e['data'].get('after_revision_id')==old_revision.id for e in g.get('entries',[]))]
    if len(transitions)!=1: raise ValueError('Не найден переход к исходнику второй правки')
    regression=transitions[0]
    records=[e for e in regression['entries'] if e.get('kind')=='regression']
    if len(records)!=1: raise ValueError('Не найдено первое сравнение')
    editor_id=records[0].get('data',{}).get('editor_id')
    editors=[g for g in groups if any(isinstance(e,dict) and e.get('id')==editor_id and e.get('kind')=='edit_candidate' for e in g.get('entries',[]))]
    if len(editors)!=1: raise ValueError('Не найдена первая правка')
    first={'intent':intent,'revision':old_revision,'verifier':verifier,'quality':quality,'style':style,
           'continuity':continuity,'extractor':extractor,'regression':regression,'editor':editors[0],
           'original_revision':initial,'accepted_revision':accepted_revision}
    prior={'regression':stage(editor_index+1,'regression_previous'),
           'previous':{'editor':stage(editor_index,'editor'),'previous':first}}
    if role=='extractor': return verify_extractor_after_second_edit(bundle,revision,original,prior)
    previous=stage(original_index+2,'extractor')
    if role=='continuity_reviewer': return verify_continuity_after_second_edit(bundle,revision,previous,original,prior)
    from .portable_second_review import verify as verify_reviews
    continuity=stage(original_index+3,'continuity_reviewer')
    if role=='style_reviewer': stages=[bundle]
    elif role=='quality': stages=[stage(original_index+4,'style_reviewer'),bundle]
    else: stages=[stage(original_index+4,'style_reviewer'),stage(original_index+5,'quality'),bundle]
    return verify_reviews(continuity,stages,revision,previous,original,prior,reports)
