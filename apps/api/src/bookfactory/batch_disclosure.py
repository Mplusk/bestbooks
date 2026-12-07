"""Historical evidence for a batch draft disclosure; never a live permit.

A valid historical bundle does not prove that the branch or target is still
current, nor that the hidden-state snapshot is complete. A worker must hold
the project and branch locks and independently rebuild those inputs before it
can disclose prose. The registered worker is opt-in and disabled by default.
"""

import copy
import hashlib
import json
import os

from sqlalchemy import JSON, CheckConstraint, ForeignKey, Integer, String, UniqueConstraint, event, select
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base
from . import literature, scene_disclosure

METHOD = 'batch-draft-disclosure-v1'
METHOD_V2 = 'batch-draft-disclosure-v2'
PROVIDERS = {'ollama', 'openai', 'deepseek', 'gigachat'}
# Both switches are sourced from one explicit opt-in so that no deployment can
# schedule a disclosure but accidentally let the writer skip its result.
# An opt-in is not authority: the existing PG guard, source and provider checks
# remain mandatory at claim, completion and before the writer call.
WORKER_AVAILABLE = os.getenv('BOOKFACTORY_BATCH_CONTEXT_ENABLED', 'false').strip().casefold() == 'true'
CONTEXT_TRANSFER_AVAILABLE = WORKER_AVAILABLE
MAX_CONTEXT_SECTIONS = 2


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


class BatchDisclosureTask(Base):
    __tablename__ = 'batch_disclosure_tasks'
    __table_args__ = (UniqueConstraint('intent_id', name='uq_batch_disclosure_task_intent'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey('literature_projects.id'), index=True)
    intent_id: Mapped[str] = mapped_column(ForeignKey('batch_disclosure_intents.id'))
    status: Mapped[str] = mapped_column(String(32), index=True)
    ordinal: Mapped[int] = mapped_column(Integer, default=1)
    fence: Mapped[int] = mapped_column(Integer, default=0)
    lease: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(String(500))


class BatchDisclosureWire(Base):
    """Append-only intent to send, or received raw answer, never a retry token."""
    __tablename__ = 'batch_disclosure_wires'
    __table_args__ = (UniqueConstraint('task_id','ordinal','kind',name='uq_batch_disclosure_wire'),
                      CheckConstraint('ordinal IN (1, 2)',name='ck_batch_disclosure_wire_ordinal'),
                      CheckConstraint("kind IN ('dispatch', 'receipt')",name='ck_batch_disclosure_wire_kind'))
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey('literature_projects.id'), index=True)
    task_id: Mapped[str] = mapped_column(ForeignKey('batch_disclosure_tasks.id'), index=True)
    ordinal: Mapped[int] = mapped_column(Integer)
    fence: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(16))
    data: Mapped[dict] = mapped_column(JSON)
    data_sha256: Mapped[str] = mapped_column(String(64))


class BatchDisclosureRelease(Base):
    """Operator attestation, not proof of a model response or retry permission."""
    __tablename__ = 'batch_disclosure_releases'
    __table_args__ = (UniqueConstraint('task_id', name='uq_batch_disclosure_release_task'),)
    id: Mapped[str] = mapped_column(String(36),primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey('literature_projects.id'),index=True)
    task_id: Mapped[str] = mapped_column(ForeignKey('batch_disclosure_tasks.id'))
    fence: Mapped[int] = mapped_column(Integer)
    attestation: Mapped[str] = mapped_column(String(2000))
    created_at: Mapped[int] = mapped_column(Integer)


class BatchWriterFence(Base):
    """Persistent network fence; an unknown outcome is never auto-released."""
    __tablename__ = 'batch_writer_fences'
    __table_args__ = (UniqueConstraint('run_id','fence',name='uq_batch_writer_run_fence'),)
    id: Mapped[str] = mapped_column(String(36),primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey('literature_projects.id'))
    run_id: Mapped[str] = mapped_column(ForeignKey('editorial_runs.id'))
    fence: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32))


class BatchWriterFenceRelease(Base):
    __tablename__ = 'batch_writer_fence_releases'
    id: Mapped[str] = mapped_column(String(36),primary_key=True)
    fence_id: Mapped[str] = mapped_column(ForeignKey('batch_writer_fences.id'),unique=True)
    attestation: Mapped[str] = mapped_column(String(2000))


@event.listens_for(BatchWriterFenceRelease,'before_update')
@event.listens_for(BatchWriterFenceRelease,'before_delete')
def _immutable_writer_release(*_args):
    raise ValueError('Batch writer release is immutable')


@event.listens_for(BatchDisclosureIntent, 'before_update')
@event.listens_for(BatchDisclosureIntent, 'before_delete')
@event.listens_for(BatchDisclosureResult, 'before_update')
@event.listens_for(BatchDisclosureResult, 'before_delete')
@event.listens_for(BatchDisclosureWire, 'before_update')
@event.listens_for(BatchDisclosureWire, 'before_delete')
@event.listens_for(BatchDisclosureRelease, 'before_update')
@event.listens_for(BatchDisclosureRelease, 'before_delete')
def _immutable(*_args):
    raise ValueError('Batch disclosure intent is immutable')


def attest_stopped_worker(db, task_id, attestation, confirmed_stopped, *, expected_run_id=None, expected_project_id=None):
    """Record an operator's explicit external-process attestation; never retry.

    The application cannot independently prove this attestation. Operators
    must first terminate and verify *all* old executors through their control
    plane. Time elapsed, a dead lease or lack of a reply is not evidence.
    """
    from . import archive_evidence, providers
    if confirmed_stopped is not True or not isinstance(attestation,str) or not 30 <= len(attestation.strip()) <= 2000:
        raise ValueError('Требуется подтверждение остановки всех исполнителей и описание проверки')
    attestation = attestation.strip()
    archive_evidence.check_sensitive({'attestation':attestation})
    providers.lock_configuration_barrier(db)
    task = db.scalar(select(BatchDisclosureTask).where(BatchDisclosureTask.id == task_id)
                     .with_for_update().execution_options(populate_existing=True))
    if not task or task.status != 'unknown_remote_outcome':
        raise ValueError('Не найдено задание с неизвестным исходом')
    intent = db.get(BatchDisclosureIntent,task.intent_id)
    if (not intent or intent.project_id != task.project_id
        or (expected_project_id is not None and task.project_id != expected_project_id)
        or (expected_run_id is not None and intent.run_id != expected_run_id)):
        raise ValueError('Задание раскрытия относится к другому запуску')
    wire = db.scalar(select(BatchDisclosureWire).where(BatchDisclosureWire.task_id == task.id,
        BatchDisclosureWire.ordinal == task.ordinal,BatchDisclosureWire.kind == 'dispatch'))
    if (not wire or wire.project_id != task.project_id or wire.fence not in (task.fence, task.fence-1)
        or wire.data_sha256 != literature.manifest_hash(wire.data)):
        raise ValueError('Не подтверждена исходная отправка')
    existing = db.scalar(select(BatchDisclosureRelease).where(BatchDisclosureRelease.task_id == task.id))
    if existing:
        if existing.fence != task.fence or existing.attestation != attestation:
            raise ValueError('Подтверждение уже записано')
        return existing
    row=BatchDisclosureRelease(id=literature.uid(),project_id=task.project_id,task_id=task.id,
                               fence=task.fence,attestation=attestation.strip(),created_at=providers.now())
    db.add(row); db.flush()
    return row


def attest_stopped_writer(db, fence_id, attestation, confirmed_stopped):
    """Record an operator's verification of a stopped unknown writer, never retry it."""
    from . import archive_evidence, batch_source_guard, jobs
    if confirmed_stopped is not True or not isinstance(attestation,str) or not 30 <= len(attestation.strip()) <= 2000:
        raise ValueError('Требуется подтверждение остановки всех исполнителей и описание проверки')
    attestation=attestation.strip()
    archive_evidence.check_sensitive({'attestation':attestation})
    project_id=db.scalar(select(BatchWriterFence.project_id).where(BatchWriterFence.id==fence_id))
    if not project_id or not batch_source_guard.lock(db,project_id):
        raise ValueError('Не удалось заблокировать исходные данные')
    fence=db.scalar(select(BatchWriterFence).where(BatchWriterFence.id==fence_id)
                    .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    run=(db.scalar(select(jobs.Run).where(jobs.Run.id==fence.run_id)
                   .with_for_update(skip_locked=True).execution_options(populate_existing=True)) if fence else None)
    if (not fence or not run or run.project_id!=project_id or fence.project_id!=project_id
        or run.status!='unknown_remote_outcome' or run.fence not in (fence.fence,fence.fence+1)
        or fence.status not in ('running','unknown_remote_outcome')):
        raise ValueError('Не найдено задание с неизвестным исходом')
    prior=db.scalar(select(BatchWriterFenceRelease).where(BatchWriterFenceRelease.fence_id==fence.id))
    if prior:
        if prior.attestation!=attestation: raise ValueError('Подтверждение уже записано')
        return prior
    row=BatchWriterFenceRelease(id=literature.uid(),fence_id=fence.id,attestation=attestation)
    db.add(row); db.flush()
    return row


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
    if not isinstance(snapshot, dict) or set(snapshot) != keys or snapshot.get('method') not in {METHOD, METHOD_V2}:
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
        or snapshot['target_source'] != run.source or run.stage != 0
        or run.status not in {'queued','waiting_disclosure','running','pause_requested'}):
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


def create_task(db, intent):
    """Idempotent local task creation; never dispatches a model request."""
    if not WORKER_AVAILABLE:
        raise ValueError('Проверка раскрытия пока недоступна')
    if intent in db.new or intent in db.dirty or intent in db.deleted:
        raise ValueError('Намерение ещё не сохранено')
    project = db.scalar(select(literature.Project).where(literature.Project.id == intent.project_id)
                        .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if not project or project.status != 'active' or project.restored_unverified:
        raise ValueError('Проект занят или не подтверждён')
    locked = db.scalar(select(BatchDisclosureIntent).where(BatchDisclosureIntent.id == intent.id)
                       .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if locked is not intent or intent.snapshot_sha256 != literature.manifest_hash(intent.snapshot):
        raise ValueError('Намерение раскрытия изменилось')
    existing = db.scalar(select(BatchDisclosureTask).where(BatchDisclosureTask.intent_id == intent.id))
    if existing:
        if existing.project_id != intent.project_id: raise ValueError('Задание другого проекта')
        return existing
    task = BatchDisclosureTask(id=literature.uid(),project_id=intent.project_id,intent_id=intent.id,
                               status='queued',ordinal=1,fence=0,lease=0)
    db.add(task); db.flush()
    return task


def prepare_review(db, run):
    """Prepare immutable input and a dormant task, without sending any prose."""
    from . import jobs
    if not WORKER_AVAILABLE:
        raise ValueError('Проверка раскрытия пока недоступна')
    marker = run.routing.get('batch_draft') if isinstance(run.routing,dict) else None
    if (not isinstance(marker,dict) or type(marker.get('cursor')) is not int or marker['cursor'] < 1
        or not isinstance(marker.get('pins'),list) or len(marker['pins']) != marker['cursor']):
        raise ValueError('Нет закреплённого предыдущего черновика')
    pin=marker['pins'][-1]
    if not isinstance(pin,dict): raise ValueError('Повреждён предыдущий черновик')
    previous=db.get(jobs.Run,pin.get('run_id'))
    scene=db.get(literature.Scene,run.scene_id)
    if not previous or not scene or scene.project_id != run.project_id or not isinstance(previous.source,dict):
        raise ValueError('Не найдены исходные данные черновика')
    text=previous.source.get('text')
    if not isinstance(text,str): raise ValueError('Не найден текст черновика')
    # Resume an existing intent using the version that was originally frozen.
    # Do not silently reinterpret previously reviewed or archived evidence.
    existing=db.scalar(select(BatchDisclosureIntent).where(BatchDisclosureIntent.run_id==run.id))
    method=METHOD_V2
    if existing is not None:
        if (existing.project_id != run.project_id or not isinstance(existing.snapshot,dict)
            or existing.snapshot_sha256 != literature.manifest_hash(existing.snapshot)):
            raise ValueError('Сохранённое намерение раскрытия повреждено')
        verify_snapshot(existing.snapshot)
        method=existing.snapshot['method']
    snapshot={'method':method,'project_id':run.project_id,'campaign_id':marker.get('campaign_id'),
              'branch_id':run.source.get('branch_id'),'cursor':marker['cursor'],
              'previous_pin':copy.deepcopy(pin),'previous_source':copy.deepcopy(previous.source),
              'previous_steps':copy.deepcopy(previous.steps),'target_source':copy.deepcopy(run.source),
              'previous_text':text,'sections':scene_disclosure.sections(text),
              'bindings':scene_disclosure.freeze_routes(db,run.project_id,scene.book_id),
              'contract':scene_disclosure.contract()}
    intent=record_intent(db,run,snapshot)
    return intent,create_task(db,intent)


def dispatch_input(intent, ordinal, fence):
    snapshot = intent.snapshot
    if intent.snapshot_sha256 != literature.manifest_hash(snapshot):
        raise ValueError('Снимок намерения изменён')
    verify_snapshot(snapshot)
    if ordinal not in (1,2) or type(fence) is not int or fence < 1:
        raise ValueError('Неверный этап отправки')
    payload = json.dumps({'previous_scene_text':snapshot['previous_text'],'sections':snapshot['sections'],
                          'target_source':snapshot['target_source']},ensure_ascii=False,separators=(',',':'))
    binding = snapshot['bindings'][ordinal-1]
    dispatch = {'intent_id':intent.id,'snapshot_sha256':intent.snapshot_sha256,'ordinal':ordinal,
                'fence':fence,'binding':copy.deepcopy(binding),
                'instruction_sha256':hashlib.sha256(scene_disclosure.INSTRUCTION.encode('utf-8')).hexdigest(),
                'payload_sha256':hashlib.sha256(payload.encode('utf-8')).hexdigest(),
                'schema_sha256':literature.manifest_hash(scene_disclosure.SCHEMA_V1)}
    return dispatch,payload


def claim(db, task_id, now):
    """Commit the returned dispatch before the caller can contact a model."""
    from . import jobs
    if not WORKER_AVAILABLE or type(now) is not int:
        return None
    if any(isinstance(obj,(BatchDisclosureTask,BatchDisclosureIntent,BatchDisclosureWire))
           for collection in (db.new,db.dirty,db.deleted) for obj in collection):
        return None
    with db.no_autoflush:
        project_id = db.scalar(select(BatchDisclosureTask.project_id).where(BatchDisclosureTask.id == task_id))
    if not project_id:
        return None
    # Commit a running marker while exclusively fencing concurrent source
    # writes; triggers enforce it after this short transaction ends.
    from . import batch_source_guard
    if not batch_source_guard.lock(db, project_id):
        return None
    project = db.scalar(select(literature.Project).where(literature.Project.id == project_id)
                        .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    task = db.scalar(select(BatchDisclosureTask).where(BatchDisclosureTask.id == task_id)
                     .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if not project or not task or task.project_id != project.id or task.status != 'queued':
        return None
    intent = db.scalar(select(BatchDisclosureIntent).where(BatchDisclosureIntent.id == task.intent_id)
                       .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    run = db.scalar(select(jobs.Run).where(jobs.Run.id == intent.run_id)
                    .with_for_update(skip_locked=True).execution_options(populate_existing=True)) if intent else None
    if not intent or intent.project_id != project.id or not run or run.project_id != project.id:
        task.status,task.error = 'paused_stale','Не подтверждены исходные данные'
        return None
    # Pausing a campaign must leave an unsent review queued and reusable.
    if run.status == 'paused_user':
        return None
    if task.ordinal not in (1,2):
        task.status,task.error = 'paused_review','Неверный этап проверки'
        return None
    existing = db.scalar(select(BatchDisclosureWire).where(BatchDisclosureWire.task_id == task.id,
        BatchDisclosureWire.ordinal == task.ordinal,BatchDisclosureWire.kind == 'dispatch'))
    if existing:
        task.status,task.error = 'unknown_remote_outcome','Предыдущая отправка может быть выполнена'
        return None
    if task.ordinal == 2:
        first = db.scalar(select(BatchDisclosureResult).where(BatchDisclosureResult.intent_id == intent.id,
                           BatchDisclosureResult.ordinal == 1))
        if not first or first.result_sha256 != literature.manifest_hash(first.result):
            task.status,task.error = 'paused_review','Не подтверждён первый ответ'
            return None
        try:
            review = scene_disclosure.validate_result(intent.snapshot,intent.snapshot['bindings'][0],first.result)
            if review.status != 'PASS' or any(section.status != 'PASS' for section in review.sections):
                raise ValueError('Первый ответ не допускает продолжение')
        except (ValueError,TypeError,KeyError):
            task.status,task.error = 'paused_review','Первый ответ не подтверждён'
            return None
    try:
        assert_current(db,run,intent)
    except (ValueError,TypeError,KeyError,AttributeError):
        task.status,task.error = 'paused_stale','Исходный снимок или настройки изменились'
        return None
    # assert_current locks the campaign through validate_campaign_pins. A
    # pause/cancel requested before this transaction may not send another call.
    from .campaigns import Campaign
    campaign=db.get(Campaign,intent.snapshot.get('campaign_id'))
    if campaign and campaign.status in {'pause_requested','paused_user','cancel_requested','cancelled'}:
        return None
    fence = task.fence + 1
    dispatch,payload = dispatch_input(intent,task.ordinal,fence)
    wire = BatchDisclosureWire(id=literature.uid(),project_id=project.id,task_id=task.id,
        ordinal=task.ordinal,fence=fence,kind='dispatch',data=dispatch,data_sha256=literature.manifest_hash(dispatch))
    db.add(wire)
    task.status,task.fence,task.lease,task.error = 'running',fence,now+900,None
    db.flush()
    return {'task_id':task.id,'fence':fence,'ordinal':task.ordinal,'binding':copy.deepcopy(dispatch['binding']),
            'snapshot':copy.deepcopy(intent.snapshot),'payload':payload,'dispatch_sha256':wire.data_sha256}


def expire(task, now):
    """A lost worker may have sent a paid request; it must never be retried."""
    if task.status == 'running' and type(task.lease) is int and task.lease <= now:
        task.status,task.error,task.lease = 'unknown_remote_outcome','Неизвестен исход отправки',0
        task.fence += 1
        return True
    return False


def finish(db, task_id, fence, *, result=None, raw_response=None, error=False):
    """Record a receipt first; late/stale results never alter a scene or canon."""
    from . import archive_evidence, jobs
    if not WORKER_AVAILABLE or type(fence) is not int:
        return None
    with db.no_autoflush:
        project_id = db.scalar(select(BatchDisclosureTask.project_id).where(BatchDisclosureTask.id == task_id))
    if not project_id: return None
    # Keep both barriers until the receipt and task state commit together.
    # If either lock is busy, leave the attempt fenced for lease recovery.
    from . import batch_source_guard
    if not batch_source_guard.lock(db, project_id, completing_task_id=task_id): return None
    project = db.scalar(select(literature.Project).where(literature.Project.id == project_id)
                        .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    task = db.scalar(select(BatchDisclosureTask).where(BatchDisclosureTask.id == task_id)
                     .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if not project or not task or task.project_id != project.id: return None
    late = task.status == 'unknown_remote_outcome' and task.fence == fence + 1
    if not late and (task.status != 'running' or task.fence != fence): return None
    wire = db.scalar(select(BatchDisclosureWire).where(BatchDisclosureWire.task_id == task.id,
        BatchDisclosureWire.ordinal == task.ordinal,BatchDisclosureWire.kind == 'dispatch',
        BatchDisclosureWire.fence == fence))
    intent = db.get(BatchDisclosureIntent,task.intent_id)
    if (not wire or not intent or wire.project_id != project.id or intent.project_id != project.id
        or wire.data_sha256 != literature.manifest_hash(wire.data)
        or wire.data.get('intent_id') != intent.id or wire.data.get('snapshot_sha256') != intent.snapshot_sha256):
        if not late: task.status,task.error,task.lease = 'unknown_remote_outcome','Не подтверждена отправка',0
        return task
    try:
        expected,_ = dispatch_input(intent,task.ordinal,fence)
        if expected != wire.data: raise ValueError('Отправка изменена')
    except (ValueError,TypeError,KeyError,AttributeError):
        if not late: task.status,task.error,task.lease = 'unknown_remote_outcome','Не подтверждены данные отправки',0
        return task
    if error or not isinstance(raw_response,str) or not isinstance(result,dict):
        if not late: task.status,task.error,task.lease = 'unknown_remote_outcome','Не подтверждён ответ провайдера',0
        return task
    try:
        response_size = len(raw_response.encode('utf-8'))
    except UnicodeEncodeError:
        if not late: task.status,task.error,task.lease = 'unknown_remote_outcome','Некорректная кодировка ответа',0
        return task
    if response_size > 2_000_000:
        if not late: task.status,task.error,task.lease = 'unknown_remote_outcome','Ответ превышает допустимый размер',0
        return task
    payload = {'dispatch_id':wire.id,'dispatch_sha256':wire.data_sha256,
               'raw_response':raw_response,'result':copy.deepcopy(result)}
    try:
        archive_evidence.check_sensitive(payload)
    except ValueError:
        if not late: task.status,task.error,task.lease = 'unknown_remote_outcome','Ответ нельзя сохранить',0
        return task
    existing = db.scalar(select(BatchDisclosureWire).where(BatchDisclosureWire.task_id == task.id,
        BatchDisclosureWire.ordinal == task.ordinal,BatchDisclosureWire.kind == 'receipt'))
    if existing:
        if existing.data != payload or existing.data_sha256 != literature.manifest_hash(payload):
            if not late: task.status,task.error,task.lease = 'unknown_remote_outcome','Получены разные ответы',0
        return task
    db.add(BatchDisclosureWire(id=literature.uid(),project_id=project.id,task_id=task.id,
        ordinal=task.ordinal,fence=fence,kind='receipt',data=payload,data_sha256=literature.manifest_hash(payload)))
    db.flush()
    if late:
        return task
    run = db.scalar(select(jobs.Run).where(jobs.Run.id == intent.run_id)
                    .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    try:
        if not run or run.project_id != project.id: raise ValueError('Нет запуска')
        assert_current(db,run,intent)
    except (ValueError,TypeError,KeyError,AttributeError):
        task.status,task.error,task.lease = 'paused_stale','Исходный снимок или настройки изменились',0
        return task
    try:
        parsed = scene_disclosure.Review.model_validate_json(raw_response).model_dump()
        if parsed != result.get('output'):
            raise ValueError('Ответ отличается от сохранённой обработки')
        saved = record_result(db,intent,task.ordinal,result)
        review = scene_disclosure.validate_result(intent.snapshot,intent.snapshot['bindings'][task.ordinal-1],saved.result)
        if review.status != 'PASS' or any(section.status != 'PASS' for section in review.sections):
            task.status,task.error,task.lease = 'paused_review','Модель не подтвердила раскрытие',0
        elif task.ordinal == 1:
            task.status,task.ordinal,task.error,task.lease = 'queued',2,None,0
        else:
            # Even two matching receipts remain evidence, not a live permit.
            task.status,task.error,task.lease = 'checked','Требуется подтверждение актуальности перед раскрытием',0
    except (ValueError,TypeError,KeyError,AttributeError):
        task.status,task.error,task.lease = 'paused_review','Ответ или его доказательства не подтверждены',0
    return task


def inspect_live_evidence(db, run):
    """Recheck both provider receipts against the current pinned target.

    This inspection returns no manuscript, creates no writer permit and must
    not bypass the release gate. Caller owns the project/run locks.
    """
    from .portable_batch_dispatch import capture, verify
    if not WORKER_AVAILABLE:
        raise ValueError('Проверка раскрытия пока недоступна')
    intent = db.scalar(select(BatchDisclosureIntent).where(BatchDisclosureIntent.run_id == run.id)
                       .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if not intent or intent.project_id != run.project_id:
        raise ValueError('Нет текущего намерения раскрытия')
    task = db.scalar(select(BatchDisclosureTask).where(BatchDisclosureTask.intent_id == intent.id)
                     .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if not task or task.project_id != run.project_id or task.status != 'checked':
        raise ValueError('Две проверки раскрытия не завершены')
    results = list(db.scalars(select(BatchDisclosureResult).where(BatchDisclosureResult.intent_id == intent.id)
        .order_by(BatchDisclosureResult.ordinal).with_for_update(skip_locked=True).execution_options(populate_existing=True)))
    wires = list(db.scalars(select(BatchDisclosureWire).where(BatchDisclosureWire.task_id == task.id)
        .with_for_update(skip_locked=True).execution_options(populate_existing=True)))
    if len(results) != 2 or len(wires) != 4 or any(row.project_id != run.project_id for row in [*results,*wires]):
        raise ValueError('Не найдены оба ответа и подтверждения отправки')
    assert_current(db,run,intent)
    for row in results:
        if row.intent_id != intent.id or row.result_sha256 != literature.manifest_hash(row.result):
            raise ValueError('Результат проверки изменён')
    verify_history(intent.snapshot,results[0].result,results[1].result)
    value={'id':intent.id,'project_id':intent.project_id,'snapshot':intent.snapshot,'snapshot_sha256':intent.snapshot_sha256}
    verify(capture(task,wires),value,[{'ordinal':r.ordinal,'result':r.result} for r in results])
    return {'status':'checked','intent_id':intent.id,'task_id':task.id,
            'snapshot_sha256':intent.snapshot_sha256,'can_disclose':False}


def prepare_limited_context(db, run):
    """Prepare bounded verbatim sections only behind the separate release gate.

    Caller must hold the same project/run locks used by inspect_live_evidence.
    This function itself does not mutate the database or call a model. The
    guarded writer may consume its result when both hard-coded gates are enabled;
    it is not a publication approval.
    """
    if not CONTEXT_TRANSFER_AVAILABLE or not WORKER_AVAILABLE:
        raise ValueError('Передача контекста пакетных черновиков пока недоступна')
    verified = inspect_live_evidence(db, run)
    from .campaigns import Campaign
    marker=run.routing.get('batch_draft') if isinstance(run.routing,dict) else None
    campaign=db.get(Campaign,marker.get('campaign_id')) if isinstance(marker,dict) else None
    # validate_campaign_pins() already holds this campaign's row lock.
    if not campaign:
        raise ValueError('Кампания приостановлена или отменена')
    if campaign.status!='running':
        # A writer whose dispatch was already committed may finish and
        # preserve its response, but no new writer may start after cancel.
        completed=(db.scalar(select(BatchWriterFence.id).where(
            BatchWriterFence.project_id==run.project_id,BatchWriterFence.run_id==run.id,
            BatchWriterFence.fence==run.fence,BatchWriterFence.status=='completed')
            .with_for_update(skip_locked=True)) if run.status in {'running','pause_requested','cancel_requested'} else None)
        if not completed: raise ValueError('Кампания приостановлена или отменена')
    intent = db.scalar(select(BatchDisclosureIntent).where(BatchDisclosureIntent.id == verified['intent_id'])
                       .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if (not intent or intent.project_id != run.project_id or intent.run_id != run.id
        or intent.snapshot_sha256 != verified['snapshot_sha256']
        or intent.snapshot_sha256 != literature.manifest_hash(intent.snapshot)):
        raise ValueError('Снимок ограниченного контекста изменился')
    snapshot = intent.snapshot
    verify_snapshot(snapshot)
    parts = _limited_sections(snapshot)
    context_method = 'batch-limited-context-v2' if snapshot['method'] == METHOD_V2 else 'batch-limited-context-v1'
    return {'method':context_method,'source_scene_id':snapshot['previous_pin']['scene_id'],
            'source_revision_id':snapshot['previous_pin']['revision_id'],
            'target_scene_id':run.scene_id,'snapshot_sha256':intent.snapshot_sha256,
            'task_id':verified['task_id'],'sections':parts,'complete':len(parts)==len(snapshot['sections'])}


def _limited_sections(snapshot):
    """V1 preserves its prefix; V2 selects first and last verified sections."""
    text = snapshot['previous_text']
    if scene_disclosure.sections(text) != snapshot['sections']:
        raise ValueError('Фрагменты ограниченного контекста изменились')
    method = snapshot.get('method', METHOD)
    if method not in {METHOD, METHOD_V2}:
        raise ValueError('Неизвестный формат контекста')
    sections = snapshot['sections'][:MAX_CONTEXT_SECTIONS]
    if method == METHOD_V2 and len(snapshot['sections']) > MAX_CONTEXT_SECTIONS:
        sections = [snapshot['sections'][0], snapshot['sections'][-1]]
    if not sections:
        raise ValueError('Нет проверенных фрагментов')
    parts = [{'id': section['id'], 'start': section['start'], 'end': section['end'],
              'sha256': section['sha256'], 'text': text[section['start']:section['end']]}
             for section in sections]
    if sum(len(part['text']) for part in parts) > MAX_CONTEXT_SECTIONS * scene_disclosure.SECTION_SIZE:
        raise ValueError('Превышен размер ограниченного контекста')
    return parts


def context_text(context):
    """Render exact approved sections without implying that a gap is prose."""
    method = context.get('method')
    if method not in {'batch-limited-context-v1', 'batch-limited-context-v2'}:
        raise ValueError('Неизвестный формат контекста')
    separator = ('\n[Между фрагментами пропущен текст предыдущей сцены.]\n'
                 if method == 'batch-limited-context-v2' and not context.get('complete') else '')
    return separator.join(part['text'] for part in context['sections'])
