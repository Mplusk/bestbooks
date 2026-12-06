"""Synthetic contract tests; these outputs are not model evidence."""
import copy
from types import SimpleNamespace
import pytest
from bookfactory import literature, semantic_diff_guard, semantic_fact_review as review


def data():
    before_text='Тим решил показать письмо Соне.'
    after_text='Тим показал письмо Соне.'
    before=SimpleNamespace(id='a',scene_id='s',text=before_text,parent_id=None,sha256=literature.digest(before_text))
    after=SimpleNamespace(id='b',scene_id='s',text=after_text,parent_id='a',sha256=literature.digest(after_text))
    base={'subject':'Тим','predicate':'показывает','value':'письмо Соне','holder':None,'basis_event_id':None}
    old={'output':{'facts':[{**base,'modality':'narrated_intention','quote':before_text}]}}
    new={'output':{'facts':[{**base,'modality':'narrated_observation','quote':after_text}]}}
    assessment={'method':'reviewed-semantic-impact-v1','status':'observed','can_reuse_checks':False,
        'before_revision_id':'a','after_revision_id':'b','before_revision_hash':before.sha256,'after_revision_hash':after.sha256,
        'before_report_id':'ra','after_report_id':'rb','before_run_id':'oa','after_run_id':'ob',
        'before_extraction_hash':'ha','after_extraction_hash':'hb','fact_difference':semantic_diff_guard._fact_difference(old,new)}
    return before,after,assessment


def output(source,previous=None,verdict='SUPPORTED'):
    return {'source_hash':literature.manifest_hash(source),
            'reviewed_output_hash':literature.manifest_hash(previous) if previous is not None else None,
            'assessments':[{'item_hash':item['item_hash'],'verdict':verdict,
                'before_quote':item['before']['quote'] if item['before'] else None,
                'after_quote':item['after']['quote'] if item['after'] else None,'reason':'Проверка по цитатам.'}
                for item in source['items']]}


def test_two_synthetic_assessments_never_authorize_reuse():
    before,after,assessment=data(); source=review.build_source(before,after,assessment)
    assert source['items'][0]['before']['modality']=='narrated_intention'
    assert source['items'][0]['after']['modality']=='narrated_observation'
    first=output(source); second=output(source,first)
    result=review.combine(source,first,second)
    assert result['items'][0]['agreement']=='both_supported_unverified'
    assert result['items'][0]['status']=='needs_review'
    assert not result['can_reuse_checks'] and not result['canon_changed']
    second=output(source,first,'INCONCLUSIVE')
    assert review.combine(source,first,second)['items'][0]['agreement']=='disagreement_or_inconclusive'


@pytest.mark.parametrize('bad',['source','quote','item','duplicate','missing','prior'])
def test_rejects_tampered_and_incomplete_second_assessment(bad):
    before,after,assessment=data(); source=review.build_source(before,after,assessment)
    first=output(source); second=output(source,first)
    if bad=='source': second['source_hash']='wrong'
    if bad=='quote': second['assessments'][0]['after_quote']='Нет в тексте'
    if bad=='item': second['assessments'][0]['item_hash']='wrong'
    if bad=='duplicate': second['assessments'].append(copy.deepcopy(second['assessments'][0]))
    if bad=='missing': second['assessments']=[]
    if bad=='prior': second['reviewed_output_hash']='wrong'
    with pytest.raises(ValueError): review.combine(source,first,second)


def test_rejects_ambiguous_evidence_or_review_snapshot():
    before,after,assessment=data()
    bad=copy.deepcopy(assessment);bad['fact_difference']['interpretation']['ambiguous_group_count']=1
    with pytest.raises(ValueError): review.build_source(before,after,bad)
    bad=copy.deepcopy(assessment);bad['after_revision_hash']='bad'
    with pytest.raises(ValueError): review.build_source(before,after,bad)
    before.text+=' '+before.text;before.sha256=literature.digest(before.text)
    assessment['before_revision_hash']=before.sha256
    with pytest.raises(ValueError): review.build_source(before,after,assessment)
