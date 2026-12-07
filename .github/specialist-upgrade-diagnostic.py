"""Disposable PostgreSQL upgrade diagnostic, synthetic data and transport only."""
import json
import os
import sys
from contextlib import nullcontext
from pathlib import Path
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from bookfactory import auth, jobs, literature, permits, providers, scene_pipeline_intent
from bookfactory.adapters import Result
from bookfactory.db import SessionLocal
from bookfactory.main import app

P='/api/v1'
fixture=Path(os.environ['BF_DIAGNOSTIC_FIXTURE'])
mailbox=[]
auth.send_link=mailbox.append
jobs.heartbeat=lambda *_:nullcontext()
permits.permit=lambda *_:nullcontext()


class SyntheticTransport:
    attempt_log=[]
    def count_tokens(self,*_): return 1
    def generate(self,model,family,*_,**__):
        return Result(json.dumps({'facts':[]}), 'version-'+model,'synthetic',{})
    def close(self): pass


jobs.adapter=lambda _:SyntheticTransport()


def client():
    c=TestClient(app,base_url='https://testserver',headers={'Origin':'https://testserver'})
    response=c.post(P+'/auth/request',json={'email':auth.OWNER})
    assert response.status_code==202,response.text
    response=c.post(P+'/auth/verify',json={'token':mailbox[-1]})
    assert response.status_code==200,response.text
    c.headers['X-CSRF-Token']=response.json()['csrf_token']
    return c


def seed():
    with client() as c:
        project=c.post(P+'/projects',json={'title':'Синтетический старый проект'}).json()['id']
        book=c.post(P+f'/projects/{project}/books',json={'title':'Диагностика'}).json()['id']
        scenes=[c.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':f'Сцена {i}','text':f'Рассвет {i}.'}).json()['id'] for i in range(2)]
        with SessionLocal.begin() as db:
            connection=providers.Connection(id=str(uuid4()),provider='openai',name='Synthetic',generation=1)
            db.add(connection); db.flush()
            for model in ('selected','reviewer','reviewer2'):
                db.add(providers.Catalog(connection_id=connection.id,model=model,name=model,raw={},methods=[],input_limit=64000,probes={
                    'responses/structured':{'result':'supported','generation':1},'resolved/responses':'version-'+model}))
            bindings={role:{'connection_id':connection.id,'model':model} for role,model in
                      (('extractor','selected'),('continuity_reviewer','reviewer'),('style_reviewer','reviewer2'))}
            db.add(providers.Profile(scope=project,preset='custom',bindings=bindings))
            connection_id=connection.id
        runs=[]
        for scene in scenes:
            response=c.post(P+'/jobs',json={'project_id':project,'scene_id':scene,'kind':'review','scene_pipeline':'local-preflight-v1'})
            assert response.status_code==202,response.text
            run_id=response.json()['id']; jobs.execute.run(run_id); runs.append(run_id)
            with SessionLocal() as db:
                run=db.get(jobs.Run,run_id)
                intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run_id))
                assert run.stage==1 and run.status=='queued',(run.stage,run.status,run.error)
                assert intent.intent['execution_graph']['version']=='scene-execution-dag-v2'
        fixture.write_text(json.dumps({'project':project,'book':book,'scenes':scenes,'runs':runs,'connection':connection_id}))
        print('Seeded old project, scenes and durable DAG v2 checkpoints on revision 0078.')


def gate(index):
    from bookfactory import specialist_source_guard as guard
    data=json.loads(fixture.read_text()); run_id=data['runs'][index]
    with SessionLocal() as db:
        assert db.connection().exec_driver_sql('select current_user').scalar_one()=='bestbooks_runtime'
        assert guard.installed(db) is (index==1)
        assert guard.installed(db,require_enabled=False)
        run=db.get(jobs.Run,run_id)
        intent=db.scalar(select(scene_pipeline_intent.ScenePipelineIntent).where(scene_pipeline_intent.ScenePipelineIntent.run_id==run_id))
        assert intent.intent['execution_graph']['version']=='scene-execution-dag-v2' and run.stage==1
    jobs.execute.run(run_id)
    with SessionLocal() as db:
        run=db.get(jobs.Run,run_id)
        assert run.stage==2 and run.steps[-1]['role']=='extractor' and run.steps[-1]['transport']=='test', (run.stage,run.status,run.error)
    with client() as c:
        archive=c.get(P+f"/projects/{data['project']}/archive-export?include_evidence=true")
        assert archive.status_code==200,archive.text
        scene=c.get(P+f"/projects/{data['project']}/scenes/{data['scenes'][index]}")
        assert scene.status_code==200,scene.text
        current=scene.json()
        response=c.put(P+f"/projects/{data['project']}/scenes/{data['scenes'][index]}",json={
            'text':f'Обновлённый рассвет {index}.','expected_revision_id':current['revision_id']})
        assert response.status_code==200,response.text
    print(f'Runtime gate {index}: old DAG continued with test transport, archive exported and normal edit saved.')


def guards():
    from bookfactory import specialist_source_guard as guard, batch_source_guard, batch_disclosure
    data=json.loads(fixture.read_text()); run_id=data['runs'][1]; project=data['project']; connection_id=data['connection']
    with SessionLocal.begin() as db:
        assert guard.installed(db) and guard.lock(db,project)
        db.add(guard.SpecialistSourceFence(id=str(uuid4()),project_id=project,run_id=run_id,
            fence=100,wire_id='synthetic',wire_hash='synthetic',status='running'))
        db.flush()
    with SessionLocal() as db:
        assert not batch_source_guard.lock(db,project)
    with SessionLocal.begin() as db:
        for sql,params in (("UPDATE literature_projects SET title='blocked' WHERE id=:id",{'id':project}),
                           ("UPDATE provider_connections SET generation=generation+1 WHERE id=:id",{'id':connection_id})):
            with db.begin_nested() as nested:
                try: db.execute(text(sql),params)
                except DBAPIError: nested.rollback()
                else: raise AssertionError('specialist fence failed to block source/configuration')
        row=db.scalar(select(guard.SpecialistSourceFence).where(guard.SpecialistSourceFence.run_id==run_id,
            guard.SpecialistSourceFence.fence==100)); row.status='completed'; db.flush()
    with SessionLocal.begin() as db:
        assert batch_source_guard.lock(db,project)
        db.add(batch_disclosure.BatchWriterFence(id=str(uuid4()),project_id=project,run_id=run_id,fence=101,status='running'))
    with SessionLocal.begin() as db:
        with db.begin_nested() as nested:
            try: db.execute(text("UPDATE literature_projects SET title='blocked' WHERE id=:id"),{'id':project})
            except DBAPIError: nested.rollback()
            else: raise AssertionError('0076 batch fence failed to block project')
        row=db.scalar(select(batch_disclosure.BatchWriterFence).where(batch_disclosure.BatchWriterFence.run_id==run_id,
            batch_disclosure.BatchWriterFence.fence==101)); row.status='completed'
    print('Runtime role: 0079 and 0076 fences both blocked conflicting writes and released after completion.')


if sys.argv[1]=='seed': seed()
elif sys.argv[1]=='gate': gate(int(sys.argv[2]))
elif sys.argv[1]=='guards': guards()
else: raise SystemExit('Unknown diagnostic mode')
