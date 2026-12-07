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
