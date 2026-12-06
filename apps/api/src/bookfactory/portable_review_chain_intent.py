"""Versioned inert history for a dependent review-stage intention."""
import copy
from . import archive_evidence, literature, review_reuse_chain
from .jobs import Run


def build(db,row):
    run = db.get(Run,row.run_id)
    if not run or not review_reuse_chain.valid(db,run):
        raise ValueError('Не подтверждено намерение цепочки проверки')
    value = {'format':'review-reuse-chain-intent-history-v1','id':row.id,'project_id':row.project_id,
             'run_id':row.run_id,'parent_intent_id':row.parent_intent_id,'plan_id':row.plan_id,
             'stage_index':row.stage_index,'intent':copy.deepcopy(row.intent),'intent_hash':row.intent_hash,
             'source':copy.deepcopy(run.source),'routing':copy.deepcopy(run.routing),
             'run_status':run.status,'run_error':run.error}
    verify(value)
    return value


def verify(value, project_id=None, revision=None):
    fields = {'format','id','project_id','run_id','parent_intent_id','plan_id','stage_index','intent','intent_hash',
              'source','routing','run_status','run_error'}
    if not isinstance(value,dict) or set(value) != fields or value.get('format') != 'review-reuse-chain-intent-history-v1':
        raise ValueError('Повреждена история намерения цепочки')
    archive_evidence.check_sensitive(value)
    i, source, routing = value['intent'], value['source'], value['routing']
    if not all(isinstance(x,dict) for x in (i,source,routing)):
        raise ValueError('Повреждён снимок цепочки')
    intent_fields = {'method','project_id','run_id','origin_run_id','stage_index','parent_intent_id','parent_intent_hash',
                     'plan_id','plan_hash','checkpoint_id','checkpoint_hash','source_hash','routing_hash'}
    if (set(i) != intent_fields or i.get('method') != 'review-reuse-chain-intent-v1'
        or i.get('project_id') != value['project_id'] or i.get('run_id') != value['run_id']
        or i.get('parent_intent_id') != value['parent_intent_id'] or i.get('plan_id') != value['plan_id']
        or value['stage_index'] != 2 or i.get('stage_index') != 2
        or i.get('source_hash') != literature.manifest_hash(source)
        or i.get('routing_hash') != literature.manifest_hash(routing)
        or source.get('project_id') != value['project_id'] or source.get('branch_id') is not None
        or not isinstance(routing.get('review_reuse'),dict) or routing['review_reuse'].get('target_stage') != 2
        or literature.manifest_hash(i) != value['intent_hash']
        or (project_id is not None and value['project_id'] != project_id)
        or any(not isinstance(value[k],str) or not value[k] for k in ('id','project_id','run_id','parent_intent_id','plan_id'))
        or any(not isinstance(i.get(k),str) or not i[k] for k in ('origin_run_id','checkpoint_id'))
        or any(not isinstance(i.get(k),str) or len(i[k]) != 64 or any(c not in '0123456789abcdef' for c in i[k])
               for k in ('parent_intent_hash','plan_hash','checkpoint_hash','source_hash','routing_hash'))
        or not isinstance(value['run_status'],str) or (value['run_error'] is not None and not isinstance(value['run_error'],str))):
        raise ValueError('История намерения не соответствует цепочке')
    if revision is not None and (revision.id != source.get('scene_revision_id') or revision.scene_id != source.get('scene_id')
                                 or revision.text != source.get('text') or revision.sha256 != literature.digest(revision.text)):
        raise ValueError('История цепочки не соответствует ревизии')
    return True
