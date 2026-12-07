"""Frozen branch contract: specialist reports are observations, never verdicts."""
from . import lqe_specialists

METHOD='branch-observations-v2'


def valid(routing):
    from .jobs import quality_identity_overlap
    try:
        bindings=routing['bindings']; passes=lqe_specialists.passes(bindings)
        roles=['writer','extractor','continuity_reviewer','style_reviewer',*passes,'quality','quality_verifier','literary_critic']
        if (routing.get('branch_observations_method')!=METHOD or not routing.get('scene_branch_pipeline')
            or not routing.get('specialists') or lqe_specialists.terminal(bindings)!='final_reviewer'
            or not passes or 'literary_critic' not in passes or bindings['quality']!=bindings['final_reviewer']):
            return False
        for role in roles:
            item=bindings.get(role)
            if (not isinstance(item,dict) or item.get('provider') not in {'ollama','openai','deepseek','gigachat'}
                or not item.get('model') or not item.get('resolved_model') or not item.get('family') or item.get('fallbacks')):
                return False
        writer=bindings['writer']; primary=bindings['quality']; verifier=bindings['quality_verifier']
        role=routing.get('quality_verifier_role')
        if not isinstance(role,str) or bindings.get(role)!=verifier: return False
        critic=bindings['literary_critic']
        if (quality_identity_overlap(writer,primary) or quality_identity_overlap(writer,verifier)
            or quality_identity_overlap(primary,verifier) or quality_identity_overlap(writer,critic)
            or any(quality_identity_overlap(bindings[role],verifier) for role in passes)):
            return False
        return True
    except (ValueError,TypeError,KeyError,AttributeError):
        return False
