"""Synthetic contract tests; these outputs are not model evidence."""
import copy
from types import SimpleNamespace
import pytest
from bookfactory import literature, semantic_diff_guard, semantic_fact_review as review
from test_private_workspace import site  # noqa:F401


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
                'before_quote':item['before']['quote'] if item['before'] else item.get('before_excerpt'),
                'after_quote':item['after']['quote'] if item['after'] else item.get('after_excerpt'),'reason':'Проверка по цитатам.'}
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


def test_identical_extractions_still_review_changed_text_without_authorizing_reuse():
    from bookfactory.semantic_pair_runner import _fact_agreement
    before,after,assessment=data()
    before.text='На рассвете Тим осторожно поднял письмо.'
    after.text='На рассвете Тим бережно поднял письмо.'
    before.sha256=literature.digest(before.text); after.sha256=literature.digest(after.text)
    assessment['before_revision_hash']=before.sha256; assessment['after_revision_hash']=after.sha256
    fact={'subject':'Тим','predicate':'поднял','value':'письмо','holder':None,
          'basis_event_id':None,'modality':'narrated_observation'}
    old={'output':{'facts':[{**fact,'quote':before.text}]}}
    new={'output':{'facts':[{**fact,'quote':after.text}]}}
    assessment['fact_difference']=semantic_diff_guard._fact_difference(old,new)
    source=review.build_source(before,after,assessment)
    assert source['method']==review.NO_DIFF_METHOD
    item=source['items'][0]
    assert item['kind']=='no_detected_fact_difference'
    assert item['before_excerpt'] in before.text and item['after_excerpt'] in after.text
    def answer(previous=None, verdict='SUPPORTED'):
        return {'source_hash':literature.manifest_hash(source),
                'reviewed_output_hash':literature.manifest_hash(previous) if previous else None,
                'assessments':[{'item_hash':item['item_hash'],'verdict':verdict,
                    'before_quote':item['before_excerpt'],'after_quote':item['after_excerpt'],
                    'reason':'В изменённом фрагменте действие сохраняется.'}]}
    first=answer(); second=answer(first)
    # Test transports are never treated as proof; merely saying "provider"
    # here exercises classification, not an actual provider response.
    evidence=[{'comparison':value,'record':{'transport':'test'}} for value in (first,second)]
    result=_fact_agreement(source,evidence)
    assert result['items'][0]['agreement']=='both_supported_unverified'
    assert result['can_reuse_checks'] is False and result['canon_changed'] is False
    assert all(stage['state']=='STALE' for stage in result['invalidation_plan']['stages'])
    for row in evidence: row['record']['transport']='provider'
    result=_fact_agreement(source,evidence)
    assert result['items'][0]['agreement']=='no_difference_supported_by_two_models'
    assert result['invalidation_plan']['confirmed_item_hashes']==[]
    assert result['can_reuse_checks'] is False
    bad=answer(first); bad['assessments'][0]['after_quote']='письмо'
    with pytest.raises(ValueError): review.combine(source,first,bad)
    disagree=review.combine(source,first,answer(first,'INCONCLUSIVE'))
    assert disagree['items'][0]['agreement']=='disagreement_or_inconclusive'


def test_unchanged_review_requires_a_bounded_unique_edit_excerpt():
    with pytest.raises(ValueError):
        review._edit_excerpt('a'*10000,5000,5001)


def test_fact_review_availability_is_read_only_and_respects_guard(site,monkeypatch):
    from sqlalchemy import func,select
    from bookfactory import semantic_pair_tasks
    from test_private_workspace import login
    client,mailbox,factory=site
    login(client,mailbox)
    project=client.post('/api/v1/projects',json={'title':'Тест'}).json()['id']
    book=client.post(f'/api/v1/projects/{project}/books',json={'title':'Книга'}).json()['id']
    scene=client.post(f'/api/v1/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Текст'}).json()['id']
    path=f'/api/v1/projects/{project}/scenes/{scene}/semantic-fact-availability'
    monkeypatch.setattr(semantic_pair_tasks,'SEMANTIC_FACT_REVIEW_ENABLED',False)
    assert client.get(path).json()['available'] is False
    monkeypatch.setattr(semantic_pair_tasks,'SEMANTIC_FACT_REVIEW_ENABLED',True)
    monkeypatch.setattr(semantic_pair_tasks,'fact_review_barrier_supported',lambda _db:False)
    assert client.get(path).json()['available'] is False
    monkeypatch.setattr(semantic_pair_tasks,'fact_review_barrier_supported',lambda _db:True)
    assert client.get(path).json()['available'] is True  # synthetic guard, no model call
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(semantic_pair_tasks.SemanticPairTask))==0


def test_invalidation_plan_distinguishes_confirmed_and_unverified():
    from bookfactory.semantic_pair_runner import _fact_agreement
    before,after,assessment=data(); source=review.build_source(before,after,assessment)
    first=output(source); second=output(source,first)
    evidence=[{'comparison':value,'record':{'transport':transport}}
              for value,transport in ((first,'test'),(second,'test'))]
    unverified=_fact_agreement(source,evidence)['invalidation_plan']
    assert unverified['scope']=='before_revision_checkpoints' and unverified['recommended_start']=='scene_local_preflight'
    assert not unverified['confirmed_item_hashes'] and len(unverified['unresolved_item_hashes'])==1
    assert all(stage['state']=='STALE' and stage['reason']=='semantic_change_not_proven' for stage in unverified['stages'])
    for entry in evidence: entry['record']['transport']='provider'
    # This unit only exercises classification; provider provenance is verified
    # by the task/receipt pipeline and is deliberately not established here.
    confirmed=_fact_agreement(source,evidence)['invalidation_plan']
    assert len(confirmed['confirmed_item_hashes'])==1 and not confirmed['unresolved_item_hashes']
    assert all(stage['reason']=='confirmed_semantic_change' for stage in confirmed['stages'])
    assert confirmed['can_reuse_checks'] is False and confirmed['canon_changed'] is False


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


def test_fact_manifest_matches_actual_test_transport(monkeypatch):
    import json
    from types import SimpleNamespace
    from bookfactory import jobs, capabilities, semantic_pair_runner as runner
    from bookfactory.semantic_fact_review import METHOD
    source={'source':{'sample':'данные'},'source_hash':'hash','prior_assessment':None}
    response={'source_hash':'hash','reviewed_output_hash':None,'assessments':[]}
    class Fake:
        attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,family,prompt,payload,limit,schema,stream=False):
            return SimpleNamespace(text=json.dumps(response),model=model,response_id='synthetic',usage={},hops=[])
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _c:Fake())
    monkeypatch.setattr(capabilities,'generation_limits',lambda *a,**k:(10000,500))
    binding={'provider':'ollama','model':'fake','family':'x'}
    record=jobs.call(binding,SimpleNamespace(provider='ollama'),runner.ROLE,source,'',[],{'semantic_fact_review_method':METHOD})
    assert record['transport']=='test' and record['output']==response
    assert all(record[k]==v for k,v in runner._fact_manifest(source).items())


@pytest.mark.parametrize('same_facts',[False,True])
def test_two_fact_reviews_are_bound_and_test_responses_never_authorize(monkeypatch,same_facts):
    import copy
    from types import SimpleNamespace
    from bookfactory import jobs, semantic_pair_runner as runner
    from semantic_test_identity import permit_test_identities
    before,after,assessment=data()
    if same_facts:
        before.text='На рассвете Тим осторожно поднял письмо.'; after.text='На рассвете Тим бережно поднял письмо.'
        before.sha256=literature.digest(before.text); after.sha256=literature.digest(after.text)
        assessment['before_revision_hash']=before.sha256; assessment['after_revision_hash']=after.sha256
        fact={'subject':'Тим','predicate':'поднял','value':'письмо','holder':None,
              'basis_event_id':None,'modality':'narrated_observation'}
        assessment['fact_difference']=semantic_diff_guard._fact_difference(
            {'output':{'facts':[{**fact,'quote':before.text}]}},
            {'output':{'facts':[{**fact,'quote':after.text}]}})
    fact_source=review.build_source(before,after,assessment)
    snapshot={'before_revision_id':before.id,'after_revision_id':after.id,'before_text':before.text,
              'after_text':after.text,'fact_review_source':fact_source}
    routes=[({'provider':'ollama','model':'a','family':'x'},SimpleNamespace(provider='ollama')),
            ({'provider':'deepseek','model':'b','family':'x'},SimpleNamespace(provider='deepseek'))]
    permit_test_identities(monkeypatch); calls=[]; saved=[]
    def call(binding,connection,role,request,instructions,previous,configuration):
        calls.append(copy.deepcopy(request)); result=output(fact_source,request['prior_assessment'])
        return {'role':role,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':binding['model'],'transport':'test','output':result,**runner._fact_manifest(request)}
    monkeypatch.setattr(jobs,'call',call)
    result=runner.run_fact_reviews(snapshot,routes,current=lambda _s:True,prepare=lambda _p:True,
        capture=lambda _p,_r:True,capture_raw=lambda _p,_r:True,capture_wire=lambda _p,_w:True,
        finish=lambda item:saved.append(item) or True)
    assert len(calls)==len(saved)==2 and calls[1]['prior_assessment']==saved[0]['comparison']
    assert result['status']=='needs_review' and not result['can_reuse_checks'] and not result['canonical']
    assert result['assessment']['items'][0]['status']=='needs_review'
    assert [item['record']['transport'] for item in result['evidence']]==['test','test']


@pytest.mark.parametrize('bad',['google','same','stale','unreserved'])
def test_fact_review_stops_before_unsafe_call(monkeypatch,bad):
    from types import SimpleNamespace
    from bookfactory import jobs, semantic_pair_runner as runner
    before,after,assessment=data(); fact_source=review.build_source(before,after,assessment)
    snapshot={'before_revision_id':before.id,'after_revision_id':after.id,'before_text':before.text,
              'after_text':after.text,'fact_review_source':fact_source}
    routes=[({'provider':'ollama','model':'a','family':'x'},SimpleNamespace(provider='ollama')),
            ({'provider':'deepseek','model':'b','family':'x'},SimpleNamespace(provider='deepseek'))]
    if bad=='google': routes[0][0]['provider']=routes[0][1].provider='gemini'
    if bad=='same': routes[1][0]['model']='a'
    monkeypatch.setattr(jobs,'call',lambda *a,**k:pytest.fail('must not call model'))
    with pytest.raises(ValueError):
        runner.run_fact_reviews(snapshot,routes,current=lambda _s:bad!='stale',prepare=lambda _p:bad!='unreserved',
            capture=lambda *_:True,capture_raw=lambda *_:True,capture_wire=lambda *_:True,finish=lambda *_:True)


@pytest.mark.parametrize('bad',['transport','first_actual','second_actual'])
def test_fact_review_requires_actual_independent_model_identity(monkeypatch,bad):
    from bookfactory import jobs, semantic_pair_runner as runner
    from semantic_test_identity import permit_test_identities
    before,after,assessment=data(); fact_source=review.build_source(before,after,assessment)
    snapshot={'before_revision_id':before.id,'after_revision_id':after.id,'before_text':before.text,
              'after_text':after.text,'fact_review_source':fact_source}
    routes=[({'provider':'ollama','model':'a','family':'x'},SimpleNamespace(provider='ollama')),
            ({'provider':'deepseek','model':'b','family':'x'},SimpleNamespace(provider='deepseek'))]
    if bad!='transport': permit_test_identities(monkeypatch)
    calls=[]
    def call(binding,_connection,role,request,_instructions,_previous,_configuration):
        calls.append(binding['model'])
        wrong=(bad=='first_actual' and len(calls)==1) or (bad=='second_actual' and len(calls)==2)
        return {'role':role,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':'other' if wrong else binding['model'],'transport':'test',
                'output':output(fact_source,request['prior_assessment']),**runner._fact_manifest(request)}
    monkeypatch.setattr(jobs,'call',call)
    with pytest.raises(ValueError):
        runner.run_fact_reviews(snapshot,routes,current=lambda _s:True,prepare=lambda _p:True,
            capture=lambda *_:True,capture_raw=lambda *_:True,capture_wire=lambda *_:True,finish=lambda *_:True)
    assert len(calls)==(2 if bad=='second_actual' else 1)


def test_fact_pair_archive_recomputes_frozen_assessments(monkeypatch):
    import copy
    from types import SimpleNamespace
    from bookfactory import semantic_pair_archive, semantic_pair_runner, semantic_guard_bundle
    from bookfactory.semantic_diff_evidence import build_source as build_pair_source
    from semantic_test_identity import permit_test_identities
    before,after,assessment=data(); fact_source=review.build_source(before,after,assessment)
    project='p'; context={'project_id':project,'scene_id':'s','scene_revision_id':'b','branch_id':None,'text':after.text}
    snapshot=build_pair_source(project,'s',None,before,after,after.id,context)
    extraction_before={'output':{'facts':[fact_source['items'][0]['before']]}}
    extraction_after={'output':{'facts':[fact_source['items'][0]['after']]}}
    bundles=[{'source':{'scene_revision_id':revision},'routing':{},'steps':[],
              'report':{'id':report},'run_id':run} for revision,report,run in [('a','ra','oa'),('b','rb','ob')]]
    snapshot.update(fact_review_source=fact_source,fact_review_bundles=bundles)
    # Only the bundle replay is substituted. Inputs and test outputs are synthetic.
    monkeypatch.setattr(semantic_guard_bundle,'verify',lambda *args:True)
    monkeypatch.setattr(semantic_diff_guard,'_selected',lambda run,_rev:{'extractor':extraction_before if run.source['scene_revision_id']=='a' else extraction_after})
    # Rebuild the assessment hashes from the actual embedded extractors.
    assessment['before_extraction_hash']=literature.manifest_hash(extraction_before)
    assessment['after_extraction_hash']=literature.manifest_hash(extraction_after)
    snapshot['fact_review_source']=fact_source=review.build_source(before,after,assessment)
    permit_test_identities(monkeypatch)
    routes={'continuity_reviewer':{'provider':'ollama','model':'a','family':'x'},
            'style_reviewer':{'provider':'deepseek','model':'b','family':'x'}}
    attempts=[]; previous=None
    for index,binding in enumerate(routes.values()):
        request={'source':fact_source,'source_hash':literature.manifest_hash(fact_source),'prior_assessment':previous,
                 'reviewed_output_hash':literature.manifest_hash(previous) if previous is not None else None}
        hashes=semantic_pair_runner._fact_manifest(request)
        plan={'index':index,'source_manifest_hash':literature.manifest_hash(snapshot),**hashes,
              'route':binding,'method':'semantic-fact-advisory-v1'}
        answer=output(fact_source,previous)
        record={'role':semantic_pair_runner.ROLE,'status':'succeeded','provider':binding['provider'],
                'model':binding['model'],'actual_model':binding['model'],'transport':'test','output':answer,**hashes}
        attempts.append({'state':'completed','plan':plan,'record':record,'comparison':answer})
        previous=answer
    result={'method':'semantic-fact-advisory-v1','status':'needs_review','source':snapshot,
            'evidence':[{k:v for k,v in item.items() if k!='state'} for item in attempts],
            'assessment':review.combine(fact_source,attempts[0]['comparison'],attempts[1]['comparison']),
            'can_reuse_checks':False,'canonical':False}
    package={'method':'semantic-pair-archive-v1','id':'task','project_id':project,'scene_id':'s','status':'succeeded',
             'snapshot':snapshot,'routes':routes,'configuration':{},'attempts':attempts,'result':result,'error':None,'created_at':1}
    assert semantic_pair_archive.verify_package(package)
    damaged=copy.deepcopy(package)
    damaged['attempts'][1]['record']['output']['assessments'][0]['after_quote']='несуществующая цитата'
    with pytest.raises(ValueError): semantic_pair_archive.verify_package(damaged)


def test_fact_job_is_disabled_without_explicit_opt_in(site,monkeypatch):
    from test_semantic_pair_tasks import ready
    client,_factory,path,body,_routes=ready(site,monkeypatch)
    body.update(before_report_id='ra',after_report_id='rb')
    response=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'fact-off'},json=body)
    assert response.status_code==409


def test_fact_job_requires_postgres_even_when_enabled(site,monkeypatch):
    from bookfactory import semantic_pair_tasks
    from test_semantic_pair_tasks import ready
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    engine=create_engine('sqlite://')
    try:
        with Session(engine) as db:
            assert semantic_pair_tasks.fact_review_barrier_supported(db) is False
    finally:
        engine.dispose()
    client,_factory,path,body,_routes=ready(site,monkeypatch)
    monkeypatch.setattr(semantic_pair_tasks,'SEMANTIC_FACT_REVIEW_ENABLED',True)
    # The shared site fixture may itself use PostgreSQL in CI. Exercise the
    # unsupported-database HTTP path deterministically on either backend.
    monkeypatch.setattr(semantic_pair_tasks,'fact_review_barrier_supported',lambda db:False)
    body.update(before_report_id='ra',after_report_id='rb')
    response=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'sqlite-denied'},json=body)
    assert response.status_code==409 and 'PostgreSQL' in response.text


@pytest.mark.parametrize(('value','expected'),[('false','False'),('true','True')])
def test_fact_review_opt_in_is_explicit(value,expected):
    import os,subprocess,sys
    environment={**os.environ,'BOOKFACTORY_SEMANTIC_FACT_REVIEW_ENABLED':value,
                 'BOOKFACTORY_BLOCK_GOOGLE_API':'true','DATABASE_URL':'sqlite://'}
    result=subprocess.run([sys.executable,'-c',
        'from bookfactory.semantic_pair_tasks import SEMANTIC_FACT_REVIEW_ENABLED; print(SEMANTIC_FACT_REVIEW_ENABLED)'],
        env=environment,capture_output=True,text=True,timeout=30,check=True)
    assert result.stdout.strip()==expected


@pytest.mark.parametrize('guard_removed',[False,True])
def test_fact_job_executes_two_synthetic_calls_without_reuse(site,monkeypatch,guard_removed):
    import copy
    from contextlib import nullcontext
    from types import SimpleNamespace
    from bookfactory import jobs, semantic_pair_tasks, semantic_pair_runner, semantic_diff_guard
    from test_semantic_pair_tasks import ready
    from semantic_test_identity import permit_test_identities
    from semantic_synthetic_bundles import install_synthetic_guard, bundles
    permit_test_identities(monkeypatch)
    install_synthetic_guard(monkeypatch)
    client,factory,path,body,_routes=ready(site,monkeypatch)
    monkeypatch.setattr(semantic_pair_tasks,'SEMANTIC_FACT_REVIEW_ENABLED',True)
    guard={'installed':True}
    monkeypatch.setattr(semantic_pair_tasks,'fact_review_barrier_supported',lambda db:guard['installed'])
    original_source=semantic_pair_tasks._source
    def fake_source(db,project,scene,before_id,after_id,branch_id,fact_reports=None):
        scene_row,before,after,source=original_source(db,project,scene,before_id,after_id,branch_id)
        if fact_reports:
            base={'subject':'Тим','predicate':'уходит','value':'дом','holder':None,'basis_event_id':None}
            old={'output':{'facts':[{**base,'modality':'narrated_intention','quote':before.text}]}}
            new={'output':{'facts':[{**base,'modality':'narrated_observation','quote':after.text}]}}
            report={'method':'reviewed-semantic-impact-v1','status':'observed','can_reuse_checks':False,
                'before_revision_id':before.id,'after_revision_id':after.id,'before_revision_hash':before.sha256,
                'after_revision_hash':after.sha256,'before_report_id':fact_reports[0],'after_report_id':fact_reports[1],
                'before_run_id':'oa','after_run_id':'ob','before_extraction_hash':literature.manifest_hash(old),
                'after_extraction_hash':literature.manifest_hash(new),
                'fact_difference':semantic_diff_guard._fact_difference(old,new)}
            source['fact_review_source']=review.build_source(before,after,report)
            source['fact_review_bundles']=bundles(before,after,fact_reports,(old,new),('oa','ob'))
        return scene_row,before,after,source
    monkeypatch.setattr(semantic_pair_tasks,'_source',fake_source)
    body.update(before_report_id='ra',after_report_id='rb')
    response=client.post(path+'/semantic-pair',headers={'Idempotency-Key':'fact-on'},json=body)
    assert response.status_code==202,response.text
    task_id=response.json()['id']
    monkeypatch.setattr(semantic_pair_tasks,'get_binding',lambda _db,b:(SimpleNamespace(provider=b['provider'],generation=1,managed=False),SimpleNamespace(),b['family']))
    monkeypatch.setattr(semantic_pair_tasks,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(jobs,'heartbeat',lambda *_a,**_k:nullcontext())
    calls=[]
    def fake_call(binding,_conn,role,request,_instructions,_previous,_configuration):
        calls.append(copy.deepcopy(request)); result=output(request['source'],request['prior_assessment'])
        if guard_removed and len(calls)==1: guard['installed']=False
        return {'role':role,'status':'succeeded','provider':binding['provider'],'model':binding['model'],
                'actual_model':binding['model'],'transport':'test','output':result,**semantic_pair_runner._fact_manifest(request)}
    monkeypatch.setattr(jobs,'call',fake_call)
    semantic_pair_tasks.execute(task_id); semantic_pair_tasks.execute(task_id)
    result=client.get(path+'/semantic-pair/'+task_id).json()
    if guard_removed:
        assert result['status']=='stale' and len(calls)==1
        assert result['can_reuse_checks'] is False
        return
    assert result['status']=='succeeded' and len(calls)==2
    assert calls[1]['prior_assessment']==result['attempts'][0]['comparison']
    assert all(item['record']['transport']=='test' for item in result['attempts'])
    assert not result['can_reuse_checks'] and result['result']['assessment']['items'][0]['status']=='needs_review'


def test_fact_review_raw_receipt_is_bound_to_request_and_output():
    import json
    from bookfactory import semantic_pair_runner, semantic_raw_receipt
    before,after,assessment=data(); fact_source=review.build_source(before,after,assessment)
    request={'source':fact_source,'source_hash':literature.manifest_hash(fact_source),
             'prior_assessment':None,'reviewed_output_hash':None}
    hashes=semantic_pair_runner._fact_manifest(request)
    route={'provider':'ollama','model':'a','family':'x'}
    plan={'index':0,'source_manifest_hash':'frozen',**hashes,'route':route,'method':'semantic-fact-advisory-v1'}
    answer=output(fact_source)
    raw={'role':'regression_previous','provider':'ollama','model':'a','actual_model':'a','response_id':'test',
         'transport':'test','raw_response':json.dumps(answer,ensure_ascii=False),**hashes}
    record={'role':'regression_previous','provider':'ollama','model':'a','actual_model':'a','response_id':'test',
            'transport':'test','output':answer}
    semantic_raw_receipt.verify(raw,literature.manifest_hash(raw),plan,record)
    forged=copy.deepcopy(record); forged['output']['assessments'][0]['after_quote']='подмена'
    with pytest.raises(ValueError):
        semantic_raw_receipt.verify(raw,literature.manifest_hash(raw),plan,forged)


@pytest.mark.parametrize('edit_during_call',[False,True])
def test_fact_review_duplicate_worker_sqlite(site,monkeypatch,edit_during_call):
    # The same barrier exercise also runs against real PostgreSQL in CI.
    from test_semantic_pair_postgres import test_fact_review_duplicate_worker_does_not_repeat_delivery
    _,_,factory=site
    test_fact_review_duplicate_worker_does_not_repeat_delivery(factory,monkeypatch,edit_during_call)


def test_unknown_semantic_release_requires_explicit_attestation(site):
    from bookfactory import semantic_pair_tasks
    from test_private_workspace import login
    client,mailbox,factory=site
    login(client,mailbox)
    project=client.post('/api/v1/projects',json={'title':'Тест'}).json()['id']
    book=client.post(f'/api/v1/projects/{project}/books',json={'title':'Книга'}).json()['id']
    scene=client.post(f'/api/v1/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':'Текст'}).json()['id']
    task=semantic_pair_tasks.SemanticPairTask(id=literature.uid(),project_id=project,scene_id=scene,
        request_key='key',body_hash='hash',status='unknown_remote_outcome',
        snapshot={'project_id':project,'scene_id':scene,'fact_review_source':{}},routes={},configuration={},
        attempts=[],result=None,error='unknown_remote_outcome',created_at=1,due=0,lease=0,fence=4)
    with factory.begin() as db: db.add(task)
    with factory.begin() as db:
        with pytest.raises(ValueError):
            semantic_pair_tasks.attest_stopped_worker(db,task.id,'Проверены и остановлены все старые процессы воркеров',False)
        row=semantic_pair_tasks.attest_stopped_worker(db,task.id,'Проверены и остановлены все старые процессы воркеров',True)
        assert row.fence==4 and db.get(semantic_pair_tasks.SemanticPairTask,task.id).status=='unknown_remote_outcome'
    with factory.begin() as db:
        row=db.get(semantic_pair_tasks.SemanticPairRelease,row.id)
        with pytest.raises(ValueError):
            db.delete(row); db.flush()


def test_semantic_release_migration_is_immutable(monkeypatch):
    import importlib.util
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine
    from sqlalchemy.exc import DBAPIError
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0072_semantic_pair_barrier.py'
    spec=importlib.util.spec_from_file_location('semantic_release_migration',path)
    migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    engine=create_engine('sqlite://')
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql('CREATE TABLE literature_projects (id varchar(36) primary key)')
            conn.exec_driver_sql('CREATE TABLE semantic_pair_tasks (id varchar(36) primary key)')
            monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
            migration.upgrade()
            conn.exec_driver_sql("INSERT INTO semantic_pair_releases (id,project_id,task_id,fence,attestation,created_at) VALUES ('r','p','t',1,'confirmed',1)")
            with pytest.raises(DBAPIError): conn.exec_driver_sql("UPDATE semantic_pair_releases SET fence=2 WHERE id='r'")
            with pytest.raises(DBAPIError): conn.exec_driver_sql("DELETE FROM semantic_pair_releases WHERE id='r'")
            with pytest.raises(RuntimeError,match='Cannot discard'): migration.downgrade()
    finally:
        engine.dispose()


@pytest.mark.parametrize('same_facts',[False,True])
def test_synthetic_fact_job_survives_two_archives_inertly(tmp_path,monkeypatch,same_facts):
    import io,json,zipfile
    from sqlalchemy import select
    from sqlalchemy.orm import sessionmaker
    from bookfactory import semantic_pair_archive, semantic_pair_runner, semantic_guard_bundle
    from bookfactory.semantic_diff_evidence import build_source as pair_source
    from bookfactory.semantic_pair_tasks import SemanticPairTask
    from bookfactory.history import ArchiveHistory
    from semantic_test_identity import permit_test_identities
    from test_restore_original_ids import client_for,post_archive
    permit_test_identities(monkeypatch)
    source,source_engine=client_for(tmp_path/'fact-source.db'); target,target_engine=client_for(tmp_path/'fact-target.db')
    sf=sessionmaker(source_engine,expire_on_commit=False); tf=sessionmaker(target_engine,expire_on_commit=False)
    try:
        project=source.post('/api/v1/projects',json={'title':'Мир'}).json()['id']
        book=source.post(f'/api/v1/projects/{project}/books',json={'title':'Книга'}).json()['id']
        old_text='Тим решил показать письмо Соне.'; new_text='Тим показал письмо Соне.'
        if same_facts:
            old_text='На рассвете Тим осторожно поднял письмо.'
            new_text='На рассвете Тим бережно поднял письмо.'
        scene=source.post(f'/api/v1/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':old_text}).json()
        base={'subject':'Тим','predicate':'показывает','value':'письмо Соне','holder':None,'basis_event_id':None}
        facts=[{**base,'modality':'plan','quote':old_text},
               {**base,'modality':'narrated_observation','quote':new_text}]
        if same_facts:
            facts=[{**base,'modality':'narrated_observation','quote':text} for text in (old_text,new_text)]
        with sf.begin() as db:
            old_saved=literature.save_ai_extractions(db,project,scene['id'],scene['revision_id'],[facts[0]])
        updated=source.put(f'/api/v1/projects/{project}/scenes/{scene["id"]}',
            json={'text':new_text,'expected_revision_id':scene['revision_id']}).json()
        with sf.begin() as db:
            before=db.get(literature.Revision,scene['revision_id']); after=db.get(literature.Revision,updated['revision_id'])
            context={'project_id':project,'scene_id':scene['id'],'scene_revision_id':after.id,'branch_id':None,'text':after.text}
            snapshot=pair_source(project,scene['id'],None,before,after,after.id,context)
            extractors=[]; bundles=[]
            for i,(revision,fact) in enumerate(zip((before,after),facts)):
                saved=old_saved if i==0 else literature.save_ai_extractions(db,project,scene['id'],revision.id,[fact])
                db.flush(); proposal=db.get(literature.Fact,saved['ids'][0])
                report=literature.Validation(id=literature.uid(),project_id=project,scene_id=scene['id'],revision_id=revision.id,
                                             status='PASS',coverage={},issues=[])
                db.add(report); db.flush()
                extractor={'output':{'facts':[fact]}}
                extractors.append(extractor)
                bundles.append({'source':{'scene_revision_id':revision.id},'routing':{},'steps':[],
                    'report':{'id':report.id},'run_id':f'run-{i}',
                    'proposals':[{key:getattr(proposal,key) for key in semantic_guard_bundle.FACT_FIELDS}]})
            assessment={'method':'reviewed-semantic-impact-v1','status':'observed','can_reuse_checks':False,
                'before_revision_id':before.id,'after_revision_id':after.id,'before_revision_hash':before.sha256,
                'after_revision_hash':after.sha256,'before_report_id':bundles[0]['report']['id'],
                'after_report_id':bundles[1]['report']['id'],'before_run_id':'run-0','after_run_id':'run-1',
                'before_extraction_hash':literature.manifest_hash(extractors[0]),
                'after_extraction_hash':literature.manifest_hash(extractors[1]),
                'fact_difference':semantic_diff_guard._fact_difference(*extractors)}
            fact_source=review.build_source(before,after,assessment)
            if same_facts: assert fact_source['method']==review.NO_DIFF_METHOD
            snapshot.update(fact_review_source=fact_source,fact_review_bundles=bundles)
            routes={'continuity_reviewer':{'provider':'ollama','model':'a','family':'x'},
                    'style_reviewer':{'provider':'deepseek','model':'b','family':'x'}}
            attempts=[]; previous=None
            for index,binding in enumerate(routes.values()):
                request={'source':fact_source,'source_hash':literature.manifest_hash(fact_source),
                         'prior_assessment':previous,'reviewed_output_hash':literature.manifest_hash(previous) if previous else None}
                hashes=semantic_pair_runner._fact_manifest(request)
                plan={'index':index,'source_manifest_hash':literature.manifest_hash(snapshot),**hashes,
                      'route':binding,'method':'semantic-fact-advisory-v1'}
                answer=output(fact_source,previous)
                record={'role':semantic_pair_runner.ROLE,'status':'succeeded','provider':binding['provider'],
                        'model':binding['model'],'actual_model':binding['model'],'transport':'test','output':answer,**hashes}
                attempts.append({'state':'completed','plan':plan,'record':record,'comparison':answer}); previous=answer
            result={'method':'semantic-fact-advisory-v1','status':'needs_review','source':snapshot,
                    'evidence':[{k:v for k,v in item.items() if k!='state'} for item in attempts],
                    'assessment':review.combine(fact_source,attempts[0]['comparison'],attempts[1]['comparison']),
                    'can_reuse_checks':False,'canonical':False}
            task_id=literature.uid()
            db.add(SemanticPairTask(id=task_id,project_id=project,scene_id=scene['id'],request_key='synthetic',body_hash='x'*64,
                status='succeeded',snapshot=snapshot,routes=routes,configuration={},attempts=attempts,result=result,error=None,
                created_at=1,due=0,lease=0,fence=1))
        # Substitute bundle and identity gates only for this synthetic archive mechanics test.
        monkeypatch.setattr(semantic_guard_bundle,'verify',lambda *args:True)
        monkeypatch.setattr(semantic_diff_guard,'_selected',lambda run,_rev:{'extractor':extractors[0] if run.source['scene_revision_id']==scene['revision_id'] else extractors[1]})
        export=f'/api/v1/projects/{project}/archive-export?include_evidence=true'
        response=source.get(export); assert response.status_code==200,response.text
        restored=post_archive(target,response.content); assert restored.status_code==201,restored.text
        with tf() as db:
            assert db.get(SemanticPairTask,task_id) is None
            assert db.scalar(select(ArchiveHistory).where(ArchiveHistory.kind=='semantic_pair')) is not None
        repeat=target.get(export); assert repeat.status_code==200,repeat.text
        with zipfile.ZipFile(io.BytesIO(repeat.content)) as archive:
            document=json.loads(archive.read('project.json'))
            history=document['history']
        stored=next(item['data']['archived_semantic_pair'] for item in history if item['kind']=='semantic_pair')
        assert [x['record']['transport'] for x in stored['attempts']]==['test','test']
        assert stored['result']['assessment']['items'][0]['status']=='needs_review'
        # Isolate the archive's project/fact binding check from the separate
        # package hash checks: a recalculated or mocked package must not let
        # an embedded proposal from another project match an archived fact.
        from bookfactory.archive_full import Archive, validate_archive
        monkeypatch.setattr(semantic_pair_archive,'verify_package',lambda *_:True)
        for field,value in [('project_id','another-project'),('value','подменённое событие')]:
            altered=copy.deepcopy(document)
            entry=next(item['data']['archived_semantic_pair'] for item in altered['history'] if item['kind']=='semantic_pair')
            entry['snapshot']['fact_review_bundles'][0]['proposals'][0][field]=value
            with pytest.raises(ValueError,match='Не найдено исходное предложение сравнения фактов'):
                validate_archive(Archive.model_validate(altered),allow_original_canon=True)
    finally:
        source.close();target.close();source_engine.dispose();target_engine.dispose()
