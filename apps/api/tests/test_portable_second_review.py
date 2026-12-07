"""Structural unit tests only; provider and deep predecessor proof are stubbed.

No synthetic receipt is promoted to real provider evidence by these tests.
"""
import copy
from types import SimpleNamespace
import pytest
from bookfactory import portable_second_review as verifier


def scenario(monkeypatch):
    monkeypatch.setattr(verifier.portable_scene_stage,'verify_continuity_after_second_edit',lambda *_: True)
    monkeypatch.setattr(verifier.portable_scene_stage,'_verify',lambda *_a,**_k: True)
    monkeypatch.setattr(verifier.specialist_source_guard,'verify_archive',lambda *_: None)
    source={'project_id':'p','scene_id':'s','scene_revision_id':'rev','text':'Текст'}
    def stage(role,index,fence,model,prefix):
        kind='review_result' if role in {'continuity_reviewer','style_reviewer'} else 'quality_result'
        method={'continuity_reviewer':'scene-continuity-result-v1','style_reviewer':'scene-style-result-v1',
                'quality':'scene-quality-result-v1','quality_verifier':'scene-quality-verifier-result-v1'}[role]
        record={'role':role,'status':'succeeded','stage_index':index}
        result={'method':method,'record':record}
        if kind=='review_result':
            record['validation_id']=role
            result['validation']={'id':role,'project_id':'p','scene_id':'s','revision_id':'rev',
                                  'status':'INCONCLUSIVE','coverage':{},'issues':[]}
        start={'role':role,'stage_index':index,'source':source,'accepted_revision_id':None,'predecessor_snapshot':copy.deepcopy(prefix)}
        bundle={'run_id':'r','project_id':'p','fence':fence,
                'source_fence_history':{'status':'completed','release':None},
                'entries':[{'kind':'start','data':start},
                           {'kind':'receipt','data':{'response':{'transport':'test','actual_model':model}}},
                           {'kind':kind,'data':result}]}
        return bundle,[*prefix,record]
    continuity,prefix=stage('continuity_reviewer',20,21,'reader',[])
    style,prefix=stage('style_reviewer',21,22,'stylist',prefix)
    quality,prefix=stage('quality',22,23,'critic',prefix)
    independent,_=stage('quality_verifier',23,24,'verifier',prefix)
    def editor(model): return {'entries':[{'kind':'receipt','data':{'response':{'actual_model':model}}}]}
    first={'editor':editor('editor-one'),'intent':{},'accepted_revision':None}
    prior={'previous':{'editor':editor('editor-two'),'previous':first}}
    reports={}
    for bundle in (continuity,style):
        validation=verifier._one(bundle,'review_result')['validation']
        reports[validation['id']]=SimpleNamespace(**validation)
    return continuity,[style,quality,independent],SimpleNamespace(),{}, {},prior,reports


@pytest.mark.parametrize('length',[1,2,3])
def test_complete_prefixes_accept_synthetic_transport(monkeypatch,length):
    continuity,stages,revision,extractor,original,prior,reports=scenario(monkeypatch)
    assert verifier.verify(continuity,stages[:length],revision,extractor,original,prior,reports)
    assert all(verifier._one(stage,'receipt')['response']['transport']=='test' for stage in stages)


@pytest.mark.parametrize('rejected_index', [1, 2])
def test_rejected_quality_is_only_an_inert_terminal_stage(monkeypatch, rejected_index):
    continuity, stages, revision, extractor, original, prior, reports = scenario(monkeypatch)
    stages[rejected_index]['entries'] = [e for e in stages[rejected_index]['entries'] if e['kind'] != 'quality_result']
    stages[rejected_index]['entries'].append({'kind': 'quote_reject', 'data': {}})
    assert verifier.verify(continuity, stages[:rejected_index + 1], revision, extractor, original, prior, reports)
    if rejected_index == 1:
        with pytest.raises(ValueError):
            verifier.verify(continuity, stages, revision, extractor, original, prior, reports)


@pytest.mark.parametrize('fault',['source','snapshot','fence','role','incomplete','unresolved',
                                  'first_editor','second_editor','same_critic','historical_id','historical_project','self_style','duplicate'])
def test_invalid_or_ambiguous_evidence_is_rejected(monkeypatch,fault):
    continuity,stages,revision,extractor,original,prior,reports=scenario(monkeypatch)
    stages=copy.deepcopy(stages)
    start=verifier._one(stages[0],'start')
    if fault=='source': start['source']={**start['source'],'text':'подмена'}
    if fault=='snapshot': start['predecessor_snapshot']=[]
    if fault=='fence': stages[0]['fence']=continuity['fence']
    if fault=='role': start['role']='quality'
    if fault=='incomplete': stages[0]['entries']=[e for e in stages[0]['entries'] if e['kind']!='receipt']
    if fault=='unresolved': stages[0]['source_fence_history']['status']='unknown_remote_outcome'
    if fault=='first_editor': verifier._one(stages[0],'receipt')['response']['actual_model']='editor-one'
    if fault=='second_editor': verifier._one(stages[1],'receipt')['response']['actual_model']='editor-two'
    if fault=='same_critic': verifier._one(stages[2],'receipt')['response']['actual_model']='critic'
    if fault=='historical_id': verifier._one(stages[0],'review_result')['validation']['id']='forged'
    if fault=='historical_project': reports['style_reviewer'].project_id='another-project'
    if fault=='self_style': verifier._one(stages[0],'review_result')['method']='scene-style-confirmed-result-v2'
    if fault=='duplicate': stages[0]['entries'].append(copy.deepcopy(stages[0]['entries'][0]))
    with pytest.raises(ValueError):
        verifier.verify(continuity,stages,revision,extractor,original,prior,reports)
