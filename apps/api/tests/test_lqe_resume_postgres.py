"""Guarded LQE continuation on disposable PG, with explicitly fake transport."""
import copy
import json
import os
import pytest
from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from bookfactory import jobs, literature, providers, scene_resume, scene_writer_provenance
from bookfactory import scene_stage_evidence as proof, specialist_source_guard, lqe_resume_link
from bookfactory.adapters import Result
from bookfactory.lqe_metrics import KEYS
from test_private_workspace import P, site  # noqa:F401
from test_job_model_trace import trace_job  # noqa:F401


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='Disposable PostgreSQL required')
@pytest.mark.parametrize('during_call',['stable','source','configuration','accepted_head','accepted_branch','before_dispatch','after_receipt'])
def test_guarded_lqe_transfer_uses_persisted_prefix_once(trace_job,monkeypatch,during_call):
    from test_specialist_source_guard_postgres import install
    from test_lqe_resume_link import migration
    from alembic.operations import Operations
    from alembic.migration import MigrationContext
    client,factory,project,connection_id,old_id,bindings=trace_job
    install(factory,monkeypatch)
    with factory.begin() as db:
        conn=db.connection()
        conn.exec_driver_sql('DROP TABLE lqe_resume_links')
        module=migration(); monkeypatch.setattr(module,'op',Operations(MigrationContext.configure(conn))); module.upgrade()
        old=db.get(jobs.Run,old_id); scene=old.scene_id
        db.add(providers.Catalog(connection_id=connection_id,model='writer',name='writer',raw={},methods=[],probes={
            'responses/stream':{'result':'supported','generation':1},'resolved/responses':'version-writer'}))
        db.flush()
        for item in db.scalars(select(providers.Catalog).where(providers.Catalog.connection_id==connection_id)):
            item.input_limit=64000
        routed=copy.deepcopy(bindings); routed['writer']={'connection_id':connection_id,'model':'writer'}
        db.add(providers.Profile(scope=project,preset='custom',bindings=routed))
    docs=P+f'/projects/{project}/documents'
    for kind in ('style','plan'):
        document=client.post(docs,json={'kind':kind,'title':kind,'content':'Тест'}).json()
        assert client.post(docs+'/'+document['id']+'/approve').status_code==200
    assert client.put(P+f'/projects/{project}/scenes/{scene}/scope',json={'plan_id':document['id']}).status_code==200
    monkeypatch.setattr(proof,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'ENABLED',True)
    # Test-only identity shim: receipts remain explicitly labelled transport=test.
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:isinstance(receipt,dict) and receipt.get('transport')=='test')
    monkeypatch.setattr(scene_resume,'ENABLED',True)
    monkeypatch.setattr(lqe_resume_link,'ENABLED',True)
    original_candidate=lqe_resume_link.candidate
    def observe_candidate(*args,**kwargs):
        try: return original_candidate(*args,**kwargs)
        except Exception as exc:
            print('Synthetic candidate diagnostic:',type(exc).__name__,str(exc))
            raise
    monkeypatch.setattr(lqe_resume_link,'candidate',observe_candidate)
    calls=[]; blocked=[]
    class Transport:
        attempt_log=[]
        def count_tokens(self,*args): return 1
        def generate(self,model,family,*args,**kwargs):
            calls.append(model)
            self.on_semantic_wire('openai_responses',args[0],args[1],args[3],{})
            if len(calls)==5 and during_call in {'source','configuration','accepted_head','accepted_branch'}:
                try:
                    with factory.begin() as db:
                        if during_call=='source': db.get(literature.Project,project).title='Concurrent change'
                        elif during_call=='accepted_head':
                            db.get(literature.Scene,scene).accepted_revision_id=db.get(literature.Scene,scene).revision_id
                        elif during_call=='accepted_branch':
                            from bookfactory.branches import BranchHead, main_branch
                            branch=main_branch(db,project)
                            db.get(BranchHead,(branch.id,scene)).accepted_revision_id=db.get(literature.Scene,scene).revision_id
                        else: db.get(providers.Connection,connection_id).generation+=1
                        db.flush()
                except DBAPIError as exc:
                    code=getattr(exc.orig,'sqlstate',None)
                    expected=('55000','Specialist disclosure active') if during_call=='configuration' else ('55000','Semantic source guard active')
                    assert code==expected[0] and expected[1] in str(exc.orig),(code,str(exc.orig))
                    blocked.append(during_call)
            if model=='selected': output={'facts':[]}
            elif len(calls)<=3:
                output={'findings':[],'summary':'Тест','extraction_span_assessments':[{'span_id':'S1',
                    'status':'NO_SIGNIFICANT_FACTS','reason':'Тест','extracted_quotes':[],'omissions':[]}]}
                if model=='reviewer': output.update(extraction_coverage={'status':'PASS','reason':'Тест'},
                    plan_compliance={'status':'PASS','reason':'Тест','quote':'Рассвет.'})
            else:
                output={'coverage':[{'criterion':key,'status':'CHECKED','quote':'Рассвет.','reason':'Тест'} for key in KEYS],
                        'findings':[],'spelling':'CLEAR','punctuation':'CLEAR','contradictions':'CLEAR'}
            result=Result(json.dumps(output,ensure_ascii=False),'version-'+model,'fixture',{})
            if len(calls)==5 and during_call=='after_receipt':
                # The actual receipt hook has completed its fence. A later
                # author change must be noticed before applying the response.
                self.on_semantic_raw_response(result)
                from bookfactory.branches import BranchHead, main_branch
                with factory.begin() as db:
                    current=db.get(literature.Scene,scene); branch=main_branch(db,project)
                    current.accepted_revision_id=current.revision_id
                    db.get(BranchHead,(branch.id,scene)).accepted_revision_id=current.revision_id
            return result
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _:Transport())
    response=client.post(P+'/jobs',json={'project_id':project,'scene_id':scene,'kind':'write',
                         'scene_pipeline':'local-preflight-v1'},headers={'Idempotency-Key':'lqe-origin'})
    assert response.status_code==202,response.text
    origin_id=response.json()['id']
    for _ in range(5): jobs.execute.run(origin_id)
    with factory() as db:
        origin=db.get(jobs.Run,origin_id)
        assert origin.stage==5 and origin.status=='queued',(origin.stage,origin.status,origin.error)
        prefix=copy.deepcopy(origin.steps)
    assert client.post(P+f'/jobs/{origin_id}/pause').status_code==200
    response=client.post(P+f'/jobs/{origin_id}/resume-from/5',headers={'Idempotency-Key':'lqe-linked'})
    assert response.status_code==202,response.text
    new_id=response.json()['id']; assert new_id!=origin_id
    assert len(calls)==4
    assert client.post(P+f'/jobs/{origin_id}/resume-from/5',headers={'Idempotency-Key':'lqe-linked'}).json()['id']==new_id
    with factory() as db:
        prior_validations=set(db.scalars(select(literature.Validation.id).where(literature.Validation.scene_id==scene)))
    if during_call=='before_dispatch':
        from bookfactory.branches import BranchHead, main_branch
        with factory.begin() as db:
            current=db.get(literature.Scene,scene); branch=main_branch(db,project)
            current.accepted_revision_id=current.revision_id
            db.get(BranchHead,(branch.id,scene)).accepted_revision_id=current.revision_id
    jobs.execute.run(new_id)
    with factory() as db:
        run=db.get(jobs.Run,new_id); origin=db.get(jobs.Run,origin_id)
        assert origin.status=='cancelled' and run.steps[:5]==prefix
        if during_call in {'before_dispatch','after_receipt'}:
            assert run.status in {'paused_review','paused_stale'} and run.stage==5,(run.status,run.error)
            assert not any(step.get('role')=='quality_verifier' and step.get('status')=='succeeded' for step in run.steps)
            assert len(calls)==(4 if during_call=='before_dispatch' else 5)
            assert not any(step.get('role')=='final_validate' for step in run.steps)
            assert set(db.scalars(select(literature.Validation.id).where(literature.Validation.scene_id==scene)))==prior_validations
            evidence=db.scalars(select(proof.SceneStageEvidence).where(proof.SceneStageEvidence.run_id==new_id)).all()
            fence=db.scalar(select(specialist_source_guard.SpecialistSourceFence).where(specialist_source_guard.SpecialistSourceFence.run_id==new_id))
            if during_call=='before_dispatch':
                assert not evidence and fence is None
            else:
                assert any(row.kind=='receipt' for row in evidence) and fence and fence.status=='completed'
            return
        assert any(step.get('role')=='quality_verifier' and step.get('transport')=='test' for step in run.steps),(run.status,run.error,run.steps)
        fence=db.scalar(select(specialist_source_guard.SpecialistSourceFence).where(specialist_source_guard.SpecialistSourceFence.run_id==new_id))
        assert fence and fence.status=='completed'
        assert db.scalar(select(lqe_resume_link.LqeResumeLink).where(lqe_resume_link.LqeResumeLink.run_id==new_id))
        if during_call in {'accepted_head','accepted_branch'}:
            from bookfactory.branches import BranchHead, main_branch
            assert db.get(literature.Scene,scene).accepted_revision_id is None
            assert db.get(BranchHead,(main_branch(db,project).id,scene)).accepted_revision_id is None
    assert len(calls)==5
    assert blocked==([] if during_call=='stable' else [during_call])
