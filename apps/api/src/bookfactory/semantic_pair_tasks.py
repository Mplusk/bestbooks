"""Private queued comparison; results remain advisory and non-portable."""
import copy
import os
import secrets
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, ForeignKey, Integer, String, UniqueConstraint, event, inspect, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import jobs, literature, semantic_pair_runner, settings
from .db import Base, SessionLocal, get_db
from .providers import effective, get_binding, require_operation

router = APIRouter(tags=['semantic-pair'])
# Disabled until PostgreSQL contention and portable evidence are verified.
SEMANTIC_FACT_REVIEW_ENABLED = os.getenv('BOOKFACTORY_SEMANTIC_FACT_REVIEW_ENABLED','false').strip().casefold() == 'true'
SOURCE_GUARD_VERSION = 'semantic-source-guard-v1'


def fact_review_barrier_supported(db):
    from sqlalchemy.exc import SQLAlchemyError
    from .semantic_source_guard import installed
    try:
        return installed(db)
    except SQLAlchemyError:
        return False


class SemanticPairTask(Base):
    __tablename__ = 'semantic_pair_tasks'
    __table_args__ = (UniqueConstraint('project_id', 'request_key', name='uq_semantic_pair_key'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey('literature_projects.id'), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey('literature_scenes.id'), index=True)
    request_key: Mapped[str] = mapped_column(String(128))
    body_hash: Mapped[str] = mapped_column(String(64))
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), index=True)
    snapshot: Mapped[dict] = mapped_column(JSON)
    routes: Mapped[dict] = mapped_column(JSON)
    configuration: Mapped[dict] = mapped_column(JSON)
    attempts: Mapped[list] = mapped_column(JSON)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(String(160), nullable=True)
    created_at: Mapped[int] = mapped_column(Integer)
    due: Mapped[int] = mapped_column(Integer, index=True)
    lease: Mapped[int] = mapped_column(Integer)
    fence: Mapped[int] = mapped_column(Integer)


class SemanticPairRelease(Base):
    """An operator attestation, never evidence of a provider response."""
    __tablename__ = 'semantic_pair_releases'
    __table_args__ = (UniqueConstraint('task_id', name='uq_semantic_pair_release_task'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey('literature_projects.id'), index=True)
    task_id: Mapped[str] = mapped_column(ForeignKey('semantic_pair_tasks.id'))
    fence: Mapped[int] = mapped_column(Integer)
    attestation: Mapped[str] = mapped_column(String(2000))
    created_at: Mapped[int] = mapped_column(Integer)


@event.listens_for(SemanticPairRelease, 'before_update')
@event.listens_for(SemanticPairRelease, 'before_delete')
def _immutable_release(*_args):
    raise ValueError('Semantic pair release is immutable')


def attest_stopped_worker(db, task_id, attestation, confirmed_stopped):
    """Record an operator assertion; it is not independently verifiable."""
    from . import archive_evidence, providers
    if confirmed_stopped is not True or not isinstance(attestation,str) or not 30 <= len(attestation.strip()) <= 2000:
        raise ValueError('Требуется подтверждение остановки всех исполнителей и описание проверки')
    attestation=attestation.strip()
    archive_evidence.check_sensitive({'attestation':attestation})
    providers.lock_configuration_barrier(db)
    task=db.scalar(select(SemanticPairTask).where(SemanticPairTask.id==task_id)
                   .with_for_update().execution_options(populate_existing=True))
    if (not task or task.status!='unknown_remote_outcome'
        or (task.snapshot.get('source_guard_version')!=SOURCE_GUARD_VERSION and _fact_reports(task.snapshot) is None)):
        raise ValueError('Не найдено защищённое сравнение с неизвестным исходом')
    existing=db.scalar(select(SemanticPairRelease).where(SemanticPairRelease.task_id==task.id))
    if existing:
        if existing.fence!=task.fence or existing.attestation!=attestation:
            raise ValueError('Подтверждение уже записано')
        return existing
    row=SemanticPairRelease(id=literature.uid(),project_id=task.project_id,task_id=task.id,
                            fence=task.fence,attestation=attestation,created_at=jobs.now())
    db.add(row); db.flush()
    return row


@event.listens_for(SemanticPairTask, 'before_insert')
def _freeze_comparison_before_insert(_mapper, _connection, row):
    from .semantic_pair_integrity import fingerprint
    computed=fingerprint(row)
    if row.snapshot_hash is not None and row.snapshot_hash!=computed:
        raise ValueError('Повреждён исходный снимок сравнения')
    row.snapshot_hash=computed


@event.listens_for(SemanticPairTask, 'before_update')
def _prevent_comparison_snapshot_update(_mapper, _connection, row):
    state=inspect(row)
    if any(state.attrs[key].history.has_changes() for key in (
        'id','created_at','project_id','scene_id','request_key','body_hash','snapshot','routes','configuration','snapshot_hash')):
        raise ValueError('Исходные данные сравнения неизменяемы')


class Start(BaseModel):
    model_config = ConfigDict(extra='forbid')
    before_revision_id: str = Field(min_length=1, max_length=36)
    after_revision_id: str = Field(min_length=1, max_length=36)
    branch_id: str | None = Field(default=None, max_length=36)
    before_report_id: str | None = Field(default=None,min_length=1,max_length=36)
    after_report_id: str | None = Field(default=None,min_length=1,max_length=36)


def _routes(db, project_id, book_id):
    from .capabilities import freeze_manual_limits
    bindings = effective(db, project_id, book_id)['bindings']
    routes = {}
    for role in ('continuity_reviewer', 'style_reviewer'):
        binding = copy.deepcopy(bindings.get(role))
        if not isinstance(binding, dict):
            raise HTTPException(409, 'Настройте две независимые модели для проверки')
        binding.pop('fallbacks', None)
        c, model, family = get_binding(db, binding)
        if c.provider not in semantic_pair_runner.ALLOWED_PROVIDERS:
            raise HTTPException(409, 'Google недоступен для этой проверки')
        require_operation(c, model, family, role, operation='structured')
        binding.update(input_limit=model.input_limit, catalog_output_limit=model.output_limit)
        binding = freeze_manual_limits(db, binding, family)
        binding.update(provider=c.provider, family=family, credential_generation=c.generation,
                       resolved_model=(model.probes or {}).get('resolved/' + family))
        routes[role] = binding
    from .lqe_independent import model_name
    a,b=routes.values()
    if jobs.known_identity_overlap(a,b) or ({model_name(a.get(k)) for k in ('model','resolved_model')} &
                                             {model_name(b.get(k)) for k in ('model','resolved_model')} - {''}):
        raise HTTPException(409, 'Для проверки нужны разные модели')
    return routes


def _source(db, project_id, scene_id, before_id, after_id, branch_id, fact_reports=None):
    scene = literature.scene(db, project_id, scene_id)
    old, new = db.get(literature.Revision, before_id), db.get(literature.Revision, after_id)
    if not old or not new or old.scene_id != scene_id or new.scene_id != scene_id:
        raise HTTPException(404, 'Ревизия этой сцены не найдена')
    context = jobs.scene_context(db, project_id, scene_id, branch_id)
    try:
        from .semantic_diff_evidence import build_source
        source = build_source(project_id, scene_id, branch_id, old, new, context['scene_revision_id'], context)
        if fact_reports is not None:
            if branch_id is not None or len(fact_reports)!=2:
                raise ValueError('Reviewed facts require main-branch reports')
            from .semantic_diff_guard import assess_semantic_changes, _review
            from .semantic_fact_review import build_source as build_fact_source
            from .semantic_guard_bundle import capture
            assessment=assess_semantic_changes(db,project_id,scene_id,old,new,*fact_reports)
            source['fact_review_source']=build_fact_source(old,new,assessment)
            rows=[_review(db,project_id,scene_id,revision,report_id)[0]
                  for revision,report_id in zip((old,new),fact_reports)]
            reports=[db.get(literature.Validation,report_id) for report_id in fact_reports]
            if any(report is None for report in reports): raise ValueError('Missing report')
            source['fact_review_bundles']=[capture(db,run,report) for run,report in zip(rows,reports)]
    except (ValueError, KeyError) as exc:
        raise HTTPException(409, 'Версии или контекст изменились') from exc
    return scene, old, new, source


def _fact_reports(snapshot):
    fact=snapshot.get('fact_review_source') if isinstance(snapshot,dict) else None
    return (fact.get('before_report_id'),fact.get('after_report_id')) if isinstance(fact,dict) else None


def _view(row, *, current=True):
    from .semantic_pair_integrity import verify
    try: verify(row)
    except ValueError as exc: raise HTTPException(409, 'Исходный снимок сравнения повреждён') from exc
    if current and row.status == 'succeeded':
        # Frozen inputs alone do not authenticate mutable attempts/results.
        # Reconstruct the complete pair, including raw/wire receipts, before
        # exposing it as a successful current comparison. Archived evidence
        # remains inert and still cannot authorize reuse.
        from .semantic_pair_archive import capture
        try: capture(row)
        except (ValueError,TypeError,KeyError,AttributeError) as exc:
            raise HTTPException(409, 'Результат сравнения повреждён или не подтверждён') from exc
    return {'id':row.id, 'status':row.status, 'scene_id':row.scene_id,
            'before_revision_id':row.snapshot['before_revision_id'], 'after_revision_id':row.snapshot['after_revision_id'],
            'candidate_label':row.snapshot.get('blind_label','B'),
            'orientation_source':'random' if 'blind_label' in row.snapshot else 'legacy_fixed',
            'attempts':row.attempts if current else [], 'result':row.result if current else None, 'error':row.error,
            'is_current':current, 'historical_evidence_exists':bool(row.attempts),
            'can_reuse_checks':False, 'portable':False}


def _current_view(db, row):
    """Use the same freshness checks for retrieval and idempotent submission."""
    try:
        if _fact_reports(row.snapshot) is not None and not SEMANTIC_FACT_REVIEW_ENABLED:
            return _view(row,current=False)
        scene, _, _, source = _source(db,row.project_id,row.scene_id,row.snapshot['before_revision_id'],
                                      row.snapshot['after_revision_id'],row.snapshot['branch_id'],_fact_reports(row.snapshot))
        if 'blind_label' in row.snapshot: source['blind_label']=row.snapshot['blind_label']
        if row.snapshot.get('source_guard_version')==SOURCE_GUARD_VERSION:
            source['source_guard_version']=SOURCE_GUARD_VERSION
        config=settings.snapshot(db)
        config['limits']['values']['network_attempts']=1
        current=source==row.snapshot and _routes(db,row.project_id,scene.book_id)==row.routes and config==row.configuration
    except (HTTPException,ValueError,KeyError,TypeError): current=False
    return _view(row,current=current)


@router.get('/projects/{project_id}/scenes/{scene_id}/semantic-fact-availability')
def fact_availability(project_id: str, scene_id: str, db: Session = Depends(get_db)):
    """Report availability without creating a task or contacting a model."""
    literature.project(db, project_id)
    literature.scene(db, project_id, scene_id)
    if not SEMANTIC_FACT_REVIEW_ENABLED:
        return {'available': False, 'reason': 'Независимая проверка фактов пока отключена настройкой сервера.'}
    if not fact_review_barrier_supported(db):
        return {'available': False, 'reason': 'Не подтверждена серверная защита исходных данных.'}
    return {'available': True, 'reason': 'Сервер повторно проверит версии, отчёты и настройки перед запуском.'}


@router.post('/projects/{project_id}/scenes/{scene_id}/semantic-pair', status_code=202)
def start(project_id:str, scene_id:str, body:Start, idempotency_key:str=Header(min_length=1,max_length=128), db:Session=Depends(get_db)):
    literature.project(db, project_id, True)
    if bool(body.before_report_id)!=bool(body.after_report_id):
        raise HTTPException(422,'Нужны оба отчёта проверенных фактов')
    if body.before_report_id and not SEMANTIC_FACT_REVIEW_ENABLED:
        raise HTTPException(409,'Независимая проверка различий пока недоступна')
    if body.before_report_id and not fact_review_barrier_supported(db):
        raise HTTPException(409,'Проверка различий требует PostgreSQL')
    body_data=body.model_dump()
    if body.before_report_id is None and body.after_report_id is None:
        body_data.pop('before_report_id'); body_data.pop('after_report_id')
    key = literature.manifest_hash(body_data)
    prior = db.scalar(select(SemanticPairTask).where(SemanticPairTask.project_id==project_id,
                                                      SemanticPairTask.request_key==idempotency_key))
    if prior:
        if prior.body_hash != key: raise HTTPException(409, 'Ключ запроса уже использован')
        if prior.scene_id != scene_id: raise HTTPException(409, 'Ключ запроса уже использован')
        return _current_view(db, prior)
    # project(..., True) serializes different keys across tabs. A prior
    # delivery with unknown outcome or consumed attempts cannot be silently
    # purchased again under a fresh idempotency key.
    previous = db.scalars(select(SemanticPairTask).where(
        SemanticPairTask.project_id==project_id, SemanticPairTask.scene_id==scene_id,
        SemanticPairTask.body_hash==key, SemanticPairTask.status.in_(('queued','running','unknown_remote_outcome','failed','stale','succeeded'))
    ).order_by(SemanticPairTask.created_at.desc(),SemanticPairTask.id.desc())).all()
    retry_limits = None
    for existing in previous:
        from .semantic_pair_integrity import verify
        try: verify(existing)
        except ValueError as exc: raise HTTPException(409, 'Исходный снимок сравнения повреждён') from exc
        # A pre-upgrade queued task was stopped before claim or delivery. It
        # may be explicitly submitted as a new protected task, but never if
        # there is any evidence of a prior attempt or worker fence.
        legacy_not_sent=(existing.status=='stale' and existing.error=='Исторический запуск не имеет защиты источника; создайте новый'
                         and isinstance(existing.snapshot,dict) and 'source_guard_version' not in existing.snapshot
                         and existing.attempts==[] and existing.fence==0)
        if legacy_not_sent:
            continue
        not_sent=(existing.status=='failed' and isinstance(existing.attempts,list) and len(existing.attempts)==1
                  and isinstance(existing.attempts[0],dict) and existing.attempts[0].get('state')=='not_sent')
        if not_sent:
            if retry_limits is None:
                retry_limits=copy.deepcopy(settings.snapshot(db).get('limits',{}).get('values',{}))
                retry_limits['network_attempts']=1
            if retry_limits==existing.configuration.get('limits',{}).get('values'):
                raise HTTPException(409, 'Для нового запуска сначала измените лимиты контекста')
            continue
        if existing.status in {'queued','running','unknown_remote_outcome','stale'} or (existing.status == 'failed' and
            (not isinstance(existing.attempts,list) or existing.attempts)):
            raise HTTPException(409, 'Проверка этой пары уже выполняется или её исход неизвестен; откройте задачу '+existing.id)
    completed=next((item for item in previous if item.status=='succeeded'),None)
    if completed:
        return _current_view(db,completed)
    if not fact_review_barrier_supported(db):
        raise HTTPException(409,'Сравнение требует PostgreSQL и полной защиты источника')
    fact_reports=(body.before_report_id,body.after_report_id) if body.before_report_id else None
    scene, _, _, source = _source(db, project_id, scene_id, body.before_revision_id, body.after_revision_id, body.branch_id,fact_reports)
    source['blind_label']=secrets.choice(('A','B'))
    source['source_guard_version']=SOURCE_GUARD_VERSION
    routes = _routes(db, project_id, scene.book_id)
    config = settings.snapshot(db)
    # A reservation represents exactly one delivery, never an adapter retry.
    config['limits']['values']['network_attempts'] = 1
    task=SemanticPairTask(id=literature.uid(),project_id=project_id,scene_id=scene_id,request_key=idempotency_key,
        body_hash=key,status='queued',snapshot=source,routes=routes,configuration=config,attempts=[],result=None,
        error=None,created_at=jobs.now(),due=0,lease=0,fence=0)
    db.add(task); db.commit()
    return _view(task)


@router.get('/projects/{project_id}/scenes/{scene_id}/semantic-pair/{task_id}')
def get_task(project_id:str, scene_id:str, task_id:str, db:Session=Depends(get_db)):
    literature.project(db,project_id)
    row=db.get(SemanticPairTask,task_id)
    if not row or row.project_id!=project_id or row.scene_id!=scene_id: raise HTTPException(404, 'Проверка не найдена')
    return _current_view(db, row)


@jobs.celery.task(name='bookfactory.semantic_pair', acks_late=True)
def execute(task_id):
    with SessionLocal.begin() as db:
        # Claim and configuration changes share the same short-lived lock.
        # The committed running status protects the subsequent network call.
        from . import providers
        providers.lock_configuration_barrier(db)
        row=db.scalar(select(SemanticPairTask).where(SemanticPairTask.id==task_id).with_for_update(skip_locked=True))
        if not row or row.status!='queued': return
        from .semantic_pair_integrity import verify
        try: verify(row)
        except ValueError:
            row.status='failed'; row.error='Исходный снимок сравнения повреждён'; row.lease=0
            return
        if _fact_reports(row.snapshot) is not None and not SEMANTIC_FACT_REVIEW_ENABLED:
            row.status='stale'; row.error='Независимая проверка различий пока недоступна'; row.lease=0
            return
        if row.snapshot.get('source_guard_version')!=SOURCE_GUARD_VERSION:
            row.status='stale'; row.error='Исторический запуск не имеет защиты источника; создайте новый'; row.lease=0
            return
        if not fact_review_barrier_supported(db):
            row.status='stale'; row.error='Сравнение требует PostgreSQL и полной защиты источника'; row.lease=0
            return
        if db.get_bind().dialect.name=='postgresql':
            # Source writers use the shared form of this project-specific
            # lock. Never wait while holding configuration/task locks.
            if db.scalar(text('SHOW transaction_isolation')) != 'read committed':
                row.status='stale'; row.error='Защите источника нужен READ COMMITTED'; row.lease=0
                return
            acquired=db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtextextended(:scope,0))"),
                               {'scope':'bookfactory:semantic-source:'+row.project_id})
            if not acquired:
                return
        row.status='running'; row.fence+=1; row.lease=jobs.now()+99
        fence=row.fence
        snapshot, routes, config=copy.deepcopy(row.snapshot),copy.deepcopy(row.routes),copy.deepcopy(row.configuration)
        project_id, scene_id=row.project_id,row.scene_id
    def valid(db):
        row=db.get(SemanticPairTask,task_id)
        if not row or row.status!='running' or row.fence!=fence or row.snapshot!=snapshot or row.routes!=routes or row.configuration!=config:
            return False
        if snapshot.get('source_guard_version')!=SOURCE_GUARD_VERSION or not fact_review_barrier_supported(db):
            return False
        from .semantic_pair_integrity import verify
        try: verify(row)
        except ValueError: return False
        try:
            scene, _, _, current=_source(db,project_id,scene_id,snapshot['before_revision_id'],snapshot['after_revision_id'],snapshot['branch_id'],_fact_reports(snapshot))
            if 'blind_label' in snapshot: current['blind_label']=snapshot['blind_label']
            current['source_guard_version']=SOURCE_GUARD_VERSION
            latest = settings.snapshot(db)
            latest['limits']['values']['network_attempts'] = 1
            return current==snapshot and _routes(db,project_id,scene.book_id)==routes and latest==config
        except (HTTPException,ValueError,KeyError,TypeError): return False
    def current(_source):
        with SessionLocal.begin() as db: return valid(db) and _source==snapshot
    def prepare(plan):
        nonlocal preflight_error
        preflight_error = 'Не удалось сохранить первую попытку сверки.'
        for attempt in range(3):
            try:
                # The worker may race a heartbeat or dispatcher write. Retry
                # only a rolled-back local row lock, before any provider I/O.
                with SessionLocal.begin() as db:
                    if db.get_bind().dialect.name=='postgresql':
                        db.execute(text("SET LOCAL lock_timeout = '2s'"))
                    row=db.scalar(select(SemanticPairTask).where(SemanticPairTask.id==task_id).with_for_update())
                    if not row or not valid(db) or len(row.attempts)!=plan['index']: return False
                    row.attempts=[*row.attempts, {'state':'reserved','plan':plan,'delivery_fence':fence}]
                    return True
            except DBAPIError as exc:
                if attempt==2 or getattr(exc.orig,'sqlstate',None)!='55P03':
                    raise
    def capture_wire(plan, wire):
        from .semantic_raw_receipt import verify_wire
        checksum=literature.manifest_hash(wire)
        verify_wire(wire,checksum,plan)
        with SessionLocal.begin() as db:
            row=db.scalar(select(SemanticPairTask).where(SemanticPairTask.id==task_id).with_for_update(skip_locked=True))
            if (not row or not valid(db) or not row.attempts or row.attempts[-1].get('state')!='reserved'
                or row.attempts[-1].get('plan')!=plan or row.attempts[-1].get('delivery_fence')!=fence
                or 'wire' in row.attempts[-1] or 'wire_hash' in row.attempts[-1]): return False
            row.attempts=[*row.attempts[:-1],{**row.attempts[-1],'wire':wire,'wire_hash':checksum}]
            return True
    def capture_raw(plan, raw):
        from sqlalchemy import text
        from sqlalchemy.exc import DBAPIError
        if not isinstance(raw,dict) or not isinstance(raw.get('raw_response'),str): return False
        from .semantic_raw_receipt import verify as verify_raw, MAX_RAW_RESPONSE_BYTES
        try:
            oversized=len(raw['raw_response'].encode('utf-8')) > MAX_RAW_RESPONSE_BYTES
        except UnicodeError:
            oversized=True
        if not oversized:
            verify_raw(raw, literature.manifest_hash(raw), plan)
        for attempt in range(3):
            try:
                with SessionLocal.begin() as db:
                    if db.get_bind().dialect.name=='postgresql': db.execute(text("SET LOCAL lock_timeout = '2s'"))
                    row=db.scalar(select(SemanticPairTask).where(SemanticPairTask.id==task_id).with_for_update())
                    from .semantic_pair_integrity import verify
                    try: verify(row)
                    except ValueError: return False
                    if (not row or not row.attempts or row.attempts[-1].get('state')!='reserved'
                        or row.attempts[-1].get('plan')!=plan or row.attempts[-1].get('delivery_fence')!=fence):
                        return False
                    late=(row.status=='unknown_remote_outcome' and row.fence==fence+1)
                    if not late and (row.status!='running' or row.fence!=fence): return False
                    if oversized:
                        if not late:
                            row.status='unknown_remote_outcome'; row.fence+=1; row.lease=0
                        row.error='Ответ слишком велик или имеет неверную кодировку; содержимое не сохранено, повтор остановлен'
                        return False
                    wire={k:row.attempts[-1][k] for k in ('wire','wire_hash') if k in row.attempts[-1]}
                    if raw.get('transport')=='provider' and set(wire)!={'wire','wire_hash'}: return False
                    if wire:
                        from .semantic_raw_receipt import verify_wire
                        verify_wire(wire.get('wire'),wire.get('wire_hash'),plan)
                    row.attempts=[*row.attempts[:-1],{'state':'raw_late' if late else 'raw_received',
                        'plan':plan,'raw':raw,'raw_hash':literature.manifest_hash(raw),'delivery_fence':fence,**wire}]
                    return not late
            except DBAPIError:
                if attempt==2: return False
        return False
    def capture(plan,record):
        from sqlalchemy import text
        from sqlalchemy.exc import DBAPIError
        # Unlike preflight, capture takes no project lock. Briefly wait for the
        # task row and retry only the local database write, never the provider.
        for attempt in range(3):
            try:
                with SessionLocal.begin() as db:
                    if db.get_bind().dialect.name=='postgresql': db.execute(text("SET LOCAL lock_timeout = '2s'"))
                    row=db.scalar(select(SemanticPairTask).where(SemanticPairTask.id==task_id).with_for_update())
                    from .semantic_pair_integrity import verify
                    try: verify(row)
                    except ValueError: return False
                    if (not row or not row.attempts or row.attempts[-1].get('state') not in {'reserved','raw_received'}
                        or row.attempts[-1].get('plan')!=plan or row.attempts[-1].get('delivery_fence')!=fence):
                        return False
                    late=(row.status=='unknown_remote_outcome' and row.fence==fence+1)
                    if not late and (row.status!='running' or row.fence!=fence): return False
                    raw = {k:row.attempts[-1][k] for k in ('raw','raw_hash') if k in row.attempts[-1]}
                    wire = {k:row.attempts[-1][k] for k in ('wire','wire_hash') if k in row.attempts[-1]}
                    from .semantic_raw_receipt import requires_receipt
                    if requires_receipt(record) and set(raw)!={'raw','raw_hash'}: return False
                    if requires_receipt(record) and set(wire)!={'wire','wire_hash'}: return False
                    if raw:
                        from .semantic_raw_receipt import verify as verify_raw
                        verify_raw(raw.get('raw'),raw.get('raw_hash'),plan,record)
                    row.attempts=[*row.attempts[:-1],{'state':'received_late' if late else 'received',
                        'plan':plan,'record':record,'record_hash':literature.manifest_hash(record),'delivery_fence':fence,**raw,**wire}]
                    # Preserve watchdog's unknown state and never validate a late response.
                    return not late
            except DBAPIError:
                if attempt==2: return False
        return False
    def finish(item):
        with SessionLocal.begin() as db:
            row=db.scalar(select(SemanticPairTask).where(SemanticPairTask.id==task_id).with_for_update(skip_locked=True))
            if not row or not valid(db):
                raise semantic_pair_runner.Stale('Source changed before storing validated result')
            if (not row.attempts or row.attempts[-1].get('state')!='received'
                or row.attempts[-1].get('plan')!=item['plan'] or row.attempts[-1].get('record')!=item['record']
                or row.attempts[-1].get('record_hash')!=literature.manifest_hash(item['record'])):
                return False
            raw = {k:row.attempts[-1][k] for k in ('raw','raw_hash') if k in row.attempts[-1]}
            wire = {k:row.attempts[-1][k] for k in ('wire','wire_hash') if k in row.attempts[-1]}
            from .semantic_raw_receipt import requires_receipt
            if requires_receipt(item['record']) and set(raw)!={'raw','raw_hash'}: return False
            if requires_receipt(item['record']) and set(wire)!={'wire','wire_hash'}: return False
            if raw:
                from .semantic_raw_receipt import verify as verify_raw
                verify_raw(raw.get('raw'),raw.get('raw_hash'),item['plan'],item['record'])
            if wire:
                from .semantic_raw_receipt import verify_wire
                verify_wire(wire.get('wire'),wire.get('wire_hash'),item['plan'])
            row.attempts=[*row.attempts[:-1],{'state':'completed',**item,'delivery_fence':fence,**raw,**wire}]
            return True
    preflight_error = 'Не удалось прочитать проверяемые версии и контекст.'
    try:
        with SessionLocal() as db:
            _, old, new, _ = _source(db,project_id,scene_id,snapshot['before_revision_id'],snapshot['after_revision_id'],snapshot['branch_id'],_fact_reports(snapshot))
            preflight_error = 'Не удалось подтвердить подключения и модели для сверки.'
            connections=[]
            for binding in (routes['continuity_reviewer'], routes['style_reviewer']):
                c, model, family = get_binding(db,binding)
                if (c.provider != binding['provider'] or c.generation != binding['credential_generation'] or family != binding['family']):
                    raise ValueError('route stale')
                if getattr(c,'managed',None) is not False:
                    preflight_error = 'Для сверки требуется подключение с ключом, сохранённым в настройках приложения.'
                    raise ValueError('managed environment credentials are not protected by the configuration barrier')
                require_operation(c,model,family,'regression_reviewer',operation='structured')
                connections.append((binding,c))
        preflight_error = 'Не удалось запустить исполнителя сверки.'
        with jobs.heartbeat(task_id,fence,model=SemanticPairTask):
            preflight_error = 'Не удалось подготовить запрос на сверку.'
            if 'fact_review_source' in snapshot:
                result=semantic_pair_runner.run_fact_reviews(snapshot,connections,current=current,prepare=prepare,
                    capture=capture,capture_raw=capture_raw,capture_wire=capture_wire,finish=finish,config=config)
            else:
                result=semantic_pair_runner.run(old,new,{'project_id':project_id,'scene_id':scene_id,
                    'branch_id':snapshot['branch_id'],'head_revision_id':snapshot['after_revision_id']},snapshot['context'],connections,
                    current=current,prepare=prepare,capture=capture,capture_raw=capture_raw,capture_wire=capture_wire,finish=finish,config=config,
                    blind_label=snapshot.get('blind_label'),source_guard_version=snapshot.get('source_guard_version'))
        with SessionLocal.begin() as db:
            row=db.scalar(select(SemanticPairTask).where(SemanticPairTask.id==task_id).with_for_update(skip_locked=True))
            if row and valid(db) and len(row.attempts)==2 and all(x.get('state')=='completed' for x in row.attempts):
                from .semantic_raw_receipt import verify as verify_raw, verify_wire, requires_receipt
                for item in row.attempts:
                    if requires_receipt(item.get('record')) and not {'raw','raw_hash'}.issubset(item):
                        raise ValueError('Не сохранён исходный ответ')
                    if requires_receipt(item.get('record')) and not {'wire','wire_hash'}.issubset(item):
                        raise ValueError('Не сохранён исходный запрос')
                    if 'raw' in item or 'raw_hash' in item:
                        verify_raw(item.get('raw'),item.get('raw_hash'),item.get('plan'),item.get('record'))
                    if 'wire' in item or 'wire_hash' in item:
                        verify_wire(item.get('wire'),item.get('wire_hash'),item.get('plan'))
                expected=[{k:v for k,v in item.items() if k not in {'state','delivery_fence','raw','raw_hash','wire','wire_hash'}}
                          for item in row.attempts]
                if not isinstance(result,dict) or result.get('evidence')!=expected:
                    raise ValueError('Ответы изменились до фиксации результата')
                row.status='succeeded'; row.result=result; row.lease=0
            else: raise semantic_pair_runner.Stale('stale at finish')
    except Exception as exc:
        with SessionLocal.begin() as db:
            row=db.scalar(select(SemanticPairTask).where(SemanticPairTask.id==task_id).with_for_update(skip_locked=True))
            if row and row.status=='running' and row.fence==fence:
                if isinstance(exc,semantic_pair_runner.Stale):
                    row.status='stale'
                    row.attempts=[{**a,'state':'received_stale'} if a.get('state')=='received' else a for a in row.attempts]
                elif (isinstance(exc,jobs.SemanticPreflightNotSent) and row.attempts and row.attempts[-1].get('state')=='reserved'
                      and isinstance(row.attempts[-1].get('wire'),dict)
                      and row.attempts[-1]['wire'].get('within_limit') is False):
                    from .semantic_raw_receipt import verify_wire
                    try:
                        verify_wire(row.attempts[-1]['wire'],row.attempts[-1].get('wire_hash'),row.attempts[-1].get('plan'))
                    except (ValueError,TypeError):
                        row.status='unknown_remote_outcome'
                    else:
                        row.status='failed'
                        row.attempts=[*row.attempts[:-1],{**row.attempts[-1],'state':'not_sent'}]
                        row.error='Контекст с резервом ответа превышает лимит; вызов модели не выполнен'
                else:
                    row.status='unknown_remote_outcome' if any(a.get('state')=='reserved' for a in row.attempts) else 'failed'
                if not row.error:
                    row.error = (preflight_error + ' Запрос модели не отправлен.'
                                 if row.status=='failed' and not row.attempts
                                 else 'Проверка остановлена; автоматический повтор выключен')
                row.lease=0
