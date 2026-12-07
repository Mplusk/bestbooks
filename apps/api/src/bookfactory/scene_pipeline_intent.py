"""Immutable opt-in marker; prevents dropping pipeline guards from a Run."""
import copy
from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint, event, select
from sqlalchemy.orm import Mapped, Session, mapped_column
from .db import Base
from . import literature
from .archive_evidence import check_sensitive
from .scene_pipeline_preflight import ROLE

METHOD = 'local-preflight-v1'


class ScenePipelineIntent(Base):
    __tablename__ = 'scene_pipeline_intents'
    __table_args__ = (UniqueConstraint('run_id',name='uq_scene_pipeline_intent_run'),)
    id: Mapped[str] = mapped_column(String(36),primary_key=True,default=literature.uid)
    project_id: Mapped[str] = mapped_column(ForeignKey('literature_projects.id'),index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey('editorial_runs.id'),index=True)
    intent: Mapped[dict] = mapped_column(JSON)
    intent_hash: Mapped[str] = mapped_column(String(64))


@event.listens_for(ScenePipelineIntent,'before_update')
@event.listens_for(ScenePipelineIntent,'before_delete')
def _immutable(*_args):
    raise ValueError('Scene pipeline intent is immutable')


def non_google_routes(routing):
    if not isinstance(routing,dict) or not isinstance(routing.get('sequence'),list) or not isinstance(routing.get('bindings'),dict):
        return False
    allowed={'openai','deepseek','gigachat','ollama'}
    for role in routing['sequence']:
        if role == ROLE:
            continue
        binding=routing['bindings'].get(role)
        if not isinstance(binding,dict) or not isinstance(binding.get('fallbacks',[]),list):
            return False
        if any(not isinstance(x,dict) or not isinstance(x.get('provider'),str) or x['provider'].casefold() not in allowed
               for x in [binding,*binding.get('fallbacks',[])]):
            return False
    return True


def valid_stage_extensions(initial, routing, kind):
    """Validate the executable edit branches, not just the frozen prefix.

    The worker appends one edge after the editor, and an entire review cycle
    after a successful regression.  A partially appended cycle or a different
    reviewer order must never be treated as an authorised execution plan.
    Actual predecessor receipts are checked separately before dispatch.
    """
    from . import lqe_specialists
    if not isinstance(initial,dict) or not isinstance(routing,dict):
        return False
    original, sequence = initial.get('sequence'), routing.get('sequence')
    if not isinstance(original,list) or not isinstance(sequence,list) or sequence[:len(original)] != original:
        return False
    suffix=sequence[len(original):]
    if not suffix:
        return True
    if kind!='write' or not original or original[-1]!='quality_verifier':
        return False
    bindings=initial.get('bindings')
    if not isinstance(bindings,dict):
        return False
    review=[ROLE,'extractor','continuity_reviewer','style_reviewer',
            *lqe_specialists.passes(bindings),'quality','quality_verifier']
    pos=0
    while pos<len(suffix):
        if suffix[pos]!='editor': return False
        pos+=1
        if pos==len(suffix): return True
        if suffix[pos]!='regression_previous': return False
        pos+=1
        if pos==len(suffix): return True
        if suffix[pos]=='regression_original':
            pos+=1
            if pos==len(suffix): return True
        if suffix[pos:pos+len(review)]!=review: return False
        pos+=len(review)
    return True


def attach(db: Session, run):
    if run.routing.get('scene_pipeline') != METHOD or not non_google_routes(run.routing):
        raise ValueError('Некорректный конвейер')
    value={'method':METHOD,'project_id':run.project_id,'scene_id':run.scene_id,'run_id':run.id,
           'body_hash':run.body_hash,'initial_source':copy.deepcopy(run.source),
           'initial_routing':copy.deepcopy(run.routing), 'source_hash':literature.manifest_hash(run.source),
           'routing_hash':literature.manifest_hash(run.routing)}
    check_sensitive(value)
    db.add(ScenePipelineIntent(project_id=run.project_id,run_id=run.id,intent=value,
                               intent_hash=literature.manifest_hash(value)))
    db.flush()


def valid(db: Session, run, intent=None):
    try:
        row = intent or db.scalar(select(ScenePipelineIntent).where(ScenePipelineIntent.run_id == run.id))
        if not row or not isinstance(row.intent,dict) or not isinstance(run.routing,dict): return False
        value=row.intent; initial=value.get('initial_routing'); source=value.get('initial_source')
        if (row.project_id != run.project_id or row.run_id != run.id or value.get('method') != METHOD
            or value.get('project_id') != run.project_id or value.get('scene_id') != run.scene_id
            or value.get('run_id') != run.id or value.get('body_hash') != run.body_hash
            or literature.manifest_hash(value) != row.intent_hash or not isinstance(initial,dict) or not isinstance(source,dict)
            or value.get('source_hash') != literature.manifest_hash(source)
            or value.get('routing_hash') != literature.manifest_hash(initial)
            or initial.get('scene_pipeline') != METHOD or run.routing.get('scene_pipeline') != METHOD
            or not isinstance(initial.get('sequence'),list) or not isinstance(run.routing.get('sequence'),list)
            or not valid_stage_extensions(initial,run.routing,run.kind)
            or any(initial.get(key) != run.routing.get(key) for key in ('bindings','configuration','preset','sources','software_version'))
            or not non_google_routes(run.routing)):
            return False
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False
