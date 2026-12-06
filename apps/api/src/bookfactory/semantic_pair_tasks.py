"""Private queued comparison; results remain advisory and non-portable."""
import copy
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import JSON, ForeignKey, Integer, String, UniqueConstraint, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import jobs, literature, semantic_pair_runner, settings
from .db import Base, SessionLocal, get_db
from .providers import effective, get_binding, require_operation

router = APIRouter(tags=['semantic-pair'])


class SemanticPairTask(Base):
    __tablename__ = 'semantic_pair_tasks'
    __table_args__ = (UniqueConstraint('project_id', 'request_key', name='uq_semantic_pair_key'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey('literature_projects.id'), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey('literature_scenes.id'), index=True)
    request_key: Mapped[str] = mapped_column(String(128))
    body_hash: Mapped[str] = mapped_column(String(64))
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


class Start(BaseModel):
    model_config = ConfigDict(extra='forbid')
    before_revision_id: str = Field(min_length=1, max_length=36)
    after_revision_id: str = Field(min_length=1, max_length=36)
    branch_id: str | None = Field(default=None, max_length=36)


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


def _source(db, project_id, scene_id, before_id, after_id, branch_id):
    scene = literature.scene(db, project_id, scene_id)
    old, new = db.get(literature.Revision, before_id), db.get(literature.Revision, after_id)
    if not old or not new or old.scene_id != scene_id or new.scene_id != scene_id:
        raise HTTPException(404, 'Ревизия этой сцены не найдена')
    context = jobs.scene_context(db, project_id, scene_id, branch_id)
    try:
        from .semantic_diff_evidence import build_source
        source = build_source(project_id, scene_id, branch_id, old, new, context['scene_revision_id'], context)
    except (ValueError, KeyError) as exc:
        raise HTTPException(409, 'Версии или контекст изменились') from exc
    return scene, old, new, source


def _view(row, *, current=True):
    return {'id':row.id, 'status':row.status, 'scene_id':row.scene_id,
            'before_revision_id':row.snapshot['before_revision_id'], 'after_revision_id':row.snapshot['after_revision_id'],
            'attempts':row.attempts if current else [], 'result':row.result if current else None, 'error':row.error,
            'is_current':current, 'historical_evidence_exists':bool(row.attempts),
            'can_reuse_checks':False, 'portable':False}


def _current_view(db, row):
    """Use the same freshness checks for retrieval and idempotent submission."""
    try:
        scene, _, _, source = _source(db,row.project_id,row.scene_id,row.snapshot['before_revision_id'],
                                      row.snapshot['after_revision_id'],row.snapshot['branch_id'])
        config=settings.snapshot(db)
        config['limits']['values']['network_attempts']=1
        current=source==row.snapshot and _routes(db,row.project_id,scene.book_id)==row.routes and config==row.configuration
    except (HTTPException,ValueError,KeyError,TypeError): current=False
    return _view(row,current=current)


@router.post('/projects/{project_id}/scenes/{scene_id}/semantic-pair', status_code=202)
def start(project_id:str, scene_id:str, body:Start, idempotency_key:str=Header(min_length=1,max_length=128), db:Session=Depends(get_db)):
    literature.project(db, project_id, True)
    key = literature.manifest_hash(body.model_dump())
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
        SemanticPairTask.body_hash==key, SemanticPairTask.status.in_(('queued','running','unknown_remote_outcome','failed'))
    )).all()
    for existing in previous:
        if existing.status != 'failed' or not isinstance(existing.attempts,list) or existing.attempts:
            raise HTTPException(409, 'Проверка этой пары уже выполняется или её исход неизвестен; откройте задачу '+existing.id)
    scene, _, _, source = _source(db, project_id, scene_id, body.before_revision_id, body.after_revision_id, body.branch_id)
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
        row=db.scalar(select(SemanticPairTask).where(SemanticPairTask.id==task_id).with_for_update(skip_locked=True))
        if not row or row.status!='queued': return
        row.status='running'; row.fence+=1; row.lease=jobs.now()+99
        fence=row.fence
        snapshot, routes, config=copy.deepcopy(row.snapshot),copy.deepcopy(row.routes),copy.deepcopy(row.configuration)
        project_id, scene_id=row.project_id,row.scene_id
    def valid(db):
        row=db.get(SemanticPairTask,task_id)
        if not row or row.status!='running' or row.fence!=fence or row.snapshot!=snapshot or row.routes!=routes or row.configuration!=config:
            return False
        try:
            scene, _, _, current=_source(db,project_id,scene_id,snapshot['before_revision_id'],snapshot['after_revision_id'],snapshot['branch_id'])
            latest = settings.snapshot(db)
            latest['limits']['values']['network_attempts'] = 1
            return current==snapshot and _routes(db,project_id,scene.book_id)==routes and latest==config
        except (HTTPException,ValueError,KeyError,TypeError): return False
    def current(_source):
        with SessionLocal.begin() as db: return valid(db) and _source==snapshot
    def prepare(plan):
        with SessionLocal.begin() as db:
            row=db.scalar(select(SemanticPairTask).where(SemanticPairTask.id==task_id).with_for_update(skip_locked=True))
            if not row or not valid(db) or len(row.attempts)!=plan['index']: return False
            row.attempts=[*row.attempts, {'state':'reserved','plan':plan}]
            return True
    def finish(item):
        with SessionLocal.begin() as db:
            row=db.scalar(select(SemanticPairTask).where(SemanticPairTask.id==task_id).with_for_update(skip_locked=True))
            if not row or not valid(db) or not row.attempts or row.attempts[-1].get('state')!='reserved' or row.attempts[-1].get('plan')!=item['plan']:
                return False
            row.attempts=[*row.attempts[:-1],{'state':'completed',**item}]
            return True
    try:
        with SessionLocal() as db:
            _, old, new, _ = _source(db,project_id,scene_id,snapshot['before_revision_id'],snapshot['after_revision_id'],snapshot['branch_id'])
            connections=[]
            for binding in (routes['continuity_reviewer'], routes['style_reviewer']):
                c, model, family = get_binding(db,binding)
                if (c.provider != binding['provider'] or c.generation != binding['credential_generation'] or family != binding['family']):
                    raise ValueError('route stale')
                require_operation(c,model,family,'regression_reviewer',operation='structured')
                connections.append((binding,c))
        with jobs.heartbeat(task_id,fence,model=SemanticPairTask):
            result=semantic_pair_runner.run(old,new,{'project_id':project_id,'scene_id':scene_id,
                'branch_id':snapshot['branch_id'],'head_revision_id':snapshot['after_revision_id']},snapshot['context'],connections,
                current=current,prepare=prepare,finish=finish,config=config)
        with SessionLocal.begin() as db:
            row=db.scalar(select(SemanticPairTask).where(SemanticPairTask.id==task_id).with_for_update(skip_locked=True))
            if row and valid(db) and len(row.attempts)==2 and all(x.get('state')=='completed' for x in row.attempts):
                row.status='succeeded'; row.result=result; row.lease=0
            else: raise ValueError('stale at finish')
    except Exception:
        with SessionLocal.begin() as db:
            row=db.scalar(select(SemanticPairTask).where(SemanticPairTask.id==task_id).with_for_update(skip_locked=True))
            if row and row.status=='running' and row.fence==fence:
                row.status='unknown_remote_outcome' if any(a.get('state')=='reserved' for a in row.attempts) else 'failed'
                row.error='Проверка остановлена; автоматический повтор выключен'; row.lease=0
