"""HTTP controls for campaign-linked jobs, using disposable PostgreSQL only."""
import os
import pytest
from sqlalchemy import select

from bookfactory import batch_disclosure, campaigns, jobs, literature
from bookfactory.branches import Branch
from test_job_model_trace import trace_job  # noqa:F401
from test_private_workspace import P, site  # noqa:F401
from test_batch_source_guard_postgres import install_batch_guard


@pytest.mark.parametrize('case',['pause','cancel','resume','unknown','standalone','cancel_requested','unknown_run'])
def test_batch_campaign_job_action_is_owner_scoped(trace_job,monkeypatch,case):
    if not os.getenv('BOOKFACTORY_TEST_POSTGRES'): pytest.skip('Требуется PostgreSQL')
    client,factory,project,_,run_id,_=trace_job
    install_batch_guard(factory,monkeypatch)
    with factory.begin() as s:
        run=s.get(jobs.Run,run_id); scene=s.get(literature.Scene,run.scene_id)
        book=scene.book_id
        s.add(Branch(id='branch',project_id=project,title='Ветка',is_main=False,parent_snapshot={}))
        s.add(campaigns.Chapter(id='chapter',project_id=project,book_id=book,title='Глава',order=0))
        run.kind='write'; run.status=('paused_user' if case=='resume' else 'queued' if case=='standalone' else
                    'cancel_requested' if case=='cancel_requested' else 'unknown_remote_outcome' if case=='unknown_run' else 'waiting_disclosure')
        run.routing={'sequence':['writer'],'batch_draft':{'campaign_id':'campaign','cursor':0,'pins':[]}}
        s.flush()
        if case!='standalone':
            s.add(campaigns.Campaign(id='campaign',project_id=project,chapter_id='chapter',branch_id='branch',
                request_key='test',body_hash='c'*64,scene_ids=[scene.id],kind='write',instructions='',cursor=0,
                config_snapshot={'campaign_workflow_mode':'batch_draft'},job_id=run.id,status='running'))
            s.add(batch_disclosure.BatchDisclosureIntent(id='intent',project_id=project,run_id=run.id,
                source_run_id=run.id,snapshot={},snapshot_sha256=literature.manifest_hash({})))
            s.flush()
            status='unknown_remote_outcome' if case in {'unknown','unknown_run'} else 'queued' if case=='resume' else 'running'
            s.add(batch_disclosure.BatchDisclosureTask(id='task',project_id=project,intent_id='intent',
                status=status,ordinal=1,fence=1,lease=100))
            if case in {'unknown','unknown_run'}:
                s.add(batch_disclosure.BatchDisclosureWire(id='wire',project_id=project,task_id='task',
                    ordinal=1,fence=1,kind='dispatch',data={},data_sha256=literature.manifest_hash({})))
    command='cancel' if case in {'unknown','unknown_run','cancel_requested'} else 'pause' if case=='standalone' else case
    response=client.post(P+f'/jobs/{run_id}/{command}',json={})
    if case=='standalone':
        assert response.status_code==200,response.text
        assert response.json()['status']=='paused_user'
        return
    if case=='cancel_requested':
        assert response.status_code==200 and response.json()['status']=='cancel_requested',response.text
        return
    if case=='unknown_run':
        assert response.status_code==409 and 'неизвестен' in response.text,response.text
        available=client.get(P+f'/jobs/{run_id}/batch-disclosure-recovery')
        assert available.status_code==200 and available.json()['available'] is True
        return
    assert response.status_code==409,response.text
    assert 'странице «Главы»' in response.json()['detail']
    with factory() as s:
        assert s.get(jobs.Run,run_id).status==('paused_user' if case=='resume' else 'waiting_disclosure')
        assert s.get(campaigns.Campaign,'campaign').status=='running'
    if case=='unknown':
        available=client.get(P+f'/jobs/{run_id}/batch-disclosure-recovery')
        assert available.status_code==200 and available.json()['available'] is True
        restored=client.post(P+f'/jobs/{run_id}/batch-disclosure-recovery',json={'task_id':'task',
            'confirmed_stopped':True,'attestation':'Все старые исполнители остановлены, завершение проверено оператором.'})
        assert restored.status_code==200 and restored.json()['retried'] is False,restored.text
        with factory() as s:
            assert s.get(batch_disclosure.BatchDisclosureTask,'task').status=='unknown_remote_outcome'
            assert s.scalar(select(batch_disclosure.BatchDisclosureRelease.id)) is not None
