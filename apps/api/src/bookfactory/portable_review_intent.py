"""Inert historical evidence of a requested review reuse; never executable."""
import copy
from . import archive_evidence, literature, review_reuse
from .jobs import Run


def build(db, row):
    run = db.get(Run,row.run_id)
    if not run or not review_reuse.valid_intent(db,run):
        raise ValueError('Не подтверждено намерение повторной проверки')
    value = {'format':'review-reuse-intent-history-v1','id':row.id,'project_id':row.project_id,
             'run_id':row.run_id,'origin_run_id':row.origin_run_id,'plan_id':row.plan_id,
             'stage_index':row.stage_index,'intent':copy.deepcopy(row.intent),'intent_hash':row.intent_hash,
             'source':copy.deepcopy(run.source),'routing':copy.deepcopy(run.routing),
             'run_status':run.status,'run_error':run.error}
    verify(value)
    return value


def verify(value, project_id=None, revision=None):
    fields={'format','id','project_id','run_id','origin_run_id','plan_id','stage_index','intent','intent_hash',
            'source','routing','run_status','run_error'}
    if not isinstance(value,dict) or set(value)!=fields or value.get('format')!='review-reuse-intent-history-v1':
        raise ValueError('Повреждена история намерения повторной проверки')
    archive_evidence.check_sensitive(value)
    i,source,routing=value['intent'],value['source'],value['routing']
    if not isinstance(i,dict) or not isinstance(source,dict) or not isinstance(routing,dict):
        raise ValueError('Повреждён снимок намерения')
    marker={'origin_run_id':value['origin_run_id'],'plan_id':value['plan_id'],'stage_index':value['stage_index']}
    if i.get('target_stage') == 2:
        marker['target_stage'] = 2
    expected={'method':'review-reuse-intent-v1','project_id':value['project_id'],'run_id':value['run_id'],
              **marker,'body_hash':i.get('body_hash'),'key_sha256':i.get('key_sha256'),
              'source_hash':literature.manifest_hash(source),'routing_hash':literature.manifest_hash(routing)}
    if (i != expected or literature.manifest_hash(i) != value['intent_hash'] or routing.get('review_reuse') != marker
        or (project_id is not None and value['project_id'] != project_id)
        or value['run_id'] == value['origin_run_id'] or type(value['stage_index']) is not int or value['stage_index'] != 1
        or any(not isinstance(value[k],str) or not value[k] for k in ('id','project_id','run_id','origin_run_id','plan_id'))
        or any(not isinstance(i.get(k),str) or len(i[k]) != 64 or any(c not in '0123456789abcdef' for c in i[k])
               for k in ('body_hash','key_sha256','source_hash','routing_hash'))
        or not isinstance(value['run_status'],str) or (value['run_error'] is not None and not isinstance(value['run_error'],str))):
        raise ValueError('История намерения не соответствует запуску')
    if revision is not None and (revision.id != source.get('scene_revision_id') or revision.scene_id != source.get('scene_id')
                                 or revision.text != source.get('text') or revision.sha256 != literature.digest(revision.text)):
        raise ValueError('История намерения не соответствует ревизии')
    return True
