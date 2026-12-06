"""Historical evidence for a batch draft disclosure; never a live permit.

A valid historical bundle does not prove that the branch or target is still
current, nor that the hidden-state snapshot is complete. A worker must hold
the project and branch locks and independently rebuild those inputs before it
can disclose prose. No batch worker is connected to this contract yet.
"""

import copy
import hashlib

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Integer, String, UniqueConstraint, event, select
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from . import literature, scene_disclosure

METHOD = 'batch-draft-disclosure-v1'
PROVIDERS = {'ollama', 'openai', 'deepseek', 'gigachat'}


class BatchDisclosureIntent(Base):
    """Immutable input only; a row is never permission to disclose text."""
    __tablename__ = 'batch_disclosure_intents'
    __table_args__ = (UniqueConstraint('run_id', name='uq_batch_disclosure_run'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey('literature_projects.id'), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey('editorial_runs.id'))
    source_run_id: Mapped[str] = mapped_column(ForeignKey('editorial_runs.id'))
    snapshot: Mapped[dict] = mapped_column(JSON)
    snapshot_sha256: Mapped[str] = mapped_column(String(64))


class BatchDisclosureResult(Base):
    """An immutable historical answer; it is not proof of dispatch."""
    __tablename__ = 'batch_disclosure_results'
    __table_args__ = (UniqueConstraint('intent_id', 'ordinal', name='uq_batch_disclosure_result_ordinal'),
                      CheckConstraint('ordinal IN (1, 2)', name='ck_batch_disclosure_result_ordinal'))
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey('literature_projects.id'), index=True)
    intent_id: Mapped[str] = mapped_column(ForeignKey('batch_disclosure_intents.id'), index=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    result: Mapped[dict] = mapped_column(JSON)
    result_sha256: Mapped[str] = mapped_column(String(64))


@event.listens_for(BatchDisclosureIntent, 'before_update')
@event.listens_for(BatchDisclosureIntent, 'before_delete')
@event.listens_for(BatchDisclosureResult, 'before_update')
@event.listens_for(BatchDisclosureResult, 'before_delete')
def _immutable(*_args):
    raise ValueError('Batch disclosure intent is immutable')


def record_intent(db, run, snapshot):
    """Bind an inert intent to locked current campaign pins, without a call.

    The caller owns the transaction. This is intentionally not an endpoint
    and cannot be used to release or transmit text.
    """
    from . import batch_draft_guard, jobs
    verify_snapshot(snapshot)
    if run in db.new or run in db.dirty or run in db.deleted:
        raise ValueError('Несохранённое пакетное задание нельзя подтвердить')
    marker = run.routing.get('batch_draft') if isinstance(run.routing, dict) else None
    if (run.status != 'queued' or run.stage != 0 or not isinstance(marker, dict)
        or marker.get('cursor') != snapshot['cursor'] or marker.get('campaign_id') != snapshot['campaign_id']
        or not isinstance(marker.get('pins'), list) or not marker['pins']
        or marker['pins'][-1] != snapshot['previous_pin'] or run.project_id != snapshot['project_id']
        or run.scene_id != snapshot['target_source'].get('scene_id') or run.source != snapshot['target_source']):
        raise ValueError('Снимок пакетного задания изменился')
    batch_draft_guard.validate_campaign_pins(db, run)
    # The supplied ORM object may have been cached before another transaction
    # changed its routing or source. Lock it only after the project/campaign
    # guards, refresh and reject changes instead of accepting stale inputs.
    before = literature.manifest_hash({'status':run.status,'stage':run.stage,
                                       'source':run.source,'routing':run.routing})
    locked = db.scalar(select(jobs.Run).where(jobs.Run.id == run.id)
                       .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if (locked is not run or before != literature.manifest_hash({'status':run.status,'stage':run.stage,
                                                                  'source':run.source,'routing':run.routing})):
        raise ValueError('Снимок пакетного задания изменился')
    prior = db.scalar(select(jobs.Run).where(jobs.Run.id == marker['pins'][-1].get('run_id'))
                      .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if (not prior or prior.source != snapshot['previous_source'] or prior.steps != snapshot['previous_steps']):
        raise ValueError('Предыдущий черновик изменился')
    existing = db.scalar(select(BatchDisclosureIntent).where(BatchDisclosureIntent.run_id == run.id))
    fingerprint = literature.manifest_hash(snapshot)
    if existing:
        if (existing.project_id != run.project_id or existing.source_run_id != prior.id
            or existing.snapshot != snapshot or existing.snapshot_sha256 != fingerprint):
            raise ValueError('Намерение раскрытия уже закреплено за другим снимком')
        return existing
    row = BatchDisclosureIntent(id=literature.uid(), project_id=run.project_id,
        run_id=run.id, source_run_id=prior.id, snapshot=copy.deepcopy(snapshot), snapshot_sha256=fingerprint)
    db.add(row)
    db.flush()
    return row


def record_result(db, intent, ordinal, result):
    """Store a matching answer as history only; never authorize disclosure.

    The eventual worker must independently bind a recorded dispatch and raw
    provider receipt. This method deliberately provides no such guarantee.
    """
    if (type(ordinal) is not int or ordinal not in (1, 2)
        or intent in db.new or intent in db.dirty or intent in db.deleted):
        raise ValueError('Не подтверждено намерение раскрытия')
    locked = db.scalar(select(BatchDisclosureIntent).where(BatchDisclosureIntent.id == intent.id)
                       .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if (locked is not intent or intent.snapshot_sha256 != literature.manifest_hash(intent.snapshot)):
        raise ValueError('Снимок раскрытия изменился')
    verify_snapshot(intent.snapshot)
    review = scene_disclosure.validate_result(intent.snapshot, intent.snapshot['bindings'][ordinal-1], result)
    author = next(step for step in intent.snapshot['previous_steps'] if isinstance(step, dict)
                  and step.get('role') == 'writer' and step.get('status') == 'succeeded'
                  and step.get('result_revision_id') == intent.snapshot['previous_pin']['revision_id']
                  and step.get('output') == intent.snapshot['previous_text'])
    if not literature.distinct_scene_reviewers(author, result):
        raise ValueError('Проверку выполнила модель автора')
    prior = db.scalar(select(BatchDisclosureResult).where(BatchDisclosureResult.intent_id == intent.id,
                        BatchDisclosureResult.ordinal == 1))
    if ordinal == 2:
        if (not prior or prior.project_id != intent.project_id
            or prior.result_sha256 != literature.manifest_hash(prior.result)):
            raise ValueError('Не подтверждён первый результат')
        prior_review = scene_disclosure.validate_result(intent.snapshot, intent.snapshot['bindings'][0], prior.result)
        if (prior_review.status != 'PASS' or any(section.status != 'PASS' for section in prior_review.sections)
            or not literature.distinct_scene_reviewers(prior.result, result)):
            raise ValueError('Первый результат или независимость проверки не подтверждены')
        if review.status == 'PASS':
            verify_history(intent.snapshot, prior.result, result)
    existing = prior if ordinal == 1 else db.scalar(select(BatchDisclosureResult).where(
        BatchDisclosureResult.intent_id == intent.id, BatchDisclosureResult.ordinal == ordinal))
    digest = literature.manifest_hash(result)
    if existing:
        if existing.project_id != intent.project_id or existing.result != result or existing.result_sha256 != digest:
            raise ValueError('Результат этапа уже закреплён')
        return existing
    row = BatchDisclosureResult(id=literature.uid(),project_id=intent.project_id,intent_id=intent.id,
                                ordinal=ordinal,result=copy.deepcopy(result),result_sha256=digest)
    db.add(row); db.flush()
    return row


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
    binding_keys = {'connection_id', 'provider', 'model', 'family', 'credential_generation',
                    'resolved_model', 'input_limit', 'catalog_output_limit', 'shared_window',
                    'output_limit', 'capability_revision', 'routing_version'}
    if (not isinstance(bindings, list) or len(bindings) != 2 or any(
        not isinstance(b, dict) or b.get('provider') not in PROVIDERS
        or bool(set(b) - binding_keys)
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


def assert_current(db, run, intent):
    """Recheck live inputs while caller owns a short database transaction.

    This performs no network call and does not by itself authorize a dispatch.
    The calling worker must add a durable dispatch fence and stop on unknown
    outcomes before any network transport can be connected.
    """
    import re
    from fastapi import HTTPException
    from sqlalchemy import text as sql_text
    from . import batch_draft_guard, jobs, providers, semantic
    snapshot = intent.snapshot
    verify_snapshot(snapshot)
    if (intent.snapshot_sha256 != literature.manifest_hash(snapshot)
        or intent.project_id != run.project_id or intent.run_id != run.id
        or snapshot['target_source'] != run.source or run.stage != 0):
        raise ValueError('Исходные данные раскрытия изменились')
    batch_draft_guard.validate_campaign_pins(db, run)
    marker = run.routing.get('batch_draft') or {}
    if (marker.get('campaign_id') != snapshot['campaign_id'] or marker.get('cursor') != snapshot['cursor']
        or not marker.get('pins') or marker['pins'][-1] != snapshot['previous_pin']):
        raise ValueError('Снимок пакетной кампании изменился')
    prior = db.scalar(select(jobs.Run).where(jobs.Run.id == intent.source_run_id)
                      .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if (not prior or prior.source != snapshot['previous_source'] or prior.steps != snapshot['previous_steps']
        or jobs.current_run_source(db,run) != snapshot['target_source']):
        raise ValueError('Ревизия или история черновика изменились')
    # Literal matches against registered secrets or hidden character state
    # are blocked before any text could reach an external reviewer. This is
    # intentionally conservative and is not proof of complete confidentiality.
    hidden = []
    for entity in db.scalars(select(semantic.Entity).where(
        semantic.Entity.project_id == run.project_id, semantic.Entity.kind == 'secret')):
        hidden.extend([entity.name, *(entity.aliases or [])])
    canon = snapshot['target_source'].get('canon')
    if not isinstance(canon, list) or any(not isinstance(fact,dict) or not fact.get('id') for fact in canon):
        raise ValueError('Не подтверждён видимый канон')
    visible = {fact['id'] for fact in canon}
    for fact in db.scalars(select(literature.Fact).where(
        literature.Fact.project_id == run.project_id, literature.Fact.status == 'accepted')):
        if not isinstance(fact.predicate,str):
            raise ValueError('Повреждены сведения канона')
        if fact.id not in visible and fact.predicate.casefold() in {'knows','belief','inferred','holds_clue','intention','revealed'}:
            hidden.append(fact.value)
    text = literature.normalized(snapshot['previous_text']).casefold()
    for value in hidden:
        term = literature.normalized(value).casefold().strip() if isinstance(value,str) else ''
        if term and re.search(r'(?<!\w)' + re.escape(term) + r'(?!\w)', text):
            raise ValueError('В предыдущем черновике есть недоступные сведения')
    # Configuration writers acquire the advisory lock before the project.
    # Here the project is already held, so only try-lock is safe: never wait
    # while holding the project lock and never overwrite unsaved objects.
    if any(isinstance(obj,(providers.Connection,providers.Catalog))
           for collection in (db.new,db.dirty,db.deleted) for obj in collection):
        raise ValueError('Настройки подключения содержат несохранённые изменения')
    if db.get_bind().dialect.name == 'postgresql':
        if not db.scalar(sql_text('SELECT pg_try_advisory_xact_lock(:key)'), {'key':18695673560544068}):
            raise ValueError('Настройки подключения заняты')
    try:
        providers.lock_model_catalogs(db,snapshot['bindings'])
        scene = db.get(literature.Scene,run.scene_id)
        if not scene or scene.project_id != run.project_id:
            raise ValueError('Целевая сцена отсутствует')
        current_routes = scene_disclosure.freeze_routes(db,run.project_id,scene.book_id)
        author = next(step for step in snapshot['previous_steps'] if step.get('role') == 'writer'
                      and step.get('status') == 'succeeded' and step.get('result_revision_id') == snapshot['previous_pin']['revision_id'])
        author_identity = literature.scene_step_identity(prior,'writer',author)
        if (not author_identity or author_identity.get('provider') not in PROVIDERS
            or not author_identity.get('actual_model') or current_routes != snapshot['bindings'] or any(jobs.quality_identity_overlap(
            {'model':author.get('actual_model')}, binding) for binding in current_routes)):
            raise ValueError('Маршруты проверки изменились или совпадают с автором')
    except (HTTPException,KeyError,TypeError,AttributeError,StopIteration) as exc:
        raise ValueError('Настройки проверки не подтверждены') from exc
    return True
