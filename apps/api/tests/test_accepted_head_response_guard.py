"""Concurrent accepted-head changes for the ordinary, unflagged worker path."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace

import pytest
from sqlalchemy import select

os.environ.setdefault('DATABASE_URL', 'sqlite://')
from bookfactory import jobs, literature, permits, providers, settings
from bookfactory.adapters import Result
from bookfactory.branches import BranchHead, main_branch
from test_private_workspace import site, login, P  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401


@pytest.mark.parametrize('target',['writer','editor','provisional'])
@pytest.mark.parametrize('change',['scene','head','both','none'])
@pytest.mark.parametrize('unknown',[False,True])
def test_late_standard_response_checks_accepted_heads(site,monkeypatch,target,change,unknown):
    if unknown and (target,change)!=('provisional','both'):
        pytest.skip('unknown provisional outcome is exercised once')
    client,mailbox,factory=site
    login(client,mailbox)
    project=client.post(P+'/projects',json={'title':'Тест'}).json()['id']
    book=client.post(P+f'/projects/{project}/books',json={'title':'Книга'}).json()['id']
    original='' if target=='writer' else 'Рассвет. На полке лежало письмо, а рядом тихо стоял старый фонарь под голубым окном маленького дома.'
    scene=client.post(P+f'/projects/{project}/books/{book}/scenes',json={'title':'Сцена','text':original}).json()['id']
    binding={'provider':'ollama','model':'test-author','family':'test','fallbacks':[]}
    critic={'provider':'deepseek','model':'test-critic','family':'test','fallbacks':[]}
    with factory.begin() as s:
        obj=s.get(literature.Scene,scene); branch=main_branch(s,project); head=s.get(BranchHead,(branch.id,scene))
        base=obj.revision_id
        if target=='provisional':
            edited=original.replace('свет','цвет')
            revision=literature.Revision(id=literature.uid(),scene_id=scene,parent_id=base,text=edited,
                sha256=literature.digest(edited),source='reviewed_edit',provider='ollama')
            s.add(revision); s.flush()
            obj.revision_id=revision.id; head.draft_revision_id=revision.id; s.flush()
            source=jobs.scene_context(s,project,scene)
            obj.revision_id=base; head.draft_revision_id=base; s.flush()
        else:
            source=jobs.scene_context(s,project,scene)
        role={'writer':'writer','editor':'editor','provisional':'extractor'}[target]
        routing={'sequence':[role], 'bindings':{'writer':binding,'editor':binding,
            'regression_previous':critic,'extractor':critic},'configuration':settings.snapshot(s)}
        if target=='provisional': routing['provisional_base']=base
        steps=([{'role':'style_reviewer','status':'succeeded','revision_id':base,
                 'output':{'findings':[{'quote':'свет','message':'Проверить слово',
                    'suggestion':'Исправить слово','severity':'major','category':'STYLE'}]}}]
               if target=='editor' else [])
        run=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene,kind='write' if target=='writer' else 'review',
            body_hash='a'*64,status='queued',stage=0,source=source,routing=routing,steps=steps,fence=0)
        s.add(run); run_id=run.id; before_steps=len(steps)
    monkeypatch.setattr(jobs,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda *_:nullcontext())
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(jobs,'get_binding',lambda _db,b:(SimpleNamespace(id='test',provider=b['provider'],generation=1),None,b.get('family','test')))
    from bookfactory import capabilities
    monkeypatch.setattr(capabilities,'observe',lambda *_a,**_k:None)
    sent,release=Event(),Event(); calls=[]
    class FixtureTransport:
        attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,family,instruction,payload,*args,**kwargs):
            calls.append(model); sent.set(); assert release.wait(15)
            if unknown:
                from bookfactory.adapters import ProviderError
                exc=ProviderError('unknown_remote_outcome')
                exc.bookfactory_attempts=[{'transport':'test','outcome':'unknown_remote_outcome'}]
                exc.bookfactory_result={'transport':'test','response_id':'synthetic-unknown'}
                raise exc
            answer={'editor':json.dumps({'edits':[{'original':'свет','replacement':'цвет'}]},ensure_ascii=False),
                    'writer':'Тим увидел письмо.', 'provisional':json.dumps({'facts':[]})}[target]
            return Result(answer,model,'test-result')
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _c:FixtureTransport())
    with ThreadPoolExecutor(1) as pool:
        future=pool.submit(jobs.execute.run,run_id)
        try:
            assert sent.wait(15)
            if change!='none':
                with factory.begin() as s:
                    obj=s.get(literature.Scene,scene); branch=main_branch(s,project); head=s.get(BranchHead,(branch.id,scene))
                    if change in {'scene','both'}: obj.accepted_revision_id=base
                    if change in {'head','both'}: head.accepted_revision_id=base
        finally:
            release.set()
        future.result(timeout=15)
    with factory() as s:
        result=s.get(jobs.Run,run_id)
        assert calls==[critic['model'] if target=='provisional' else binding['model']]
        if unknown:
            assert result.status==result.error=='unknown_remote_outcome' and result.stage==0
            assert len(result.steps)==before_steps+1 and result.steps[-1]['error']=='unknown_remote_outcome'
        elif change!='none':
            assert result.status=='paused_stale' and result.stage==0,(result.status,result.error)
            assert len(result.steps)==before_steps
            assert s.get(literature.Scene,scene).revision_id==base
        else:
            assert result.stage>0,(result.status,result.error,result.steps)
            assert any(step.get('role')==role and step.get('transport')=='test' for step in result.steps)


@pytest.mark.parametrize('cancel',[False,True])
@pytest.mark.parametrize('change',['archive','accepted_head'])
def test_archived_unknown_keeps_attempt_evidence(trace_job,monkeypatch,cancel,change):
    from bookfactory.adapters import ProviderError
    client,factory,project,_,run_id,_=trace_job
    monkeypatch.setattr(jobs,'get_binding',lambda _db,b:(SimpleNamespace(id='test',provider=b['provider'],generation=1),None,b.get('family','test')))
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    def fake_call(*_a,**_k):
        with factory.begin() as s:
            if change=='archive':
                s.get(literature.Project,project).status='archived'
            else:
                run=s.get(jobs.Run,run_id); scene=s.get(literature.Scene,run.scene_id)
                branch=main_branch(s,project); head=s.get(BranchHead,(branch.id,run.scene_id))
                scene.accepted_revision_id=scene.revision_id; head.accepted_revision_id=scene.revision_id
            if cancel: s.get(jobs.Run,run_id).status='cancel_requested'
        exc=ProviderError('unknown_remote_outcome')
        exc.bookfactory_attempts=[{'transport':'test','outcome':'unknown_remote_outcome'}]
        exc.bookfactory_result={'transport':'test','response_id':'synthetic-unknown'}
        raise exc
    monkeypatch.setattr(jobs,'call',fake_call)
    jobs.execute.run(run_id)
    with factory() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status==run.error=='unknown_remote_outcome'
        assert len(run.steps)==1 and run.steps[0]['error']=='unknown_remote_outcome'
        assert run.steps[0]['transport']=='test' and run.steps[0]['response_id']=='synthetic-unknown'
        assert run.steps[0]['attempts']==[{'transport':'test','outcome':'unknown_remote_outcome'}]
