"""Experimental content-bound continuation immediately after a writer.

This does not carry any model review result or publication authority. The
writer transition must be independently portable and the draft must still be
the exact head. All following stages are run afresh.
"""
import copy
import hashlib
from types import SimpleNamespace

from sqlalchemy import select

from . import literature, scene_pipeline_intent, scene_stage_evidence, scene_writer_provenance

METHOD = 'writer-resume-v1'


def author_identity(db, origin, *, require_current=True):
    """Return only the original author identified by a verified writer receipt."""
    if not origin or not scene_writer_provenance.valid_single_writer_history(
        db,origin,origin.source,origin.stage,origin.fence,require_current=require_current):
        raise ValueError('Не подтверждён исходный автор')
    rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
        scene_stage_evidence.SceneStageEvidence.run_id==origin.id)).all()
    transitions=[x for x in rows if x.kind=='transition']
    receipts=[x for x in rows if x.kind=='receipt' and len(transitions)==1 and x.fence==transitions[0].fence]
    raw=receipts[0].data.get('response') if len(receipts)==1 and isinstance(receipts[0].data,dict) else None
    if not scene_writer_provenance.provider_receipt(raw) or not isinstance(raw,dict):
        raise ValueError('Не подтверждён ответ автора')
    identity={key:raw.get(key) for key in ('provider','model','actual_model')}
    if any(not isinstance(value,str) or not value.strip() for value in identity.values()):
        raise ValueError('Не подтверждена фактическая модель автора')
    return {'role':'writer','status':'succeeded',**identity}


def equivalent_source(before, after, verified_author):
    """Permit only freshly derived attribution for the same verified Ollama writer."""
    if before==after: return True
    if (not isinstance(before,dict) or not isinstance(after,dict) or not isinstance(verified_author,dict)
        or before.get('provider')!='ollama' or after.get('provider')!='ollama'
        or verified_author.get('provider')!='ollama' or before.get('ollama_author') is not None):
        return False
    from .lqe_independent import model_name
    expected={'model':model_name(verified_author.get('model')),
              'actual_model':model_name(verified_author.get('actual_model'))}
    return bool(all(expected.values()) and after.get('ollama_author')==expected
                and {k:v for k,v in before.items() if k!='ollama_author'}==
                    {k:v for k,v in after.items() if k!='ollama_author'})


def reviewers_resolved_independent(db, origin, routing):
    """Screen every configured reviewer/fallback against the writer's actual model.

    This is only a pre-dispatch screen. It cannot replace comparison with the
    actual model returned by each future reviewer, so those calls remain closed.
    """
    from .scene_review_provenance import different_writer_model
    if not isinstance(routing,dict) or not isinstance(routing.get('sequence'),list):
        return False
    bindings=routing.get('bindings')
    if not isinstance(bindings,dict): return False
    for role in ('continuity_reviewer','style_reviewer','quality','quality_verifier'):
        if role not in routing['sequence']: continue
        binding=bindings.get(role)
        if not isinstance(binding,dict) or not isinstance(binding.get('fallbacks',[]),list): return False
        for choice in [binding,*binding.get('fallbacks',[])]:
            if (not isinstance(choice,dict) or not isinstance(choice.get('resolved_model'),str)
                or not choice['resolved_model'].strip()
                or not different_writer_model(db,origin,{'resolved_model':choice['resolved_model']})):
                return False
    return True


def snapshot(db, origin, current, key, *, require_current=True, allow_consumed=False):
    # A paused writer can be handed over only immediately after its single
    # completed writer call, before any subsequent stage or ambiguous result.
    paused_writer=(origin.status=='paused_user' or (allow_consumed and origin.status=='cancelled'))
    safe_paused=(paused_writer and origin.error is None and origin.stage==1 and isinstance(origin.steps,list)
                 and len(origin.steps)==1 and origin.steps[0].get('role')=='writer'
                 and origin.steps[0].get('status')=='succeeded'
                 and origin.steps[0].get('error') is None)
    if (origin.id == current.id or origin.kind != 'write' or current.kind != 'write'
        or origin.project_id != current.project_id or origin.scene_id != current.scene_id
        or not ((origin.status=='succeeded' and origin.error is None) or safe_paused)
        or current.retry_of != origin.id or not isinstance(origin.source, dict)
        or not origin.source.get('text', '').strip()
        or not equivalent_source(origin.source,current.source,author_identity(db,origin,require_current=require_current))
        or not isinstance(origin.routing, dict) or not isinstance(current.routing, dict)
        or not isinstance(origin.routing.get('sequence'), list)
        or not origin.routing['sequence'] or origin.routing['sequence'][0] != 'writer'
        or current.routing.get('sequence') != origin.routing['sequence'][1:]
        or current.stage != 0 or current.steps != [] or not isinstance(origin.steps, list)
        or not isinstance(origin.instructions, str) or current.instructions != origin.instructions
        or not scene_pipeline_intent.non_google_routes(origin.routing)
        or not scene_pipeline_intent.non_google_routes(current.routing)
        or any(origin.routing.get(k) != current.routing.get(k) for k in
               ('bindings', 'configuration', 'preset', 'sources', 'software_version',
                'scene_branch_pipeline', 'branch_writer_guard_method', 'batch_draft'))
        or (require_current and (not scene_writer_provenance.ENABLED or not scene_stage_evidence.ENABLED))
        or not scene_writer_provenance.valid_single_writer_history(
            db, origin, origin.source, origin.stage, origin.fence, require_current=require_current)
        or not reviewers_resolved_independent(db,origin,current.routing)):
        raise ValueError('Не подтверждён переход после написания')
    rows = db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
        scene_stage_evidence.SceneStageEvidence.run_id == origin.id,
        scene_stage_evidence.SceneStageEvidence.kind == 'transition')).all()
    if len(rows) != 1:
        raise ValueError('Не найден результат написания')
    row = rows[0]
    return {'version': METHOD, 'project_id': origin.project_id, 'scene_id': origin.scene_id,
            'origin_run_id': origin.id, 'run_id': current.id, 'target_stage': 1,
            'writer_transition_id': row.id, 'writer_transition_hash': row.data_hash,
            'source_hash': literature.manifest_hash(current.source),
            'routing_hash': literature.manifest_hash(current.routing),
            'origin_steps_hash': literature.manifest_hash(origin.steps), 'body_hash': current.body_hash,
            'instructions_hash': hashlib.sha256(current.instructions.encode()).hexdigest(),
            'key_hash': hashlib.sha256(key.encode()).hexdigest(), 'prefix': copy.deepcopy(current.steps)}


def valid(db, origin, current, row, *, require_current=True, completing_guard_id=None):
    if not isinstance(current.request_key, str) or not current.request_key:
        return False
    # The new Run accumulates its own steps; the immutable intent binds its
    # initial empty prefix, not later stage records.
    initial = SimpleNamespace(**{key: getattr(current, key) for key in (
        'id', 'kind', 'project_id', 'scene_id', 'retry_of', 'source', 'routing', 'instructions', 'body_hash')},
        stage=0, steps=[])
    try:
        # A branch continuation owns a new disclosure fence, not the writer's
        # old one. Verify the writer historically, then validate the original
        # ancestry using the *current* run that owns the completing fence.
        guarded_branch = bool(completing_guard_id and current.source.get('branch_id'))
        if guarded_branch:
            from . import scene_branch_contract
            original_intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
                scene_pipeline_intent.ScenePipelineIntent.run_id==origin.id))
            if (not original_intent or not isinstance(original_intent.intent,dict)
                or not scene_branch_contract.current(db,current,original_intent.intent.get('branch_ancestry'),
                                                     completing_fence_id=completing_guard_id)):
                return False
        expected = snapshot(db, origin, initial, current.request_key,
                            require_current=require_current and not guarded_branch,allow_consumed=True)
        return (row.project_id == current.project_id and row.run_id == current.id
                and row.origin_run_id == origin.id and row.target_stage == 1
                and row.intent == expected and row.intent_hash == literature.manifest_hash(expected)
                and isinstance(current.steps, list) and type(current.stage) is int
                and 0 <= current.stage <= len(current.routing['sequence']))
    except (ValueError, TypeError, KeyError, AttributeError):
        return False


def stage_predecessor(db, current, role, *, completing_guard_id=None):
    """Verify a carried author and the exact durable prefix for a later call."""
    from . import jobs, scene_resume
    link=db.scalar(select(scene_resume.SceneResumeIntent).where(scene_resume.SceneResumeIntent.run_id==current.id))
    if (not link or not isinstance(link.intent,dict) or link.intent.get('version')!=METHOD
        or not scene_resume.valid(db,current,link,completing_guard_id=completing_guard_id)):
        return False
    origin=db.get(jobs.Run,link.origin_run_id)
    if not origin: return False
    if role=='extractor': return True
    if role=='continuity_reviewer': return extractor_predecessor(db,current)
    if role=='style_reviewer': return continuity_predecessor(db,current,origin)
    if role=='quality': return style_predecessor(db,current,origin)
    if role=='quality_verifier': return quality_predecessor(db,current,origin)
    return False


def extractor_predecessor(db, current):
    """Verify the complete post-resume extraction, without trusting Run.steps alone."""
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage
    from .portable_story_event import FACT_FIELDS
    try:
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==current.id))
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==current.id)).all()
        results=[row for row in rows if row.kind=='extract_result']
        if not intent or len(results)!=1 or not isinstance(results[0].data,dict): return False
        result=results[0]; group=[row for row in rows if row.fence==result.fence]
        starts=[row for row in group if row.kind=='start']
        receipts=[row for row in group if row.kind=='receipt']
        if (len(starts)!=1 or len(receipts)!=1 or not isinstance(starts[0].data,dict)
            or starts[0].data.get('role')!='extractor' or starts[0].data.get('source')!=current.source
            or type(starts[0].data.get('stage_index')) is not int
            or starts[0].data['stage_index']>=current.stage
            or not scene_writer_provenance.provider_receipt(receipts[0].data.get('response'))):
            return False
        record=result.data.get('record'); facts=result.data.get('facts')
        if (not isinstance(record,dict) or not isinstance(facts,list)
            or record.get('extraction',{}).get('status')!='PROPOSED' or record.get('extraction',{}).get('rejected')
            or sum(step==record for step in current.steps)!=1): return False
        ids=[saved.get('id') for saved in facts if isinstance(saved,dict)]
        if len(ids)!=len(facts) or len(set(ids))!=len(ids) or any(not isinstance(item,str) for item in ids): return False
        if any(isinstance(item,literature.Fact) and item.id in ids
               for collection in (db.dirty,db.new,db.deleted) for item in collection): return False
        with db.no_autoflush:
            locked=(db.scalars(select(literature.Fact).where(literature.Fact.id.in_(ids)).order_by(literature.Fact.id)
                .with_for_update(skip_locked=True).execution_options(populate_existing=True)).all() if ids else [])
        by_id={fact.id:fact for fact in locked}
        if len(by_id)!=len(ids): return False
        for saved in facts:
            fact=by_id.get(saved['id'])
            if not fact or any(getattr(fact,key)!=saved[key] for key in FACT_FIELDS): return False
        revision=db.get(literature.Revision,current.source['scene_revision_id'])
        accepted_id=starts[0].data.get('accepted_revision_id')
        accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
        portable=capture_intent(db,intent,current,revision)
        capture_stage(group,portable,revision,accepted_revision=accepted)
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def continuity_predecessor(db, current, origin):
    """Lock and replay the continuity result before and after the style call."""
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage
    from . import scene_review_provenance
    try:
        if not extractor_predecessor(db,current): return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==current.id))
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==current.id)).all()
        results=[x for x in rows if x.kind=='review_result' and isinstance(x.data,dict)
                 and x.data.get('method')=='scene-continuity-result-v1']
        extracts=[x for x in rows if x.kind=='extract_result']
        if not intent or len(results)!=1 or len(extracts)!=1: return False
        result=results[0]; group=[x for x in rows if x.fence==result.fence]
        starts=[x for x in group if x.kind=='start']; receipts=[x for x in group if x.kind=='receipt']
        if (len(starts)!=1 or len(receipts)!=1 or extracts[0].fence>=result.fence
            or starts[0].data.get('role')!='continuity_reviewer'
            or starts[0].data.get('source')!=current.source
            or type(starts[0].data.get('stage_index')) is not int
            or starts[0].data['stage_index']>=current.stage): return False
        raw=receipts[0].data.get('response'); record=result.data.get('record'); saved=result.data.get('validation')
        if (not scene_writer_provenance.provider_receipt(raw) or not isinstance(raw,dict)
            or not scene_review_provenance.different_writer_model(db,origin,{'model':raw.get('actual_model')})
            or not isinstance(record,dict) or not isinstance(saved,dict)
            or sum(step==record for step in current.steps)!=1): return False
        if any(isinstance(item,literature.Validation) and item.id==saved.get('id')
               for collection in (db.dirty,db.new,db.deleted) for item in collection): return False
        with db.no_autoflush:
            validation=db.scalar(select(literature.Validation).where(literature.Validation.id==saved.get('id'))
                                 .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if not validation or any(getattr(validation,k)!=saved[k] for k in
            ('id','project_id','scene_id','revision_id','status','coverage','issues')): return False
        revision=db.get(literature.Revision,current.source['scene_revision_id'])
        accepted_id=starts[0].data.get('accepted_revision_id')
        accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
        portable=capture_intent(db,intent,current,revision)
        capture_stage(group,portable,revision,accepted_revision=accepted)
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def style_predecessor(db, current, origin):
    """Replay both reviewers and hold their saved reports through commit."""
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage
    from . import scene_review_provenance
    try:
        if not continuity_predecessor(db,current,origin): return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==current.id))
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==current.id)).all()
        styles=[x for x in rows if x.kind=='review_result' and isinstance(x.data,dict)
                and x.data.get('method')=='scene-style-result-v1']
        prior=[x for x in rows if x.kind=='review_result' and isinstance(x.data,dict)
               and x.data.get('method')=='scene-continuity-result-v1']
        if not intent or len(styles)!=1 or len(prior)!=1: return False
        result=styles[0]; group=[x for x in rows if x.fence==result.fence]
        starts=[x for x in group if x.kind=='start']; receipts=[x for x in group if x.kind=='receipt']
        if (len(starts)!=1 or len(receipts)!=1 or prior[0].fence>=result.fence
            or starts[0].data.get('role')!='style_reviewer' or starts[0].data.get('source')!=current.source
            or type(starts[0].data.get('stage_index')) is not int or starts[0].data['stage_index']>=current.stage
            or not isinstance(starts[0].data.get('predecessor_snapshot'),list)
            or sum(step==prior[0].data.get('record') for step in starts[0].data['predecessor_snapshot'])!=1): return False
        raw=receipts[0].data.get('response'); record=result.data.get('record'); saved=result.data.get('validation')
        if (not scene_writer_provenance.provider_receipt(raw) or not isinstance(raw,dict)
            or not scene_review_provenance.different_writer_model(db,origin,{'model':raw.get('actual_model')})
            or not isinstance(record,dict) or not isinstance(saved,dict)
            or sum(step==record for step in current.steps)!=1): return False
        if any(isinstance(item,literature.Validation) and item.id==saved.get('id')
               for collection in (db.dirty,db.new,db.deleted) for item in collection): return False
        with db.no_autoflush:
            validation=db.scalar(select(literature.Validation).where(literature.Validation.id==saved.get('id'))
                                 .with_for_update(skip_locked=True).execution_options(populate_existing=True))
        if not validation or any(getattr(validation,k)!=saved[k] for k in
            ('id','project_id','scene_id','revision_id','status','coverage','issues')): return False
        revision=db.get(literature.Revision,current.source['scene_revision_id'])
        accepted_id=starts[0].data.get('accepted_revision_id')
        accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
        portable=capture_intent(db,intent,current,revision)
        capture_stage(group,portable,revision,accepted_revision=accepted)
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False


def quality_predecessor(db, current, origin):
    """Replay the primary literary result and its reviewed inputs."""
    from .portable_scene_pipeline_intent import capture as capture_intent
    from .portable_scene_stage import capture as capture_stage
    from . import scene_review_provenance
    try:
        if not style_predecessor(db,current,origin): return False
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==current.id))
        rows=db.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==current.id)).all()
        quality=[x for x in rows if x.kind=='quality_result' and isinstance(x.data,dict)
                 and x.data.get('method')=='scene-quality-result-v1']
        styles=[x for x in rows if x.kind=='review_result' and isinstance(x.data,dict)
                and x.data.get('method')=='scene-style-result-v1']
        if not intent or len(quality)!=1 or len(styles)!=1: return False
        result=quality[0]; group=[x for x in rows if x.fence==result.fence]
        starts=[x for x in group if x.kind=='start']; receipts=[x for x in group if x.kind=='receipt']
        if (len(starts)!=1 or len(receipts)!=1 or styles[0].fence>=result.fence
            or starts[0].data.get('role')!='quality' or starts[0].data.get('source')!=current.source
            or type(starts[0].data.get('stage_index')) is not int or starts[0].data['stage_index']>=current.stage
            or not isinstance(starts[0].data.get('predecessor_snapshot'),list)
            or sum(step==styles[0].data.get('record') for step in starts[0].data['predecessor_snapshot'])!=1): return False
        raw=receipts[0].data.get('response'); record=result.data.get('record')
        if (not scene_writer_provenance.provider_receipt(raw) or not isinstance(raw,dict)
            or not scene_review_provenance.different_writer_model(db,origin,{'model':raw.get('actual_model')})
            or not isinstance(record,dict) or sum(step==record for step in current.steps)!=1): return False
        revision=db.get(literature.Revision,current.source['scene_revision_id'])
        accepted_id=starts[0].data.get('accepted_revision_id')
        accepted=db.get(literature.Revision,accepted_id) if accepted_id else None
        portable=capture_intent(db,intent,current,revision)
        capture_stage(group,portable,revision,accepted_revision=accepted)
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False
