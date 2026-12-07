from types import SimpleNamespace
import pytest
from bookfactory import branch_final_stage, jobs, lqe_independent


@pytest.mark.parametrize('which', ['clear','plan','quote','finding','primary','verifier'])
def test_defer_only_when_prior_reviews_are_clear(monkeypatch,which):
    findings=[]
    plan={'status':'PASS','quote':'Текст'}
    if which=='plan': plan['status']='FAIL'
    if which=='quote': plan['quote']='Несуществующая цитата'
    if which=='finding': findings.append({'quote':'Текст','severity':'major'})
    primary={'quality':{'blockers':['проблема'] if which=='primary' else []}}
    verifier={'role':'quality_verifier','verification_quality':{'blockers':['проблема'] if which=='verifier' else []}}
    run=SimpleNamespace(source={'text':'Текст'},steps=[verifier])
    monkeypatch.setattr(jobs,'recent_verified_reviews',lambda *_:[{'output':{'findings':findings,'plan_compliance':plan}}])
    monkeypatch.setattr(lqe_independent,'earlier',lambda *_:(primary,[]))
    assert branch_final_stage.clear_for_defer(None,run) is (which=='clear')


def test_portable_terminal_decision_requires_branch_and_marker():
    import copy
    from bookfactory import inplace_resume, literature, portable_inplace_resume, scene_branch_inplace_resume
    sequence=scene_branch_inplace_resume.SEQUENCE
    routing={'sequence':sequence,'branch_defer_final_method':branch_final_stage.METHOD,
             'bindings':{r:{'provider':'ollama'} for r in sequence if r!='scene_local_preflight'}}
    run=SimpleNamespace(project_id='p',id='r',scene_id='s',stage=7,fence=8,
        source={'project_id':'p','scene_id':'s','branch_id':'b'},routing=routing,
        steps=[{'role':role,'stage_index':index,'status':'succeeded','error':None}
               for index,role in enumerate(sequence)])
    snap=inplace_resume.snapshot(run,'a'*64)
    bundle={'format':'inplace-resume-history-v1','id':'d','project_id':'p','run_id':'r','stage':7,'fence':8,
            'key_hash':'a'*64,'snapshot':snap,'snapshot_hash':literature.manifest_hash(snap)}
    assert portable_inplace_resume.shape(bundle,'p')
    for key in ('branch_id','branch_defer_final_method'):
        damaged=copy.deepcopy(bundle)
        part=damaged['snapshot']['source'] if key=='branch_id' else damaged['snapshot']['routing']
        part.pop(key)
        for field in ('source','routing','steps'):
            damaged['snapshot'][field+'_hash']=literature.manifest_hash(damaged['snapshot'][field])
        damaged['snapshot_hash']=literature.manifest_hash(damaged['snapshot'])
        with pytest.raises(ValueError): portable_inplace_resume.shape(damaged,'p')
