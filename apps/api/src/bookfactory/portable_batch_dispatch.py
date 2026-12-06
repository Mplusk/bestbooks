"""Validate dispatch evidence as inert history; this never grants disclosure."""

import copy
from types import SimpleNamespace

from . import archive_evidence, batch_disclosure, literature, scene_disclosure

METHOD = 'batch-dispatch-history-v1'


def capture(task, wires, release=None):
    value = {'method': METHOD, 'task': {k: copy.deepcopy(getattr(task, k)) for k in
             ('id', 'project_id', 'intent_id', 'status', 'ordinal', 'fence', 'lease', 'error')},
             'wires': [{k: copy.deepcopy(getattr(row, k)) for k in
                       ('id', 'project_id', 'task_id', 'ordinal', 'fence', 'kind', 'data', 'data_sha256')}
                       for row in wires],
             'release': None if release is None else {k:copy.deepcopy(getattr(release,k)) for k in
                         ('id','project_id','task_id','fence','attestation','created_at')}}
    return {'value': value, 'sha256': literature.manifest_hash(value)}


def verify(bundle, intent, results):
    """Replay exact inputs and receipts; the caller must verify the intent separately."""
    if not isinstance(bundle, dict) or set(bundle) != {'value', 'sha256'}:
        raise ValueError('Повреждена история отправок')
    value = bundle['value']
    if (not isinstance(value, dict) or set(value) != {'method', 'task', 'wires', 'release'}
        or value['method'] != METHOD or bundle['sha256'] != literature.manifest_hash(value)):
        raise ValueError('Повреждён снимок отправок')
    archive_evidence.check_sensitive(value)
    task, wires = value['task'], value['wires']
    fields = {'id', 'project_id', 'intent_id', 'status', 'ordinal', 'fence', 'lease', 'error'}
    if (not isinstance(task, dict) or set(task) != fields
        or not isinstance(task['id'], str) or not task['id']
        or task['project_id'] != intent['project_id'] or task['intent_id'] != intent['id']
        or task['status'] not in {'queued', 'running', 'unknown_remote_outcome', 'paused_stale', 'paused_review', 'checked'}
        or task['ordinal'] not in (1, 2) or type(task['fence']) is not int or task['fence'] < 0
        or type(task['lease']) is not int or task['lease'] < 0
        or task['error'] is not None and not isinstance(task['error'], str)):
        raise ValueError('Повреждено состояние отправки')
    release = value['release']
    if release is not None and (not isinstance(release,dict)
        or set(release) != {'id','project_id','task_id','fence','attestation','created_at'}
        or not isinstance(release['id'],str) or not release['id']
        or release['project_id'] != task['project_id'] or release['task_id'] != task['id']
        or release['fence'] != task['fence'] or task['status'] != 'unknown_remote_outcome'
        or not isinstance(release['attestation'],str) or not 30 <= len(release['attestation']) <= 2000
        or type(release['created_at']) is not int or release['created_at'] < 0):
        raise ValueError('Повреждено свидетельство остановки исполнителя')
    if not isinstance(wires, list) or len(wires) > 4:
        raise ValueError('Повреждён перечень отправок')
    identity = SimpleNamespace(id=intent['id'], snapshot=intent['snapshot'], snapshot_sha256=intent['snapshot_sha256'])
    by_key, ids = {}, set()
    for row in wires:
        if (not isinstance(row, dict) or set(row) != {'id','project_id','task_id','ordinal','fence','kind','data','data_sha256'}
            or not isinstance(row['id'], str) or not row['id'] or row['id'] in ids
            or row['project_id'] != task['project_id'] or row['task_id'] != task['id']
            or row['ordinal'] not in (1, 2) or type(row['fence']) is not int or row['fence'] < 1
            or row['kind'] not in ('dispatch', 'receipt') or not isinstance(row['data'], dict)
            or row['data_sha256'] != literature.manifest_hash(row['data'])):
            raise ValueError('Повреждена запись отправки')
        key = (row['ordinal'], row['kind'])
        if key in by_key: raise ValueError('Повторяется запись отправки')
        ids.add(row['id']); by_key[key] = row
    result_by_ordinal = {row['ordinal']: row for row in results}
    if len(result_by_ordinal) != len(results): raise ValueError('Повторяются результаты')
    for ordinal in (1, 2):
        dispatch = by_key.get((ordinal, 'dispatch')); receipt = by_key.get((ordinal, 'receipt'))
        result = result_by_ordinal.get(ordinal)
        if receipt and not dispatch or result and not receipt: raise ValueError('Нет доказательства отправки и ответа')
        if dispatch:
            expected, _ = batch_disclosure.dispatch_input(identity, ordinal, dispatch['fence'])
            if dispatch['data'] != expected: raise ValueError('Параметры отправки изменены')
        if receipt:
            data = receipt['data']
            if (receipt['fence'] != dispatch['fence'] or set(data) != {'dispatch_id','dispatch_sha256','raw_response','result'}
                or data['dispatch_id'] != dispatch['id'] or data['dispatch_sha256'] != dispatch['data_sha256']
                or not isinstance(data['raw_response'], str) or not isinstance(data['result'], dict)):
                raise ValueError('Ответ не связан с отправкой')
            if result:
                try: parsed = scene_disclosure.Review.model_validate_json(data['raw_response']).model_dump()
                except Exception as exc: raise ValueError('Некорректный ответ модели') from exc
                if data['result'] != result['result'] or parsed != result['result'].get('output'):
                    raise ValueError('Результат отличается от ответа модели')
    if by_key.get((2, 'dispatch')) and not result_by_ordinal.get(1):
        raise ValueError('Вторая отправка не имеет первого результата')
    first, second = by_key.get((1, 'dispatch')), by_key.get((2, 'dispatch'))
    if second and (not first or second['fence'] <= first['fence']):
        raise ValueError('Нарушена последовательность отправок')
    if any(row['ordinal'] > task['ordinal'] or row['fence'] > task['fence'] for row in wires):
        raise ValueError('Отправка находится за пределами состояния задачи')
    current = by_key.get((task['ordinal'], 'dispatch'))
    if task['status'] == 'running' and (not current or current['fence'] != task['fence']
                                        or (task['ordinal'], 'receipt') in by_key):
        raise ValueError('Нарушено состояние выполняющейся отправки')
    if task['status'] == 'checked' and (task['ordinal'] != 2 or not second
                                        or second['fence'] != task['fence']
                                        or set(result_by_ordinal) != {1, 2} or len(by_key) != 4):
        raise ValueError('Проверка не завершена')
    return {'status': 'historical_unverified', 'can_disclose': False}
