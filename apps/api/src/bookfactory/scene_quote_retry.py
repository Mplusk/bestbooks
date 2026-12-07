"""Immutable proof for one rejected literary quotation and one retry.

This module never sends requests and never treats a rejected response as a
literary result. The caller holds the Run/project and configuration barriers.
"""
import copy

from sqlalchemy import select

from . import literature, lqe_quality, scene_pipeline_intent, scene_stage_evidence as evidence

REJECT_METHOD = 'scene-quote-reject-v1'
RETRY_METHOD = 'scene-quote-retry-v1'
ROLES = frozenset({'quality', 'quality_verifier'})


def supports(run,role):
    """Only protected main-branch LQE without specialist combinations."""
    try:
        return bool(evidence.ENABLED and run.kind=='write' and role in ROLES
            and isinstance(run.source,dict) and run.source.get('branch_id') is None
            and isinstance(run.routing,dict) and not run.routing.get('specialists')
            and not run.routing.get('scene_branch_pipeline')
            and run.routing.get('scene_pipeline')==scene_pipeline_intent.METHOD
            and type(run.stage) is int and run.routing.get('sequence',[])[run.stage:run.stage+1]==[role])
    except (ValueError,TypeError,AttributeError):
        return False


def verify_rejection(plan, raw, record, revision):
    """Recompute InvalidQuote from the exact frozen response and revision."""
    from . import lqe_independent
    try:
        source=plan['source']; routing=plan['routing']; role=plan['role']
        if (role not in ROLES or not isinstance(source,dict) or source.get('branch_id') is not None
            or not isinstance(routing,dict) or routing.get('specialists') or routing.get('scene_branch_pipeline')
            or not isinstance(raw,dict) or not isinstance(record,dict)
            or not isinstance(raw.get('raw_response'),str)):
            raise ValueError('Unsupported quotation rejection')
        output=lqe_quality.QualityReview.model_validate_json(raw['raw_response']).model_dump()
        if (not evidence.matching_actual_model(plan,raw)
            or raw.get('role')!=role or raw.get('provider')!=plan['binding'].get('provider')
            or raw.get('model')!=plan['binding'].get('model') or raw.get('transport') not in {'provider','test'}
            or record.get('role')!=role or record.get('status')!='invalid_quote'
            or record.get('output')!=output or record.get('stage_index')!=plan.get('stage_index')
            or any(record.get(k)!=raw.get(k) for k in ('provider','model','actual_model','transport','response_id'))
            or record.get('source_hash')!=plan['request_hash'] or record.get('prompt_sha256')!=plan['prompt_hash']
            or record.get('schema_sha256')!=plan['schema_hash']
            or raw.get('source_hash')!=plan['request_hash'] or raw.get('prompt_sha256')!=plan['prompt_hash']
            or raw.get('schema_sha256')!=plan['schema_hash']
            or record.get('revision_id')!=source.get('scene_revision_id')
            or record.get('target_revision_id')!=source.get('scene_revision_id')
            or record.get('source_manifest_hash')!=literature.manifest_hash(source)
            or (role=='quality_verifier' and (routing.get('quality_verifier_method')!=lqe_independent.BLIND_REVIEW_METHOD
                or record.get('independent_review_method')!=routing.get('quality_verifier_method')))
            or not revision or revision.id!=source.get('scene_revision_id') or revision.scene_id!=source.get('scene_id')
            or revision.text!=source.get('text') or revision.sha256!=literature.digest(revision.text)
            or record.get('retry_instruction') not in (None,lqe_quality.QUOTE_RETRY)):
            raise ValueError('Rejected quotation does not match its receipt')
        policy=routing.get('configuration',{}).get('policies',{}).get('values',{})
        try:
            lqe_quality.assess(source['text'],output,policy)
        except lqe_quality.InvalidQuote as exc:
            if record.get('reason')!=str(exc):
                raise ValueError('Quotation rejection reason changed') from exc
            return True
        raise ValueError('Response does not contain an invalid quotation')
    except (KeyError,TypeError,AttributeError,UnicodeError) as exc:
        raise ValueError('Invalid quotation rejection evidence') from exc


def _parts(db,run,fence):
    """Validate immutable request/response links, including a completed fence."""
    from . import specialist_source_guard
    start=evidence._checked_row(db,run.id,fence,'start')
    plan=evidence._checked_row(db,run.id,fence,'plan')
    dispatch=evidence._checked_row(db,run.id,fence,'dispatch')
    wire=evidence._checked_row(db,run.id,fence,'wire')
    receipt=evidence._checked_row(db,run.id,fence,'receipt')
    p=plan.data; d=dispatch.data; w=wire.data; receipt_data=receipt.data
    intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(
        scene_pipeline_intent.ScenePipelineIntent.run_id==run.id))
    if (any(row.project_id!=run.project_id for row in (start,plan,dispatch,wire,receipt))
        or not intent or not scene_pipeline_intent.valid(db,run,intent)
        or p.get('run_id')!=run.id or p.get('project_id')!=run.project_id
        or p.get('scene_id')!=run.scene_id or p.get('fence')!=fence
        or p.get('intent_id')!=intent.id or p.get('intent_hash')!=intent.intent_hash
        or start.data.get('body_hash')!=run.body_hash
        or not isinstance(p.get('payload'),str) or not isinstance(p.get('prompt'),str)
        or any(p.get(k)!=v for k,v in evidence._hashes(p['payload'],p['prompt'],p.get('schema')).items())
        or any(d.get(k)!=p.get(k) for k in ('request_hash','prompt_hash','schema_hash'))
        or d.get('plan_id')!=plan.id or d.get('plan_hash')!=plan.data_hash
        or w.get('plan_id')!=plan.id or w.get('plan_hash')!=plan.data_hash
        or w.get('dispatch_id')!=dispatch.id or w.get('dispatch_hash')!=dispatch.data_hash
        or w.get('verification')!='unverified_adapter_metadata' or not w.get('wire',{}).get('within_limit')
        or receipt_data.get('plan_id')!=plan.id or receipt_data.get('plan_hash')!=plan.data_hash
        or receipt_data.get('dispatch_id')!=dispatch.id or receipt_data.get('dispatch_hash')!=dispatch.data_hash
        or receipt_data.get('wire_id')!=wire.id or receipt_data.get('wire_hash')!=wire.data_hash
        or any(start.data.get(k)!=p.get(k) for k in ('run_id','project_id','scene_id','fence','stage_index',
               'role','intent_id','intent_hash','source','routing','binding','predecessor_snapshot'))):
        raise ValueError('Quotation attempt evidence does not match')
    guard=db.scalar(select(specialist_source_guard.SpecialistSourceFence).where(
        specialist_source_guard.SpecialistSourceFence.run_id==run.id,
        specialist_source_guard.SpecialistSourceFence.fence==fence))
    if specialist_source_guard.required(p.get('routing'),p.get('role')):
        if (not guard or guard.project_id!=run.project_id or guard.status!='completed'
            or guard.wire_id!=wire.id or guard.wire_hash!=wire.data_hash):
            raise ValueError('Quotation attempt fence is not completed')
    elif guard is not None and (guard.project_id!=run.project_id or guard.status!='completed'
                                  or guard.wire_id!=wire.id or guard.wire_hash!=wire.data_hash):
        raise ValueError('Quotation attempt fence is inconsistent')
    return start,plan,dispatch,wire,receipt


def _same_current(run,plan,role,binding):
    p=plan.data
    if (run.kind!='write' or not isinstance(run.source,dict) or run.source.get('branch_id') is not None
        or not isinstance(run.routing,dict) or run.routing.get('specialists') or run.routing.get('scene_branch_pipeline')
        or type(run.stage) is not int or role not in ROLES
        or run.routing.get('sequence',[])[run.stage:run.stage+1]!=[role]
        or p.get('stage_index')!=run.stage or p.get('role')!=role
        or p.get('source')!=run.source or p.get('routing')!=run.routing or p.get('binding')!=binding
        or not isinstance(run.steps,list) or p.get('predecessor_snapshot')!=run.steps
        or not scene_pipeline_intent.non_google_routes(run.routing)):
        raise ValueError('Quotation retry source or route changed')


def record_rejection(db,run,fence,record):
    """Persist a real invalid response in the same transaction as its receipt."""
    start,plan,dispatch,wire,receipt=_parts(db,run,fence)
    if run.fence!=fence or run.status not in {'running','pause_requested'}:
        raise ValueError('Quotation response is not current')
    p=plan.data; role=p.get('role')
    # Depending on the worker phase, its tentative successful record may
    # already be appended. It must match exactly before removing it.
    provisional=copy.deepcopy(record); provisional['status']='succeeded'
    provisional.pop('reason',None); provisional.pop('retry_instruction',None)
    steps=run.steps
    prefix=p.get('predecessor_snapshot',[])
    pending=steps[-1] if isinstance(steps,list) and steps[:-1]==prefix and len(steps)==len(prefix)+1 else None
    if (isinstance(pending,dict) and all(provisional.get(k)==v for k,v in pending.items())
        and set(provisional)-set(pending)<=({'independent_review_method'} if role=='quality_verifier' else set())):
        from types import SimpleNamespace
        view=SimpleNamespace(**{k:getattr(run,k) for k in ('id','kind','project_id','scene_id','stage','source','routing')},
                             steps=steps[:-1])
    else:
        view=run
    _same_current(view,plan,role,p.get('binding'))
    second=bool(run.routing.get('editor_next_cycle_method')=='editor-next-cycle-prototype-v1'
                and run.routing.get('sequence',[])[:run.stage].count('editor')==2)
    evidence._checked_origin(db,plan,dispatch,provisional_scope=second)
    revision=db.get(literature.Revision,run.source['scene_revision_id'])
    verify_rejection(p,receipt.data.get('response'),record,revision)
    return evidence._append(db,run.project_id,run.id,fence,'quote_reject',{
        'method':REJECT_METHOD,'plan_id':plan.id,'plan_hash':plan.data_hash,
        'receipt_id':receipt.id,'receipt_hash':receipt.data_hash,'record':copy.deepcopy(record)})


def _verified_rejection(db,run,row,role,binding):
    if (not isinstance(row,evidence.SceneStageEvidence) or row.project_id!=run.project_id or row.run_id!=run.id
        or row.kind!='quote_reject' or not isinstance(row.data,dict)
        or literature.manifest_hash(row.data)!=row.data_hash
        or set(row.data)!={'method','plan_id','plan_hash','receipt_id','receipt_hash','record'}
        or row.data.get('method')!=REJECT_METHOD):
        raise ValueError('Invalid quotation rejection sidecar')
    start,plan,dispatch,wire,receipt=_parts(db,run,row.fence)
    if (row.data.get('plan_id')!=plan.id or row.data.get('plan_hash')!=plan.data_hash
        or row.data.get('receipt_id')!=receipt.id or row.data.get('receipt_hash')!=receipt.data_hash):
        raise ValueError('Quotation rejection sidecar changed')
    _same_current(run,plan,role,binding)
    verify_rejection(plan.data,receipt.data.get('response'),row.data.get('record'),
                     db.get(literature.Revision,run.source['scene_revision_id']))
    return start,plan


def prior_rejection(db,run,role,binding):
    """Find exactly one verified rejection before any subsequent attempt."""
    rows=db.scalars(select(evidence.SceneStageEvidence).where(
        evidence.SceneStageEvidence.run_id==run.id,evidence.SceneStageEvidence.kind=='quote_reject')).all()
    if any(not isinstance(row.data,dict) or not isinstance(row.data.get('record'),dict)
           or type(row.data['record'].get('stage_index')) is not int for row in rows):
        raise ValueError('Malformed quotation rejection')
    matches=[row for row in rows if row.data['record']['stage_index']==run.stage]
    if not matches:
        markers=db.scalars(select(evidence.SceneStageEvidence).where(
            evidence.SceneStageEvidence.run_id==run.id,evidence.SceneStageEvidence.kind=='quote_retry')).all()
        for marker in markers:
            start=evidence._checked_row(db,run.id,marker.fence,'start')
            if start.data.get('stage_index')==run.stage:
                raise ValueError('Quotation retry has no rejection')
        return None
    if len(matches)!=1: raise ValueError('Quotation retry limit reached')
    rejection=matches[0]
    if type(rejection.fence) is not int or rejection.fence!=run.fence:
        raise ValueError('Quotation rejection is not the latest attempt')
    _verified_rejection(db,run,rejection,role,binding)
    attempts=db.scalars(select(evidence.SceneStageEvidence).where(
        evidence.SceneStageEvidence.run_id==run.id,evidence.SceneStageEvidence.kind.in_(['start','quote_retry']))).all()
    for row in attempts:
        if not isinstance(row.data,dict): raise ValueError('Malformed quotation delivery history')
        if row.kind=='start' and row.data.get('stage_index')==run.stage and row.fence>rejection.fence:
            raise ValueError('A later quotation attempt already exists')
        if row.kind=='quote_retry' and row.data.get('reject_id')==rejection.id:
            raise ValueError('Quotation retry already exists')
    return rejection


def mark_retry(db,run,fence,rejection):
    """Bind the new immutable start to its one proven previous rejection."""
    if run.status!='running' or run.fence!=fence or type(fence) is not int or fence!=rejection.fence+1:
        raise ValueError('Quotation retry fence changed')
    start=evidence._checked_row(db,run.id,fence,'start'); s=start.data
    _,plan=_verified_rejection(db,run,rejection,s.get('role'),s.get('binding'))
    if (start.project_id!=run.project_id or s.get('fence')!=fence
        or s.get('source')!=run.source or s.get('routing')!=run.routing
        or s.get('stage_index')!=run.stage or s.get('predecessor_snapshot')!=run.steps
        or s.get('role')!=plan.data.get('role') or s.get('binding')!=plan.data.get('binding')):
        raise ValueError('Quotation retry start changed')
    starts=db.scalars(select(evidence.SceneStageEvidence).where(
        evidence.SceneStageEvidence.run_id==run.id,evidence.SceneStageEvidence.kind=='start',
        evidence.SceneStageEvidence.fence>rejection.fence)).all()
    if (len(starts)!=1 or starts[0].id!=start.id or db.scalar(select(evidence.SceneStageEvidence.id).where(
        evidence.SceneStageEvidence.run_id==run.id,evidence.SceneStageEvidence.kind=='quote_retry',
        evidence.SceneStageEvidence.data['reject_id'].as_string()==rejection.id)) is not None):
        raise ValueError('Quotation retry is not unique')
    return evidence._append(db,run.project_id,run.id,fence,'quote_retry',{
        'method':RETRY_METHOD,'reject_id':rejection.id,'reject_hash':rejection.data_hash,
        'reject_fence':rejection.fence,'start_id':start.id,'start_hash':start.data_hash})


def verify_retry_request(db,run,fence,role,binding,payload,prompt,schema):
    """Reject an unbound or altered retry before plan/dispatch is recorded."""
    if role not in ROLES: return True
    rows=db.scalars(select(evidence.SceneStageEvidence).where(
        evidence.SceneStageEvidence.run_id==run.id,evidence.SceneStageEvidence.kind=='quote_reject')).all()
    if any(not isinstance(row.data,dict) or not isinstance(row.data.get('record'),dict)
           or type(row.data['record'].get('stage_index')) is not int for row in rows):
        raise ValueError('Malformed quotation rejection')
    matches=[row for row in rows if row.data['record']['stage_index']==run.stage]
    marker=db.scalar(select(evidence.SceneStageEvidence).where(evidence.SceneStageEvidence.run_id==run.id,
        evidence.SceneStageEvidence.fence==fence,evidence.SceneStageEvidence.kind=='quote_retry'))
    if not matches and marker is None: return True
    if len(matches)!=1 or marker is None: raise ValueError('Quotation retry is not uniquely bound')
    rejection=matches[0]; start=evidence._checked_row(db,run.id,fence,'start')
    checked=evidence._checked_row(db,run.id,fence,'quote_retry')
    if (checked.id!=marker.id or checked.project_id!=run.project_id
        or checked.data!={'method':RETRY_METHOD,'reject_id':rejection.id,'reject_hash':rejection.data_hash,
                          'reject_fence':rejection.fence,'start_id':start.id,'start_hash':start.data_hash}
        or fence!=rejection.fence+1):
        raise ValueError('Quotation retry marker changed')
    _,previous=_verified_rejection(db,run,rejection,role,binding)
    if (start.data.get('predecessor_snapshot')!=run.steps or start.data.get('binding')!=binding
        or payload!=previous.data.get('payload') or schema!=previous.data.get('schema')
        or prompt!=previous.data.get('prompt','')+'\n'+lqe_quality.QUOTE_RETRY):
        raise ValueError('Quotation retry request changed')
    return True


def authorized_attempts(db,run,active_fence=None,*,require_current_start=False):
    """Accept only no prior send, or the one linked invalid-quote retry."""
    try:
        role=run.routing['sequence'][run.stage]
        if not supports(run,role): return False
        starts=db.scalars(select(evidence.SceneStageEvidence).where(
            evidence.SceneStageEvidence.run_id==run.id,evidence.SceneStageEvidence.kind=='start')).all()
        if any(not isinstance(row.data,dict) for row in starts): return False
        attempts=[row for row in starts if row.data.get('stage_index')==run.stage]
        rejected=db.scalars(select(evidence.SceneStageEvidence).where(
            evidence.SceneStageEvidence.run_id==run.id,evidence.SceneStageEvidence.kind=='quote_reject')).all()
        if any(not isinstance(row.data,dict) or not isinstance(row.data.get('record'),dict)
               or type(row.data['record'].get('stage_index')) is not int for row in rejected): return False
        old=[row for row in rejected if row.data['record']['stage_index']==run.stage]
        if not old:
            return (not attempts if active_fence is None else type(active_fence) is int
                    and len(attempts)<=1 and (not require_current_start or len(attempts)==1)
                    and (not attempts or attempts[0].fence==active_fence))
        if len(old)!=1: return False
        rejection=old[0]
        old_starts=[row for row in attempts if row.fence==rejection.fence]
        if len(old_starts)!=1: return False
        binding=old_starts[0].data.get('binding')
        _verified_rejection(db,run,rejection,role,binding)
        if active_fence is None:
            return bool(run.fence==rejection.fence and len(attempts)==1
                        and prior_rejection(db,run,role,binding) is not None)
        if type(active_fence) is not int or active_fence!=run.fence or active_fence!=rejection.fence+1:
            return False
        current=[row for row in attempts if row.fence==active_fence]
        if len(attempts)!=1+len(current) or len(current)>1: return False
        # start_attempt checks the boundary before creating its start. All
        # later checks must see the immutable retry link as well as the start.
        if not current: return not require_current_start
        marker=evidence._checked_row(db,run.id,active_fence,'quote_retry')
        return bool(marker.project_id==run.project_id and marker.data=={
            'method':RETRY_METHOD,'reject_id':rejection.id,'reject_hash':rejection.data_hash,
            'reject_fence':rejection.fence,'start_id':current[0].id,'start_hash':current[0].data_hash})
    except (ValueError,TypeError,KeyError,AttributeError,IndexError):
        return False


def visible_rejections(db,run):
    """Return stored rejection records for display; never mutate the Run."""
    rows=db.scalars(select(evidence.SceneStageEvidence).where(
        evidence.SceneStageEvidence.run_id==run.id,evidence.SceneStageEvidence.kind=='quote_reject')
        .order_by(evidence.SceneStageEvidence.fence)).all()
    result=[]
    for row in rows:
        if (row.project_id!=run.project_id or not isinstance(row.data,dict)
            or row.data.get('method')!=REJECT_METHOD or not isinstance(row.data.get('record'),dict)
            or literature.manifest_hash(row.data)!=row.data_hash):
            raise ValueError('Quotation rejection history is corrupted')
        result.append({**copy.deepcopy(row.data['record']),'attempt_fence':row.fence})
    return result


def visible_steps(db,run):
    """Project failures into the UI history without altering canonical steps."""
    steps=copy.deepcopy(run.steps)
    for rejected in reversed(visible_rejections(db,run)):
        index=rejected.get('stage_index')
        if type(index) is not int: raise ValueError('Invalid quotation history stage')
        at=next((i for i,item in enumerate(steps) if isinstance(item,dict)
                 and type(item.get('stage_index')) is int and item['stage_index']>=index),len(steps))
        steps.insert(at,rejected)
    return steps
