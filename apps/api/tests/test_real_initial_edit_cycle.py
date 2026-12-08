"""Real HTTP/start/worker path, with synthetic model responses only."""
import copy
import io
import json
import zipfile

import pytest
from sqlalchemy import select

from bookfactory import jobs, literature, providers, scene_edit_provenance, scene_resume, scene_writer_provenance
from bookfactory import scene_stage_evidence as proof
from bookfactory.adapters import Result
from bookfactory.lqe_metrics import KEYS
from test_private_workspace import P, site  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401
from test_scene_resume import v2_real_migrations  # noqa:F401
from test_lqe_regression import passing_review


def archived_stage_manifest(payload):
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        data=json.loads(archive.read('project.json'))
    return {entry['id']:entry['data']['archived_scene_stage_evidence'] for entry in data['history']
            if entry['kind']=='scene_stage_evidence' and 'archived_scene_stage_evidence' in entry['data']}


@pytest.mark.parametrize('target',[7, 70, 71, 72, 73, 74, 75, 76, 77, 78, 79, 80, 81, 82, 83, 84, 85, 86, 87, 88, 89, 90, 91, 92, 93, 94, 95, 96, 97, 98, 99, 100, 101, 102, 8, 9, 10, 11, 12, 13, 152])
def test_real_existing_scene_reaches_postedit_review(trace_job,monkeypatch,tmp_path,target,request):
    case=target
    guarded=70<=target<=152
    if guarded:
        target=7 if case<=79 or case==94 or case>=96 else 13 if case==95 else 12 if case>=86 else case-72
        if case==152: target=6
        if trace_job[1].kw['bind'].dialect.name!='postgresql': pytest.skip('requires PostgreSQL triggers')
    if target==7 or guarded:
        request.getfixturevalue('v2_real_migrations')
    client,factory,project,connection_id,old_id,bindings=trace_job
    with factory.begin() as db:
        if guarded:
            # Explicit synthetic capability; no provider limits are inferred.
            for catalog in db.scalars(select(providers.Catalog)).all():
                catalog.input_limit=64000
        book=db.get(literature.Scene,db.get(jobs.Run,old_id).scene_id).book_id
        for model in ('writer','editor','regression'):
            db.add(providers.Catalog(connection_id=connection_id,model=model,name=model,input_limit=64000 if guarded else None,raw={},methods=[],probes={
                'responses/stream':{'result':'supported','generation':1},
                'responses/structured':{'result':'supported','generation':1},'resolved/responses':'version-'+model}))
        chosen=copy.deepcopy(bindings)
        chosen.update({role:{'connection_id':connection_id,'model':role} for role in ('writer','editor')})
        chosen['regression_reviewer']={'connection_id':connection_id,'model':'regression'}
        db.add(providers.Profile(scope=project,preset='custom',bindings=chosen))
    original=('Тим приветливо помахал лапой. На полке стоял маленький фонарь. '
              'За окном медленно просыпался сад, и солнечный луч скользнул по старой дорожке. '
              'Почтальон поправил сумку и прислушался к тихому шороху листьев у ворот.')
    candidate=original.replace('маленький фонарь','фонарь')
    initial=original.replace('старой дорожке','узкой дорожке') if case>=96 else original
    created=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Правка','text':initial}).json()
    scene=created['id']
    if case>=96:
        with factory.begin() as db:
            literature.save_ai_draft(db,project,scene,created['revision_id'],original,None,revision_source='reviewed_edit')
    for kind in ('style','plan'):
        doc=client.post(P+f'/projects/{project}/documents',json={'kind':kind,'title':kind,'content':'Для теста'}).json()
        assert client.post(P+f'/projects/{project}/documents/{doc["id"]}/approve').status_code==200
    assert client.put(P+f'/projects/{project}/scenes/{scene}/scope',json={'plan_id':doc['id']}).status_code==200
    monkeypatch.setattr(proof,'ENABLED',True)
    monkeypatch.setattr(scene_edit_provenance,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:isinstance(receipt,dict) and receipt.get('transport')=='test')
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    if guarded:
        from bookfactory import scene_editor_resume
        monkeypatch.setattr(scene_editor_resume,'ENABLED',case!=94)
        if case>=97:
            monkeypatch.setattr(scene_editor_resume,'ORIGINAL_AVAILABLE',True)
        if case>=140 or case in {104,105,106,107,108,109,110,111,112,113,114,115,116,117,118,119,120,121,122,123,124,125,126,127,128,129,130,131,132,133,134,135,136,137,138,139}:
            monkeypatch.setattr(scene_editor_resume,'NEXT_AVAILABLE',True)
            monkeypatch.setattr(scene_editor_resume,'NEXT_PROJECT_ID',project)
    if case>=80:
        # Diagnostic names and exception types only; all transport is synthetic.
        from bookfactory import scene_edit_resume, scene_review_provenance, specialist_source_guard
        for name in ('valid_style_predecessor','valid_quality_predecessor'):
            original_check=getattr(scene_review_provenance,name)
            def no_wrong_chain(db,run,*args,_f=original_check,**kwargs):
                if isinstance(run.routing,dict) and run.routing.get('provisional_base'):
                    raise AssertionError('writer provenance used on an editor revision')
                return _f(db,run,*args,**kwargs)
            monkeypatch.setattr(scene_review_provenance,name,no_wrong_chain)
        for module,name in ((scene_edit_resume,'valid_boundary'),(specialist_source_guard,'complete'),
                            (scene_edit_provenance,'valid_second_extractor_boundary'),(proof,'capture_edit_candidate'),(proof,'capture_first_regression'),(proof,'capture_original_regression'),(proof,'_checked_origin'),
                            (jobs,'call'),
                            (proof,'receipt_in_transaction'),(proof,'capture_extractor_result'),
                            (proof,'capture_continuity_result'),(proof,'capture_style_result'),
                            (proof,'capture_quality_result'),(proof,'capture_quality_verifier_result')):
            original=getattr(module,name)
            def diagnostic(*args,_f=original,_name=name,**kwargs):
                try:
                    result=_f(*args,**kwargs)
                    if _name in {'valid_boundary','valid_second_extractor_boundary'}: print('synthetic fence boundary:',_name,bool(result))
                    return result
                except Exception as exc:
                    import traceback
                    print('synthetic fence exception:',_name,type(exc).__name__)
                    traceback.print_exc()
                    raise
            monkeypatch.setattr(module,name,diagnostic)
        if case in {105,106,107}:
            from bookfactory import lqe_edits
            for module,name in ((scene_edit_provenance,'valid_first_verifier_before_next_edit'),
                                (scene_edit_provenance,'valid_quality_predecessor'),
                                (lqe_edits,'repeated_reason'),(lqe_edits,'repair_limit_reason'),
                                (lqe_edits,'cross_run_repair_reason')):
                check=getattr(module,name)
                def trace_check(*args,_f=check,_name=name,**kwargs):
                    result=_f(*args,**kwargs)
                    if (result is False or isinstance(result,str)):
                        print('synthetic next cycle check:',_name,repr(result),kwargs)
                    return result
                monkeypatch.setattr(module,name,trace_check)
            if case==106:
                from bookfactory import portable_scene_stage
                capture=portable_scene_stage.capture_editor_after_verifier
                def traced_capture(*args,**kwargs):
                    try: return capture(*args,**kwargs)
                    except Exception as exc:
                        import traceback
                        print('synthetic next cycle portable exception:',type(exc).__name__)
                        traceback.print_exc()
                        raise
                monkeypatch.setattr(portable_scene_stage,'capture_editor_after_verifier',traced_capture)
    calls=[]; race_asserted=[]
    class Transport:
        attempt_log=[]
        def count_tokens(self,*args): return 1
        def generate(self,model,family,instruction,payload,*args,**kwargs):
            calls.append(model)
            schema=args[1]
            properties=set(schema.get('properties',{})) if isinstance(schema,dict) else set()
            contracts=[name for name,required in (
                ('extraction',{'facts'}),('editor',{'edits'}),
                ('regression',{'preferred','dimensions','targets','A','B'}),
                ('quality',{'coverage','spelling','punctuation','contradictions'}),
                ('continuity',{'findings','summary','extraction_coverage','plan_compliance'}),
                ('style',{'findings','summary'}),
            ) if required<=properties and not (name=='style' and 'extraction_coverage' in properties)]
            assert len(contracts)==1,('unsupported synthetic response contract',sorted(properties),contracts)
            contract=contracts[0]
            retry_test = getattr(request.node, "bookfactory_quote_retry", None)
            if guarded and (model=='regression' or case>=80 and len(calls)>=8
                            or retry_test is not None and contract=='quality'):
                self.on_semantic_wire('openai_responses',instruction,payload,args[1],{})
                if (case==77 or case==88 and len(calls)==11 or case==100 and model=='regression' and calls.count('regression')==2
                    or case==126 and contract=='quality' and 'ремешок сумки' in payload):
                    import sqlalchemy as sa
                    with factory.begin() as s:
                        s.execute(sa.text("SET LOCAL lock_timeout = '500ms'"))
                        for sql,params in [('UPDATE literature_projects SET title=:v WHERE id=:id',{'v':'blocked','id':project}),
                                           ('UPDATE provider_connections SET generation=generation+1 WHERE id=:id',{'id':connection_id})]:
                            with pytest.raises(sa.exc.DBAPIError):
                                with s.begin_nested(): s.execute(sa.text(sql),params)
                    if case==126: race_asserted.append('quality')
                if case==79 or case==90 and len(calls)==11 or case==101 and model=='regression' and calls.count('regression')==2:
                    from bookfactory import scene_editor_resume
                    monkeypatch.setattr(scene_editor_resume,'ENABLED',False)
                if case==114 and model=='selected' and calls.count('selected')==3:
                    from bookfactory.adapters import ProviderError
                    raise ProviderError('unknown_remote_outcome')
                if case==125 and contract=='quality' and 'ремешок сумки' in payload:
                    from bookfactory.adapters import ProviderError
                    raise ProviderError('unknown_remote_outcome')
                if case==104 and model=='editor' and calls.count('editor')==2:
                    from bookfactory.adapters import ProviderError
                    raise ProviderError('unknown_remote_outcome')
                if case==76 or case==91 and len(calls)==11 or case==102 and model=='regression' and calls.count('regression')==2:
                    from bookfactory.adapters import ProviderError
                    raise ProviderError('unknown_remote_outcome')
            if contract=='extraction':
                output={'facts':[{'subject':'Тим','predicate':'помахал','value':'лапой',
                                  'quote':'Тим приветливо помахал лапой.','modality':'narrated_observation'}]
                        if (case>=140 or case in {115,116,117,118,119,120,121,122,123,124,125,126,128,129,130,131,132,133,134,135,136,137,138,139}) and calls.count('selected')==3 else []}
            elif contract=='editor':
                output={'edits':[{'original':'Почтальон поправил сумку','replacement':'Почтальон поправил ремешок сумки'}]
                        if (case>=140 or case in {105,106,107,108,109,110,111,112,113,114,115,116,117,118,119,120,121,122,123,124,125,126,127,128,129,130,131,132,133,134,135,136,137,138,139}) and calls.count('editor')==2 else [{'original':'маленький фонарь','replacement':'фонарь'}]}
            elif contract=='regression':
                pair=json.loads(payload)
                second=candidate.replace('Почтальон поправил сумку','Почтальон поправил ремешок сумки')
                expected=second if second in pair['versions'].values() else candidate
                label='A' if pair['versions']['A']==expected else 'B'
                output=passing_review(pair,label)
            elif contract in {'continuity','style'}:
                text=json.loads(payload)['источники']['text']
                findings=([{'severity':'major','category':'STYLE','quote':'маленький фонарь',
                    'message':'Лишнее определение ослабляет ритм','suggestion':'Убрать определение'}]
                    if contract=='style' and 'маленький фонарь' in text else
                    [{'severity':'major','category':'STYLE','quote':'Почтальон поправил сумку',
                    'message':'Фраза требует уточнения','suggestion':'Уточнить действие'}]
                    if contract=='style' and case>=103 and 'Почтальон поправил сумку' in text else [])
                output={'findings':findings,'summary':'Проверка','extraction_span_assessments':[{'span_id':'S1',
                    'status':'NO_SIGNIFICANT_FACTS','reason':'Тест','extracted_quotes':[],'omissions':[]}]}
                if contract=='continuity': output.update(extraction_coverage={'status':'PASS','reason':'Тест'},
                    plan_compliance={'status':'PASS','reason':'Тест','quote':'Тим приветливо помахал лапой.'})
            else:
                output={'coverage':[{'criterion':key,'status':'CHECKED','quote':'Тим приветливо помахал лапой.',
                    'reason':'Тест'} for key in KEYS],'findings':[],'spelling':'CLEAR','punctuation':'CLEAR','contradictions':'CLEAR'}
                if retry_test is not None and (
                    model == "reviewer2" and "маленький фонарь" in payload
                    or model == "reviewer" and "ремешок сумки" in payload
                ):
                    from bookfactory.lqe_quality import QUOTE_RETRY
                    retry = instruction.endswith("\n" + QUOTE_RETRY)
                    retry_test.append((model, retry))
                    if not retry:
                        output["coverage"][0]["quote"] = "Этой строки нет в сцене."
            return Result(json.dumps(output,ensure_ascii=False),'version-'+model,'fixture',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:Transport())
    response=client.post(P+'/jobs',json={'project_id':project,'scene_id':scene,'kind':'write',
        'scene_pipeline':'local-preflight-v1'},headers={'Idempotency-Key':'actual-edit'})
    assert response.status_code==202,response.text
    run_id=response.json()['id']
    for _ in range(target):
        jobs.execute.run(run_id)
        with factory() as db:
            run=db.get(jobs.Run,run_id)
            if run.status!='queued': break
    with factory() as db:
        run=db.get(jobs.Run,run_id)
        assert run.stage==target and run.status=='queued',(run.stage,run.status,run.error,calls)
        prefix=copy.deepcopy(run.steps)
    if case==152:
        assert client.post(P+f'/jobs/{run_id}/pause').status_code==200
        assert 'editor' not in calls
        preview=client.get(P+f'/jobs/{run_id}/resume-here').json()
        assert preview['available'] and preview['stage_index']==6,preview
        headers={'Idempotency-Key':'first-editor-boundary'}
        assert client.post(P+f'/jobs/{run_id}/resume-here/5',headers=headers).status_code==409
        assert client.post(P+f'/jobs/{run_id}/resume-here/6',headers=headers).status_code==202
        jobs.execute.run(run_id)
        with factory() as db:
            run=db.get(jobs.Run,run_id)
            assert run.stage==7 and run.status=='queued',(run.status,run.error,calls)
            assert run.steps[:6]==prefix and run.steps[6]['role']=='editor'
        assert calls.count('editor')==1
        archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert archive.status_code==200,archive.text[:600]
        from bookfactory.archive_full import Archive, validate_archive
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
            replay=Archive.model_validate_json(zipped.read('project.json'))
        validate_archive(replay, allow_original_canon=True)
        assert any(item.kind=='scene_inplace_resume'
                   and item.data['archived_scene_inplace_resume']['stage']==6 for item in replay.history)
        return
    with factory() as db:
        run=db.get(jobs.Run,run_id)
        assert sum(step.get('role')=='editor' for step in run.steps)==1
        assert sum(step.get('role')=='extractor' for step in run.steps)==(2 if target>=10 else 1)
        assert (db.get(literature.Scene,scene).revision_id==run.source['scene_revision_id']) == (target==7)
    if case==72:
        jobs.execute.run(run_id)
        with factory() as db:
            continued=db.get(jobs.Run,run_id)
            assert continued.stage==8 and calls.count('regression')==1,(continued.status,continued.error)
        assert client.get(P+f'/projects/{project}/archive-export?include_evidence=true').status_code==200
        return
    assert client.post(P+f'/jobs/{run_id}/pause').status_code==200
    if case>=96:
        from bookfactory import scene_editor_resume
        with factory() as db:
            run=db.get(jobs.Run,run_id)
            edits=db.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                            proof.SceneStageEvidence.kind=='edit_candidate')).all()
            assert len(edits)==1 and edits[0].data['record']['regression']['baseline_revision_id']==created['revision_id']
            assert scene_editor_resume.candidate(db,run)
        assert client.post(P+f'/jobs/{run_id}/resume').status_code==200
        jobs.execute.run(run_id)
        with factory() as db:
            run=db.get(jobs.Run,run_id)
            first=db.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                            proof.SceneStageEvidence.kind=='regression')).all()
            assert run.stage==8 and run.steps[-1]['regression']['status']=='PENDING'
            assert len(first)==1 and first[0].data['record']==run.steps[-1]
            assert scene_editor_resume.original_candidate(db,run)
            from bookfactory import lqe_edits, scene_pipeline_intent
            intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run_id))
            editor_row=db.scalar(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                                 proof.SceneStageEvidence.kind=='edit_candidate'))
            pair=lqe_edits.comparison_input(db,run,'regression_original')
            label=run.steps[6]['labels']['regression_original']
            output=passing_review(pair,label)
            binding=run.routing['bindings']['regression_original']
            raw={'role':'regression_original','provider':binding['provider'],'model':binding['model'],
                 'actual_model':'version-regression','transport':'test','raw_response':json.dumps(output,ensure_ascii=False)}
            record={'role':'regression_original','status':'succeeded','provider':raw['provider'],'model':raw['model'],
                    'actual_model':raw['actual_model'],'transport':'test','output':output,
                    'revision_id':run.source['scene_revision_id'],'stage_index':8,
                    'source_manifest_hash':literature.manifest_hash(run.source)}
            record['regression']=lqe_edits.compare(db,run,record)
            plan={'role':'regression_original','source':run.source,'routing':run.routing,'binding':binding,
                  'stage_index':8,'payload':json.dumps(pair,ensure_ascii=False),'predecessor_snapshot':copy.deepcopy(run.steps)}
            assert proof.verify_original_regression(plan,raw,editor_row.data,first[0].data,record,
                                                    ancestry=intent.intent['editor_ancestry'])['status']=='PASS'
            bad=copy.deepcopy(record); bad['regression']['status']='PENDING'
            with pytest.raises(ValueError):
                proof.verify_original_regression(plan,raw,editor_row.data,first[0].data,bad,
                                                 ancestry=intent.intent['editor_ancestry'])
            bad=copy.deepcopy(plan); payload=json.loads(bad['payload']); payload['versions'][label]='Подмена'
            bad['payload']=json.dumps(payload,ensure_ascii=False)
            with pytest.raises(ValueError):
                proof.verify_original_regression(bad,raw,editor_row.data,first[0].data,record,
                                                 ancestry=intent.intent['editor_ancestry'])
            saved=run.steps; changed=copy.deepcopy(saved)
            changed[-1]['regression']['comparisons'][0]['reviewer']='forged'
            run.steps=changed
            assert not scene_editor_resume.original_candidate(db,run)
            run.steps=saved
            run.error='unknown_remote_outcome'
            assert not scene_editor_resume.original_candidate(db,run)
            run.error=None
            with monkeypatch.context() as production_policy:
                production_policy.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:False)
                assert not scene_editor_resume.original_candidate(db,run)
        assert calls.count('regression')==1
        if case==96:
            jobs.execute.run(run_id)
            with factory() as db:
                run=db.get(jobs.Run,run_id)
                assert run.status=='paused_review' and 'не поддерживается' in run.error
            assert calls.count('regression')==1
        else:
            if case in {98,99}:
                assert client.post(P+f'/jobs/{run_id}/pause').status_code==200
                if case==99:
                    with factory.begin() as db:
                        current=db.get(jobs.Run,run_id); changed=copy.deepcopy(current.steps)
                        changed[-1]['regression']['comparisons'][0]['reviewer']='forged'
                        current.steps=changed
                    assert not client.get(P+f'/jobs/{run_id}/resume-here').json()['available']
                    assert client.post(P+f'/jobs/{run_id}/resume').status_code==409
                    assert calls.count('regression')==1
                    return
                preview=client.get(P+f'/jobs/{run_id}/resume-here')
                assert preview.status_code==200 and preview.json()['available'],preview.text
                resumed=client.post(P+f'/jobs/{run_id}/resume-here/8',headers={'Idempotency-Key':'resume-original'})
                assert resumed.status_code==202,resumed.text
            if case in {101,102}:
                jobs.execute.run(run_id)
                with factory() as db:
                    stopped=db.get(jobs.Run,run_id)
                    assert stopped.status=='unknown_remote_outcome',(stopped.status,stopped.error)
                    assert db.get(literature.Scene,scene).revision_id==stopped.source['scene_revision_id']
                jobs.execute.run(run_id)
                assert calls.count('regression')==2
                return
            for _ in range(7):
                jobs.execute.run(run_id)
                with factory() as db:
                    run=db.get(jobs.Run,run_id)
                    if run.status!='queued': break
            if case>=140:
                # Explicit test transport, same run and exact second-cycle boundary.
                from bookfactory import inplace_resume, scene_edit_resume
                stage=15+(case-140)//2
                for _ in range(stage-15): jobs.execute.run(run_id)
                with factory() as db:
                    run=db.get(jobs.Run,run_id)
                    assert run.status=='queued' and run.stage==stage,(run.status,run.error,calls)
                    assert run.routing['sequence']==(scene_edit_resume.NEXT_SEQUENCE[:stage+1] if stage<18 else scene_edit_resume.NEXT_SEQUENCE)
                    before={row.id:(row.fence,row.kind,row.data_hash) for row in db.scalars(
                        select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id)).all()}
                    accepted=db.get(literature.Scene,scene).accepted_revision_id
                    base=db.get(literature.Scene,scene).revision_id
                    runs=set(db.scalars(select(jobs.Run.id).where(jobs.Run.project_id==project)).all())
                assert client.post(P+f'/jobs/{run_id}/pause').status_code==200
                with factory() as db:
                    run=db.get(jobs.Run,run_id)
                    assert inplace_resume.current_evidence(db,run,reconstruct=False)
                    with db.no_autoflush:
                        old=run.steps; altered=copy.deepcopy(old)
                        altered[-1]['attempts']=[{'outcome':'unknown_remote_outcome'}]; run.steps=altered
                        assert not inplace_resume.current_evidence(db,run,reconstruct=False)
                        run.steps=old
                        old_route=run.routing; altered_route=copy.deepcopy(old_route)
                        altered_route['sequence']=(scene_edit_resume.NEXT_SEQUENCE if stage<18 else scene_edit_resume.NEXT_SEQUENCE[:stage+1])
                        run.routing=altered_route
                        assert not inplace_resume.current_evidence(db,run,reconstruct=False)
                        run.routing=old_route
                    if stage==15:
                        nested=db.begin_nested()
                        try:
                            db.add(proof.SceneStageEvidence(project_id=project,run_id=run_id,fence=run.fence+100,
                                   kind='start',data=[],data_hash=literature.manifest_hash([])))
                            db.flush()
                            assert not inplace_resume.current_evidence(db,run,reconstruct=False)
                        finally: nested.rollback()
                    if stage==18:
                        from bookfactory.scene_pipeline_preflight import SceneLocalCheckpoint
                        nested=db.begin_nested()
                        try:
                            db.add(SceneLocalCheckpoint(project_id=project,run_id=run_id,stage_index=stage,record={},record_hash='x'*64))
                            db.flush()
                            assert not inplace_resume.current_evidence(db,run,reconstruct=False)
                        finally: nested.rollback()
                preview=client.get(P+f'/jobs/{run_id}/resume-here')
                assert preview.status_code==200 and preview.json()['available'],preview.text
                attempted=len(calls); key=f'second-early-{stage}'
                first=client.post(P+f'/jobs/{run_id}/resume-here/{stage}',headers={'Idempotency-Key':key})
                assert first.status_code==202 and first.json()['id']==run_id,first.text
                replay=client.post(P+f'/jobs/{run_id}/resume-here/{stage}',headers={'Idempotency-Key':key})
                assert replay.status_code==202 and replay.json()['id']==run_id and len(calls)==attempted
                expected_head=base
                if case%2:
                    if case%4==1:
                        with factory.begin() as db: db.get(providers.Connection,connection_id).generation+=1
                    else:
                        changed=client.put(P+f'/projects/{project}/scenes/{scene}',json={'text':'Другой текст.','expected_revision_id':base})
                        assert changed.status_code==200,changed.text
                        with factory() as db: expected_head=db.get(literature.Scene,scene).revision_id
                        assert expected_head!=base
                jobs.execute.run(run_id)
                if case==146 and getattr(request.node,'bookfactory_busy_resume',False):
                    with factory() as db:
                        waiting=db.get(jobs.Run,run_id)
                        assert waiting.status=='queued' and waiting.stage==18
                        assert waiting.inplace_resume_fence==waiting.fence
                    assert len(calls)==attempted
                    jobs.execute.run(run_id)
                with factory() as db:
                    run=db.get(jobs.Run,run_id)
                    head=db.get(literature.Scene,scene)
                    assert head.revision_id==expected_head and head.accepted_revision_id==accepted
                    if case==146 and not case%2: assert run.inplace_resume_fence is None
                    after={row.id:(row.fence,row.kind,row.data_hash) for row in db.scalars(
                        select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id)).all()}
                    assert all(after.get(key)==value for key,value in before.items())
                    assert set(db.scalars(select(jobs.Run.id).where(jobs.Run.project_id==project)).all())==runs
                    if case%2:
                        assert run.status=='paused_stale' and len(calls)==attempted,(run.status,run.error,calls)
                    else:
                        assert run.status=='queued' and run.stage==stage+1,(run.status,run.error,calls)
                        assert len(calls)==attempted+(0 if stage==18 else 1)
                return
            if case in {103,104,105,106,107,108,109,110,111,112,113,114,115,116,117,118,119,120,121,122,123,124,125,126,127,128,129,130,131,132,133,134,135,136,137,138,139}:
                with factory() as db:
                    run=db.get(jobs.Run,run_id)
                    assert run.stage==15 and run.status=='queued',(run.stage,run.status,run.error,calls)
                    assert run.routing['sequence'][15]=='editor'
                    assert scene_edit_provenance.valid_first_verifier_before_next_edit(db,run)
                    with db.no_autoflush:
                        old_fence=run.fence; old_status=run.status
                        run.status='running'; run.fence=old_fence+1
                        assert scene_edit_provenance.valid_first_verifier_before_next_edit(db,run,active_fence=run.fence)
                        assert not scene_edit_provenance.valid_first_verifier_before_next_edit(db,run)
                        run.status=old_status; run.fence=old_fence
                    proven=scene_edit_provenance.valid_first_verifier_before_next_edit(db,run,return_proof=True)
                    from bookfactory import portable_scene_stage
                    previous=next(row for row in proven['verifier']['entries'] if row['kind']=='start')
                    next_start=copy.deepcopy(previous)
                    next_start['id']=literature.uid(); next_start['fence']=run.fence+1
                    next_start['data'].update(fence=run.fence+1,stage_index=run.stage,role='editor',
                        routing=copy.deepcopy(run.routing),binding=copy.deepcopy(run.routing['bindings']['editor']),
                        predecessor_snapshot=copy.deepcopy(run.steps))
                    next_start['data_hash']=literature.manifest_hash(next_start['data'])
                    bundle={'method':'scene-stage-evidence-history-v1','id':next_start['id'],
                            'project_id':project,'run_id':run_id,'fence':run.fence+1,'entries':[next_start]}
                    assert portable_scene_stage.verify_editor_after_verifier(bundle,**proven)
                    forged=copy.deepcopy(bundle); forged['entries'][0]['data']['source']['text']='подмена'
                    forged['entries'][0]['data_hash']=literature.manifest_hash(forged['entries'][0]['data'])
                    with pytest.raises(ValueError): portable_scene_stage.verify_editor_after_verifier(forged,**proven)
                    guard=db.scalar(select(specialist_source_guard.SpecialistSourceFence).where(
                        specialist_source_guard.SpecialistSourceFence.run_id==run_id,
                        specialist_source_guard.SpecialistSourceFence.fence==run.fence))
                    assert guard.status=='completed'
                    with db.no_autoflush:
                        guard.status='unknown_remote_outcome'
                        assert not scene_edit_provenance.valid_first_verifier_before_next_edit(db,run)
                        guard.status='completed'
                    saved=run.steps; changed=copy.deepcopy(saved)
                    changed[-1]['actual_model']='forged'; run.steps=changed
                    assert not scene_edit_provenance.valid_first_verifier_before_next_edit(db,run)
                    run.steps=saved
                    assert db.get(literature.Scene,scene).revision_id==run.routing['provisional_base']
                archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
                assert archive.status_code==200,archive.text
                from test_restore_original_ids import client_for,post_archive
                restored,engine=client_for(tmp_path/'pending-next-editor.db')
                try:
                    imported=post_archive(restored,archive.content)
                    assert imported.status_code==201,imported.text
                    assert restored.get(P+f'/projects/{project}/archive-export?include_evidence=true').status_code==200
                finally:
                    restored.close(); engine.dispose()
                jobs.execute.run(run_id)
                with factory() as db:
                    stopped=db.get(jobs.Run,run_id)
                    if case==103:
                        assert stopped.status=='paused_stale' and 'Нет подтверждённой цепочки' in stopped.error
                    elif case==104:
                        assert stopped.status=='unknown_remote_outcome',(stopped.status,stopped.error,calls)
                        fence=db.scalar(select(specialist_source_guard.SpecialistSourceFence).where(
                            specialist_source_guard.SpecialistSourceFence.run_id==run_id,
                            specialist_source_guard.SpecialistSourceFence.fence==stopped.fence))
                        assert fence and fence.status=='unknown_remote_outcome'
                        assert db.get(literature.Scene,scene).revision_id==stopped.routing['provisional_base']
                    else:
                        assert stopped.status=='queued' and stopped.stage==16,(stopped.status,stopped.error,calls)
                        assert stopped.routing['sequence'][16]=='regression_previous'
                        assert stopped.steps[-1]['candidate'].count('ремешок сумки')==1
                        assert db.get(literature.Scene,scene).revision_id==stopped.routing['provisional_base']
                        evidence=db.scalars(select(proof.SceneStageEvidence).where(
                            proof.SceneStageEvidence.run_id==run_id,proof.SceneStageEvidence.kind=='edit_candidate')).all()
                        assert len(evidence)==2
                        if case in {106,107,108,109,110,111,112,113,114,115,116,117,118,119,120,121,122,123,124,125,126,127,128,129,130,131,132,133,134,135,136,137,138,139}:
                            from bookfactory import scene_editor_resume
                            assert scene_editor_resume.next_candidate(db,stopped)
                            saved=stopped.steps; changed=copy.deepcopy(saved)
                            changed[-1]['candidate']='подменённый вариант'; stopped.steps=changed
                            assert not scene_editor_resume.next_candidate(db,stopped)
                            stopped.steps=saved
                assert calls.count('editor')==(1 if case==103 else 2)
                if case in {104,105,106,107,108,109,110,111,112,113,114,115,116,117,118,119,120,121,122,123,124,125,126,127,128,129,130,131,132,133,134,135,136,137,138,139}:
                    jobs.execute.run(run_id)
                    assert calls.count('editor')==2
                    if case in {107,108,109,110,111,112,113,114,115,116,117,118,119,120,121,122,123,124,125,126,127,128,129,130,131,132,133,134,135,136,137,138,139}:
                        with factory() as db:
                            continued=db.get(jobs.Run,run_id)
                            assert continued.status=='queued' and continued.stage==17,(continued.status,continued.error,calls)
                            assert continued.routing['sequence'][17]=='regression_original'
                            assert continued.steps[-1]['regression']['status']=='PENDING'
                            assert db.get(literature.Scene,scene).revision_id==continued.routing['provisional_base']
                            if case in {108,109,110,111,112,113,114,115,116,117,118,119,120,121,122,123,124,125,126,127,128,129,130,131,132,133,134,135,136,137,138,139}:
                                from bookfactory import scene_editor_resume
                                assert scene_editor_resume.next_original_candidate(db,continued)
                                if case in {109,110,111,112,113,114,115,116,117,118,119,120,121,122,123,124,125,126,127,128,129,130,131,132,133,134,135,136,137,138,139}:
                                    portable_proof=scene_editor_resume.next_original_candidate(db,continued,return_proof=True)
                                saved=continued.steps; changed=copy.deepcopy(saved)
                                changed[-1]['regression']['status']='PASS'; continued.steps=changed
                                assert not scene_editor_resume.next_original_candidate(db,continued)
                                continued.steps=saved
                        assert calls.count('regression')==3
                        if case in {109,110,111,112,113,114,115,116,117,118,119,120,121,122,123,124,125,126,127,128,129,130,131,132,133,134,135,136,137,138,139}:
                            jobs.execute.run(run_id)
                            with factory() as db:
                                continued=db.get(jobs.Run,run_id)
                                assert continued.status=='queued' and continued.stage==18,(continued.status,continued.error,calls)
                                assert continued.routing['sequence'][18]=='scene_local_preflight'
                                assert continued.steps[-1]['regression']['status']=='PASS'
                                assert db.get(literature.Scene,scene).revision_id==continued.routing['provisional_base']
                                transitions=db.scalars(select(proof.SceneStageEvidence).where(
                                    proof.SceneStageEvidence.run_id==run_id,proof.SceneStageEvidence.kind=='transition')).all()
                                assert len(transitions)==2
                                from bookfactory import portable_scene_stage
                                first=portable_proof['previous']['previous']
                                first['revision']=db.get(literature.Revision,first['revision'].id)
                                first['original_revision']=db.get(literature.Revision,first['original_revision'].id)
                                if first['accepted_revision'] is not None:
                                    first['accepted_revision']=db.get(literature.Revision,first['accepted_revision'].id)
                                group=db.scalars(select(proof.SceneStageEvidence).where(
                                    proof.SceneStageEvidence.run_id==run_id,proof.SceneStageEvidence.fence==continued.fence)).all()
                                bundle=portable_scene_stage.capture_original_after_next_regression(
                                    group,next_regression=portable_proof['regression'],next_editor=portable_proof['previous']['editor'],
                                    after_revision=db.get(literature.Revision,continued.source['scene_revision_id']),**first)
                                forged=copy.deepcopy(bundle)
                                row=next(row for row in forged['entries'] if row['kind']=='regression')
                                row['data']['previous_bundle']['entries'][0]['data']['fence']=-1
                                row['data_hash']=literature.manifest_hash(row['data'])
                                with pytest.raises(ValueError):
                                    portable_scene_stage.verify_original_after_next_regression(
                                        forged,next_regression=portable_proof['regression'],next_editor=portable_proof['previous']['editor'],
                                        after_revision=db.get(literature.Revision,continued.source['scene_revision_id']),**first)
                            assert calls.count('regression')==4
                            if case==109:
                                archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
                                assert archive.status_code==200,archive.text
                                from test_restore_original_ids import client_for,post_archive
                                restored,engine=client_for(tmp_path/'two-editor-cycles.db')
                                try:
                                    imported=post_archive(restored,archive.content)
                                    assert imported.status_code==201,imported.text
                                    repeated=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
                                    assert repeated.status_code==200,repeated.text
                                    assert archived_stage_manifest(repeated.content)==archived_stage_manifest(archive.content)
                                finally:
                                    restored.close();engine.dispose()
                                with zipfile.ZipFile(io.BytesIO(archive.content)) as source_zip:
                                    members={name:source_zip.read(name) for name in source_zip.namelist()}
                                document=json.loads(members['project.json'])
                                bundles=[h['data']['archived_scene_stage_evidence'] for h in document['history']
                                    if h['kind']=='scene_stage_evidence' and 'archived_scene_stage_evidence' in h['data']]
                                original=next(b for b in bundles if any(e['kind']=='start' and e['data'].get('stage_index')==17 for e in b['entries']))
                                outer=next(e for e in original['entries'] if e['kind']=='regression')
                                previous=next(e for e in outer['data']['previous_bundle']['entries'] if e['kind']=='regression')
                                previous['data']['record']['regression']['status']='REJECT'
                                previous['data_hash']=literature.manifest_hash(previous['data'])
                                outer['data_hash']=literature.manifest_hash(outer['data'])
                                from bookfactory.archive_full import Archive,validate_archive
                                with pytest.raises(ValueError,match='История предыдущего сравнения не совпадает'):
                                    validate_archive(Archive.model_validate(document),allow_original_canon=True)
                                members['project.json']=json.dumps(document,ensure_ascii=False).encode()
                                import hashlib
                                manifest=json.loads(members['manifest.json'])
                                manifest['sha256']=hashlib.sha256(members['project.json']).hexdigest()
                                members['manifest.json']=json.dumps(manifest,ensure_ascii=False).encode()
                                corrupted=io.BytesIO()
                                with zipfile.ZipFile(corrupted,'w',zipfile.ZIP_DEFLATED) as target_zip:
                                    for name,content in members.items(): target_zip.writestr(name,content)
                                rejected,engine=client_for(tmp_path/'two-editor-tamper.db')
                                try:
                                    result=post_archive(rejected,corrupted.getvalue())
                                    assert result.status_code in {400,409,422},result.text
                                    assert 'Контрольная сумма не совпадает' not in result.text
                                    assert rejected.get(P+f'/projects/{project}').status_code==404
                                finally:
                                    rejected.close();engine.dispose()
                            if case in {110,111,112,113,114,115,116,117,118,119,120,121,122,123,124,125,126,127,128,129,130,131,132,133,134,135,136,137,138,139}:
                                with factory() as db:
                                    ready=db.get(jobs.Run,run_id)
                                    assert scene_edit_provenance.valid_second_edit_transition(db,ready)
                                    old=ready.source; ready.source={**old,'text':'подмена'}
                                    assert not scene_edit_provenance.valid_second_edit_transition(db,ready)
                                    ready.source=old
                                if case in {111,112,113}:
                                    from bookfactory import lqe_edits
                                    with factory.begin() as db:
                                        ready=db.get(jobs.Run,run_id)
                                        with lqe_edits.provisional(db,ready):
                                            assert scene_edit_provenance.valid_second_edit_transition(db,ready,provisional_scope=True)
                                jobs.execute.run(run_id)
                                with factory() as db:
                                    ready=db.get(jobs.Run,run_id)
                                    assert ready.status=='queued' and ready.stage==19,(ready.status,ready.error,calls)
                                    assert ready.steps[-1]['role']=='scene_local_preflight'
                                    assert db.get(literature.Scene,scene).revision_id==ready.routing['provisional_base']
                                    if case in {112,113}:
                                        assert scene_edit_provenance.valid_second_extractor_boundary(db,ready)
                                        old=ready.source; ready.source={**old,'text':'подмена'}
                                        assert not scene_edit_provenance.valid_second_extractor_boundary(db,ready)
                                        ready.source=old
                                if case in {112,113}:
                                    from bookfactory import lqe_edits
                                    with factory.begin() as db:
                                        ready=db.get(jobs.Run,run_id)
                                        with lqe_edits.provisional(db,ready):
                                            assert scene_edit_provenance.valid_second_extractor_boundary(db,ready,provisional_scope=True)
                                assert calls.count('regression')==4
                                if case in {113,114,115,116,117,118,119,120,121,122,123,124,125,126,127,128,129,130,131,132,133,134,135,136,137,138,139}:
                                    jobs.execute.run(run_id)
                                    with factory() as db:
                                        ready=db.get(jobs.Run,run_id)
                                        if case==114:
                                            assert ready.status=='unknown_remote_outcome',(ready.status,ready.error,calls)
                                            guard=db.scalar(select(specialist_source_guard.SpecialistSourceFence).where(
                                                specialist_source_guard.SpecialistSourceFence.run_id==run_id,
                                                specialist_source_guard.SpecialistSourceFence.fence==ready.fence))
                                            assert guard and guard.status=='unknown_remote_outcome'
                                        else:
                                            assert ready.status=='queued' and ready.stage==20,(ready.status,ready.error,calls)
                                            assert ready.steps[-1]['role']=='extractor'
                                            assert ready.steps[-1]['extraction']['status']=='PROPOSED'
                                            extracted=db.scalars(select(proof.SceneStageEvidence).where(
                                                proof.SceneStageEvidence.run_id==run_id,proof.SceneStageEvidence.kind=='extract_result')).all()
                                            assert len(extracted)==3
                                            current=[row for row in extracted if row.fence==ready.fence]
                                            assert len(current)==1 and current[0].data['record']['revision_id']==ready.source['scene_revision_id']
                                            if case in {115,116,117,118,119,120,121,122,123,124,125,126,128,129,130,131,132,133,134,135,136,137,138,139}:
                                                ids=ready.steps[-1]['extraction']['ids']; assert len(ids)==1
                                                fact=db.get(literature.Fact,ids[0]); revision=db.get(literature.Revision,ready.source['scene_revision_id'])
                                                assert fact.status=='proposal' and fact.source_revision_id==revision.id
                                                assert revision.text[fact.start_offset:fact.end_offset]==fact.quote=='Тим приветливо помахал лапой.'
                                                if case==116:
                                                    assert scene_edit_provenance.valid_second_extraction_predecessor(db,ready)
                                                    with db.no_autoflush:
                                                        saved_value=fact.value; fact.value='подмена'
                                                        assert not scene_edit_provenance.valid_second_extraction_predecessor(db,ready)
                                                        fact.value=saved_value
                                        assert db.get(literature.Scene,scene).revision_id==ready.routing['provisional_base']
                                    if case==116:
                                        from bookfactory import lqe_edits
                                        with factory.begin() as db:
                                            ready=db.get(jobs.Run,run_id)
                                            with lqe_edits.provisional(db,ready):
                                                assert scene_edit_provenance.valid_second_extraction_predecessor(db,ready,provisional_scope=True)
                                    assert calls.count('selected')==3
                                    if case==118:
                                        archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
                                        assert archive.status_code==200,archive.text
                                        from test_restore_original_ids import client_for,post_archive
                                        restored,engine=client_for(tmp_path/'two-editor-extractor.db')
                                        try:
                                            imported=post_archive(restored,archive.content)
                                            assert imported.status_code==201,imported.text
                                            repeated=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
                                            assert repeated.status_code==200,repeated.text
                                            assert archived_stage_manifest(repeated.content)==archived_stage_manifest(archive.content)
                                        finally:
                                            restored.close();engine.dispose()
                                    if case in {117,119,120,121,122,123,124,125,126,127,128,129,130,131,132,133,134,135,136,137,138,139}:
                                        with factory() as db:
                                            ready=db.get(jobs.Run,run_id)
                                            previous=scene_edit_provenance.valid_second_extraction_predecessor(db,ready,return_proof=True)
                                            assert isinstance(previous,dict)
                                            assert scene_edit_provenance.different_second_cycle_editors(db,ready,{'model':'version-reviewer'})
                                            assert not scene_edit_provenance.different_second_cycle_editors(db,ready,{'model':'version-editor'})
                                        jobs.execute.run(run_id)
                                        with factory() as db:
                                            ready=db.get(jobs.Run,run_id)
                                            assert ready.status=='queued' and ready.stage==21,(ready.status,ready.error,calls)
                                            assert ready.steps[-1]['role']=='continuity_reviewer'
                                            assert db.get(literature.Scene,scene).revision_id==ready.routing['provisional_base']
                                            from bookfactory import portable_scene_stage
                                            rows=db.scalars(select(proof.SceneStageEvidence).where(
                                                proof.SceneStageEvidence.run_id==run_id,proof.SceneStageEvidence.fence==ready.fence)).all()
                                            prior=previous['previous']; revision=db.get(literature.Revision,ready.source['scene_revision_id'])
                                            bundle=portable_scene_stage.capture_continuity_after_second_edit(
                                                rows,revision,previous['extractor'],prior['original'],prior['prior'])
                                            assert bundle['run_id']==run_id
                                            def single(kind):
                                                entries=[entry for entry in bundle['entries'] if entry['kind']==kind]
                                                assert len(entries)==1
                                                return entries[0]['data']
                                            single('wire')
                                            receipt=single('receipt')['response']; review=single('review_result')
                                            assert receipt['transport']=='test' and receipt['actual_model']=='version-reviewer'
                                            assert review['validation']['id']==review['record']['validation_id']==ready.steps[-1]['validation_id']
                                            assert db.get(literature.Validation,review['validation']['id']).revision_id==revision.id
                                            forged=copy.deepcopy(bundle)
                                            start=next(entry for entry in forged['entries'] if entry['kind']=='start')
                                            start['data']['predecessor_snapshot'][-1]['role']='forged'
                                            start['data_hash']=literature.manifest_hash(start['data'])
                                            with pytest.raises(ValueError):
                                                portable_scene_stage.verify_continuity_after_second_edit(
                                                    forged,revision,previous['extractor'],prior['original'],prior['prior'])
                                            if case==120:
                                                assert scene_edit_provenance.valid_second_continuity_predecessor(db,ready)
                                                validation=db.get(literature.Validation,ready.steps[-1]['validation_id'])
                                                with db.no_autoflush:
                                                    saved_status=validation.status; validation.status='PASS'
                                                    assert not scene_edit_provenance.valid_second_continuity_predecessor(db,ready)
                                                    validation.status=saved_status
                                        if case==120:
                                            from bookfactory import lqe_edits
                                            with factory.begin() as db:
                                                ready=db.get(jobs.Run,run_id)
                                                with lqe_edits.provisional(db,ready):
                                                    assert scene_edit_provenance.valid_second_continuity_predecessor(db,ready,provisional_scope=True)
                                        if case in {121,122,123,124,125,126,127,136,137,138,139}:
                                            with factory() as db:
                                                ready=db.get(jobs.Run,run_id)
                                                assert scene_edit_provenance.valid_second_continuity_predecessor(db,ready)
                                            jobs.execute.run(run_id)
                                            with factory() as db:
                                                ready=db.get(jobs.Run,run_id)
                                                assert ready.status=='queued' and ready.stage==22,(ready.status,ready.error,calls)
                                                assert ready.steps[-1]['role']=='style_reviewer'
                                                validation=db.get(literature.Validation,ready.steps[-1]['validation_id'])
                                                assert validation and validation.revision_id==ready.source['scene_revision_id']
                                                assert db.get(literature.Scene,scene).revision_id==ready.routing['provisional_base']
                                                if case==122:
                                                    from bookfactory import scene_next_review_provenance
                                                    assert scene_next_review_provenance.valid(db,ready)
                                                    with db.no_autoflush:
                                                        original_status=validation.status; validation.status='PASS'
                                                        assert not scene_next_review_provenance.valid(db,ready)
                                                        validation.status=original_status
                                            if case==122:
                                                from bookfactory import lqe_edits, scene_next_review_provenance
                                                with factory.begin() as db:
                                                    ready=db.get(jobs.Run,run_id)
                                                    with lqe_edits.provisional(db,ready):
                                                        assert scene_next_review_provenance.valid(db,ready,provisional_scope=True)
                                            if case in {123,124,125,126,127}:
                                                from bookfactory import scene_next_review_provenance
                                                with factory() as db:
                                                    ready=db.get(jobs.Run,run_id)
                                                    assert scene_next_review_provenance.valid(db,ready)
                                                jobs.execute.run(run_id)
                                                with factory() as db:
                                                    ready=db.get(jobs.Run,run_id)
                                                    if case==125:
                                                        assert ready.status=='unknown_remote_outcome',(ready.status,ready.error,calls)
                                                        guard=db.scalar(select(specialist_source_guard.SpecialistSourceFence).where(
                                                            specialist_source_guard.SpecialistSourceFence.run_id==run_id,
                                                            specialist_source_guard.SpecialistSourceFence.fence==ready.fence))
                                                        assert guard and guard.status=='unknown_remote_outcome'
                                                    else:
                                                        assert ready.status=='queued' and ready.stage==23,(ready.status,ready.error,calls)
                                                        assert ready.steps[-1]['role']=='quality' and not ready.steps[-1]['quality']['blockers']
                                                    assert db.get(literature.Scene,scene).revision_id==ready.routing['provisional_base']
                                                if case==125:
                                                    attempted=len(calls); jobs.execute.run(run_id)
                                                    assert len(calls)==attempted
                                                if case==126:
                                                    assert race_asserted==['quality']
                                                if case in {124,127}:
                                                    if case==127:
                                                        # Test-only provenance substitution. Receipts stay transport=test;
                                                        # this isolates transactional promotion, not real qualification.
                                                        monkeypatch.setattr(literature,'independent_scene_review',lambda *_args,**_kwargs:True)
                                                    jobs.execute.run(run_id)
                                                    with factory() as db:
                                                        ready=db.get(jobs.Run,run_id)
                                                        assert ready.status in {'succeeded','paused_review'},(ready.status,ready.error,calls)
                                                        reports=[step for step in ready.steps if step.get('role')=='quality_verifier'
                                                                 and step.get('stage_index')==23]
                                                        assert len(reports)==1 and reports[0].get('status')=='succeeded'
                                                        finals=[step for step in ready.steps if step.get('role')=='final_validate']
                                                        assert len(finals)==1 and finals[0].get('status') in {'PASS','FAIL','INCONCLUSIVE'}
                                                        head=db.get(literature.Scene,scene).revision_id
                                                        assert head==(ready.source['scene_revision_id'] if ready.status=='succeeded' and finals[0]['status']=='PASS'
                                                                     else ready.routing['provisional_base'])
                                                        if case==127:
                                                            assert ready.status=='succeeded' and finals[0]['status']=='PASS',(ready.status,ready.error,finals[0])
                                                            assert head==ready.source['scene_revision_id']
                                                            assert all(step.get('transport') in (None,'local','test') for step in ready.steps)
                                        if case in {128,129,130,131,132,133,134,135}:
                                            if case==128:
                                                with factory() as db:
                                                    before_evidence={row.id:(row.fence,row.kind,row.data_hash) for row in
                                                        db.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id)).all()}
                                                    before_runs=set(db.scalars(select(jobs.Run.id).where(jobs.Run.project_id==project)).all())
                                                assert before_evidence
                                            assert client.post(P+f'/jobs/{run_id}/pause').status_code==200
                                            if case in {129,130,134,135}:
                                                with factory.begin() as db:
                                                    stopped=db.get(jobs.Run,run_id)
                                                    if case==129: db.get(providers.Connection,connection_id).generation+=1
                                                    elif case==130: stopped.error='unknown_remote_outcome'
                                                    elif case==134:
                                                        changed=copy.deepcopy(stopped.steps)
                                                        changed[20]['attempts']=[{'outcome':'unknown_remote_outcome'}]
                                                        stopped.steps=changed
                                                    else:
                                                        # An earlier unresolved start blocks another send even without a receipt.
                                                        proof._append(db,project,run_id,stopped.fence+1,'start',{'stage_index':21})
                                                availability=client.get(P+f'/jobs/{run_id}/resume-here')
                                                assert availability.status_code==200 and availability.json()['available'] is False
                                                denied=client.post(P+f'/jobs/{run_id}/resume-here/21',headers={'Idempotency-Key':'second-style-stale'})
                                                assert denied.status_code==409
                                            else:
                                                availability=client.get(P+f'/jobs/{run_id}/resume-here')
                                                assert availability.status_code==200 and availability.json()['available'] is True,availability.text
                                                attempted=len(calls)
                                                resumed=client.post(P+f'/jobs/{run_id}/resume-here/21',headers={'Idempotency-Key':'second-style-resume'})
                                                assert resumed.status_code==202 and resumed.json()['id']==run_id,resumed.text
                                                replay=client.post(P+f'/jobs/{run_id}/resume-here/21',headers={'Idempotency-Key':'second-style-resume'})
                                                assert replay.status_code==202 and replay.json()['id']==run_id
                                                assert len(calls)==attempted
                                                if case in {131,132,133}:
                                                    if case==131:
                                                        with factory() as db: base=db.get(literature.Scene,scene).revision_id
                                                        changed=client.put(P+f'/projects/{project}/scenes/{scene}',json={'text':'Другой текст.','expected_revision_id':base})
                                                        assert changed.status_code==200,changed.text
                                                    elif case==132:
                                                        with factory.begin() as db: db.get(providers.Connection,connection_id).generation+=1
                                                    else:
                                                        monkeypatch.setattr(scene_editor_resume,'NEXT_AVAILABLE',False)
                                                    jobs.execute.run(run_id)
                                                    with factory() as db:
                                                        stopped=db.get(jobs.Run,run_id)
                                                        assert stopped.status=='paused_stale',(stopped.status,stopped.error)
                                                    assert len(calls)==attempted
                                                if case==128:
                                                    jobs.execute.run(run_id)
                                                    with factory() as db:
                                                        ready=db.get(jobs.Run,run_id)
                                                        assert ready.status=='queued' and ready.stage==22,(ready.status,ready.error,calls)
                                                        assert ready.steps[-1]['role']=='style_reviewer'
                                                        assert db.get(literature.Scene,scene).revision_id==ready.routing['provisional_base']
                                                        after_evidence={row.id:(row.fence,row.kind,row.data_hash) for row in
                                                            db.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id)).all()}
                                                        assert all(after_evidence.get(key)==value for key,value in before_evidence.items())
                                                        assert set(db.scalars(select(jobs.Run.id).where(jobs.Run.project_id==project)).all())==before_runs
                                                    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
                                                    assert archive.status_code==200,archive.text
                                                    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
                                                        archived=json.loads(zipped.read('project.json'))
                                                    decisions=[item['data']['archived_scene_inplace_resume'] for item in archived['history']
                                                               if item['kind']=='scene_inplace_resume' and 'archived_scene_inplace_resume' in item['data']]
                                                    assert len(decisions)==1
                                                    damaged=copy.deepcopy(decisions[0]); damaged['snapshot']['steps'][20]['attempts']=[{'outcome':'unknown_remote_outcome'}]
                                                    damaged['snapshot']['steps_hash']=literature.manifest_hash(damaged['snapshot']['steps'])
                                                    damaged['snapshot_hash']=literature.manifest_hash(damaged['snapshot'])
                                                    from bookfactory.portable_inplace_resume import shape as resume_shape
                                                    with pytest.raises(ValueError,match='История доставки'):
                                                        resume_shape(damaged,project)
                                                    from test_restore_original_ids import client_for,post_archive
                                                    restored,engine=client_for(tmp_path/'second-style-resume.db')
                                                    try:
                                                        imported=post_archive(restored,archive.content)
                                                        assert imported.status_code==201,imported.text
                                                        repeated=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
                                                        assert repeated.status_code==200,repeated.text
                                                        assert archived_stage_manifest(repeated.content)==archived_stage_manifest(archive.content)
                                                    finally:
                                                        restored.close();engine.dispose()
                                        if case in {136,137,138,139}:
                                            if case in {137,139}:
                                                jobs.execute.run(run_id)
                                                with factory() as db:
                                                    ready=db.get(jobs.Run,run_id)
                                                    assert ready.status=='queued' and ready.stage==23,(ready.status,ready.error,calls)
                                            target_stage=22 if case in {136,138} else 23
                                            with factory() as db:
                                                ready=db.get(jobs.Run,run_id)
                                                assert ready.stage==target_stage
                                                before_evidence={row.id:(row.fence,row.kind,row.data_hash) for row in
                                                    db.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id)).all()}
                                                before_runs=set(db.scalars(select(jobs.Run.id).where(jobs.Run.project_id==project)).all())
                                            assert client.post(P+f'/jobs/{run_id}/pause').status_code==200
                                            availability=client.get(P+f'/jobs/{run_id}/resume-here')
                                            assert availability.status_code==200 and availability.json()['available'] is True,availability.text
                                            attempted=len(calls); key=f'second-literary-{target_stage}'
                                            resumed=client.post(P+f'/jobs/{run_id}/resume-here/{target_stage}',headers={'Idempotency-Key':key})
                                            assert resumed.status_code==202 and resumed.json()['id']==run_id,resumed.text
                                            replay=client.post(P+f'/jobs/{run_id}/resume-here/{target_stage}',headers={'Idempotency-Key':key})
                                            assert replay.status_code==202 and replay.json()['id']==run_id and len(calls)==attempted
                                            if case in {138,139}:
                                                with factory() as db: base=db.get(literature.Scene,scene).revision_id
                                                if case==138:
                                                    changed=client.put(P+f'/projects/{project}/scenes/{scene}',json={'text':'Другой текст.','expected_revision_id':base})
                                                    assert changed.status_code==200,changed.text
                                                else:
                                                    with factory.begin() as db: db.get(providers.Connection,connection_id).generation+=1
                                                jobs.execute.run(run_id)
                                                with factory() as db:
                                                    stopped=db.get(jobs.Run,run_id)
                                                    assert stopped.status=='paused_stale',(stopped.status,stopped.error)
                                                    head=db.get(literature.Scene,scene).revision_id
                                                    assert (head!=base) if case==138 else (head==base)
                                                assert len(calls)==attempted
                                            if case in {136,137}:
                                                jobs.execute.run(run_id)
                                                with factory() as db:
                                                    ready=db.get(jobs.Run,run_id)
                                                    expected_role='quality' if case==136 else 'quality_verifier'
                                                    done=[step for step in ready.steps if step.get('role')==expected_role and step.get('stage_index')==target_stage]
                                                    assert len(done)==1 and done[0].get('status')=='succeeded',(ready.status,ready.error,calls)
                                                    if case==136: assert ready.status=='queued' and ready.stage==23
                                                    else:
                                                        final=[step for step in ready.steps if step.get('role')=='final_validate']
                                                        assert len(final)==1 and final[0].get('status')=='INCONCLUSIVE' and ready.status=='paused_review'
                                                    assert db.get(literature.Scene,scene).revision_id==ready.routing['provisional_base']
                                                    after={row.id:(row.fence,row.kind,row.data_hash) for row in
                                                        db.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id)).all()}
                                                    assert all(after.get(key)==value for key,value in before_evidence.items())
                                                    assert set(db.scalars(select(jobs.Run.id).where(jobs.Run.project_id==project)).all())==before_runs
                                                archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
                                                assert archive.status_code==200,archive.text
                                                from test_restore_original_ids import client_for,post_archive
                                                restored,engine=client_for(tmp_path/f'second-literary-{target_stage}.db')
                                                try:
                                                    imported=post_archive(restored,archive.content)
                                                    assert imported.status_code==201,imported.text
                                                    repeated=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
                                                    assert repeated.status_code==200,repeated.text
                                                    assert archived_stage_manifest(repeated.content)==archived_stage_manifest(archive.content)
                                                finally:
                                                    restored.close();engine.dispose()
                                        if case==119:
                                            # Synthetic transport; a restored archive is inert and
                                            # retains original evidence and historical IDs.
                                            archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
                                            assert archive.status_code==200,archive.text
                                            with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
                                                document=json.loads(zipped.read('project.json'))
                                            groups=[h['data']['archived_scene_stage_evidence'] for h in document['history']
                                                    if h['kind']=='scene_stage_evidence' and 'archived_scene_stage_evidence' in h['data']]
                                            def continuity_group(data):
                                                candidates=[g for g in data if g['run_id']==run_id and any(
                                                    e['kind']=='start' and e['data'].get('stage_index')==20
                                                    and e['data'].get('role')=='continuity_reviewer' for e in g['entries'])]
                                                assert len(candidates)==1
                                                return candidates[0]
                                            group=continuity_group(groups)
                                            receipt=next(e for e in group['entries'] if e['kind']=='receipt')
                                            review=next(e for e in group['entries'] if e['kind']=='review_result')
                                            historical_id=review['data']['validation']['id']
                                            assert receipt['data']['response']['transport']=='test'
                                            assert review['data']['record']['validation_id']==historical_id
                                            assert sum(v['id']==historical_id for v in document['validations'])==1
                                            from bookfactory.archive_full import Archive,validate_archive
                                            validate_archive(Archive.model_validate(document),allow_original_canon=True)
                                            from test_restore_original_ids import client_for,post_archive
                                            restored,engine=client_for(tmp_path/'two-editor-continuity.db')
                                            try:
                                                imported=post_archive(restored,archive.content)
                                                assert imported.status_code==201,imported.text
                                                repeated=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
                                                assert repeated.status_code==200,repeated.text
                                                assert archived_stage_manifest(repeated.content)==archived_stage_manifest(archive.content)
                                                with zipfile.ZipFile(io.BytesIO(repeated.content)) as zipped:
                                                    replay=json.loads(zipped.read('project.json'))
                                                assert sum(v['id']==historical_id for v in replay['validations'])==1
                                            finally:
                                                restored.close();engine.dispose()
                                            for mode in ('validation_id','missing_review','prefix'):
                                                damaged=copy.deepcopy(document)
                                                changed=continuity_group([h['data']['archived_scene_stage_evidence']
                                                    for h in damaged['history'] if h['kind']=='scene_stage_evidence'
                                                    and 'archived_scene_stage_evidence' in h['data']])
                                                if mode=='missing_review':
                                                    changed['entries']=[e for e in changed['entries'] if e['kind']!='review_result']
                                                elif mode=='validation_id':
                                                    entry=next(e for e in changed['entries'] if e['kind']=='review_result')
                                                    entry['data']['record']['validation_id']='forged-historical-id'
                                                    entry['data']['validation']['id']='forged-historical-id'
                                                    entry['data_hash']=literature.manifest_hash(entry['data'])
                                                else:
                                                    entry=next(e for e in changed['entries'] if e['kind']=='start')
                                                    entry['data']['predecessor_snapshot'][-1]['role']='forged'
                                                    entry['data_hash']=literature.manifest_hash(entry['data'])
                                                with pytest.raises(ValueError):
                                                    validate_archive(Archive.model_validate(damaged),allow_original_canon=True)
                                    if case==114:
                                        jobs.execute.run(run_id)
                                        assert calls.count('selected')==3
                                if case==110:
                                    second_archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
                                    assert second_archive.status_code==200,second_archive.text
                                    from test_restore_original_ids import client_for,post_archive
                                    restored,engine=client_for(tmp_path/'two-editor-preflight.db')
                                    try:
                                        imported=post_archive(restored,second_archive.content)
                                        assert imported.status_code==201,imported.text
                                        repeated=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
                                        assert repeated.status_code==200,repeated.text
                                        assert archived_stage_manifest(repeated.content)==archived_stage_manifest(second_archive.content)
                                    finally:
                                        restored.close();engine.dispose()
                return
            with factory() as db:
                run=db.get(jobs.Run,run_id)
                assert run.stage==15 and run.status=='paused_review',(run.stage,run.status,run.error,calls)
                assert run.steps[-1]['role']=='final_validate' and run.steps[-1]['status']=='INCONCLUSIVE'
                assert db.get(literature.Scene,scene).accepted_revision_id is None
            assert calls.count('regression')==2
        archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert archive.status_code==200,archive.text
        from bookfactory.archive_full import Archive
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
            exported=Archive.model_validate_json(zipped.read('project.json'))
        frozen=next(h.data['archived_scene_pipeline_intent'] for h in exported.history
                    if h.kind=='scene_pipeline_intent' and h.data['archived_scene_pipeline_intent']['run_id']==run_id)
        stage=next(h.data['archived_scene_stage_evidence'] for h in exported.history
                   if h.kind=='scene_stage_evidence' and h.data['archived_scene_stage_evidence']['run_id']==run_id
                   and any(e['kind']=='start' and e['data']['role']=='editor'
                           for e in h.data['archived_scene_stage_evidence']['entries']))
        start=copy.deepcopy(next(e for e in stage['entries'] if e['kind']=='start'))
        start['data']['routing']['editor_regression_guard_method']='forged'
        start['data_hash']=literature.manifest_hash(start['data'])
        forged={k:copy.deepcopy(stage[k]) for k in ('method','id','project_id','run_id','fence')}
        forged['entries']=[start]
        revision=next(row for row in exported.revisions if row.id==start['data']['source']['scene_revision_id'])
        from bookfactory import portable_scene_stage
        with pytest.raises(ValueError): portable_scene_stage.verify(forged,frozen,revision)
        from test_restore_original_ids import client_for,post_archive
        restored,engine=client_for(tmp_path/'ancestor-candidate.db')
        try:
            imported=post_archive(restored,archive.content)
            assert imported.status_code==201,imported.text
            assert restored.get(P+f'/projects/{project}/archive-export?include_evidence=true').status_code==200
        finally:
            restored.close();engine.dispose()
        return
    if case==94:
        from bookfactory import scene_editor_resume
        before_calls=list(calls)
        monkeypatch.setattr(scene_editor_resume,'ENABLED',True)
        assert client.post(P+f'/jobs/{run_id}/resume').status_code==409
        with factory.begin() as db: db.get(jobs.Run,run_id).status='queued'
        jobs.execute.run(run_id)
        with factory() as db:
            run=db.get(jobs.Run,run_id)
            assert run.status=='paused_review' and 'Историческая редактура' in run.error
        assert calls==before_calls
        return
    if case in {86,87,92}:
        before_calls=list(calls)
        with factory.begin() as db:
            run=db.get(jobs.Run,run_id)
            if case==86:
                run.routing={**run.routing,'editor_regression_guard_method':'forged'}
            elif case==87:
                run.source={**run.source,'branch_id':'forged'}
            else:
                changed=copy.deepcopy(run.steps)
                changed[11]['output']['summary']='forged review'
                run.steps=changed
        assert not client.get(P+f'/jobs/{run_id}/resume-here').json()['available']
        resumed=client.post(P+f'/jobs/{run_id}/resume')
        if resumed.status_code==200:
            jobs.execute.run(run_id)
        with factory() as db:
            run=db.get(jobs.Run,run_id)
            assert run.status in {'paused_stale','paused_user','paused_review'}
        assert calls==before_calls
        return
    if target==7:
        from bookfactory import scene_editor_resume
        with factory.begin() as db:
            run=db.get(jobs.Run,run_id)
            assert scene_editor_resume.candidate(db,run)
            steps=copy.deepcopy(run.steps)
            changed=copy.deepcopy(steps); changed[-1]['candidate']+=' подмена'
            run.steps=changed
            assert not scene_editor_resume.candidate(db,run)
            assert not scene_edit_provenance.valid_editor_before_regression(db,run)
            run.steps=steps
            run.error='unknown_remote_outcome'
            assert not scene_editor_resume.candidate(db,run)
            run.error=None
            savepoint=db.begin_nested()
            try:
                proof._append(db,project,run_id,run.fence+1,'start',{'role':'regression_previous'})
                assert not scene_editor_resume.candidate(db,run)
            finally:
                savepoint.rollback()
            with monkeypatch.context() as no_synthetic_receipt:
                # Synthetic transport must never become provider evidence.
                no_synthetic_receipt.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:False)
                assert not scene_editor_resume.candidate(db,run)
        assert calls.count('editor')==1 and calls.count('regression')==0
        if guarded:
            if case==73:
                monkeypatch.setattr(scene_editor_resume,'ENABLED',False)
                assert not client.get(P+f'/jobs/{run_id}/resume-here').json()['available']
                assert client.post(P+f'/jobs/{run_id}/resume').status_code==409
                return
            if case==74:
                with factory.begin() as db: db.get(providers.Connection,connection_id).generation+=1
                assert not client.get(P+f'/jobs/{run_id}/resume-here').json()['available']
                assert client.post(P+f'/jobs/{run_id}/resume').status_code==409
                return
            if case==75:
                with factory.begin() as db:
                    run=db.get(jobs.Run,run_id)
                    proof._append(db,project,run_id,run.fence+1,'start',{'role':'regression_previous'})
                assert not client.get(P+f'/jobs/{run_id}/resume-here').json()['available']
                assert client.post(P+f'/jobs/{run_id}/resume').status_code==409
                return
            preview=client.get(P+f'/jobs/{run_id}/resume-here')
            assert preview.status_code==200 and preview.json()['available'],preview.text
            result=(client.post(P+f'/jobs/{run_id}/resume') if case==71 else
                    client.post(P+f'/jobs/{run_id}/resume-here/7',headers={'Idempotency-Key':'guarded-editor'}))
            assert result.status_code in {200,202},result.text
            if case==78:
                original_receipt=proof.receipt_in_transaction
                def fail_after_receipt(*args,**kwargs):
                    original_receipt(*args,**kwargs)
                    raise ValueError('Synthetic failure after receipt, before application')
                monkeypatch.setattr(proof,'receipt_in_transaction',fail_after_receipt)
            jobs.execute.run(run_id)
            with factory() as db:
                continued=db.get(jobs.Run,run_id)
                wires=db.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==run_id,
                    proof.SceneStageEvidence.kind=='wire')).all()
                budgets=[w.data.get('wire',{}) for w in wires if w.data.get('wire',{}).get('requested_model')=='regression']
                if case in {76,78,79}:
                    assert continued.status=='unknown_remote_outcome' and calls.count('regression')==1
                else:
                    assert budgets
                    print('synthetic regression input bytes / cap / output reserve:',
                          budgets[-1]['input_bound_bytes'],budgets[-1]['effective_input_cap'],budgets[-1]['reserved_output_tokens'])
                    assert continued.stage==8 and calls.count('regression')==1,(continued.status,continued.error,budgets)
            if case in {76,78,79}:
                assert client.post(P+f'/jobs/{run_id}/resume').status_code==409
                jobs.execute.run(run_id)
                assert calls.count('regression')==1
                return
            archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
            assert archive.status_code==200,archive.text
            if case==70:
                from test_restore_original_ids import client_for,post_archive
                restored,engine=client_for(tmp_path/'guarded-editor.db')
                try:
                    imported=post_archive(restored,archive.content)
                    assert imported.status_code==201,imported.text
                    exported=restored.get(P+f'/projects/{project}/archive-export?include_evidence=true')
                    assert exported.status_code==200,exported.text
                finally:
                    restored.close(); engine.dispose()
            return
        # Exercise only the inert portable history; no live continuation is
        # authorized by this synthetic decision or its test transport.
        from bookfactory import inplace_resume
        with factory.begin() as db:
            run=db.get(jobs.Run,run_id); value=inplace_resume.snapshot(run,'a'*64)
            db.add(inplace_resume.InplaceResumeDecision(project_id=project,run_id=run_id,key_hash='a'*64,
                stage=7,fence=run.fence,snapshot=value,snapshot_hash=literature.manifest_hash(value)))
        archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert archive.status_code==200,archive.text
        from bookfactory.archive_full import Archive,validate_archive
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
            altered=Archive.model_validate_json(zipped.read('project.json'))
        altered.history=[item for item in altered.history if not (item.kind=='scene_stage_evidence'
            and any(entry.get('kind')=='edit_candidate' for entry in item.data.get('archived_scene_stage_evidence',{}).get('entries',[])))]
        with pytest.raises(ValueError): validate_archive(altered,allow_original_canon=True)
        from test_restore_original_ids import client_for,post_archive
        restored,engine=client_for(tmp_path/'editor-pending.db')
        try:
            imported=post_archive(restored,archive.content)
            assert imported.status_code==201,imported.text
            assert restored.get(P+f'/projects/{project}/archive-export?include_evidence=true').status_code==200
            from sqlalchemy.orm import Session
            with Session(engine) as db: assert db.scalar(select(jobs.Run.id)) is None
        finally:
            restored.close(); engine.dispose()
        # A later archive may contain the first comparison after the saved
        # decision; its later fence must not invalidate prior history.
        assert client.post(P+f'/jobs/{run_id}/resume').status_code==200
        jobs.execute.run(run_id)
        with factory() as db:
            continued=db.get(jobs.Run,run_id)
            assert continued.stage==8 and calls.count('regression')==1,(continued.status,continued.error)
        later=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert later.status_code==200,later.text
        return
    if target in (8,9,10,11,12,13):
        from sqlalchemy import event
        before_calls=list(calls); writes=[]; engine=factory.kw['bind']
        def observe(_conn,_cursor,statement,_parameters,_context,_executemany):
            if statement.lstrip().split(None,1)[0].upper() in {'INSERT','UPDATE','DELETE'}: writes.append(statement)
        event.listen(engine,'before_cursor_execute',observe)
        try: preview=client.get(P+f'/jobs/{run_id}/resume-here')
        finally: event.remove(engine,'before_cursor_execute',observe)
        assert preview.status_code==200 and preview.json()['available'] is True,preview.text
        assert preview.json()['stage_index']==target and not writes and calls==before_calls
        if target==8:
            from bookfactory import lqe_edits
            with factory.begin() as db:
                current=db.get(jobs.Run,run_id)
                readonly=jobs.scene_context(db,project,scene,revision_override=current.source['scene_revision_id'])
                with lqe_edits.provisional(db,current):
                    transactional=jobs.current_run_source(db,current)
                assert readonly==transactional==current.source
            with factory.begin() as db: db.get(providers.Connection,connection_id).generation+=1
            stale=client.get(P+f'/jobs/{run_id}/resume-here')
            assert stale.status_code==200 and stale.json()['available'] is False and calls==before_calls
            with factory.begin() as db: db.get(providers.Connection,connection_id).generation-=1
    result=client.post(P+f'/jobs/{run_id}/resume-here/{target}',headers={'Idempotency-Key':'resume-edit'})
    assert result.status_code==202,result.text
    if case==95:
        # This synthetic gate is only a transaction probe, not publication evidence.
        actual_final_validate=literature.final_validate
        def synthetic_pass(db,*args,**kwargs):
            report=actual_final_validate(db,*args,**kwargs)
            validation=db.get(literature.Validation,report['id'])
            validation.status='PASS'; report['status']='PASS'
            db.flush()
            return report
        monkeypatch.setattr(literature,'final_validate',synthetic_pass)
    if case in {89,93}:
        name='receipt_in_transaction' if case==89 else 'capture_quality_result'
        original=getattr(proof,name)
        def fail_after_write(*args,**kwargs):
            original(*args,**kwargs)
            raise ValueError('Synthetic post-edit rollback after write')
        monkeypatch.setattr(proof,name,fail_after_write)
    jobs.execute.run(run_id)
    with factory() as db:
        run=db.get(jobs.Run,run_id)
        if case in {89,90,91,93}:
            from bookfactory import specialist_source_guard
            fence=db.scalar(select(specialist_source_guard.SpecialistSourceFence).where(
                specialist_source_guard.SpecialistSourceFence.run_id==run_id,
                specialist_source_guard.SpecialistSourceFence.fence==run.fence))
            assert run.status=='unknown_remote_outcome' and fence and fence.status=='unknown_remote_outcome'
            assert not db.scalar(select(proof.SceneStageEvidence.id).where(
                proof.SceneStageEvidence.run_id==run_id,proof.SceneStageEvidence.fence==run.fence,
                proof.SceneStageEvidence.kind=='receipt'))
            scene_row=db.get(literature.Scene,scene)
            assert scene_row.revision_id==run.routing['provisional_base']
        else:
            fence=None
        budgets=[row.data.get('wire',{}) for row in db.scalars(select(proof.SceneStageEvidence).where(
            proof.SceneStageEvidence.run_id==run_id,proof.SceneStageEvidence.kind=='wire')).all()]
        if guarded and case>=80:
            print('synthetic post-edit wire budgets:',[(v.get('requested_model'),v.get('input_bound_bytes'),
                  v.get('effective_input_cap'),v.get('reserved_output_tokens')) for v in budgets])
        if case not in {89,90,91,93}:
            assert run.stage==target+1 and run.steps[:target]==prefix,(run.stage,run.status,run.error,calls,budgets)
        if target==13:
            assert run.steps[-1]['role']=='final_validate',(run.status,run.error,run.steps[-1])
            assert run.steps[-1]['status']==('PASS' if case==95 else 'INCONCLUSIVE')
            assert run.status==('succeeded' if case==95 else 'paused_review')
            if case==95:
                from bookfactory.branches import BranchHead,main_branch
                scene_row=db.get(literature.Scene,scene)
                head=db.get(BranchHead,(main_branch(db,project).id,scene))
                assert scene_row.revision_id==head.draft_revision_id==run.source['scene_revision_id']
                assert scene_row.accepted_revision_id is None and head.accepted_revision_id is None
            from bookfactory.scene_pipeline_preflight import SceneLocalCheckpoint
            point=db.scalar(select(SceneLocalCheckpoint).where(SceneLocalCheckpoint.run_id==run.id,
                            SceneLocalCheckpoint.stage_index==run.stage))
            assert point and point.record['result']==run.steps[-1]['output']
    if case in {89,90,91,93}:
        before_calls=list(calls)
        assert client.post(P+f'/jobs/{run_id}/resume').status_code==409
        jobs.execute.run(run_id)
        assert calls==before_calls
        return
    assert calls.count('editor')==1 and calls.count('regression')==1
    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code==200,archive.text
    if target==13:
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
            payload=json.loads(zipped.read('project.json'))
        assert len([h for h in payload['history'] if h['kind']=='scene_final_checkpoint'])==1
    from bookfactory.archive_full import Archive, validate_archive
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        altered=Archive.model_validate_json(zipped.read('project.json'))
    if target>=10:
        altered.history=[item for item in altered.history if not (item.kind=='scene_stage_evidence'
            and any(entry.get('kind')=='start' and entry.get('data',{}).get('role')=='extractor'
                    and entry.get('data',{}).get('source',{}).get('text')==candidate
                    for entry in item.data.get('archived_scene_stage_evidence',{}).get('entries',[])))]
        with pytest.raises(ValueError): validate_archive(altered,allow_original_canon=True)
    if target==13:
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
            altered=Archive.model_validate_json(zipped.read('project.json'))
        for item in altered.history:
            if item.kind=='scene_stage_evidence':
                bundle=item.data.get('archived_scene_stage_evidence',{})
                bundle['entries']=[entry for entry in bundle.get('entries',[]) if entry.get('kind')!='final_result']
        with pytest.raises(ValueError): validate_archive(altered,allow_original_canon=True)
        # A modified saved run must not hide a missing final receipt by
        # pretending that the final verifier belonged to the earlier revision.
        for item in altered.history:
            if item.kind=='run':
                verifiers=[s for s in item.data.get('steps',[]) if s.get('role')=='quality_verifier']
                if len(verifiers)==2:
                    verifiers[-1]['target_revision_id']=verifiers[0].get('target_revision_id')
        with pytest.raises(ValueError): validate_archive(altered,allow_original_canon=True)
    from test_restore_original_ids import client_for, post_archive
    restored,engine=client_for(tmp_path/'real-edit.db')
    try:
        result=post_archive(restored,archive.content)
        assert result.status_code==201,result.text
        assert restored.get(P+f'/projects/{project}/archive-export?include_evidence=true').status_code==200
        from sqlalchemy.orm import Session
        with Session(engine) as db: assert db.scalar(select(jobs.Run.id)) is None
    finally:
        restored.close(); engine.dispose()
