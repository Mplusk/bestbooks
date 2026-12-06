"""PostgreSQL serialization with synthetic runs; no provider delivery."""
import copy
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from sqlalchemy import select
from fastapi.testclient import TestClient

from bookfactory import jobs, literature, scene_resume
from test_postgres_integration import postgres  # noqa:F401
from test_review_reuse_postgres import build


def test_same_resume_key_is_serialized(postgres,monkeypatch):
    client,app,project,old_id,_=build(postgres,monkeypatch)
    app.include_router(scene_resume.router,prefix='/api/v1')
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    with postgres.begin() as s:
        old=s.get(jobs.Run,old_id);route=copy.deepcopy(old.routing)
        route['sequence']=['extractor','continuity_reviewer','style_reviewer']
        route['bindings']['style_reviewer']={'provider':'ollama','model':'style','fallbacks':[]}
        old.routing=route
    created=[]
    def fake_start(db,data,key=None,retry_of=None,commit=True):
        old=db.get(jobs.Run,retry_of)
        run=jobs.Run(id=literature.uid(),project_id=data.project_id,scene_id=data.scene_id,kind='review',
            request_key=key,retry_of=retry_of,body_hash='b'*64,status='queued',stage=0,
            source=copy.deepcopy(old.source),routing=copy.deepcopy(old.routing),steps=[],instructions=old.instructions)
        db.add(run);db.flush();created.append(run.id);return run
    monkeypatch.setattr(jobs,'start',fake_start)
    barrier=Barrier(2,timeout=10)
    def submit():
        with TestClient(app) as session:
            barrier.wait()
            return session.post(f'/api/v1/jobs/{old_id}/resume-from/0',headers={'Idempotency-Key':'same'})
    with ThreadPoolExecutor(2) as pool:
        futures=[pool.submit(submit) for _ in range(2)]
        results=[f.result(timeout=15) for f in futures]
    assert [r.status_code for r in results]==[202,202]
    assert results[0].json()['id']==results[1].json()['id'] and len(created)==1
    assert client.post(f'/api/v1/jobs/{old_id}/resume-from/1',headers={'Idempotency-Key':'same'}).status_code==409
    with postgres() as s:
        rows=s.scalars(select(scene_resume.SceneResumeIntent)).all()
        assert len(rows)==1 and rows[0].run_id==created[0]
    client.close()
