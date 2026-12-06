"""Inert historical batch warnings. Never creates a campaign or a Run."""
import copy
from types import SimpleNamespace

from . import archive_evidence, batch_draft_guard, literature

METHOD = 'batch-warning-history-v1'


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
    if campaign.status != 'needs_audit' or campaign.job_id is not None:
        raise ValueError('Незавершённая кампания не переносится')
    warnings, valid = batch_draft_guard.warning_snapshot(db, campaign)
    if not valid or campaign.cursor != len(campaign.scene_ids):
        raise ValueError('Очередь предупреждений не подтверждена')
    entries = []
    for pin in campaign.config_snapshot['batch_pins']:
        run = db.get(jobs.Run, pin['run_id'])
        head = db.get(BranchHead, (campaign.branch_id, pin['scene_id']))
        report = db.get(literature.Validation, pin['report_id'])
        revision = db.get(literature.Revision, pin['revision_id'])
        if not run or not head or not report or not revision:
            raise ValueError('Не найдены исходные доказательства')
        entries.append({'pin': copy.deepcopy(pin),
            'head': {'branch_id': head.branch_id, 'scene_id': head.scene_id,
                     'draft_revision_id': head.draft_revision_id, 'accepted_revision_id': head.accepted_revision_id},
            'run': {'id': run.id, 'project_id': run.project_id, 'scene_id': run.scene_id, 'kind': run.kind,
                    'status': run.status, 'error': run.error, 'source': copy.deepcopy(run.source),
                    'routing': copy.deepcopy(run.routing), 'steps': copy.deepcopy(run.steps)},
            'report': {'id': report.id, 'project_id': report.project_id, 'scene_id': report.scene_id,
                       'revision_id': report.revision_id, 'status': report.status,
                       'coverage': copy.deepcopy(report.coverage), 'issues': copy.deepcopy(report.issues)}})
    value = {'method': METHOD, 'campaign_id': campaign.id, 'project_id': campaign.project_id,
             'chapter_id': campaign.chapter_id, 'branch_id': campaign.branch_id,
             'scene_ids': copy.deepcopy(campaign.scene_ids), 'cursor': campaign.cursor,
             'status': campaign.status, 'entries': entries, 'warnings': warnings}
    archive_evidence.check_sensitive(value)
    return {'value': value, 'sha256': literature.manifest_hash(value)}


def verify(bundle, project_id, revisions):
    if not isinstance(bundle, dict) or set(bundle) != {'value', 'sha256'} or not isinstance(bundle['value'], dict):
        raise ValueError('Повреждена история предупреждений')
    v = bundle['value']
    if (set(v) != {'method','campaign_id','project_id','chapter_id','branch_id','scene_ids','cursor','status','entries','warnings'}
        or v['method'] != METHOD or v['project_id'] != project_id or v['status'] != 'needs_audit'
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
    for scene_id, entry in zip(v['scene_ids'], v['entries']):
        if not isinstance(entry, dict) or set(entry) != {'pin','head','run','report'}:
            raise ValueError('Неполная история предупреждения')
        pin, head, run, report = (entry[k] for k in ('pin','head','run','report'))
        if not all(isinstance(x, dict) for x in (pin,head,run,report)):
            raise ValueError('Неполные исходные данные')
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
        batch_draft_guard.validate_routes(run_obj)
        if (uncertain_campaign_run(run_obj) or not provider_steps_verified(run_obj)
            or not independent_review_evidence(run_obj.steps)):
            raise ValueError('Не подтверждены исходные модели')
        _verify_literary_check(run_obj, revision.id)
        for step in run_obj.steps:
            role = step.get('role')
            if role == 'final_validate':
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
