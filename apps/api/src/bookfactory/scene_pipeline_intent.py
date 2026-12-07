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
    from .scene_execution_dag import edit_review_roles
    if not isinstance(initial,dict) or not isinstance(routing,dict):
        return False
    original, sequence = initial.get('sequence'), routing.get('sequence')
    if not isinstance(original,list) or not isinstance(sequence,list) or sequence[:len(original)] != original:
        return False
    suffix=sequence[len(original):]
    if not suffix:
        return True
    if not original or not (kind=='write' and original[-1]=='quality_verifier'
                            or kind in {'write','review'} and original==['editor']):
        return False
    # Some pinned legacy/test runs start directly at an editor; their first
    # extension is still the ordinary editor-to-regression edge.
    if original[-1]=='editor':
        suffix=['editor',*suffix]
    bindings=initial.get('bindings')
    if not isinstance(bindings,dict):
        return False
    review=edit_review_roles(bindings)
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


def valid_stage_cursor(run, initial_routing=None, *, at_end=False):
    """Reject skipped, duplicated and out-of-order completed executable nodes.

    This verifies the structural prefix only; provenance of every response is
    still checked by the stage-specific evidence before any reuse or promotion.
    """
    if not isinstance(run.routing,dict) or not isinstance(run.steps,list): return False
    seq=run.routing.get('sequence')
    if not isinstance(seq, list) or type(run.stage) is not int:
        return False
    if at_end:
        if not seq or run.stage != len(seq):
            return False
    elif not 0 <= run.stage < len(seq):
        return False
    successes=[0]*len(seq)
    completed={}
    last=-1
    for record in run.steps:
        if not isinstance(record,dict): return False
        if 'stage_index' not in record:
            continue  # Final local validation is separately verified.
        index=record['stage_index']
        if (type(index) is not int or not 0<=index<len(seq) or index<last
            or index>run.stage or record.get('role')!=seq[index]): return False
        last=index
        if record.get('status') in {'succeeded','reused'}:
            if index>=run.stage: return False
            successes[index]+=1
            completed[index]=record
    if not all(value==1 for value in successes[:run.stage]): return False
    if initial_routing is not None:
        original=initial_routing.get('sequence') if isinstance(initial_routing,dict) else None
        if not isinstance(original,list): return False
        for index in range(len(original),len(seq)):
            role=seq[index]
            if role not in {'editor','regression_previous','regression_original',ROLE}: continue
            previous=completed.get(index-1)
            if not previous: return False
            regression=previous.get('regression')
            if role=='editor' and previous.get('role')!='quality_verifier': return False
            if role in {'regression_previous','regression_original'}:
                expected='editor' if role=='regression_previous' else 'regression_previous'
                if previous.get('role')!=expected or not isinstance(regression,dict) or regression.get('status')!='PENDING': return False
            if role==ROLE:
                if (previous.get('role') not in {'regression_previous','regression_original'}
                    or not isinstance(regression,dict) or regression.get('status')!='PASS'
                    or not previous.get('result_revision_id')): return False
    return True


def attach(db: Session, run):
    if run.routing.get('scene_pipeline') != METHOD or not non_google_routes(run.routing):
        raise ValueError('Некорректный конвейер')
    from . import scene_stage_evidence
    if scene_stage_evidence.ENABLED:
        run.routing={**run.routing,'local_checkpoint_method':'scene-local-checkpoint-v1'}
    from . import specialist_source_guard, review_final_stage, scene_editor_resume
    editor_ancestry_snapshot=None
    if (scene_editor_resume.ENABLED and run.kind=='write' and run.source.get('branch_id') is None
        and isinstance(run.source.get('text'),str) and run.source['text'].strip()):
        from . import scene_edit_provenance, scene_writer_provenance
        if not (scene_stage_evidence.ENABLED and scene_edit_provenance.ENABLED and scene_writer_provenance.ENABLED
                and specialist_source_guard.installed(db)):
            raise ValueError('Защита сравнения правки недоступна')
        run.routing={**run.routing,'specialist_guard_method':'specialist-source-fence-v1',
                     'editor_regression_guard_method':scene_editor_resume.GUARD_METHOD}
        from . import editor_ancestry, jobs
        if (not specialist_source_guard.lock(db,run.project_id)
            or jobs.current_run_source(db,run)!=run.source):
            raise ValueError('Не подтверждён источник редакторской истории')
        editor_ancestry_snapshot=editor_ancestry.capture(db,run.project_id,run.scene_id,run.source['scene_revision_id'])
        if scene_editor_resume.next_cycle_eligible(run,editor_ancestry_snapshot):
            run.routing={**run.routing,'editor_next_cycle_method':scene_editor_resume.NEXT_METHOD}
    if run.source.get('branch_id') is not None and run.kind=='write':
        from . import scene_branch_contract
        if (not specialist_source_guard.ENABLED or not scene_stage_evidence.ENABLED
            or run.routing.get('branch_writer_guard_method')!=scene_branch_contract.WRITER_FENCE_METHOD):
            raise ValueError('Не включена защищённая запись ветки')
        run.routing={**run.routing,'specialist_guard_method':'specialist-source-fence-v1'}
        from . import branch_final_stage, scene_branch_inplace_resume
        if (branch_final_stage.ENABLED and run.routing.get('sequence')==scene_branch_inplace_resume.SEQUENCE
            and not run.routing.get('specialists') and not run.routing.get('batch_draft')):
            run.routing={**run.routing,'branch_defer_final_method':branch_final_stage.METHOD}
    if run.kind=='review' and review_final_stage.ENABLED:
        if not scene_stage_evidence.ENABLED or not specialist_source_guard.ENABLED:
            raise ValueError('Для отложенной итоговой проверки нужны доказательства и защита источника')
        run.routing={**run.routing,'review_defer_final_method':review_final_stage.METHOD}
    if specialist_source_guard.ENABLED and (run.routing.get('specialists') or run.routing.get('lqe_resume_guard_method')):
        run.routing={**run.routing,'specialist_guard_method':'specialist-source-fence-v1'}
    if specialist_source_guard.ENABLED and scene_stage_evidence.ENABLED and run.kind=='review':
        run.routing={**run.routing,'specialist_guard_method':'specialist-source-fence-v1',
                     'review_extractor_guard_method':'review-extractor-source-fence-v1'}
    value={'method':METHOD,'project_id':run.project_id,'scene_id':run.scene_id,'run_id':run.id,
           'body_hash':run.body_hash,'initial_source':copy.deepcopy(run.source),
           'initial_routing':copy.deepcopy(run.routing), 'source_hash':literature.manifest_hash(run.source),
           'routing_hash':literature.manifest_hash(run.routing)}
    if run.routing.get('editor_regression_guard_method')==scene_editor_resume.GUARD_METHOD:
        value['editor_ancestry']=editor_ancestry_snapshot
    if run.source.get('branch_id') is not None:
        from . import scene_branch_contract
        if run.routing.get('scene_branch_pipeline')!=scene_branch_contract.METHOD:
            raise ValueError('Не подтверждён контракт конвейера ветки')
        value['branch_ancestry']=scene_branch_contract.capture(db,run)
    if scene_stage_evidence.ENABLED:
        value['final_checkpoint_method']='scene-final-checkpoint-v1'
        from . import style_provisional
        if style_provisional.eligible(db,run):
            value['self_style_candidate_method']=style_provisional.METHOD
    # Pin a known initial graph. Legacy/special editor-only runs retain their
    # existing guards; do not silently invent dependencies for them.
    from . import scene_execution_dag
    try:
        value['execution_graph'] = scene_execution_dag.compile_graph(run.kind,run.routing)
    except ValueError:
        pass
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
            or any(initial.get(key) != run.routing.get(key) for key in ('bindings','configuration','preset','sources','software_version','local_checkpoint_method','specialist_guard_method','lqe_resume_guard_method','review_extractor_guard_method','review_defer_final_method','branch_defer_final_method','editor_regression_guard_method','editor_next_cycle_method','scene_branch_pipeline','branch_writer_guard_method','branch_observations_method','batch_draft'))
            or not non_google_routes(run.routing)):
            return False
        graph=value.get('execution_graph')
        if graph is not None:
            from . import scene_execution_dag
            if not scene_execution_dag.valid_frozen_graph(graph,run.kind,initial): return False
        if source.get('branch_id') is not None:
            from . import scene_branch_contract
            frozen=value.get('branch_ancestry')
            if (not isinstance(frozen,dict) or initial.get('scene_branch_pipeline')!=scene_branch_contract.METHOD
                or run.routing.get('scene_branch_pipeline')!=scene_branch_contract.METHOD
                or frozen.get('project_id')!=run.project_id or frozen.get('scene_id')!=run.scene_id
                or frozen.get('branch_id')!=source['branch_id']
                or frozen.get('initial_revision_id')!=source.get('scene_revision_id')): return False
            revision_ids=[x.get('id') for x in frozen.get('initial_ancestry',[]) if isinstance(x,dict)]
            parent_snapshot=frozen.get('parent_snapshot')
            if not isinstance(parent_snapshot,dict): return False
            for head in parent_snapshot.values():
                if not isinstance(head,dict): return False
                revision_ids.extend(value for value in head.values() if value is not None)
            revisions={r.id:r for r in db.scalars(select(literature.Revision).where(literature.Revision.id.in_(revision_ids)))}
            scene_branch_contract.verify_archive(frozen,revisions)
        elif value.get('branch_ancestry') is not None or initial.get('scene_branch_pipeline') is not None:
            return False
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False
