"""Portable writer-dispatch history. It never authorizes a live dispatch."""
import copy
from . import archive_evidence, literature

METHOD='batch-writer-history-v1'


def capture(run, fences, releases):
    value={'method':METHOD,'project_id':run.project_id,'run_id':run.id,'run_status':run.status,
           'run_fence':run.fence,
           'fences':[{k:copy.deepcopy(getattr(row,k)) for k in ('id','project_id','run_id','fence','status')}
                     for row in fences],
           'releases':[{k:copy.deepcopy(getattr(row,k)) for k in ('id','fence_id','attestation')}
                       for row in releases]}
    bundle={'value':value,'sha256':literature.manifest_hash(value)}
    verify(bundle,run.project_id,run.id,run.status)
    return bundle


def verify(bundle,project_id,run_id,run_status):
    if not isinstance(bundle,dict) or set(bundle)!={'value','sha256'} or not isinstance(bundle['value'],dict):
        raise ValueError('Повреждена история отправок писателя')
    value=bundle['value']
    if (set(value)!={'method','project_id','run_id','run_status','run_fence','fences','releases'}
        or value['method']!=METHOD or value['project_id']!=project_id or value['run_id']!=run_id
        or value['run_status']!=run_status or type(value['run_fence']) is not int or value['run_fence']<1
        or value['run_status'] in {'running','queued','pause_requested','cancel_requested','waiting_retry'}
        or literature.manifest_hash(value)!=bundle['sha256']):
        raise ValueError('История отправки не относится к сохранённому запуску')
    archive_evidence.check_sensitive(value)
    fences,releases=value['fences'],value['releases']
    if not isinstance(fences,list) or not fences or len(fences)>100 or not isinstance(releases,list) or len(releases)>len(fences):
        raise ValueError('Повреждён перечень отправок писателя')
    ids=set(); numbers=set()
    for row in fences:
        if (not isinstance(row,dict) or set(row)!={'id','project_id','run_id','fence','status'}
            or not isinstance(row['id'],str) or not row['id'] or row['id'] in ids
            or row['project_id']!=project_id or row['run_id']!=run_id
            or type(row['fence']) is not int or not 1<=row['fence']<=value['run_fence']
            or row['fence'] in numbers or row['status'] not in {'running','unknown_remote_outcome','completed'}):
            raise ValueError('Повреждён маркер отправки')
        ids.add(row['id']); numbers.add(row['fence'])
    released=set(); release_ids=set()
    for row in releases:
        if (not isinstance(row,dict) or set(row)!={'id','fence_id','attestation'}
            or not isinstance(row['id'],str) or not row['id'] or row['id'] in release_ids
            or row['fence_id'] not in ids or row['fence_id'] in released
            or not isinstance(row['attestation'],str) or not 30<=len(row['attestation'].strip())<=2000):
            raise ValueError('Повреждено подтверждение остановки')
        released.add(row['fence_id']); release_ids.add(row['id'])
    for row in fences:
        if row['status']=='completed' and row['id'] in released:
            raise ValueError('Подтверждение относится к завершённому вызову')
        if row['status']!='completed' and (value['run_status']!='unknown_remote_outcome' or row['id'] not in released):
            raise ValueError('Не подтверждена остановка неизвестного вызова')
    return {'status':'historical_unverified','can_disclose':False}
