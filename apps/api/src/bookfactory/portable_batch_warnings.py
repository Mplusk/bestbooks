"""Inert historical batch warnings. Never creates a campaign or a Run."""
import copy
from types import SimpleNamespace

from . import archive_evidence, batch_draft_guard, literature

METHOD = 'batch-warning-history-v1'
HISTORICAL_METHOD = 'batch-warning-history-v2'
PIPELINE_METHOD = 'batch-warning-history-v3'
HISTORICAL_PIPELINE_METHOD = 'batch-warning-history-v4'


def _verify_literary_check(run, revision_id):
    """Replay the saved independent LQE result against its exact source."""
    from . import lqe_independent
    steps = run.steps
    positions = [i for i, step in enumerate(steps) if step.get('role') == 'quality_verifier']
    if len(positions) != 1:
        raise ValueError('Не найдена единственная литературная проверка')
    index = positions[0]
    checker = steps[index]
    if (any(step.get('role') != 'final_validate' for step in steps[index + 1:])
        or checker.get('status') != 'succeeded' or checker.get('target_revision_id') != revision_id
        or checker.get('source_manifest_hash') != literature.manifest_hash(run.source)):
        raise ValueError('Литературная проверка относится к другой версии')
    scoped = SimpleNamespace(steps=steps[:index + 1], source=run.source, routing=run.routing)
    try:
        primary, first, second = lqe_independent.assess(scoped, checker)
        if (checker.get('verified_quality_hash') != literature.manifest_hash(primary)
            or checker.get('verification_quality') != second or first.get('blockers') or second.get('blockers')):
            raise ValueError('Не подтверждён литературный результат')
    except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError('Не подтверждена независимая литературная проверка') from exc


def capture(db, campaign):
    from . import jobs
    from .branches import BranchHead
    if campaign.status not in {'needs_audit', 'cancelled'}:
        raise ValueError('Незавершённая кампания не переносится')
    warnings, valid = batch_draft_guard.warning_snapshot(db, campaign)
    historical = campaign.status == 'cancelled' or not valid
    if campaign.status == 'needs_audit' and (campaign.job_id is not None or campaign.cursor != len(campaign.scene_ids)):
        raise ValueError('Незавершённая кампания не переносится')
    if historical:
        warnings = []
    entries = []
    for pin in campaign.config_snapshot['batch_pins']:
        run = db.get(jobs.Run, pin['run_id'])
        head = db.get(BranchHead, (campaign.branch_id, pin['scene_id']))
        report = db.get(literature.Validation, pin['report_id'])
        revision = db.get(literature.Revision, pin['revision_id'])
        if not run or not head or not report or not revision:
            raise ValueError('Не найдены исходные доказательства')
        frozen_head = {'branch_id': campaign.branch_id, 'scene_id': pin['scene_id'],
                       'draft_revision_id': pin['revision_id'], 'accepted_revision_id': pin['accepted_revision_id']}
        if historical:
            warnings.extend({'scene_id':pin['scene_id'],'revision_id':pin['revision_id'],
                             'run_id':pin['run_id'],'report_id':pin['report_id'],**w} for w in pin['soft_warnings'])
        entries.append({'pin': copy.deepcopy(pin),
            'head': frozen_head if historical else {'branch_id': head.branch_id, 'scene_id': head.scene_id,
                     'draft_revision_id': head.draft_revision_id, 'accepted_revision_id': head.accepted_revision_id},
            'run': {'id': run.id, 'project_id': run.project_id, 'scene_id': run.scene_id, 'kind': run.kind,
                    'status': run.status, 'error': run.error, 'source': copy.deepcopy(run.source),
                    'routing': copy.deepcopy(run.routing), 'steps': copy.deepcopy(run.steps)},
            'report': {'id': report.id, 'project_id': report.project_id, 'scene_id': report.scene_id,
                       'revision_id': report.revision_id, 'status': report.status,
                       'coverage': copy.deepcopy(report.coverage), 'issues': copy.deepcopy(report.issues)}})
    pipeline = any(isinstance(entry['run'].get('routing'), dict)
                   and entry['run']['routing'].get('scene_pipeline') for entry in entries)
    value = {'method': (HISTORICAL_PIPELINE_METHOD if historical else PIPELINE_METHOD) if pipeline
                       else (HISTORICAL_METHOD if historical else METHOD), 'campaign_id': campaign.id, 'project_id': campaign.project_id,
             'chapter_id': campaign.chapter_id, 'branch_id': campaign.branch_id,
             'scene_ids': copy.deepcopy(campaign.scene_ids), 'cursor': campaign.cursor,
             'status': campaign.status, 'entries': entries, 'warnings': warnings}
    if historical:
        pending = db.get(jobs.Run, campaign.job_id) if campaign.job_id else None
        if campaign.job_id and not pending:
            raise ValueError('Не найден незавершённый запуск')
        value['unfinished_run'] = ({k: copy.deepcopy(getattr(pending, k)) for k in
            ('id','project_id','scene_id','kind','status','error','stage','request_key','body_hash',
             'source','routing','steps','instructions','preview','retry_of','created_at','due','lease','fence')}
            if pending else None)
        if value['unfinished_run'] is not None:
            value['unfinished_run']['evidence_status'] = 'not_verified'
    archive_evidence.check_sensitive(value)
    return {'value': value, 'sha256': literature.manifest_hash(value)}


def verify(bundle, project_id, revisions, history=None):
    if not isinstance(bundle, dict) or set(bundle) != {'value', 'sha256'} or not isinstance(bundle['value'], dict):
        raise ValueError('Повреждена история предупреждений')
    v = bundle['value']
    if v.get('method') in (HISTORICAL_METHOD, HISTORICAL_PIPELINE_METHOD):
        return _verify_historical(bundle, project_id, revisions, history)
    pipeline = v.get('method') == PIPELINE_METHOD
    if (set(v) != {'method','campaign_id','project_id','chapter_id','branch_id','scene_ids','cursor','status','entries','warnings'}
        or v['method'] not in (METHOD, PIPELINE_METHOD) or v['project_id'] != project_id or v['status'] != 'needs_audit'
        or any(not isinstance(v[k], str) or not v[k] for k in ('campaign_id','project_id','chapter_id','branch_id'))
        or not isinstance(v['scene_ids'], list) or not v['scene_ids']
        or any(not isinstance(s, str) or not s for s in v['scene_ids'])
        or len(set(v['scene_ids'])) != len(v['scene_ids'])
        or type(v['cursor']) is not int or v['cursor'] != len(v['scene_ids'])
        or not isinstance(v['entries'], list) or len(v['entries']) != v['cursor']
        or not isinstance(v['warnings'], list) or literature.manifest_hash(v) != bundle['sha256']):
        raise ValueError('История предупреждений не соответствует кампании')
    archive_evidence.check_sensitive(v)
    warnings = []
    from .review_triage import reviewer_issues_match
    from .campaigns import provider_steps_verified, uncertain_campaign_run
    from .qualification import independent_review_evidence
    from .lqe_independent import model_name
    for index, (scene_id, entry) in enumerate(zip(v['scene_ids'], v['entries'])):
        if not isinstance(entry, dict) or set(entry) != {'pin','head','run','report'}:
            raise ValueError('Неполная история предупреждения')
        pin, head, run, report = (entry[k] for k in ('pin','head','run','report'))
        if not all(isinstance(x, dict) for x in (pin,head,run,report)):
            raise ValueError('Неполные исходные данные')
        if pipeline and pin.get('method') != 'batch-draft-pin-v2':
            raise ValueError('Пакетный снимок не содержит литературные замечания')
        if pipeline:
            marker = run.get('routing', {}).get('batch_draft') if isinstance(run.get('routing'), dict) else None
            previous = [item['pin'] for item in v['entries'][:index] if isinstance(item, dict) and 'pin' in item]
            if (not isinstance(marker, dict) or set(marker) != {'campaign_id','cursor','pins','initial_revision_id'}
                or marker.get('campaign_id') != v['campaign_id'] or marker.get('cursor') != index
                or len(previous) != index or marker.get('pins') != previous
                or not isinstance(marker.get('initial_revision_id'), str)):
                raise ValueError('Запуск не связан с позицией пакетной кампании')
            initial = revisions.get(marker['initial_revision_id'])
            if not initial or initial.scene_id != scene_id or initial.text.strip():
                raise ValueError('Не найдена исходная пустая версия пакетного запуска')
        if (any(not isinstance(pin.get(k), str) or not pin[k] for k in ('scene_id','run_id','revision_id','report_id'))
            or not isinstance(run.get('steps'), list) or any(not isinstance(s,dict) or not isinstance(s.get('role'),str)
                                                            for s in run['steps'])
            or not isinstance(run.get('routing'), dict)
            or not isinstance(run['routing'].get('sequence'), list)
            or any(not isinstance(role,str) for role in run['routing']['sequence'])
            or not isinstance(run['routing'].get('bindings'),dict)
            or any(not isinstance(binding,dict) or (binding.get('resolved_model') is not None
                   and not isinstance(binding['resolved_model'],str)) for binding in run['routing']['bindings'].values())):
            raise ValueError('Некорректная структура исходной проверки')
        revision = revisions.get(pin.get('revision_id'))
        if not revision or pin.get('scene_id') != scene_id:
            raise ValueError('Не найдена ревизия предупреждения')
        source = run.get('source')
        if (not isinstance(source, dict) or source.get('project_id') != project_id
            or source.get('scene_id') != scene_id or source.get('scene_revision_id') != revision.id
            or source.get('text') != revision.text):
            raise ValueError('Исходный снимок не соответствует ревизии')
        if not batch_draft_guard.unchanged(pin, project_id, v['branch_id'], scene_id,
            SimpleNamespace(**head), revision, SimpleNamespace(**run), SimpleNamespace(**report), run.get('source')):
            raise ValueError('Изменились исходные доказательства')
        run_obj = SimpleNamespace(**run)
        if pipeline:
            from .portable_batch_pipeline import verify as verify_pipeline
            verify_pipeline(run, project_id, revisions, history)
            if uncertain_campaign_run(run_obj):
                raise ValueError('Не подтверждены исходные модели')
        else:
            batch_draft_guard.validate_routes(run_obj)
            if (uncertain_campaign_run(run_obj) or not provider_steps_verified(run_obj)
                or not independent_review_evidence(run_obj.steps)):
                raise ValueError('Не подтверждены исходные модели')
        _verify_literary_check(run_obj, revision.id)
        for step in run_obj.steps:
            role = step.get('role')
            if role == 'final_validate' or (pipeline and role == 'scene_local_preflight'):
                continue
            if role == 'quality_verifier':
                role = run_obj.routing.get('quality_verifier_role')
            if role == 'quality' and step.get('reviewer_role'):
                role = step['reviewer_role']
            if role in {'regression_previous', 'regression_original'}:
                role = 'regression_reviewer' if 'regression_reviewer' in run_obj.routing['bindings'] else 'style_reviewer'
            binding = run_obj.routing.get('bindings', {}).get(role, {})
            expected = binding.get('resolved_model') or binding.get('model')
            if not model_name(expected) or model_name(expected) != model_name(step.get('actual_model')):
                raise ValueError('Фактическая модель не совпадает с назначенной')
        selected = {}
        for role in ('continuity_reviewer','style_reviewer'):
            candidates = [s for s in run['steps'] if isinstance(s,dict) and s.get('role') == role
                          and s.get('target_revision_id') == revision.id and s.get('status') == 'succeeded']
            if len(candidates) != 1:
                raise ValueError('Не найдены исходные проверяющие')
            selected[role] = candidates[0]
            if selected[role].get('source_manifest_hash') != literature.manifest_hash(source):
                raise ValueError('Проверяющий не связан с исходным снимком')
        if not reviewer_issues_match(report['issues'], selected, revision.text):
            raise ValueError('Замечания не связаны с ответами проверяющих')
        warnings.extend({'scene_id':scene_id,'revision_id':pin['revision_id'],
                         'run_id':pin['run_id'],'report_id':pin['report_id'],**w} for w in pin['soft_warnings'])
    if warnings != v['warnings']:
        raise ValueError('Очередь предупреждений изменена')
    return True


def _verify_historical(bundle, project_id, revisions, history=None):
    """Verify historical pins; retain a stopped request only as unverified data."""
    v = bundle['value']
    keys = {'method','campaign_id','project_id','chapter_id','branch_id','scene_ids','cursor',
            'status','entries','warnings','unfinished_run'}
    if (set(v) != keys or v.get('status') not in {'cancelled','needs_audit'}
        or v.get('project_id') != project_id or literature.manifest_hash(v) != bundle['sha256']
        or any(not isinstance(v.get(k),str) or not v[k] for k in ('campaign_id','project_id','chapter_id','branch_id'))
        or not isinstance(v.get('scene_ids'),list) or not v['scene_ids']
        or any(not isinstance(s,str) or not s for s in v['scene_ids'])
        or len(set(v['scene_ids'])) != len(v['scene_ids'])
        or type(v.get('cursor')) is not int or not 0 <= v['cursor'] <= len(v['scene_ids'])
        or not isinstance(v.get('entries'),list) or len(v['entries']) != v['cursor']
        or not isinstance(v.get('warnings'),list)
        or (v['status'] == 'needs_audit' and (v['cursor'] != len(v['scene_ids']) or v['unfinished_run'] is not None))):
        raise ValueError('Историческая кампания повреждена')
    archive_evidence.check_sensitive(v)
    if v['cursor']:
        old = {key: copy.deepcopy(v[key]) for key in ('campaign_id','project_id','chapter_id','branch_id','cursor','entries','warnings')}
        old.update(method=PIPELINE_METHOD if v.get('method') == HISTORICAL_PIPELINE_METHOD else METHOD,
                   scene_ids=v['scene_ids'][:v['cursor']], status='needs_audit')
        verify({'value':old,'sha256':literature.manifest_hash(old)}, project_id, revisions, history)
    elif v['warnings']:
        raise ValueError('Предупреждения не связаны с проверенными сценами')
    pending = v['unfinished_run']
    if pending is None:
        return True
    required = {'id','project_id','scene_id','kind','status','error','stage','request_key','body_hash',
                'source','routing','steps','instructions','preview','retry_of','created_at','due','lease','fence',
                'evidence_status'}
    if (v['status'] != 'cancelled' or v['cursor'] >= len(v['scene_ids']) or not isinstance(pending,dict)
        or set(pending) != required or not isinstance(pending['id'],str) or not pending['id']
        or pending['project_id'] != project_id or pending['scene_id'] != v['scene_ids'][v['cursor']]
        or pending['kind'] != 'write' or pending['status'] not in {'cancelled','failed','succeeded','unknown_remote_outcome'}
        or pending['evidence_status'] != 'not_verified'
        or type(pending['stage']) is not int or pending['stage'] < 0
        or any(type(pending[key]) is not int for key in ('created_at','due','lease','fence'))
        or not isinstance(pending['body_hash'],str)
        or any(pending[key] is not None and not isinstance(pending[key],str) for key in ('error','preview','retry_of'))
        or pending['request_key'] != f"campaign:{v['campaign_id']}:{v['cursor']}"
        or not isinstance(pending['source'],dict) or not isinstance(pending['routing'],dict)
        or not isinstance(pending['steps'],list) or not isinstance(pending['instructions'],str)):
        raise ValueError('Незавершённый запуск не соответствует кампании')
    source, marker = pending['source'], pending['routing'].get('batch_draft')
    revision = revisions.get(source.get('scene_revision_id')) if isinstance(source.get('scene_revision_id'),str) else None
    if (not revision or revision.scene_id != pending['scene_id'] or source.get('project_id') != project_id
        or source.get('scene_id') != pending['scene_id'] or source.get('branch_id') != v['branch_id']
        or source.get('text') != revision.text or not isinstance(marker,dict)
        or set(marker) != {'campaign_id','cursor','pins','initial_revision_id'}
        or marker.get('campaign_id') != v['campaign_id'] or marker.get('cursor') != v['cursor']
        or marker.get('pins') != [entry['pin'] for entry in v['entries']]
        or not isinstance(marker.get('initial_revision_id'),str)):
        raise ValueError('Источники незавершённого запуска не подтверждены')
    initial = revisions.get(marker['initial_revision_id'])
    if not initial or initial.scene_id != pending['scene_id'] or initial.text.strip():
        raise ValueError('Исходная пустая версия не найдена')
    # No output in this stopped run is asserted to be provider-verified.
    return True
