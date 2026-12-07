"""Read-only verification of a pinned scene against its portable evidence.

This never starts a task or grants a restored project permission to proceed.
Only the initial writer pipeline is supported; editing branches fail closed.
"""
from . import literature, scene_pipeline_intent, lqe_specialists


def _provider_transport(receipt):
    return isinstance(receipt, dict) and receipt.get('transport') == 'provider'


def verify(run, project_id, revisions, history):
    from . import (portable_scene_pipeline_intent, portable_scene_preflight,
                   portable_scene_stage, portable_style_confirmation, scene_branch_contract,
                   specialist_source_guard, style_provisional, branch_observations)
    from .qualification import _independent_review_evidence
    from .style_confirmation_contract import PROVISIONAL_METHOD
    from .scene_pipeline_preflight import ROLE
    from .literature import distinct_scene_reviewers, scene_step_identity

    if not isinstance(run, dict) or not isinstance(history, list):
        raise ValueError('История конвейера отсутствует')
    run_id = run.get('id'); source = run.get('source'); routing = run.get('routing'); steps = run.get('steps')
    if (not isinstance(run_id, str) or not isinstance(source, dict) or not isinstance(routing, dict)
        or not isinstance(steps, list) or source.get('project_id') != project_id
        or source.get('scene_id') != run.get('scene_id')):
        raise ValueError('Источник пакетного запуска повреждён')
    bindings = routing.get('bindings', {})
    if not isinstance(bindings, dict):
        raise ValueError('Назначения пакетного запуска повреждены')
    passes = lqe_specialists.passes(bindings)
    sequence = ['writer', ROLE, 'extractor', 'continuity_reviewer', 'style_reviewer', *passes, 'quality', 'quality_verifier']
    if (routing.get('sequence') != sequence
        or (bool(passes) != bool(routing.get('specialists')))
        or len(steps) != len(sequence) + 1
        or [step.get('role') if isinstance(step, dict) else None for step in steps] != [*sequence, 'final_validate']):
        raise ValueError('История содержит неподдерживаемые проходы или правки')
    def bundles(kind, field):
        return [h.data.get(field) for h in history if h.kind == kind and isinstance(h.data, dict)
                and isinstance(h.data.get(field), dict) and h.data[field].get('run_id') == run_id]
    intents = bundles('scene_pipeline_intent', 'archived_scene_pipeline_intent')
    if len(intents) != 1:
        raise ValueError('Не найдено единственное намерение')
    intent = intents[0]; frozen = intent.get('intent', {}); initial = frozen.get('initial_source', {})
    original = revisions.get(initial.get('scene_revision_id')); revision = revisions.get(source.get('scene_revision_id'))
    portable_scene_pipeline_intent.verify(intent, project_id, original,revisions=revisions)
    initial_route = frozen.get('initial_routing', {})
    immutable = ('bindings', 'configuration', 'preset', 'sources', 'software_version', 'local_checkpoint_method',
                 'specialist_guard_method', 'lqe_resume_guard_method', 'review_extractor_guard_method',
                 'review_defer_final_method', 'branch_defer_final_method', 'editor_regression_guard_method',
                 'scene_branch_pipeline', 'branch_writer_guard_method', 'batch_draft', 'specialists',
                 'branch_observations_method')
    if (frozen.get('scene_id') != run.get('scene_id') or frozen.get('self_style_candidate_method') != style_provisional.METHOD
        or any(initial_route.get(k) != routing.get(k) for k in immutable)
        or initial_route.get('sequence') != sequence or intent.get('run_status') != 'succeeded'
        or intent.get('run_error') is not None or not revision
        or not isinstance(initial_route.get('batch_draft'), dict)
        or initial_route['batch_draft'].get('initial_revision_id') != initial.get('scene_revision_id')
        or source.get('branch_id') != frozen.get('branch_ancestry', {}).get('branch_id')):
        raise ValueError('Замороженный маршрут не соответствует запуску')
    scene_branch_contract.verify_archive(frozen.get('branch_ancestry'), revisions)
    role, critic = style_provisional.verifier_route(routing)
    if role != 'literary_critic' or (routing.get('bindings', {}).get('quality') != critic and not branch_observations.valid(routing)):
        raise ValueError('Не назначен конечный независимый критик')
    locals_ = [s for s in steps if isinstance(s, dict) and s.get('role') == ROLE]
    preflights = bundles('scene_preflight', 'archived_scene_preflight')
    if len(locals_) != 1 or len(preflights) != 1 or preflights[0].get('record') != locals_[0]:
        raise ValueError('Не подтверждён локальный этап')
    portable_scene_preflight.verify(preflights[0], project_id, revision)
    if (preflights[0].get('intent_id') != intent['id'] or locals_[0].get('source_snapshot') != source
        or (initial_route.get('local_checkpoint_method') is not None and 'checkpoint' not in preflights[0])):
        raise ValueError('Локальный этап относится к другому намерению')
    groups = bundles('scene_stage_evidence', 'archived_scene_stage_evidence')
    roles = [r for r in sequence if r != ROLE]
    selected = {}
    for role_name in roles:
        matches = []
        for group in groups:
            starts = [x.get('data') for x in group.get('entries', []) if isinstance(x, dict) and x.get('kind') == 'start']
            if len(starts) == 1 and isinstance(starts[0], dict) and starts[0].get('role') == role_name:
                matches.append(group)
        if len(matches) != 1:
            raise ValueError('Не найдена единственная попытка этапа')
        selected[role_name] = matches[0]
        specialist_source_guard.verify_archive(matches[0])
    fences = [selected[r].get('fence') for r in roles]
    if any(type(n) is not int for n in fences) or any(a >= b for a, b in zip(fences, fences[1:])):
        raise ValueError('Нарушена последовательность попыток')
    def entries(group, kind):
        return [e['data'] for e in group.get('entries', []) if isinstance(e, dict)
                and e.get('kind') == kind and isinstance(e.get('data'), dict)]
    writer = selected['writer']; start = entries(writer, 'start')
    if len(start) != 1:
        raise ValueError('Нет старта писателя')
    accepted_id = start[0].get('accepted_revision_id')
    accepted = revisions.get(accepted_id) if accepted_id else None
    w, x, c, s, q, v = (selected[r] for r in ('writer','extractor','continuity_reviewer','style_reviewer','quality','quality_verifier'))
    portable_scene_stage.verify(w, intent, original, revision, accepted_revision=accepted)
    portable_scene_stage.verify_extractor_after_writer(x, intent, revision, w, original, accepted)
    portable_scene_stage.verify_continuity_after_writer(c, intent, revision, x, w, original, accepted)
    portable_scene_stage.verify_style_after_writer(s, intent, revision, c, x, w, original, accepted)
    portable_scene_stage.verify_quality_after_writer(q, intent, revision, s, c, x, w, original, accepted)
    portable_scene_stage.verify_quality_verifier_after_writer(v, intent, revision, q, s, c, x, w, original, accepted)
    if passes:
        specialists = [selected[role_name] for role_name in passes]
        portable_scene_stage.verify_specialists_after_writer(specialists, intent, revision, s, c, x, w, original, accepted)
        portable_scene_stage.verify_specialists_before_quality(q, specialists, intent, revision, s, c, x, w, original, accepted)
        portable_scene_stage.verify_specialists_before_quality(v, specialists, intent, revision, s, c, x, w, original, accepted)
    final_rows = entries(v, 'final_result')
    final_step = steps[-1]
    final_output = final_step.get('output') if isinstance(final_step, dict) else None
    final_snapshot = final_rows[0].get('validation') if len(final_rows) == 1 else None
    if (not isinstance(final_output, dict) or final_step.get('status') != 'PASS'
        or not isinstance(final_snapshot, dict) or final_snapshot.get('project_id') != project_id
        or any(final_snapshot.get(key) != final_output.get(key) for key in
               ('id', 'scene_id', 'revision_id', 'status', 'coverage', 'issues'))
        or final_snapshot.get('status') != 'PASS'):
        raise ValueError('Итоговый отчёт не связан с сохранённой проверкой')
    if frozen.get('final_checkpoint_method') is not None:
        from types import SimpleNamespace
        from . import portable_scene_final_checkpoint, scene_final_checkpoint
        points = [h.data.get('archived_scene_final_checkpoint') for h in history
                  if h.kind == 'scene_final_checkpoint' and isinstance(h.data, dict)
                  and isinstance(h.data.get('archived_scene_final_checkpoint'), dict)
                  and h.data['archived_scene_final_checkpoint'].get('record', {}).get('run_id') == run_id]
        if (frozen['final_checkpoint_method'] != scene_final_checkpoint.METHOD or len(points) != 1
            or points[0].get('intent_id') != intent['id'] or points[0].get('record', {}).get('result') != final_output):
            raise ValueError('Не найдена контрольная точка итоговой проверки')
        portable_scene_final_checkpoint.verify(points[0], project_id, revision, SimpleNamespace(**final_output))
    by_role = {}
    result_kind = {'extractor':'extract_result', 'continuity_reviewer':'review_result',
                   'style_reviewer':'review_result', 'quality':'quality_result', 'quality_verifier':'quality_result',
                   **{role_name:'special_result' for role_name in passes}}
    for role_name in roles:
        matches = [z for z in steps if isinstance(z, dict) and z.get('role') == role_name]
        receipts = entries(selected[role_name], 'receipt')
        if len(matches) != 1 or len(receipts) != 1 or not _provider_transport(receipts[0].get('response')):
            raise ValueError('Нет ответа реального транспорта')
        step = matches[0]; by_role[role_name] = step
        if (step.get('status') != 'succeeded' or step.get('stage_index') != sequence.index(role_name)
            or step.get('fallback_index') is not None):
            raise ValueError('Нарушена история выполненного этапа')
        if role_name == 'writer':
            raw = receipts[0]['response']; transitions = entries(w, 'transition'); plans = entries(w, 'plan')
            if (len(transitions) != 1 or len(plans) != 1 or step.get('output') != raw.get('raw_response')
                or step.get('result_revision_id') != revision.id
                or step.get('revision_id') != original.id or step.get('target_revision_id') != original.id
                or step.get('source_manifest_hash') != literature.manifest_hash(initial)
                or any(step.get(a) != plans[0].get(b) for a, b in
                       (('source_hash', 'request_hash'), ('prompt_sha256', 'prompt_hash'), ('schema_sha256', 'schema_hash')))
                or any(step.get(k) != raw.get(k) for k in ('provider','model','actual_model','transport','response_id'))):
                raise ValueError('Писатель не связан с квитанцией')
        else:
            results = entries(selected[role_name], result_kind[role_name])
            if len(results) != 1 or results[0].get('record') != step:
                raise ValueError('Результат не связан с квитанцией этапа')
        route_role = routing.get('quality_verifier_role') if role_name == 'quality_verifier' else role_name
        if role_name == 'quality' and step.get('reviewer_role'):
            route_role = step['reviewer_role']
        if not isinstance(route_role, str) or not scene_step_identity(
                type('FrozenRun', (), {'routing': routing})(), route_role, step):
            raise ValueError('Фактическая модель не связана с маршрутом')
    style_results = entries(s, 'review_result')
    confirmed = style_results[0] if style_results else None
    tasks = bundles('style_confirmation', 'archived_style_confirmation')
    if (not isinstance(confirmed, dict) or confirmed.get('method') != 'scene-style-confirmed-result-v2'
        or len(tasks) != 1 or confirmed.get('confirmation') != tasks[0]):
        raise ValueError('Независимая проверка стиля не связана с отчётом')
    task = tasks[0]; portable_style_confirmation.verify(task, project_id, revision)
    value = task['input']; challenge = value.get('challenge', {})
    results = [e.get('data') for e in task['entries'] if e.get('kind') == 'result']
    raws = [e.get('data') for e in task['entries'] if e.get('kind') == 'raw']
    if (task.get('status') != 'succeeded' or value.get('route_role') != role or value.get('binding') != critic
        or challenge.get('method') != PROVISIONAL_METHOD or len(results) != 1 or len(raws) != 1
        or not _provider_transport(raws[0]) or results[0].get('assessment') != 'CONSISTENT'):
        raise ValueError('Независимый критик не подтвердил стиль')
    identities = [scene_step_identity(type('FrozenRun', (), {'routing': routing})(), r, by_role[r])
                  for r in ('continuity_reviewer', 'style_reviewer')]
    if (not all(identities) or not distinct_scene_reviewers(*identities)
        or not _independent_review_evidence(steps, (by_role['style_reviewer'], results[0].get('record')))):
        raise ValueError('Независимость проверяющих не подтверждена')
    return True
