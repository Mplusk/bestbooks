"""Recompute an LQE observation from a frozen response; never authorize reuse."""
from . import literature, lqe_quality, scene_stage_evidence


def verify_specialist(plan,raw,record,revision):
    """Recompute one specialist's exact response, without authorizing reuse."""
    from . import lqe_independent, lqe_specialists, branch_observations
    from .planning import different_models
    try:
        source=plan['source']; routing=plan['routing']; previous=plan['predecessor_snapshot']; role=plan['role']
        if (role not in lqe_specialists.passes(routing.get('bindings',{}))
            or role not in lqe_specialists.ROLES or not isinstance(previous,list)):
            raise ValueError('Specialist is not in the frozen plan')
        model=lqe_specialists.FocusReview if role in lqe_specialists.FOCUS else lqe_quality.QualityReview
        output=model.model_validate_json(raw['raw_response']).model_dump()
        policy=routing.get('configuration',{}).get('policies',{}).get('values',{})
        lqe_specialists.validate(role,source['text'],output,policy)
        if (not scene_stage_evidence.matching_actual_model(plan,raw)
            or raw.get('role')!=role or raw.get('provider')!=plan['binding'].get('provider')
            or raw.get('model')!=plan['binding'].get('model')
            or raw.get('transport') not in {'provider','test'}
            or record.get('role')!=role or record.get('status')!='succeeded' or record.get('output')!=output
            or (record.get('advisory') is not True if branch_observations.valid(routing) else 'advisory' in record)
            or any(record.get(k)!=raw.get(k) for k in ('provider','model','actual_model','transport','response_id'))
            or record.get('source_hash')!=plan['request_hash'] or record.get('prompt_sha256')!=plan['prompt_hash']
            or record.get('schema_sha256')!=plan['schema_hash']
            or raw.get('source_hash')!=plan['request_hash'] or raw.get('prompt_sha256')!=plan['prompt_hash']
            or raw.get('schema_sha256')!=plan['schema_hash']
            or record.get('target_revision_id')!=source['scene_revision_id']
            or record.get('source_manifest_hash')!=literature.manifest_hash(source)
            or not revision or revision.id!=source['scene_revision_id'] or revision.scene_id!=source['scene_id']
            or revision.text!=source['text'] or revision.sha256!=literature.digest(revision.text)):
            raise ValueError('Specialist result does not match the request')
        creators=[step for step in previous if isinstance(step,dict) and step.get('role') in {'writer','editor'}
                  and step.get('status')=='succeeded']
        if creators and not branch_observations.valid(routing):
            author=creators[-1]
            if (not different_models(author,record) or not lqe_independent.model_name(author.get('actual_model'))
                or lqe_independent.model_name(author.get('actual_model'))==lqe_independent.model_name(record.get('actual_model'))):
                raise ValueError('Specialist is not independent from the author')
        elif not creators and not branch_observations.valid(routing) and not lqe_independent.independent_source_author(source,record):
            raise ValueError('Specialist is not independent from the source author')
    except Exception as exc:
        raise ValueError('Specialist result is not supported by its receipt') from exc
    return True


def verify_primary(plan,raw,record,revision):
    """Recompute a literary result and any frozen specialist combination."""
    try:
        source=plan['source']; routing=plan['routing']
        output=lqe_quality.QualityReview.model_validate_json(raw['raw_response']).model_dump()
        values=routing.get('configuration',{}).get('policies',{}).get('values',{})
        if routing.get('specialists'):
            from types import SimpleNamespace
            from . import lqe_specialists
            prior=lqe_specialists.previous(SimpleNamespace(source=source,routing=routing,steps=plan['predecessor_snapshot']))
            if (record.get('reviewer_output')!=output or record.get('reviewer_role')!=lqe_specialists.terminal(routing['bindings'])
                or record.get('specialist_hashes')!=[literature.manifest_hash(step) for step in prior]):
                raise ValueError('Specialist combination is not tied to its inputs')
            from . import branch_observations
            if not branch_observations.valid(routing):
                output=lqe_specialists.combine(source['text'],output,prior,values)
        assessed=lqe_quality.assess(source['text'],output,values)
        if (plan['role']!='quality' or not scene_stage_evidence.matching_actual_model(plan,raw)
            or record.get('role')!='quality' or record.get('status')!='succeeded'
            or record.get('output')!=output or record.get('quality')!=assessed
            or any(record.get(k)!=raw.get(k) for k in ('provider','model','actual_model','transport','response_id'))
            or record.get('source_hash')!=plan['request_hash'] or record.get('prompt_sha256')!=plan['prompt_hash']
            or record.get('schema_sha256')!=plan['schema_hash']
            or record.get('target_revision_id')!=source['scene_revision_id']
            or record.get('source_manifest_hash')!=literature.manifest_hash(source)
            or not revision or revision.id!=source['scene_revision_id'] or revision.scene_id!=source['scene_id']
            or revision.text!=source['text'] or revision.sha256!=literature.digest(revision.text)):
            raise ValueError('LQE result is not supported by its receipt')
    except Exception as exc:
        raise ValueError('LQE result is not supported by its receipt') from exc
    return True


def verify_independent(plan,raw,record,revision,*,verified_author=None):
    """Recompute both blind LQE assessments and require distinct models."""
    from types import SimpleNamespace
    from . import lqe_independent
    try:
        source=plan['source']; routing=plan['routing']; previous=plan['predecessor_snapshot']
        if not isinstance(previous,list):
            raise ValueError('Literary predecessor history is missing')
        output=lqe_quality.QualityReview.model_validate_json(raw['raw_response']).model_dump()
        if (plan['role']!='quality_verifier' or not scene_stage_evidence.matching_actual_model(plan,raw)
            or record.get('role')!='quality_verifier' or record.get('status')!='succeeded'
            or record.get('output')!=output
            or any(record.get(k)!=raw.get(k) for k in ('provider','model','actual_model','transport','response_id'))
            or record.get('source_hash')!=plan['request_hash'] or record.get('prompt_sha256')!=plan['prompt_hash']
            or record.get('schema_sha256')!=plan['schema_hash']
            or record.get('target_revision_id')!=source['scene_revision_id']
            or record.get('source_manifest_hash')!=literature.manifest_hash(source)
            or not revision or revision.id!=source['scene_revision_id'] or revision.scene_id!=source['scene_id']
            or revision.text!=source['text'] or revision.sha256!=literature.digest(revision.text)):
            raise ValueError('Independent LQE does not match the request')
        frozen=SimpleNamespace(source=source,routing=routing,steps=[*previous,record])
        primary,_,checked=lqe_independent.assess(frozen,record,verified_author=verified_author)
        if (record.get('verification_quality')!=checked
            or record.get('verified_quality_hash')!=literature.manifest_hash(primary)):
            raise ValueError('Independent LQE does not match its saved result')
    except Exception as exc:
        raise ValueError('Independent LQE is not supported by its receipt') from exc
    return True
