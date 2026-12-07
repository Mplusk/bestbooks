"""Synthetic receipts; they do not prove a provider call or accept facts."""
import json
from types import SimpleNamespace

import pytest

from bookfactory import fact_span_coverage, fact_state_review, jobs, literature, scene_stage_evidence
from test_job_model_trace import trace_job  # noqa:F401
from test_private_workspace import P, site  # noqa:F401
from test_scene_resume import v2_real_migrations  # noqa:F401


def evidence(mode):
    text='Кот вошёл в лес.'
    source={'project_id':'p','scene_id':'s','scene_revision_id':'v','text':text}
    routing={}
    output={'findings':[],'summary':'Тест','extraction_coverage':{'status':'PASS','reason':'Тест'},
            'plan_compliance':{'status':'PASS','reason':'Тест','quote':text}}
    cls=jobs.ContinuityReport
    if mode in {'span','state'}:
        routing['extraction_span_method']=fact_span_coverage.METHOD
        output['extraction_span_assessments']=[{'span_id':'S1','status':'COVERED','reason':'Тест',
                                                  'extracted_quotes':[text],'omissions':[]}]
        cls=jobs.SpanContinuityReport
    if mode=='state':
        routing['fact_state_review_method']=fact_state_review.METHOD
        output['fact_state_assessments']=[{'item_hash':'a'*64,'quote':text,'status':'PASS',
            'identity_reason':'Участник указан','entailment_reason':'Состояние указано','temporal_reason':'Время сцены'}]
        cls=jobs.FactStateContinuityReport
    parsed=cls.model_validate(output).model_dump()
    plan={'role':'continuity_reviewer','source':source,'routing':routing,
          'binding':{'provider':'ollama','model':'reviewer','resolved_model':'reviewer'},
          'request_hash':'r','prompt_hash':'p','schema_hash':'s'}
    raw={'provider':'ollama','model':'reviewer','actual_model':'reviewer','transport':'test',
         'response_id':'fixture','raw_response':json.dumps(output,ensure_ascii=False)}
    record={'role':'continuity_reviewer','status':'succeeded','output':parsed,
            **{key:raw[key] for key in ('provider','model','actual_model','transport','response_id')},
            'source_hash':'r','prompt_sha256':'p','schema_sha256':'s','target_revision_id':'v',
            'source_manifest_hash':literature.manifest_hash(source),'validation_id':'validation'}
    validation={'id':'validation','project_id':'p','scene_id':'s','revision_id':'v','status':'INCONCLUSIVE',
                'coverage':{'role':'continuity_reviewer','branch_id':None,'summary':'Тест',
                            'reason':'Обязательные стадии и проверка evidence не завершены'},'issues':[]}
    revision=SimpleNamespace(id='v',scene_id='s',text=text,sha256=literature.digest(text))
    return plan,raw,record,validation,revision


@pytest.mark.parametrize('mode',['legacy','span','state'])
def test_continuity_receipt_retains_exact_selected_schema(mode):
    plan,raw,record,validation,revision=evidence(mode)
    assert scene_stage_evidence.verify_continuity_result(plan,raw,record,validation,revision)
    if mode=='state': assert record['output']['fact_state_assessments'][0]['item_hash']=='a'*64


@pytest.mark.parametrize('variant',['record','raw','missing','model','contract','span'])
def test_fact_state_continuity_rejects_altered_evidence(variant):
    plan,raw,record,validation,revision=evidence('state')
    if variant=='record': record['output']['fact_state_assessments'][0]['status']='FAIL'
    elif variant=='raw':
        value=json.loads(raw['raw_response']); value['fact_state_assessments'][0]['quote']='Не было'
        raw['raw_response']=json.dumps(value,ensure_ascii=False)
    elif variant=='missing':
        value=json.loads(raw['raw_response']); del value['fact_state_assessments']
        raw['raw_response']=json.dumps(value,ensure_ascii=False)
    elif variant=='model': raw['actual_model']='another'
    elif variant=='contract': plan['routing']['fact_state_review_method']='forged'
    else: del plan['routing']['extraction_span_method']
    with pytest.raises(ValueError,match='does not match its receipt'):
        scene_stage_evidence.verify_continuity_result(plan,raw,record,validation,revision)


def test_guarded_fact_state_review_survives_archive_and_rejects_substitution(trace_job,monkeypatch,v2_real_migrations,tmp_path):
    import io
    import os
    import zipfile
    from sqlalchemy import select
    from bookfactory import automatic_consensus, providers, scene_resume, scene_writer_provenance, settings
    from bookfactory.adapters import Result
    from bookfactory.archive_full import Archive,validate_archive
    from test_restore_original_ids import client_for,post_archive
    from test_scene_pipeline_preflight import start_local
    if not os.getenv('BOOKFACTORY_TEST_POSTGRES'): pytest.skip('Требуется PostgreSQL с защитой 0079')
    client,factory,project,_,old_id,_=trace_job
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    monkeypatch.setattr(scene_stage_evidence,'ENABLED',True)
    # Test-only identity adapter; every saved provider response remains test.
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:
                        isinstance(receipt,dict) and receipt.get('transport')=='test')
    monkeypatch.setattr(automatic_consensus,'enabled',lambda _db:True)
    original_snapshot=settings.snapshot
    def autopilot(db):
        value=original_snapshot(db)
        value['policies']['values']['mode']='autopilot'
        return value
    monkeypatch.setattr(settings,'snapshot',autopilot)
    with factory.begin() as s:
        for model in s.scalars(select(providers.Catalog)).all(): model.input_limit=64000
        old=s.get(jobs.Run,old_id); scene=s.get(literature.Scene,old.scene_id)
        scene_id=scene.id; revision_id=scene.revision_id
    text='Кот вошёл в лес.'
    assert client.put(P+f'/projects/{project}/scenes/{scene_id}',json={
        'expected_revision_id':revision_id,'text':text}).status_code==200
    calls=[]
    class Transport:
        attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,family,prompt,payload,limit,schema,stream=False):
            calls.append(model)
            self.on_semantic_wire('openai_responses',prompt,payload,schema,{})
            if model=='selected':
                output={'facts':[{'subject':'Кот','predicate':'location','value':'Лес','quote':text,
                                  'modality':'narrated_observation','holder':None,'basis_event_id':None}]}
            else:
                assert model=='reviewer' and 'fact_state_assessments' in schema['properties']
                items=json.loads(payload)['проверяемые_состояния']
                assert len(items)==1 and items[0]['quote']==text
                output={'findings':[],'summary':'Тест','extraction_coverage':{'status':'PASS','reason':'Тест'},
                    'plan_compliance':{'status':'PASS','reason':'Тест','quote':text},
                    'extraction_span_assessments':[{'span_id':'S1','status':'COVERED','reason':'Тест',
                        'extracted_quotes':[text],'omissions':[]}],
                    'fact_state_assessments':[{'item_hash':items[0]['item_hash'],'quote':text,'status':'PASS',
                        'identity_reason':'Кот','entailment_reason':'Указано в тексте','temporal_reason':'Время сцены'}]}
            return Result(json.dumps(output,ensure_ascii=False),'version-'+model,'fixture')
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:Transport())
    run_id,_=start_local(client,factory,old_id,project)
    for _ in range(3): jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='queued' and run.stage==3,(run.status,run.error,calls)
        step=run.steps[-1]
        assert step['transport']=='test' and len(step['output']['fact_state_assessments'])==1
        rows=s.scalars(select(scene_stage_evidence.SceneStageEvidence).where(
            scene_stage_evidence.SceneStageEvidence.run_id==run_id,
            scene_stage_evidence.SceneStageEvidence.fence==run.fence)).all()
        by_kind={row.kind:row for row in rows}
        assert {'plan','dispatch','wire','receipt','review_result'} <= set(by_kind)
        assert by_kind['receipt'].data['response']['transport']=='test'
        assert by_kind['review_result'].data['record']==step
        assert by_kind['review_result'].data['validation']['id']==step['validation_id']
        assert s.get(literature.Validation,step['validation_id']).status=='INCONCLUSIVE'
    assert calls==['selected','reviewer']
    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code==200,archive.text
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        saved=Archive.model_validate_json(zipped.read('project.json'))
    validate_archive(saved,allow_original_canon=True)
    damaged=saved.model_copy(deep=True)
    group=next(h.data['archived_scene_stage_evidence'] for h in damaged.history
        if h.kind=='scene_stage_evidence' and h.data['archived_scene_stage_evidence']['run_id']==run_id
        and any(e['kind']=='review_result' for e in h.data['archived_scene_stage_evidence']['entries']))
    receipt=next(e for e in group['entries'] if e['kind']=='receipt')
    result=next(e for e in group['entries'] if e['kind']=='review_result')
    raw=receipt['data']['response']; output=json.loads(raw['raw_response'])
    output['fact_state_assessments'][0]['status']='FAIL'
    raw['raw_response']=json.dumps(output,ensure_ascii=False)
    receipt['data_hash']=literature.manifest_hash(receipt['data'])
    result['data']['receipt_hash']=receipt['data_hash']
    result['data_hash']=literature.manifest_hash(result['data'])
    with pytest.raises(ValueError): validate_archive(damaged,allow_original_canon=True)
    restored,engine=client_for(tmp_path/'fact-state-continuity.db')
    try:
        imported=post_archive(restored,archive.content)
        assert imported.status_code==201,imported.text
        again=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert again.status_code==200,again.text
        with zipfile.ZipFile(io.BytesIO(again.content)) as zipped:
            replay=Archive.model_validate_json(zipped.read('project.json'))
        saved_review=next(e for h in replay.history if h.kind=='scene_stage_evidence'
            for e in h.data['archived_scene_stage_evidence']['entries'] if e['kind']=='review_result')
        assert saved_review['data']['record']['output']['fact_state_assessments']==step['output']['fact_state_assessments']
        assert saved_review['data']['validation']['id']==step['validation_id']
    finally:
        restored.close();engine.dispose()
