"""Recompute an LQE observation from a frozen response; never authorize reuse."""
from . import literature, lqe_quality, scene_stage_evidence


def verify_primary(plan,raw,record,revision):
    """Check a single non-specialist literary result against its exact input."""
    try:
        source=plan['source']; routing=plan['routing']
        if routing.get('specialists'):
            raise ValueError('Specialist reports require their own provenance')
        output=lqe_quality.QualityReview.model_validate_json(raw['raw_response']).model_dump()
        values=routing.get('configuration',{}).get('policies',{}).get('values',{})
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
        if routing.get('specialists') or not isinstance(previous,list):
            raise ValueError('Specialist reports require their own provenance')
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
