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
