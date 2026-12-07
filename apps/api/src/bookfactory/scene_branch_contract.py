"""Frozen branch ancestry for a future, explicitly versioned scene pipeline.

This verifies ancestry and heads; it never starts a run or grants acceptance.
Callers must hold the source/configuration advisory fence before using it.
"""
import copy
import os
from sqlalchemy import select
from . import literature, specialist_source_guard
from .branches import Branch, BranchHead

METHOD='scene-branch-ancestry-v1'
WRITER_FENCE_METHOD='scene-branch-writer-source-fence-v1'
ENABLED=os.getenv('BOOKFACTORY_BRANCH_PIPELINE_ENABLED','false').strip().casefold()=='true'
MAX_ANCESTRY=2048


def _chain(db,scene_id,start_id,ancestor_id):
    result=[]; seen=set(); current=start_id
    while current is not None:
        if current in seen or len(result)>=MAX_ANCESTRY: raise ValueError('Цикл или слишком длинная история ревизий')
        seen.add(current)
        revision=db.get(literature.Revision,current)
        if not revision or revision.scene_id!=scene_id or revision.sha256!=literature.digest(revision.text):
            raise ValueError('Ревизия ветки повреждена или принадлежит другой сцене')
        result.append({'id':revision.id,'parent_id':revision.parent_id,'sha256':revision.sha256})
        if current==ancestor_id: return result
        current=revision.parent_id
    if ancestor_id is not None: raise ValueError('Принятая ревизия не является предком черновика')
    return result


def capture(db,run,*,completing_fence_id=None):
    """Capture only a current child of main, with an unchanged parent snapshot."""
    source=run.source if run else None
    if completing_fence_id is not None:
        fence=db.scalar(select(specialist_source_guard.SpecialistSourceFence).where(
            specialist_source_guard.SpecialistSourceFence.id==completing_fence_id,
            specialist_source_guard.SpecialistSourceFence.project_id==run.project_id,
            specialist_source_guard.SpecialistSourceFence.run_id==run.id,
            specialist_source_guard.SpecialistSourceFence.fence==run.fence,
            specialist_source_guard.SpecialistSourceFence.status=='running')
            .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if (not fence or run.status not in ('running','pause_requested','cancel_requested')
            or db.scalar(select(specialist_source_guard.SpecialistSourceFenceRelease.id).where(
                specialist_source_guard.SpecialistSourceFenceRelease.fence_id==fence.id))):
            raise ValueError('Не подтверждена защита вызова ветки')
    if (not isinstance(source,dict) or not source.get('branch_id') or not source.get('scene_revision_id')
        or source.get('project_id')!=run.project_id or source.get('scene_id')!=run.scene_id
        or not specialist_source_guard.lock(db,run.project_id,completing_fence_id=completing_fence_id)):
        raise ValueError('Ветка или блокировка исходных данных недоступна')
    scene=db.get(literature.Scene,run.scene_id)
    if not scene or scene.project_id!=run.project_id:
        raise ValueError('Сцена принадлежит другому проекту')
    branch=db.scalar(select(Branch).where(Branch.id==source['branch_id'],Branch.project_id==run.project_id)
                     .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    parent=db.scalar(select(Branch).where(Branch.id==branch.parent_id,Branch.project_id==run.project_id)
                     .with_for_update(skip_locked=True).execution_options(populate_existing=True)) if branch else None
    if not branch or branch.is_main or branch.archived or not parent or not parent.is_main or parent.archived:
        raise ValueError('Родительская ветка недоступна или архивирована')
    parent_heads=db.scalars(select(BranchHead).where(BranchHead.branch_id==parent.id)
                            .order_by(BranchHead.scene_id).with_for_update(skip_locked=True)
                            .execution_options(populate_existing=True)).all()
    parent_snapshot={h.scene_id:{'draft_revision_id':h.draft_revision_id,'accepted_revision_id':h.accepted_revision_id}
                     for h in parent_heads}
    head=db.scalar(select(BranchHead).where(BranchHead.branch_id==branch.id,BranchHead.scene_id==run.scene_id)
                   .with_for_update(skip_locked=True).execution_options(populate_existing=True))
    if (run.scene_id not in parent_snapshot or parent_snapshot!=branch.parent_snapshot or parent.canon_head_id!=branch.canon_head_id
        or not head or head.draft_revision_id!=source['scene_revision_id']):
        raise ValueError('Голова ветки или родительский снимок изменились')
    chain=_chain(db,run.scene_id,head.draft_revision_id,head.accepted_revision_id)
    if source.get('text')!=db.get(literature.Revision,head.draft_revision_id).text:
        raise ValueError('Текст не соответствует текущей ревизии ветки')
    return {'method':METHOD,'project_id':run.project_id,'scene_id':run.scene_id,'branch_id':branch.id,
            'parent_id':parent.id,'canon_head_id':branch.canon_head_id,'parent_snapshot':copy.deepcopy(parent_snapshot),
            'initial_revision_id':head.draft_revision_id,'accepted_revision_id':head.accepted_revision_id,
            'initial_ancestry':chain}


def current(db,run,frozen,*,completing_fence_id=None):
    """Require unchanged ancestry and a current descendant of the initial head."""
    try:
        if (not isinstance(frozen,dict) or frozen.get('method')!=METHOD
            or frozen.get('project_id')!=run.project_id or frozen.get('scene_id')!=run.scene_id
            or frozen.get('branch_id')!=run.source.get('branch_id')):
            return False
        now=capture(db,run,completing_fence_id=completing_fence_id)
        if any(now.get(k)!=frozen.get(k) for k in ('project_id','scene_id','branch_id','parent_id','canon_head_id',
                                                   'parent_snapshot','accepted_revision_id')):
            return False
        if _chain(db,run.scene_id,frozen['initial_revision_id'],frozen['accepted_revision_id'])!=frozen['initial_ancestry']:
            return False
        _chain(db,run.scene_id,now['initial_revision_id'],frozen['initial_revision_id'])
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def verify_archive(frozen,revisions):
    """Check every stored ancestry edge against immutable archived revisions."""
    fields={'method','project_id','scene_id','branch_id','parent_id','canon_head_id','parent_snapshot',
            'initial_revision_id','accepted_revision_id','initial_ancestry'}
    if (not isinstance(frozen,dict) or set(frozen)!=fields or frozen.get('method')!=METHOD or not isinstance(revisions,dict)
        or any(not isinstance(frozen.get(k),str) or not frozen[k] for k in
               ('project_id','scene_id','branch_id','parent_id','initial_revision_id'))
        or frozen['branch_id']==frozen['parent_id'] or not isinstance(frozen.get('parent_snapshot'),dict)
        or frozen.get('scene_id') not in frozen['parent_snapshot']
        or any(value is not None and (not isinstance(value,str) or not value) for value in
               (frozen.get('canon_head_id'),frozen.get('accepted_revision_id')))
        or any(not isinstance(k,str) or not k or not isinstance(v,dict)
               or set(v)!={'draft_revision_id','accepted_revision_id'}
               or any(x is not None and (not isinstance(x,str) or not x) for x in v.values())
               for k,v in frozen['parent_snapshot'].items())
        or not isinstance(frozen.get('initial_ancestry'),list) or not frozen['initial_ancestry']
        or len(frozen['initial_ancestry'])>MAX_ANCESTRY):
        raise ValueError('История ветки повреждена')
    seen=set(); previous=frozen.get('initial_revision_id')
    for scene_id,head in frozen['parent_snapshot'].items():
        for revision_id in head.values():
            if revision_id is not None:
                revision=revisions.get(revision_id)
                if (not revision or revision.scene_id!=scene_id or revision.sha256!=literature.digest(revision.text)):
                    raise ValueError('Не найдена ревизия родительского снимка')
    for saved in frozen['initial_ancestry']:
        if not isinstance(saved,dict) or set(saved)!={'id','parent_id','sha256'} or saved['id']!=previous or saved['id'] in seen:
            raise ValueError('История предков ветки повреждена')
        seen.add(saved['id']); revision=revisions.get(saved['id'])
        if (not revision or revision.scene_id!=frozen.get('scene_id') or revision.parent_id!=saved['parent_id']
            or revision.sha256!=saved['sha256'] or revision.sha256!=literature.digest(revision.text)):
            raise ValueError('Архив не содержит точную историю предков ветки')
        previous=saved['parent_id']
    last=frozen['initial_ancestry'][-1]['id']
    if (last!=frozen.get('accepted_revision_id') if frozen.get('accepted_revision_id') is not None else previous is not None):
        raise ValueError('Не найдена принятая ревизия ветки')
    return True
