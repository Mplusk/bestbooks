"""Historical evidence for a batch draft disclosure; never a live permit.

A valid historical bundle does not prove that the branch or target is still
current, nor that the hidden-state snapshot is complete. A worker must hold
the project and branch locks and independently rebuild those inputs before it
can disclose prose. No batch worker is connected to this contract yet.
"""

import hashlib

from . import literature, scene_disclosure

METHOD = 'batch-draft-disclosure-v1'
PROVIDERS = {'ollama', 'openai', 'deepseek', 'gigachat'}


def verify_snapshot(snapshot):
    keys = {'method', 'project_id', 'campaign_id', 'branch_id', 'cursor',
            'previous_pin', 'previous_source', 'previous_steps', 'target_source', 'previous_text',
            'sections', 'bindings', 'contract'}
    if not isinstance(snapshot, dict) or set(snapshot) != keys or snapshot.get('method') != METHOD:
        raise ValueError('Повреждён снимок раскрытия пакетного черновика')
    project, branch = snapshot['project_id'], snapshot['branch_id']
    if (any(not isinstance(snapshot.get(k), str) or not snapshot[k] or len(snapshot[k]) > 128
            for k in ('project_id', 'campaign_id', 'branch_id'))
        or type(snapshot['cursor']) is not int or snapshot['cursor'] < 1):
        raise ValueError('Не подтверждена кампания')
    pin, previous, target, text = (snapshot[k] for k in ('previous_pin', 'previous_source', 'target_source', 'previous_text'))
    if (not isinstance(pin, dict) or pin.get('method') != 'batch-draft-pin-v2'
        or pin.get('project_id') != project or pin.get('branch_id') != branch
        or not isinstance(previous, dict) or not isinstance(target, dict) or not isinstance(text, str)
        or previous.get('project_id') != project or target.get('project_id') != project
        or previous.get('branch_id') != branch or target.get('branch_id') != branch
        or previous.get('scene_id') != pin.get('scene_id')
        or previous.get('scene_revision_id') != pin.get('revision_id')
        or target.get('scene_id') == previous.get('scene_id')
        or not target.get('scene_id') or not target.get('scene_revision_id')
        or previous.get('text') != text or pin.get('revision_sha256') != literature.digest(text)
        or pin.get('raw_text_sha256') != hashlib.sha256(text.encode('utf-8')).hexdigest()
        or pin.get('source_sha256') != literature.manifest_hash(previous)
        or scene_disclosure.sections(text) != snapshot['sections']
        or snapshot['contract'] != scene_disclosure.contract()):
        raise ValueError('Не подтверждены черновик или целевая сцена')
    steps = snapshot['previous_steps']
    if not isinstance(steps, list) or pin.get('steps_sha256') != literature.manifest_hash(steps):
        raise ValueError('Не подтверждена история написания')
    writers = [step for step in steps if isinstance(step, dict) and step.get('role') == 'writer'
               and step.get('status') == 'succeeded' and step.get('result_revision_id') == pin['revision_id']
               and step.get('output') == text]
    if len(writers) != 1:
        raise ValueError('Не подтверждён автор черновика')
    prior_world, future_world = previous.get('world'), target.get('world')
    if not isinstance(prior_world, dict) or not isinstance(future_world, dict):
        raise ValueError('Не подтверждены снимки мира')
    prior, future = prior_world.get('frame'), future_world.get('frame')
    if (not isinstance(prior, dict) or not isinstance(future, dict)
        or not future.get('pov_id') or prior.get('pov_id') != future.get('pov_id')
        or prior.get('layer') != future.get('layer')
        or (prior.get('calendar_id') or 'story') != (future.get('calendar_id') or 'story')
        or type(prior.get('at')) is not int or type(future.get('at')) is not int
        or type(prior.get('reading_order')) is not int or type(future.get('reading_order')) is not int
        or prior['at'] > future['at'] or prior['reading_order'] >= future['reading_order']):
        raise ValueError('Не подтверждены время и точка зрения')
    bindings = snapshot['bindings']
    if (not isinstance(bindings, list) or len(bindings) != 2 or any(
        not isinstance(b, dict) or b.get('provider') not in PROVIDERS
        or not isinstance(b.get('model'), str) or not b['model'].strip()
        or not isinstance(b.get('connection_id'), str) or not b['connection_id']
        or not isinstance(b.get('family'), str) or not b['family']
        or type(b.get('credential_generation')) is not int or b['credential_generation'] < 1
        for b in bindings)):
        raise ValueError('Не подтверждены маршруты проверки')
    return True


def verify_history(snapshot, first, second):
    """Replay two independent provider results; never authorize a new call."""
    verify_snapshot(snapshot)
    for binding, result in zip(snapshot['bindings'], (first, second), strict=True):
        review = scene_disclosure.validate_result(snapshot, binding, result)
        if review.status != 'PASS' or any(section.status != 'PASS' for section in review.sections):
            raise ValueError('Не подтверждены все участки черновика')
    author = next(step for step in snapshot['previous_steps'] if isinstance(step, dict)
                  and step.get('role') == 'writer' and step.get('status') == 'succeeded'
                  and step.get('result_revision_id') == snapshot['previous_pin']['revision_id']
                  and step.get('output') == snapshot['previous_text'])
    if (not literature.distinct_scene_reviewers(first, second)
        or not literature.distinct_scene_reviewers(first, author)
        or not literature.distinct_scene_reviewers(second, author)):
        raise ValueError('Не подтверждены две разные модели')
    return {'status': 'historical_unverified', 'can_disclose': False}
