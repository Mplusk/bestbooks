"""Synthetic v2 observations never supply a publication verdict."""
import copy
from types import SimpleNamespace
import pytest
from bookfactory import branch_observations, lqe_independent, lqe_specialists, literature


def route():
    def b(model): return {'provider':'ollama','model':model,'resolved_model':model,'family':'test','fallbacks':[]}
    bindings={'writer':b('glm'),'style_reviewer':b('glm'),'extractor':b('flash'),
        'continuity_reviewer':b('deepseek'),'dialogue_expert':b('glm'),'plot_expert':b('deepseek'),
        'literary_critic':b('kimi'),'final_reviewer':b('deepseek'),'quality':b('deepseek'),
        'quality_verifier':b('flash')}
    return {'branch_observations_method':branch_observations.METHOD,'scene_branch_pipeline':'branch',
            'specialists':{'synthetic':True},'quality_verifier_role':'extractor','bindings':bindings}


def test_observations_contract_rejects_unproven_pair_or_route():
    value=route(); assert branch_observations.valid(value)
    for mutate in (
        lambda x:x.pop('branch_observations_method'),
        lambda x:x['bindings']['quality_verifier'].update(model='glm',resolved_model='glm'),
        lambda x:x['bindings']['literary_critic'].update(model='glm',resolved_model='glm'),
        lambda x:x['bindings']['quality'].update(provider='gemini'),
        lambda x:x['bindings']['dialogue_expert'].update(fallbacks=[{'model':'other'}]),
        lambda x:x.update(quality_verifier_role='writer'),
    ):
        changed=copy.deepcopy(value);mutate(changed)
        assert not branch_observations.valid(changed)


def test_high_advisory_is_excluded_from_required_literary_evidence():
    source={'scene_revision_id':'rev','text':'Кот у окна.'}
    common={'status':'succeeded','target_revision_id':'rev','source_manifest_hash':literature.manifest_hash(source)}
    steps=[{**common,'role':'dialogue_expert','advisory':True,'output':{'findings':[{'severity':'HIGH'}]}},
           {**common,'role':'quality','quality':{'score':100},'output':{'findings':[]}}]
    primary,rows=lqe_independent.earlier(SimpleNamespace(steps=steps,source=source,routing=route()))
    assert primary['role']=='quality' and [row['role'] for row in rows]==['quality']


def test_advisory_quote_must_be_real_and_unique():
    report={'coverage':{'criterion':'dialogue','status':'CHECKED','quote':'Несуществующий фрагмент','reason':'Тест'},
            'checks':[],'findings':[]}
    with pytest.raises(ValueError): lqe_specialists.validate('dialogue_expert','Кот у окна.',report,{})
