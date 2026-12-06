"""Executable local preflight before fact extraction, not a publication gate."""
import copy
import hashlib
import re
from contextlib import contextmanager, nullcontext

from fastapi import HTTPException
from . import literature, voice_signals
from .archive_evidence import check_sensitive

METHOD = 'scene-local-preflight-v1'
ROLE = 'scene_local_preflight'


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
    output = {'method':METHOD,'word_count':len(re.findall(r'[^\W_]+(?:[-’\'][^\W_]+)*',text,re.UNICODE)),
              'protected_quote_counts':counts, 'voice':voice_signals.observations(text),
              'protected_ok':all(count == 1 for count in counts),
              'limitations':['Локальные наблюдения не оценивают качество и не разрешают публикацию.']}
    return {'role':ROLE,'status':'succeeded' if output['protected_ok'] else 'failed',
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


def run_local(db, run):
    """Complete one local node atomically while the Run is locked."""
    from . import jobs
    try:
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
    run.steps = [*run.steps,record]
    if record['status'] != 'succeeded':
        run.status,run.error,run.lease = 'paused_review','Защищённый фрагмент отсутствует или встречается неоднократно',0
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
    try:
        with _guarded_source(db,run) as source:
            revision = db.get(literature.Revision,source.get('scene_revision_id'))
            return source == run.source and verify(records[0],source,run.project_id,run.scene_id,run.stage - 1,revision)
    except BusySource:
        return None
    except (HTTPException,ValueError,TypeError,KeyError,AttributeError,UnicodeError):
        return False
