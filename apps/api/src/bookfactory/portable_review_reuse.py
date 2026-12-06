"""Inert review reuse evidence; restored data never authorizes reuse."""
import copy
from sqlalchemy import select
from . import archive_evidence, literature, portable_stage_checkpoint, review_reuse, stage_checkpoints
from .jobs import Run


def build(db, row):
    run = db.get(Run, row.run_id)
    if not run or run.project_id != row.project_id or not isinstance(run.steps, list):
        raise ValueError('Не найден исходный запуск повторной проверки')
    matches = [i for i, step in enumerate(run.steps) if isinstance(step,dict) and step.get('reuse_decision_id') == row.id]
    if len(matches) != 1:
        raise ValueError('Не найден результат повторной проверки')
    index = matches[0]; record = run.steps[index]; role = record.get('role')
    if not review_reuse.valid_materialized(db, run, role, record):
        raise ValueError('Повторная проверка не подтверждена')
    plan = db.get(stage_checkpoints.StageAttemptPlan, record.get('origin_plan_id'))
    old = db.get(Run, record.get('origin_run_id'))
    cp = db.get(stage_checkpoints.StageCheckpoint, record.get('origin_checkpoint_id'))
    if not plan or not old or not cp:
        raise ValueError('Не найдена история исходной проверки')
    dispatch = db.scalar(select(stage_checkpoints.StageAttemptDispatch).where(
        stage_checkpoints.StageAttemptDispatch.run_id == old.id, stage_checkpoints.StageAttemptDispatch.fence == plan.fence))
    old_v = db.get(literature.Validation, (cp.commitment or {}).get('validation_id'))
    new_v = db.get(literature.Validation, record.get('validation_id'))
    if not dispatch or not old_v or not new_v:
        raise ValueError('Не найдены исходный или восстановленный отчёт')
    validation = {'id':new_v.id, 'project_id':new_v.project_id, 'scene_id':new_v.scene_id,
                  'revision_id':new_v.revision_id, 'status':new_v.status,
                  'coverage':copy.deepcopy(new_v.coverage), 'issues':copy.deepcopy(new_v.issues)}
    bundle = {'format':'review-reuse-history-v1', 'id':row.id, 'project_id':run.project_id,
              'scene_id':run.scene_id, 'run_id':run.id, 'source':copy.deepcopy(run.source),
              'routing':copy.deepcopy(run.routing), 'predecessors':copy.deepcopy(run.steps[:index]),
              'record':copy.deepcopy(record), 'decision':copy.deepcopy(row.decision),
              'decision_hash':row.decision_hash, 'validation':validation,
              'origin':portable_stage_checkpoint.build_attempt(old,plan,dispatch,cp,old_v)}
    if role == 'style_reviewer':
        prior = next((step for step in run.steps[:index] if isinstance(step,dict)
                      and step.get('role') == 'continuity_reviewer' and step.get('status') == 'reused'),None)
        previous_row = db.get(stage_checkpoints.StageReuseDecision,prior.get('reuse_decision_id')) if prior else None
        if not previous_row:
            raise ValueError('Не найдено происхождение предыдущей проверки')
        bundle['format'] = 'review-reuse-history-v2'
        bundle['prior_reuse'] = build(db,previous_row)
    verify(bundle)
    return bundle


def verify(bundle, project_id=None, revision=None):
    fields = {'format','id','project_id','scene_id','run_id','source','routing','predecessors',
              'record','decision','decision_hash','validation','origin'}
    if isinstance(bundle,dict) and bundle.get('format') == 'review-reuse-history-v2':
        return _verify_style(bundle,project_id,revision)
    if not isinstance(bundle,dict) or set(bundle) != fields or bundle.get('format') != 'review-reuse-history-v1':
        raise ValueError('Повреждена история повторной проверки')
    archive_evidence.check_sensitive(bundle)
    source,routing,prefix,record,d,v,origin = (bundle[k] for k in ('source','routing','predecessors','record','decision','validation','origin'))
    if (not all(isinstance(x,dict) for x in (source,routing,record,d,v,origin)) or not isinstance(prefix,list)
        or (project_id is not None and bundle['project_id'] != project_id)):
        raise ValueError('Некорректный снимок повторной проверки')
    portable_stage_checkpoint.verify_attempt(origin, project_id, revision)
    completed = origin.get('completed')
    if not isinstance(completed,dict):
        raise ValueError('Нет завершённой исходной проверки')
    p = origin['plan']; original = completed['record']; old_v = completed['validation']
    marker = {'origin_run_id':origin['run_id'],'plan_id':origin['plan_id'],'stage_index':p['stage_index']}
    if isinstance(routing.get('review_reuse'),dict) and routing['review_reuse'].get('target_stage') == 2:
        marker['target_stage'] = 2
    if (source != p.get('source_snapshot') or {k:x for k,x in routing.items() if k != 'review_reuse'} != p.get('routing_snapshot')
        or routing.get('review_reuse') != marker or bundle['scene_id'] != origin['scene_id']
        or bundle['project_id'] != origin['project_id'] or bundle['run_id'] == origin['run_id']
        or len(prefix) != 1 or len(p.get('predecessor_snapshot',[])) != 1):
        raise ValueError('Изменился исходный контекст повторной проверки')
    extracted, copied = p['predecessor_snapshot'][0], prefix[0]
    if not isinstance(extracted,dict) or not isinstance(copied,dict):
        raise ValueError('Повреждено происхождение извлечения')
    normalized = {k:x for k,x in copied.items() if k not in {'origin_run_id','reused_for_manifest_hash'}}
    normalized['status'] = 'succeeded'
    if (extracted.get('role') != 'extractor' or extracted.get('status') != 'succeeded'
        or copied.get('role') != 'extractor' or copied.get('status') != 'reused'
        or copied.get('origin_run_id') != origin['run_id'] or normalized != extracted
        or copied.get('reused_for_manifest_hash') != literature.manifest_hash(source)):
        raise ValueError('Извлечение не соответствует исходному запуску')
    expected_record = {**copy.deepcopy(original), 'status':'reused', 'validation_id':v.get('id'),
        'origin_run_id':origin['run_id'], 'origin_plan_id':origin['plan_id'],
        'origin_checkpoint_id':completed['checkpoint_id'], 'origin_record_hash':completed['checkpoint']['record_hash'],
        'reuse_decision_id':bundle['id'], 'reuse_fence':d.get('fence')}
    expected_decision = {'method':'review-reuse-v1', 'project_id':bundle['project_id'], 'run_id':bundle['run_id'],
        'stage_index':p['stage_index'], 'role':p['role'], 'fence':d.get('fence'),
        'origin_run_id':origin['run_id'], 'origin_plan_id':origin['plan_id'],
        'origin_checkpoint_id':completed['checkpoint_id'], 'origin_record_hash':completed['checkpoint']['record_hash'],
        'source_hash':literature.manifest_hash(source), 'routing_hash':literature.manifest_hash(routing),
        'predecessor_hashes':[literature.manifest_hash(x) for x in prefix],
        'record_hash':literature.manifest_hash(record), 'validation_id':v.get('id')}
    if (type(d.get('fence')) is not int or d['fence'] < 0 or d != expected_decision
        or literature.manifest_hash(d) != bundle['decision_hash'] or record != expected_record
        or v.get('project_id') != bundle['project_id'] or v.get('scene_id') != bundle['scene_id']
        or v.get('revision_id') != p.get('revision_id') or v.get('id') == old_v.get('id')
        or v.get('status') != old_v.get('status') or v.get('coverage') != old_v.get('coverage') or v.get('issues') != old_v.get('issues')):
        raise ValueError('Повторный результат или отчёт не соответствуют исходному')
    return True


def _verify_style(bundle, project_id=None, revision=None):
    fields = {'format','id','project_id','scene_id','run_id','source','routing','predecessors',
              'record','decision','decision_hash','validation','origin','prior_reuse'}
    if set(bundle) != fields:
        raise ValueError('Повреждена история повторной проверки стиля')
    archive_evidence.check_sensitive(bundle)
    source,routing,prefix,record,d,v,origin,prior = (bundle[k] for k in (
        'source','routing','predecessors','record','decision','validation','origin','prior_reuse'))
    if not all(isinstance(x,dict) for x in (source,routing,record,d,v,origin,prior)) or not isinstance(prefix,list):
        raise ValueError('Повреждён снимок повторной проверки стиля')
    if prior.get('format') != 'review-reuse-history-v1':
        raise ValueError('Предыдущий этап должен быть проверкой связности')
    verify(prior,project_id,revision)
    portable_stage_checkpoint.verify_attempt(origin,project_id,revision)
    completed = origin.get('completed')
    if not isinstance(completed,dict):
        raise ValueError('Не найден исходный результат стиля')
    p, original, old_v = origin['plan'], completed['record'], completed['validation']
    predecessor = p.get('predecessor_snapshot')
    if (p.get('role') != 'style_reviewer' or p.get('stage_index') != 2
        or not isinstance(predecessor,list) or len(predecessor) != 2 or len(prefix) != 2
        or prior.get('format') != 'review-reuse-history-v1' or prior.get('run_id') != bundle['run_id']
        or prior.get('project_id') != bundle['project_id'] or prior.get('scene_id') != bundle['scene_id']
        or prior.get('source') != source or prior.get('routing') != routing
        or prior['origin']['run_id'] != origin['run_id'] or origin['scene_id'] != bundle['scene_id']
        or source != p.get('source_snapshot')
        or {k:x for k,x in routing.items() if k != 'review_reuse'} != p.get('routing_snapshot')
        or prefix != [*prior['predecessors'],prior['record']]
        or predecessor[0] != prior['origin']['plan']['predecessor_snapshot'][0]
        or predecessor[1] != prior['origin']['completed']['record']):
        raise ValueError('Нарушена связь проверки стиля с предыдущими этапами')
    expected_record = {**copy.deepcopy(original), 'status':'reused', 'validation_id':v.get('id'),
        'origin_run_id':origin['run_id'], 'origin_plan_id':origin['plan_id'],
        'origin_checkpoint_id':completed['checkpoint_id'], 'origin_record_hash':completed['checkpoint']['record_hash'],
        'reuse_decision_id':bundle['id'], 'reuse_fence':d.get('fence')}
    expected_decision = {'method':'review-reuse-v1', 'project_id':bundle['project_id'], 'run_id':bundle['run_id'],
        'stage_index':2, 'role':'style_reviewer', 'fence':d.get('fence'),
        'origin_run_id':origin['run_id'], 'origin_plan_id':origin['plan_id'],
        'origin_checkpoint_id':completed['checkpoint_id'], 'origin_record_hash':completed['checkpoint']['record_hash'],
        'source_hash':literature.manifest_hash(source), 'routing_hash':literature.manifest_hash(routing),
        'predecessor_hashes':[literature.manifest_hash(x) for x in prefix],
        'record_hash':literature.manifest_hash(record), 'validation_id':v.get('id')}
    if (type(d.get('fence')) is not int or d['fence'] < 0 or d != expected_decision
        or literature.manifest_hash(d) != bundle['decision_hash'] or record != expected_record
        or v.get('project_id') != bundle['project_id'] or v.get('scene_id') != bundle['scene_id']
        or v.get('revision_id') != p.get('revision_id') or v.get('id') == old_v.get('id')
        or v.get('status') != old_v.get('status') or v.get('coverage') != old_v.get('coverage') or v.get('issues') != old_v.get('issues')):
        raise ValueError('Результат проверки стиля не соответствует исходному')
    return True
