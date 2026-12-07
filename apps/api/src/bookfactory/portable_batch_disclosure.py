"""Inert historical batch disclosure evidence, never a dispatch permit."""

import copy

from . import archive_evidence, batch_disclosure, literature, scene_disclosure

METHOD = 'batch-disclosure-history-v1'


def capture(intent, results, task=None, wires=None, release=None, writer_history=None):
    value = {'method':METHOD,'id':intent.id,'project_id':intent.project_id,'run_id':intent.run_id,
             'source_run_id':intent.source_run_id,'snapshot':copy.deepcopy(intent.snapshot),
             'snapshot_sha256':intent.snapshot_sha256,
             'results':[{k:copy.deepcopy(getattr(row,k)) for k in
                         ('id','project_id','intent_id','ordinal','result','result_sha256')} for row in results]}
    if task is not None:
        from .portable_batch_dispatch import capture as capture_dispatch
        value['dispatch_history'] = capture_dispatch(task,wires or [],release)
    if writer_history is not None:
        value['writer_history']=copy.deepcopy(writer_history)
    return {'value':value,'sha256':literature.manifest_hash(value)}


def verify(bundle, project_id, revisions):
    if not isinstance(bundle,dict) or set(bundle) != {'value','sha256'} or not isinstance(bundle['value'],dict):
        raise ValueError('Повреждена история раскрытия пакетного черновика')
    value = bundle['value']
    required={'method','id','project_id','run_id','source_run_id','snapshot','snapshot_sha256','results'}
    if (not required<=set(value) or set(value)-required-{'dispatch_history','writer_history'}
        or value['method'] != METHOD or value['project_id'] != project_id
        or any(not isinstance(value[k],str) or not value[k] for k in ('id','run_id','source_run_id'))
        or literature.manifest_hash(value) != bundle['sha256']
        or literature.manifest_hash(value['snapshot']) != value['snapshot_sha256']):
        raise ValueError('Повреждён снимок раскрытия')
    archive_evidence.check_sensitive(value)
    snapshot=value['snapshot']; batch_disclosure.verify_snapshot(snapshot)
    pin=snapshot['previous_pin']; previous=revisions.get(pin['revision_id'])
    target_source=snapshot['target_source']; target=revisions.get(target_source['scene_revision_id'])
    if (snapshot['project_id'] != project_id or value['source_run_id'] != pin.get('run_id')
        or not previous or previous.scene_id != pin['scene_id'] or previous.text != snapshot['previous_text']
        or not target or target.scene_id != target_source['scene_id'] or target.text != target_source.get('text')
        or previous.sha256 != literature.digest(previous.text) or target.sha256 != literature.digest(target.text)):
        raise ValueError('Ревизии раскрытия изменились')
    rows=value['results']
    if not isinstance(rows,list) or len(rows)>2:
        raise ValueError('Повреждена история ответов')
    ordered=sorted(rows,key=lambda row:row.get('ordinal',0) if isinstance(row,dict) else 0)
    if [row.get('ordinal') for row in ordered if isinstance(row,dict)] != list(range(1,len(rows)+1)):
        raise ValueError('Нарушен порядок ответов')
    if len({row.get('id') for row in ordered if isinstance(row,dict)}) != len(ordered):
        raise ValueError('Повторяется идентификатор ответа')
    author=next(step for step in snapshot['previous_steps'] if isinstance(step,dict)
                and step.get('role')=='writer' and step.get('status')=='succeeded'
                and step.get('result_revision_id')==pin['revision_id'] and step.get('output')==previous.text)
    for row in ordered:
        if (set(row) != {'id','project_id','intent_id','ordinal','result','result_sha256'}
            or row['project_id'] != project_id or row['intent_id'] != value['id']
            or not isinstance(row['id'],str) or not row['id']
            or row['result_sha256'] != literature.manifest_hash(row['result'])):
            raise ValueError('Повреждён ответ раскрытия')
        scene_disclosure.validate_result(snapshot,snapshot['bindings'][row['ordinal']-1],row['result'])
        if not literature.distinct_scene_reviewers(author,row['result']):
            raise ValueError('Ответ получен от модели автора')
    if len(ordered)==2:
        first=scene_disclosure.validate_result(snapshot,snapshot['bindings'][0],ordered[0]['result'])
        if first.status != 'PASS' or any(section.status != 'PASS' for section in first.sections):
            raise ValueError('Второй ответ не мог следовать за отрицательным первым')
        if not literature.distinct_scene_reviewers(ordered[0]['result'],ordered[1]['result']):
            raise ValueError('Не подтверждена независимость ответов')
    if 'dispatch_history' in value:
        from .portable_batch_dispatch import verify as verify_dispatch
        verify_dispatch(value['dispatch_history'],value,ordered)
    if 'writer_history' in value:
        from .portable_batch_writer import verify as verify_writer
        history=value['writer_history']
        status=history.get('value',{}).get('run_status') if isinstance(history,dict) and isinstance(history.get('value'),dict) else None
        if 'dispatch_history' not in value or len(ordered)!=2:
            raise ValueError('Нет двух проверок перед отправкой писателю')
        verify_writer(history,project_id,value['run_id'],status)
    return {'status':'historical_unverified','can_disclose':False}
