"""HTTP writer continuation using jobs.start and synthetic model transport."""
import copy
import io
import json
import os
import zipfile
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from sqlalchemy import select

from bookfactory import jobs, literature, providers, scene_pipeline_intent, scene_resume
from bookfactory import scene_stage_evidence as proof, scene_writer_provenance
from bookfactory.adapters import Result
from bookfactory.lqe_metrics import KEYS
from test_private_workspace import P, site  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401


def test_source_rebaseline_allows_only_verified_ollama_attribution():
    from bookfactory.writer_resume import equivalent_source
    before={'provider':'ollama','text':'Текст','scene_revision_id':'rev'}
    author={'provider':'ollama','model':'Writer:latest','actual_model':'models/writer:1'}
    after={**before,'ollama_author':{'model':'writer:latest','actual_model':'writer:1'}}
    assert equivalent_source(before,after,author)
    for changed in ({**after,'text':'Подмена'}, {**after,'ollama_author':{'model':'writer:latest','actual_model':'other'}},
                    {**after,'provider':'gemini'}, {**after,'extra':'value'}):
        assert not equivalent_source(before,changed,author)
    assert not equivalent_source(before,after,{**author,'provider':'gemini'})


@pytest.mark.parametrize('variant',['stable','rotated','routing_changed','changed_revision','google','actual_mismatch',
    'inplace_1','inplace_2','inplace_3','inplace_4','inplace_5','inplace_6','inplace_quality_mismatch','inplace_rotated','inplace_preview_rotated','inplace_ollama','inplace_ollama_spoof',
    'existing_1','existing_2','existing_3','existing_4','existing_5',
    pytest.param('inplace_pg_race',marks=pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='PostgreSQL required')),
    pytest.param('existing_pg_race',marks=pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='PostgreSQL required')),
    pytest.param('inplace_concurrent',marks=pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='PostgreSQL required')),
    pytest.param('concurrent',marks=pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='PostgreSQL required'))])
def test_real_start_writer_continues_to_formal_gate(trace_job,monkeypatch,variant,tmp_path):
    client,factory,project,connection_id,old_id,bindings=trace_job
    with factory.begin() as db:
        old=db.get(jobs.Run,old_id); book=db.get(literature.Scene,old.scene_id).book_id
        db.add(providers.Catalog(connection_id=connection_id,model='writer',name='writer',raw={},methods=[],probes={
            'responses/stream':{'result':'supported','generation':1},
            'responses/structured':{'result':'supported','generation':1},'resolved/responses':'version-writer'}))
        new_bindings=copy.deepcopy(bindings); new_bindings['writer']={'connection_id':connection_id,'model':'writer'}
        if variant.startswith('inplace_ollama'):
            ollama_id=providers.uid()
            db.add(providers.Connection(id=ollama_id,provider='ollama',name='Тест Ollama',generation=1))
            db.flush()
            db.add(providers.Catalog(connection_id=ollama_id,model='writer',name='writer',raw={},methods=[],probes={
                'chatCompletions/stream':{'result':'supported','generation':1},
                'resolved/chatCompletions':'version-writer'}))
            new_bindings['writer']={'connection_id':ollama_id,'model':'writer'}
        db.add(providers.Profile(scope=project,preset='custom',bindings=new_bindings))
    existing=variant.startswith('existing_')
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Новая','text':'Тим увидел рассвет.' if existing else ''}).json()['id']
    docs=P+f'/projects/{project}/documents'
    for kind in ('style','plan'):
        document=client.post(docs,json={'kind':kind,'title':kind,'content':'Для теста'}).json()
        assert client.post(docs+'/'+document['id']+'/approve').status_code==200
    assert client.put(P+f'/projects/{project}/scenes/{scene}/scope',json={'plan_id':document['id']}).status_code==200
    monkeypatch.setattr(proof,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:isinstance(receipt,dict) and receipt.get('transport')=='test')
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    calls=[]; quality_started=Event(); quality_release=Event()
    class Transport:
        attempt_log=[]
        def count_tokens(self,*args): return 1
        def generate(self,model,family,*args,**kwargs):
            calls.append(model)
            if (variant=='inplace_pg_race' and len(calls)==5 or variant=='existing_pg_race' and len(calls)==4):
                quality_started.set()
                if not quality_release.wait(20): raise RuntimeError('quality race timed out')
            if model=='writer': value='Тим увидел рассвет.'
            elif model=='selected': value=json.dumps({'facts':[]},ensure_ascii=False)
            elif model in {'reviewer','reviewer2'} and len(calls)<=(3 if existing else 4):
                value={'findings':[],'summary':'Тест','extraction_span_assessments':[{'span_id':'S1',
                    'status':'NO_SIGNIFICANT_FACTS','reason':'Тест','extracted_quotes':[],'omissions':[]}]}
                if model=='reviewer': value.update(extraction_coverage={'status':'PASS','reason':'Тест'},
                    plan_compliance={'status':'PASS','reason':'Тест','quote':'Тим увидел рассвет.'})
                value=json.dumps(value,ensure_ascii=False)
            else:
                value=json.dumps({'coverage':[{'criterion':key,'status':'CHECKED','quote':'Тим увидел рассвет.',
                    'reason':'Тест'} for key in KEYS],'findings':[],'spelling':'CLEAR','punctuation':'CLEAR',
                    'contradictions':'CLEAR'},ensure_ascii=False)
            actual='version-unexpected' if variant=='actual_mismatch' and model=='selected' else 'version-'+model
            if variant=='inplace_quality_mismatch' and len(calls)==5: actual='version-writer'
            return Result(value,actual,'fixture',{})
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:Transport())
    created=client.post(P+'/jobs',json={'project_id':project,'scene_id':scene,'kind':'write',
                         'scene_pipeline':'local-preflight-v1'},headers={'Idempotency-Key':'real-writer'})
    assert created.status_code==202,created.text
    origin_id=created.json()['id']; jobs.execute.run(origin_id)
    with factory() as db:
        origin=db.get(jobs.Run,origin_id)
        assert origin.stage==1 and origin.status=='queued', (origin.status,origin.error)
    if variant.startswith('inplace_') or existing:
        target=int(variant[-1]) if variant[-1].isdigit() else 5 if variant in {'inplace_quality_mismatch','inplace_pg_race'} else 4 if variant=='existing_pg_race' else 3
        for _ in range(target-1): jobs.execute.run(origin_id)
    assert client.post(P+f'/jobs/{origin_id}/pause').status_code==200
    if variant.startswith('inplace_') or existing:
        with factory() as db:
            old=db.get(jobs.Run,origin_id)
            assert old.stage==target and old.status=='paused_user', (old.stage,old.status,old.error)
            prefix=copy.deepcopy(old.steps); before_calls=list(calls)
        path=P+f'/jobs/{origin_id}/resume-here/{target}'
        if variant=='inplace_preview_rotated':
            with factory.begin() as db: db.get(providers.Connection,connection_id).generation+=1
            preview=client.get(P+f'/jobs/{origin_id}/resume-here')
            assert preview.status_code==200 and preview.json()['available'] is False
            assert preview.json()['reason_code']=='unverified' and calls==before_calls
            return
        if variant in {'inplace_1','existing_1'}:
            with factory() as db: runs_before=len(db.scalars(select(jobs.Run.id)).all())
            from sqlalchemy import event
            writes=[]; engine=factory.kw['bind']
            def observe(_conn,_cursor,statement,_parameters,_context,_executemany):
                if statement.lstrip().split(None,1)[0].upper() in {'INSERT','UPDATE','DELETE'}: writes.append(statement)
            event.listen(engine,'before_cursor_execute',observe)
            try: preview=client.get(P+f'/jobs/{origin_id}/resume-here')
            finally: event.remove(engine,'before_cursor_execute',observe)
            assert preview.status_code==200 and preview.json()['available'] is True,preview.text
            assert preview.json()['stage_index']==target and preview.json()['reason_code']=='ready'
            assert not writes
            with factory() as db: assert len(db.scalars(select(jobs.Run.id)).all())==runs_before
            assert calls==before_calls
            if variant=='inplace_1':
                from fastapi.testclient import TestClient
                from bookfactory import auth
                with TestClient(client.app) as anonymous:
                    assert anonymous.get(P+f'/jobs/{origin_id}/resume-here').status_code==401
                token=client.cookies.get(auth.COOKIE)
                with factory.begin() as db:
                    credential=db.get(auth.Credential,auth.digest(token)); touched=credential.touched
                    credential.touched=0
                try: assert client.get(P+f'/jobs/{origin_id}/resume-here').status_code==401
                finally:
                    with factory.begin() as db: db.get(auth.Credential,auth.digest(token)).touched=touched
            monkeypatch.setattr(scene_resume,'ENABLED',False)
            assert client.get(P+f'/jobs/{origin_id}/resume-here').json()['reason_code']=='disabled'
            monkeypatch.setattr(scene_resume,'ENABLED',True)
        if variant=='inplace_ollama_spoof':
            from bookfactory import lqe_independent
            monkeypatch.setattr(lqe_independent,'ollama_author',lambda *_:{'model':'writer','actual_model':'forged'})
            assert client.post(path,headers={'Idempotency-Key':'inplace-key'}).status_code==409
            assert calls==before_calls
            return
        if variant=='inplace_concurrent':
            barrier=Barrier(2,timeout=10)
            def submit():
                barrier.wait()
                return client.post(path,headers={'Idempotency-Key':'inplace-key'})
            with ThreadPoolExecutor(2) as pool:
                responses=[future.result(timeout=15) for future in [pool.submit(submit),pool.submit(submit)]]
            assert any(item.status_code==202 for item in responses)
            assert all(item.status_code in {202,409} for item in responses)
            first=next(item for item in responses if item.status_code==202)
        else:
            first=client.post(path,headers={'Idempotency-Key':'inplace-key'})
        assert first.status_code==202,first.text
        second=client.post(path,headers={'Idempotency-Key':'inplace-key'})
        assert second.status_code==202 and second.json()['id']==origin_id
        from bookfactory.inplace_resume import InplaceResumeDecision
        with factory() as db:
            assert len(db.scalars(select(InplaceResumeDecision).where(InplaceResumeDecision.run_id==origin_id)).all())==1
            assert not db.scalars(select(jobs.Run).where(jobs.Run.retry_of==origin_id)).all()
        if variant=='inplace_rotated':
            with factory.begin() as db: db.get(providers.Connection,connection_id).generation+=1
            jobs.execute.run(origin_id)
            with factory() as db:
                run=db.get(jobs.Run,origin_id)
                assert run.status=='paused_stale' and run.steps==prefix
            assert calls==before_calls
            return
        if variant in {'inplace_pg_race','existing_pg_race'}:
            with ThreadPoolExecutor(1) as pool:
                future=pool.submit(jobs.execute.run,origin_id)
                try:
                    assert quality_started.wait(15)
                    with factory.begin() as db:
                        report=db.get(literature.Validation,prefix[3 if existing else 4]['validation_id'])
                        report.coverage={'concurrent_test_change':True}
                finally:
                    quality_release.set()
                future.result(timeout=25)
            with factory() as db:
                run=db.get(jobs.Run,origin_id)
                assert run.stage==target and run.status in {'paused_review','paused_stale'}
                assert run.steps[:target]==prefix
                assert not any(step.get('role')=='final_validate' for step in run.steps)
            assert len(calls)==len(before_calls)+1
            return
        jobs.execute.run(origin_id)
        with factory() as db:
            run=db.get(jobs.Run,origin_id)
            if variant=='inplace_quality_mismatch':
                assert run.stage==target and run.status in {'paused_review','paused_stale'}
                assert run.steps[:target]==prefix
                assert not any(step.get('role')=='final_validate' for step in run.steps)
                return
            assert run.stage==target+1 and run.steps[:target]==prefix,(run.stage,run.status,run.error)
            if target==6 and not existing:
                assert run.steps[5]['role']=='quality' and run.steps[6]['role']=='quality_verifier'
                assert run.steps[5]['actual_model']!=run.steps[6]['actual_model']
                assert run.steps[0]['actual_model'] not in {run.steps[5]['actual_model'],run.steps[6]['actual_model']}
                assert run.steps[6]['transport']=='test'
                assert run.steps[-1]['role']=='final_validate' and run.steps[-1]['status']=='INCONCLUSIVE'
            if target==5 and existing:
                assert run.steps[4]['role']=='quality' and run.steps[5]['role']=='quality_verifier'
                assert run.steps[4]['actual_model']!=run.steps[5]['actual_model']
                assert run.steps[-1]['role']=='final_validate' and run.steps[-1]['status']=='INCONCLUSIVE'
        assert calls.count('writer')==(0 if existing else 1)
        if target==1 and not existing: assert calls==before_calls
        assert client.get(P+f'/projects/{project}/archive-export').status_code==409
        archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
        assert archive.status_code==200,archive.text
        from bookfactory.archive_full import Archive, validate_archive
        with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
            altered=Archive.model_validate_json(zipped.read('project.json'))
        decision=next(item.data['archived_scene_inplace_resume'] for item in altered.history
                      if item.kind=='scene_inplace_resume')
        decision['snapshot']['source']['text']='Подменённый текст.'
        decision['snapshot']['source_hash']=literature.manifest_hash(decision['snapshot']['source'])
        decision['snapshot_hash']=literature.manifest_hash(decision['snapshot'])
        with pytest.raises(ValueError):
            validate_archive(altered,allow_original_canon=True)
        if target==6 or target==5 and existing:
            with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
                altered=Archive.model_validate_json(zipped.read('project.json'))
            for item in altered.history:
                stage=item.data.get('archived_scene_stage_evidence',{})
                if item.kind=='scene_stage_evidence' and stage.get('run_id')==origin_id:
                    stage['entries']=[entry for entry in stage.get('entries',[]) if entry.get('kind')!='final_result']
            with pytest.raises(ValueError):
                validate_archive(altered,allow_original_canon=True)
        from test_restore_original_ids import client_for, post_archive
        restored,engine=client_for(tmp_path/f'inplace-{target}.db')
        try:
            result=post_archive(restored,archive.content)
            assert result.status_code==201,result.text
            assert restored.get(P+f'/projects/{project}/archive-export?include_evidence=true').status_code==200
            from sqlalchemy.orm import Session
            with Session(engine) as db:
                assert db.scalar(select(jobs.Run.id)) is None
                assert db.scalar(select(InplaceResumeDecision.id)) is None
        finally:
            restored.close(); engine.dispose()
        return
    if variant in {'rotated','google'}:
        with factory.begin() as db:
            connection=db.get(providers.Connection,connection_id)
            if variant=='rotated': connection.generation+=1
            else: connection.provider='gemini'
    elif variant=='routing_changed':
        with factory.begin() as db:
            changed=copy.deepcopy(new_bindings); changed['extractor']={'connection_id':connection_id,'model':'reviewer'}
            db.add(providers.Profile(scope=project,preset='custom',bindings=changed))
    elif variant=='changed_revision':
        with factory() as db:
            revision=db.get(literature.Scene,scene).revision_id
        assert client.put(P+f'/projects/{project}/scenes/{scene}',json={'text':'Другой текст.','expected_revision_id':revision}).status_code==200
    if variant=='concurrent':
        barrier=Barrier(2,timeout=10)
        def submit():
            barrier.wait()
            return client.post(P+f'/jobs/{origin_id}/resume-from/1',headers={'Idempotency-Key':'real-resume'})
        with ThreadPoolExecutor(2) as pool:
            responses=[future.result(timeout=15) for future in [pool.submit(submit),pool.submit(submit)]]
        assert any(item.status_code==202 for item in responses)
        assert all(item.status_code in {202,409} for item in responses)
        assert len({item.json()['id'] for item in responses if item.status_code==202})==1
        continued=next(item for item in responses if item.status_code==202)
    else:
        continued=client.post(P+f'/jobs/{origin_id}/resume-from/1',headers={'Idempotency-Key':'real-resume'})
    if variant not in {'stable','actual_mismatch','concurrent'}:
        assert continued.status_code==409,continued.text
        with factory() as db:
            assert db.get(jobs.Run,origin_id).status=='paused_user'
            assert db.scalar(select(jobs.Run.id).where(jobs.Run.retry_of==origin_id)) is None
        assert calls==['writer']
        return
    assert continued.status_code==202,continued.text
    new_id=continued.json()['id']
    with factory() as db:
        run=db.get(jobs.Run,new_id)
        assert run.source==jobs.scene_context(db,project,scene)
        assert run.routing['sequence']==['scene_local_preflight','extractor','continuity_reviewer',
                                         'style_reviewer','quality','quality_verifier']
        assert db.scalar(select(scene_pipeline_intent.ScenePipelineIntent.id).where(
            scene_pipeline_intent.ScenePipelineIntent.run_id==new_id))
    for _ in range(6): jobs.execute.run(new_id)
    with factory() as db:
        run=db.get(jobs.Run,new_id)
        if variant=='actual_mismatch':
            assert run.status=='paused_stale' and run.stage==1
            assert run.steps[-1]['status']=='model_version_changed' and run.steps[-1]['actual_model']=='version-unexpected'
            assert db.get(literature.Scene,scene).accepted_revision_id is None
            return
        assert run.steps[-1]['role']=='final_validate' and run.steps[-1]['status']=='INCONCLUSIVE'
        assert all(step.get('transport') in {None,'local','test'} for step in run.steps)
        assert all(step.get('actual_model')=='version-'+step['model'] for step in run.steps if step.get('transport')=='test')
        assert db.get(literature.Scene,scene).accepted_revision_id is None
    assert calls.count('writer')==1
    archive=client.get(P+f'/projects/{project}/archive-export?include_evidence=true')
    assert archive.status_code==200,archive.text
    from test_restore_original_ids import client_for, post_archive
    restored,engine=client_for(tmp_path/'real-start-resume.db')
    try:
        result=post_archive(restored,archive.content)
        assert result.status_code==201,result.text
        assert restored.get(P+f'/projects/{project}/archive-export?include_evidence=true').status_code==200
        from sqlalchemy.orm import Session
        with Session(engine) as db:
            assert db.scalar(select(jobs.Run.id)) is None
    finally:
        restored.close(); engine.dispose()
