"""Qualification of terminal-only branch results; synthetic records only."""
import copy
from types import SimpleNamespace

from bookfactory import campaigns, jobs, qualification, scene_branch_contract, scene_stage_evidence


def test_terminal_only_final_reviewer_qualifies_without_trusting_test_transport(monkeypatch):
    roles=('writer','extractor','continuity_reviewer','style_reviewer','editor','final_reviewer')
    configured={role:{'provider':'ollama','model':role,'resolved':role} for role in roles}
    config={'bindings':configured}
    frozen={role:{'provider':'ollama','model':role,'resolved_model':role} for role in roles}
    frozen['quality']=copy.deepcopy(frozen['final_reviewer'])
    frozen['quality_verifier']=copy.deepcopy(frozen['continuity_reviewer'])
    routing={'qualification_hash':qualification.manifest_hash(config),
             'scene_branch_pipeline':scene_branch_contract.METHOD,'bindings':frozen,
             'quality_verifier_role':'continuity_reviewer'}
    def result(role,model=None):
        name=model or role
        return {'role':role,'status':'succeeded','provider':'ollama','model':name,
                'actual_model':name,'transport':'provider'}
    run=SimpleNamespace(status='succeeded',project_id='project',routing=routing,
        steps=[result('writer'),result('extractor'),result('continuity_reviewer'),
               result('style_reviewer'),result('quality','final_reviewer'),
               result('quality_verifier','continuity_reviewer'),{'role':'final_validate','status':'PASS'}])
    monkeypatch.setattr(qualification,'configuration',lambda *_:config)
    monkeypatch.setattr(qualification,'current',lambda *_:{'status':'qualified'})
    monkeypatch.setattr(scene_stage_evidence,'ENABLED',False)
    assert jobs.normalized_terminal_quality(routing,configured,run.steps[4])
    assert qualification.qualifies_for_automatic_acceptance(None,run,'book')
    assert campaigns.provider_steps_verified(run)
    marked=copy.deepcopy(run); marked.steps[4]['reviewer_role']='final_reviewer'
    assert qualification.qualifies_for_automatic_acceptance(None,marked,'book')
    marked.steps[4]['transport']='test'
    assert not qualification.qualifies_for_automatic_acceptance(None,marked,'book')

    for field,value in [('transport','test'),('actual_model','different'),('model','different'),('fallback_index',0)]:
        changed=copy.deepcopy(run); changed.steps[4][field]=value
        assert not qualification.qualifies_for_automatic_acceptance(None,changed,'book')
    for field,value in [('scene_branch_pipeline',None),('specialists',{} )]:
        changed=copy.deepcopy(run); changed.routing[field]=value
        assert not qualification.qualifies_for_automatic_acceptance(None,changed,'book')
    changed=copy.deepcopy(run); changed.routing['bindings']['quality']['model']='different'
    assert not qualification.qualifies_for_automatic_acceptance(None,changed,'book')
    changed=copy.deepcopy(run); changed.routing['bindings']['final_reviewer']['resolved_model']=None
    assert not qualification.qualifies_for_automatic_acceptance(None,changed,'book')
