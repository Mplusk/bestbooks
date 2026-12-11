"""Executable local preflight before fact extraction, not a publication gate."""
import copy
import hashlib
import re
from contextlib import contextmanager, nullcontext

from fastapi import HTTPException
from sqlalchemy import JSON, ForeignKey, Integer, String, UniqueConstraint, event, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column
from .db import Base
from . import literature, voice_signals
from .archive_evidence import check_sensitive

METHOD = 'scene-local-preflight-v1'
ROLE = 'scene_local_preflight'
RESUME_ENVELOPE = 'scene-local-resume-checkpoint-v2'
RESUME_LINK = 'scene-local-preflight-inplace-v1'


class SceneLocalCheckpoint(Base):
    __tablename__='scene_local_checkpoints'
    __table_args__=(UniqueConstraint('run_id','stage_index',name='uq_scene_local_checkpoint_stage'),)
    id: Mapped[str]=mapped_column(String(36),primary_key=True,default=literature.uid)
    project_id: Mapped[str]=mapped_column(ForeignKey('literature_projects.id'),index=True)
    run_id: Mapped[str]=mapped_column(ForeignKey('editorial_runs.id'),index=True)
    stage_index: Mapped[int]=mapped_column(Integer)
    record: Mapped[dict]=mapped_column(JSON)
    record_hash: Mapped[str]=mapped_column(String(64))


@event.listens_for(SceneLocalCheckpoint,'before_update')
@event.listens_for(SceneLocalCheckpoint,'before_delete')
def _immutable(*_args):
    raise ValueError('Local scene checkpoint is immutable')


def resume_reference(decision, run, record):
    """Bind only a validated stage-18 decision to this exact local source."""
    from .inplace_resume import InplaceResumeDecision
    if (not isinstance(decision, InplaceResumeDecision) or not decision.id
        or decision.project_id != run.project_id or decision.run_id != run.id
        or decision.stage != 18 or run.stage != 18 or record.get('stage_index') != 18
        or type(decision.fence) is not int or decision.fence < 0
        or not isinstance(decision.snapshot, dict)
        or decision.snapshot.get('stage') != 18 or decision.snapshot.get('fence') != decision.fence
        or decision.snapshot.get('run_id') != run.id or decision.snapshot.get('project_id') != run.project_id
        or decision.snapshot.get('source') != record.get('source_snapshot')
        or decision.snapshot.get('source_hash') != record.get('source_manifest_hash')
        or literature.manifest_hash(decision.snapshot) != decision.snapshot_hash):
        raise ValueError('Invalid local continuation decision')
    return {'method':RESUME_LINK,'id':decision.id,'snapshot_hash':decision.snapshot_hash,'fence':decision.fence}


def valid_resume_envelope(envelope, record):
    if not isinstance(envelope,dict) or set(envelope)!={'method','record','resume_ref'}:
        return False
    ref=envelope.get('resume_ref')
    return bool(envelope.get('method')==RESUME_ENVELOPE and envelope.get('record')==record
        and record.get('stage_index')==18 and isinstance(ref,dict)
        and set(ref)=={'method','id','snapshot_hash','fence'} and ref.get('method')==RESUME_LINK
        and isinstance(ref.get('id'),str) and ref['id']
        and isinstance(ref.get('snapshot_hash'),str) and re.fullmatch('[0-9a-f]{64}',ref['snapshot_hash'])
        and type(ref.get('fence')) is int and ref['fence']>=0)


def checkpoint(db,run,record,resume_decision=None):
    """Persist the complete local result in the Run transaction, once."""
    from .archive_evidence import check_sensitive
    if not isinstance(record,dict) or record.get('stage_index')!=run.stage:
        raise ValueError('Invalid local checkpoint stage')
    stored=record
    if resume_decision is not None:
        from .inplace_resume import InplaceResumeDecision
        persisted=db.get(InplaceResumeDecision,resume_decision.id)
        if persisted is not resume_decision or persisted.fence != run.fence:
            raise ValueError('Local continuation decision is not current')
        ref=resume_reference(persisted,run,record)
        stored={'method':RESUME_ENVELOPE,'record':copy.deepcopy(record),'resume_ref':ref}
    check_sensitive(stored)
    existing=db.scalar(select(SceneLocalCheckpoint).where(SceneLocalCheckpoint.run_id==run.id,
                        SceneLocalCheckpoint.stage_index==run.stage))
    if existing is not None:
        if (existing.project_id!=run.project_id or existing.record!=stored
            or existing.record_hash!=literature.manifest_hash(stored)):
            raise ValueError('Local checkpoint already belongs to a different result')
        return existing
    row=SceneLocalCheckpoint(project_id=run.project_id,run_id=run.id,stage_index=run.stage,
                             record=copy.deepcopy(stored),record_hash=literature.manifest_hash(stored))
    db.add(row); db.flush()
    return row


def checkpoint_matches(db,run,record):
    index=record.get('stage_index') if isinstance(record,dict) else None
    if type(index) is not int: return False
    rows=db.scalars(select(SceneLocalCheckpoint).where(SceneLocalCheckpoint.run_id==run.id,
        SceneLocalCheckpoint.stage_index==index)).all()
    if len(rows)!=1 or rows[0].project_id!=run.project_id: return False
    stored=rows[0].record
    if rows[0].record_hash!=literature.manifest_hash(stored): return False
    if stored==record: return True
    if not valid_resume_envelope(stored,record): return False
    from .inplace_resume import InplaceResumeDecision
    decision=db.get(InplaceResumeDecision,stored['resume_ref']['id'])
    try:
        # The Run may have advanced since the immutable local checkpoint.
        from types import SimpleNamespace
        at_stage=SimpleNamespace(project_id=run.project_id,id=run.id,stage=index)
        return decision is not None and resume_reference(decision,at_stage,record)==stored['resume_ref']
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


class BusySource(Exception):
    pass


@contextmanager
def _guarded_source(db,run):
    """Use a short, no-wait snapshot, including provisional edit scope."""
    from sqlalchemy import select
    from . import jobs, lqe_edits
    from .branches import Branch, BranchHead
    project = db.scalar(select(literature.Project).where(literature.Project.id == run.project_id)
                        .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if not project:
        raise BusySource()
    if project.status != 'active':
        raise ValueError('Проект архивирован')
    scope = nullcontext()
    if run.routing.get('provisional_base'):
        # This opt-in currently supports only the main branch. Acquire the
        # rows that provisional() would otherwise wait for, without blocking
        # while holding the Run/project locks.
        branch = db.scalar(select(Branch).where(Branch.project_id == run.project_id,Branch.is_main.is_(True)))
        scene = db.scalar(select(literature.Scene).where(literature.Scene.id == run.scene_id,
            literature.Scene.project_id == run.project_id).with_for_update(skip_locked=True).execution_options(populate_existing=True))
        head = db.scalar(select(BranchHead).where(BranchHead.branch_id == branch.id,BranchHead.scene_id == run.scene_id)
                         .with_for_update(skip_locked=True).execution_options(populate_existing=True)) if branch else None
        if not branch or not scene or not head:
            raise BusySource()
        scope = lqe_edits.provisional(db,run)
    with scope:
        yield jobs.current_run_source(db,run)


_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_FOREIGN_SCRIPT_RE = re.compile(
    r"[\u4E00-\u9FFF\u3400-\u4DBF\u3040-\u30FF\uAC00-\uD7AF\u0600-\u06FF\u0900-\u097F]+"
)


def _foreign_script_artifacts(text: str) -> list[str]:
    """Detect stray CJK/Hangul/Arabic/Devanagari generation glitches in Cyrillic prose."""
    if not isinstance(text, str) or len(_CYRILLIC_RE.findall(text)) < 50:
        return []
    found = _FOREIGN_SCRIPT_RE.findall(text)
    if not found:
        return []
    seen: list[str] = []
    for token in found:
        if token not in seen:
            seen.append(token[:32])
        if len(seen) >= 5:
            break
    return seen


def build(source, project_id, scene_id, index):
    if (not isinstance(source, dict) or source.get('project_id') != project_id
        or source.get('scene_id') != scene_id or not isinstance(source.get('scene_revision_id'),str)
        or not isinstance(source.get('text'),str) or type(index) is not int or index < 0):
        raise ValueError('Некорректный источник локальной проверки')
    protected = source.get('protected', [])
    if not isinstance(protected,list) or any(not isinstance(x,dict) or not isinstance(x.get('quote'),str) or not x['quote'] for x in protected):
        raise ValueError('Некорректные защищённые фрагменты')
    check_sensitive(source)
    text = source['text']
    counts = [text.count(x['quote']) for x in protected]
    manifest = {'method':METHOD, 'project_id':project_id, 'scene_id':scene_id,
                'revision_id':source['scene_revision_id'], 'stage_index':index,
                'source_hash':literature.manifest_hash(source), 'raw_text_sha256':hashlib.sha256(text.encode()).hexdigest(),
                'revision_sha256':literature.digest(text), 'protected_hash':literature.manifest_hash(protected),
                'model_route':'local-none'}
    foreign = _foreign_script_artifacts(text)
    output = {'method':METHOD,'word_count':len(re.findall(r'[^\W_]+(?:[-’\'][^\W_]+)*',text,re.UNICODE)),
              'protected_quote_counts':counts, 'voice':voice_signals.observations(text),
              'protected_ok':all(count == 1 for count in counts),
              **({'foreign_script_artifacts':foreign} if foreign else {}),
              'limitations':['Локальные наблюдения не оценивают качество и не разрешают публикацию.']}
    ok = output['protected_ok'] and not foreign
    return {'role':ROLE,'status':'succeeded' if ok else 'failed',
            'stage_index':index,'revision_id':source['scene_revision_id'],
            'source_manifest_hash':manifest['source_hash'],'source_snapshot':copy.deepcopy(source),
            'input_manifest':manifest,'input_hash':literature.manifest_hash(manifest),
            'output':output,'output_hash':literature.manifest_hash(output),'transport':'local'}


def verify(record, source, project_id, scene_id, index, revision):
    if not isinstance(record,dict) or not revision or revision.scene_id != scene_id:
        return False
    try:
        if (revision.id != source.get('scene_revision_id') or revision.text != source.get('text')
            or revision.sha256 != literature.digest(revision.text)):
            return False
        return record == build(source, project_id, scene_id, index)
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError,UnicodeError):
        return False


def verified_for_automatic_acceptance(db, run, record):
    """Authenticate a current local step without treating it as a model call.

    Historical steps for an older revision remain unsupported and fail closed.
    This local evidence does not replace independent remote reviews.
    """
    try:
        routing, source = run.routing, run.source
        if not isinstance(routing,dict) or not isinstance(source,dict) or not isinstance(run.steps,list): return False
        sequence = routing.get('sequence')
        index = record.get('stage_index') if isinstance(record,dict) else None
        if (type(index) is not int or index < 0 or not isinstance(sequence,list) or index + 1 >= len(sequence)
            or sequence[index] != ROLE or sequence[index + 1] != 'extractor'
            or index >= len(run.steps) or run.steps[index] != record or record.get('status') != 'succeeded'
            or record.get('source_snapshot') != source
            or sum(1 for item in run.steps if isinstance(item,dict) and item.get('stage_index') == index) != 1):
            return False
        revision = db.get(literature.Revision,source.get('scene_revision_id'))
        if not verify(record,source,run.project_id,run.scene_id,index,revision): return False
        method = routing.get('local_checkpoint_method')
        if method is not None:
            from . import scene_stage_evidence
            if (method != 'scene-local-checkpoint-v1' or not scene_stage_evidence.ENABLED
                or not checkpoint_matches(db,run,record)): return False
        return True
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError,UnicodeError):
        return False


def run_local(db, run, resume_decision=None):
    """Complete one local node atomically while the Run is locked."""
    from . import jobs
    try:
        from . import scene_stage_evidence
        method=run.routing.get('local_checkpoint_method')
        if resume_decision is not None and method!='scene-local-checkpoint-v1':
            raise ValueError('Local continuation requires immutable checkpoint')
        if method is not None and (method!='scene-local-checkpoint-v1' or not scene_stage_evidence.ENABLED):
            raise ValueError('Local checkpoint disabled or unknown')
        with _guarded_source(db,run) as source:
            if source != run.source:
                raise ValueError('Источник изменился')
            revision = db.get(literature.Revision,source.get('scene_revision_id'))
            record = build(source,run.project_id,run.scene_id,run.stage)
            if not verify(record,source,run.project_id,run.scene_id,run.stage,revision):
                raise ValueError('Ревизия не подтверждена')
    except BusySource:
        run.status,run.error,run.lease,run.due = 'queued',None,0,jobs.now()+5
        jobs.log(db,run); return
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError,UnicodeError):
        run.status,run.error,run.lease = 'paused_stale','Не подтверждён источник локальной проверки',0
        jobs.log(db,run); return
    if method=='scene-local-checkpoint-v1':
        try:
            with db.begin_nested():
                checkpoint(db,run,record,resume_decision=resume_decision)
        except (SQLAlchemyError,ValueError,TypeError,KeyError,AttributeError):
            run.status,run.error,run.lease='paused_stale','Не удалось подтвердить контрольную точку локальной проверки',0
            jobs.log(db,run); return
    run.steps = [*run.steps,record]
    if record['status'] != 'succeeded':
        reason = (
            'Обнаружены символы чужого алфавита (артефакт генерации)'
            if record.get('output', {}).get('foreign_script_artifacts')
            else 'Защищённый фрагмент отсутствует или встречается неоднократно'
        )
        run.status,run.error,run.lease = 'paused_review',reason,0
    else:
        run.stage += 1
        run.status,run.error,run.lease,run.due = 'queued',None,0,0
    jobs.log(db,run)


def extraction_allowed(db, run):
    """Do not send text to a model if the immediate local prerequisite is stale."""
    from . import jobs
    if (run.stage < 1 or not isinstance(run.routing.get('sequence'),list)
        or run.routing['sequence'][run.stage - 1] != ROLE or not isinstance(run.steps,list)):
        return False
    records = [s for s in run.steps if isinstance(s,dict) and s.get('role') == ROLE and s.get('stage_index') == run.stage - 1]
    if len(records) != 1 or records[0].get('status') != 'succeeded':
        return False
    method=run.routing.get('local_checkpoint_method')
    if method is not None:
        from . import scene_stage_evidence
        if (method!='scene-local-checkpoint-v1' or not scene_stage_evidence.ENABLED
            or not checkpoint_matches(db,run,records[0])): return False
    try:
        with _guarded_source(db,run) as source:
            revision = db.get(literature.Revision,source.get('scene_revision_id'))
            return source == run.source and verify(records[0],source,run.project_id,run.scene_id,run.stage - 1,revision)
    except BusySource:
        return None
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError,UnicodeError):
        return False
