"""Inert, bounded evidence for the revisions used by edit comparisons.

This evidence never authorizes a model call or a manuscript update. The caller
must independently hold the source fence before turning it into live authority.
"""
from . import literature

METHOD='editor-ancestry-v1'
MAX_REVISIONS=2048
MAX_BASELINE_BYTES=1024*1024


def capture(db,project_id,scene_id,head_id):
    scene=db.get(literature.Scene,scene_id)
    if not scene or scene.project_id!=project_id:
        raise ValueError('Сцена истории принадлежит другому проекту')
    items=[]; seen=set(); current=head_id
    while True:
        if not isinstance(current,str) or not current or current in seen or len(items)>=MAX_REVISIONS:
            raise ValueError('Повреждена или слишком длинная история редакции')
        rev=db.get(literature.Revision,current)
        if (not rev or rev.scene_id!=scene_id or not isinstance(rev.text,str)
            or rev.sha256!=literature.digest(rev.text)):
            raise ValueError('Ревизия истории не подтверждена')
        if items and not rev.text.strip():
            break
        seen.add(current)
        items.append({'id':rev.id,'parent_id':rev.parent_id,'source':rev.source,'sha256':rev.sha256})
        if rev.source not in {'ai','reviewed_edit'} or not rev.parent_id:
            break
        current=rev.parent_id
    if not items or not db.get(literature.Revision,head_id).text.strip():
        raise ValueError('Для сравнения нужен непустой текст')
    baseline=db.get(literature.Revision,items[-1]['id'])
    if len(baseline.text.encode('utf-8'))>MAX_BASELINE_BYTES:
        raise ValueError('Исходная ревизия слишком велика для доказательства сравнения')
    return {'method':METHOD,'project_id':project_id,'scene_id':scene_id,
            'head_id':head_id,'baseline_id':items[-1]['id'],'baseline_text':baseline.text,'revisions':items}


def verify_archive(value,revisions):
    """Rebuild the same ordered chain against archived immutable revisions."""
    if (not isinstance(value,dict) or set(value) not in ({'method','project_id','scene_id','head_id','baseline_id','revisions'},
                                                       {'method','project_id','scene_id','head_id','baseline_id','baseline_text','revisions'})
        or value.get('method')!=METHOD or not isinstance(revisions,dict)
        or any(not isinstance(value.get(key),str) or not value[key] for key in ('project_id','scene_id','head_id','baseline_id'))
        or not isinstance(value.get('revisions'),list) or not 1<=len(value['revisions'])<=MAX_REVISIONS):
        raise ValueError('Повреждена история сравнения')
    seen=set(); expected=value['head_id']; scene_id=value['scene_id']
    for index,item in enumerate(value['revisions']):
        if (not isinstance(item,dict) or set(item)!={'id','parent_id','source','sha256'}
            or item.get('id')!=expected or expected in seen):
            raise ValueError('Нарушена последовательность ревизий сравнения')
        rev=revisions.get(expected)
        if (not rev or rev.scene_id!=scene_id or not isinstance(rev.text,str) or not rev.text.strip()
            or rev.sha256!=literature.digest(rev.text)
            or any(getattr(rev,key)!=item[key] for key in ('id','parent_id','source','sha256'))):
            raise ValueError('Ревизия сравнения не совпадает с архивом')
        seen.add(expected)
        if index+1<len(value['revisions']):
            if rev.source not in {'ai','reviewed_edit'} or not rev.parent_id:
                raise ValueError('Лишняя ревизия истории')
            expected=rev.parent_id
        elif rev.source in {'ai','reviewed_edit'} and rev.parent_id:
            parent=revisions.get(rev.parent_id)
            if (not parent or parent.scene_id!=scene_id or parent.sha256!=literature.digest(parent.text)
                or parent.text.strip()):
                raise ValueError('История сравнения обрезана до исходной ревизии')
    if value['baseline_id']!=value['revisions'][-1]['id']:
        raise ValueError('Исходная ревизия сравнения не совпадает')
    if 'baseline_text' in value:
        baseline=revisions.get(value['baseline_id'])
        if (not isinstance(value['baseline_text'],str) or len(value['baseline_text'].encode('utf-8'))>MAX_BASELINE_BYTES
            or not baseline or value['baseline_text']!=baseline.text):
            raise ValueError('Исходный текст сравнения не совпадает с архивом')
    return True
