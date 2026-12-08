"""Disposable PostgreSQL races and migration checks; no external provider."""
import importlib.util
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path
from threading import Event
from types import SimpleNamespace
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import event, select, text
from sqlalchemy.exc import DBAPIError
from bookfactory import jobs, literature, scene_pipeline_intent, scene_pipeline_preflight, scene_stage_evidence as proof
from bookfactory.branches import BranchHead
from test_postgres_integration import postgres  # noqa:F401


def seed(factory,full_context=False,role='extractor',queued=False):
    with factory() as s:
        project=literature.create_project(literature.ProjectCreate(title='Мир'),s)['id']
        book=literature.create_book(project,literature.BookCreate(title='Книга'),s)['id']
        scene=literature.create_scene(project,book,literature.SceneCreate(title='Сцена',text='Текст.'),s)
        source={'project_id':project,'scene_id':scene['id'],'scene_revision_id':scene['revision_id'],
                'text':'Текст.','branch_id':None,'protected':[]}
        if full_context: source=jobs.scene_context(s,project,scene['id'])
        routing={'scene_pipeline':'local-preflight-v1','sequence':([scene_pipeline_preflight.ROLE,'extractor'] if role=='extractor' else [role]),
                 'bindings':{role:{'provider':'ollama','model':'model-a','family':'test','fallbacks':[]}},'configuration':{}}
        run=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='review',
                     body_hash='a'*64,status=('queued' if role=='extractor' or queued else 'running'),
                     fence=(0 if role=='extractor' or queued else 1),stage=0,source=source,routing=routing,steps=[])
        s.add(run); s.flush(); scene_pipeline_intent.attach(s,run)
        if role!='extractor' and not queued: proof.start_attempt(s,run,1,role,routing['bindings'][role])
        run_id=run.id; s.commit()
        return project,run_id


@pytest.fixture(autouse=True)
def finite_db_timeouts(postgres):
    engine=postgres.kw['bind']
    def limit(dbapi, *_):
        cursor=dbapi.cursor()
        try:
            cursor.execute("SET lock_timeout = '2s'")
            cursor.execute("SET statement_timeout = '4s'")
        finally:
            cursor.close()
    event.listen(engine,'checkout',limit)
    yield
    event.remove(engine,'checkout',limit)


@pytest.mark.parametrize('damaged',[False,True])
def test_busy_project_requeues_without_network_or_partial_result(postgres,monkeypatch,damaged):
    project,run_id=seed(postgres)
    if damaged:
        with postgres.begin() as s:
            run=s.get(jobs.Run,run_id)
            run.routing={k:v for k,v in run.routing.items() if k!='scene_pipeline'}
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    calls=[]; monkeypatch.setattr(jobs,'adapter',lambda *_:calls.append('network'))
    with ThreadPoolExecutor(1) as pool:
        with postgres.begin() as holder:
            literature.project(holder,project,writable=True)
            pool.submit(jobs.execute.run,run_id).result(timeout=5)
    with postgres() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='queued' and run.stage==0 and run.steps==[]
        assert not list(s.scalars(select(jobs.Event).where(jobs.Event.run_id==run_id)))
    assert not calls


@pytest.mark.parametrize('locked_row',['project','run'])
def test_pipeline_preview_drops_busy_output_without_waiting(postgres,monkeypatch,locked_row):
    project,run_id=seed(postgres,full_context=True,role='writer')
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    buffer=jobs.PreviewBuffer(run_id,1)
    with ThreadPoolExecutor(1) as pool:
        with postgres.begin() as holder:
            if locked_row=='project': literature.project(holder,project,writable=True)
            else: holder.scalar(select(jobs.Run).where(jobs.Run.id==run_id).with_for_update())
            pool.submit(buffer.add,'x'*40000).result(timeout=5)
            assert buffer.pending==''
    with postgres() as s:
        assert s.get(jobs.Run,run_id).preview is None
        assert not list(s.scalars(select(jobs.Event).where(jobs.Event.run_id==run_id)))


def test_pipeline_preview_flushes_without_inflight_source_fence(postgres):
    _, run_id = seed(postgres, full_context=True, role='writer')
    buffer = jobs.PreviewBuffer(run_id, 1)
    buffer.add('Тестовый фрагмент')
    buffer.flush()
    with postgres() as db:
        assert db.get(jobs.Run, run_id).preview == 'Тестовый фрагмент'
        event = db.scalar(select(jobs.Event).where(jobs.Event.run_id == run_id))
        assert event.delta == 'Тестовый фрагмент'


@pytest.mark.parametrize('locked_row',['project','run'])
@pytest.mark.parametrize(('action','status'),[('pause','queued'),('resume','paused_user'),('cancel','running')])
def test_pipeline_action_fails_closed_when_rows_busy(postgres,locked_row,action,status):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from bookfactory.db import get_db
    project,run_id=seed(postgres,full_context=True,role='writer')
    with postgres.begin() as s: s.get(jobs.Run,run_id).status=status
    app=FastAPI(); app.include_router(jobs.router,prefix='/api/v1')
    def override():
        with postgres() as s: yield s
    app.dependency_overrides[get_db]=override
    with TestClient(app) as client:
        with ThreadPoolExecutor(1) as pool:
            with postgres.begin() as holder:
                if locked_row=='project': literature.project(holder,project,writable=True)
                else: holder.scalar(select(jobs.Run).where(jobs.Run.id==run_id).with_for_update())
                result=pool.submit(client.post,f'/api/v1/jobs/{run_id}/{action}').result(timeout=5)
                assert result.status_code==409
    with postgres() as s:
        assert s.get(jobs.Run,run_id).status==status
        assert not list(s.scalars(select(jobs.Event).where(jobs.Event.run_id==run_id)))


def test_changed_scene_after_delivery_does_not_apply_old_answer(postgres,monkeypatch):
    from bookfactory import capabilities, permits, providers
    project,run_id=seed(postgres,full_context=True)
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    monkeypatch.setattr(jobs,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda *_:nullcontext())
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(capabilities,'observe',lambda *_a,**_k:None)
    monkeypatch.setattr(jobs,'get_binding',lambda *_:(SimpleNamespace(id='synthetic',provider='ollama',generation=1),None,'test'))
    sent=Event(); release=Event()
    def fake_call(binding,connection,role,source,*args,**kwargs):
        sent.set()
        assert release.wait(5)
        return {'role':role,'status':'succeeded','provider':'ollama','model':'model-a',
                'actual_model':'model-a','transport':'test','output':{'facts':[]}}
    monkeypatch.setattr(jobs,'call',fake_call)
    jobs.execute.run(run_id)
    with postgres() as s:
        run=s.get(jobs.Run,run_id); scene_id=run.scene_id; revision=run.source['scene_revision_id']
        assert run.status=='queued' and run.stage==1
    with ThreadPoolExecutor(1) as pool:
        future=pool.submit(jobs.execute.run,run_id)
        try:
            assert sent.wait(5)
            with postgres() as s:
                literature.update_scene(project,scene_id,literature.SceneUpdate(text='Другая версия.',expected_revision_id=revision),s)
        finally:
            release.set()
        future.result(timeout=5)
    with postgres() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='paused_stale' and run.stage==1
        assert not any(step.get('extraction') for step in run.steps)


@pytest.mark.parametrize('change',['revision','archive','fact'])
@pytest.mark.parametrize('target',['extractor','continuity_reviewer','style_reviewer'])
def test_extractor_after_writer_keeps_late_receipt_without_applying(postgres,monkeypatch,change,target):
    """The provider response is synthetic; concurrent edits use real PG rows."""
    if target=='extractor' and change=='fact': pytest.skip('proposal exists only after extraction')
    import json
    from bookfactory import capabilities, permits, providers, scene_writer_provenance
    from bookfactory.adapters import Result
    with postgres() as s:
        project=literature.create_project(literature.ProjectCreate(title='Мир'),s)['id']
        book=literature.create_book(project,literature.BookCreate(title='Книга'),s)['id']
        scene=literature.create_scene(project,book,literature.SceneCreate(title='Сцена',text=''),s)
        source=jobs.scene_context(s,project,scene['id'])
        binding={'provider':'ollama','model':'model-a','family':'test','fallbacks':[]}
        reviewer={'provider':'ollama','model':'model-b','family':'test','fallbacks':[]}
        stylist={'provider':'ollama','model':'model-c','family':'test','fallbacks':[]}
        routing={'scene_pipeline':'local-preflight-v1',
                 'sequence':['writer',scene_pipeline_preflight.ROLE,'extractor','continuity_reviewer','style_reviewer'],
                 'bindings':{'writer':binding,'extractor':binding,'continuity_reviewer':reviewer,'style_reviewer':stylist},'configuration':{}}
        run=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='write',
                     body_hash='c'*64,status='queued',fence=0,stage=0,source=source,routing=routing,steps=[])
        s.add(run); s.flush(); scene_pipeline_intent.attach(s,run); run_id=run.id; s.commit()
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    monkeypatch.setattr(proof,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'ENABLED',True)
    monkeypatch.setattr(scene_writer_provenance,'provider_receipt',lambda receipt:receipt.get('transport')=='test')
    monkeypatch.setattr(jobs,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda *_:nullcontext())
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(capabilities,'observe',lambda *_a,**_k:None)
    monkeypatch.setattr(jobs,'get_binding',lambda *_:(SimpleNamespace(id='synthetic',provider='ollama',generation=1),None,'test'))
    sent=Event(); release=Event(); calls=[]
    class Transport:
        attempt_log=[]
        def count_tokens(self,*_): return 1
        def generate(self,model,family,*args,**kwargs):
            calls.append(model)
            if len(args)>3 and args[3]:
                if (model=='model-a' and target=='extractor') or (model=='model-b' and target=='continuity_reviewer') or (model=='model-c' and target=='style_reviewer'):
                    sent.set()
                    assert release.wait(10)
                output=({'facts':[{'subject':'Тим','predicate':'sees','value':'рассвет',
                    'quote':'Тим увидел рассвет.','modality':'narrated_observation'}]} if model=='model-a' else {'findings':[],'summary':'Тест',
                    'extraction_coverage':{'status':'PASS','reason':'Тест'},
                    'plan_compliance':{'status':'PASS','reason':'Тест','quote':'Тим увидел рассвет.'}} if model=='model-b' else {'findings':[],'summary':'Стиль'})
                return Result(json.dumps(output,ensure_ascii=False),model,'synthetic-review')
            return Result('Тим увидел рассвет.',model,'synthetic-writer')
        def close(self): pass
    monkeypatch.setattr(jobs,'adapter',lambda _c:Transport())
    jobs.execute.run(run_id); jobs.execute.run(run_id)
    if target in {'continuity_reviewer','style_reviewer'}: jobs.execute.run(run_id)
    if target=='style_reviewer': jobs.execute.run(run_id)
    with postgres() as s:
        run=s.get(jobs.Run,run_id)
        expected_stage={'extractor':2,'continuity_reviewer':3,'style_reviewer':4}[target]
        assert run.status=='queued' and run.stage==expected_stage
        draft=run.source['scene_revision_id']
        accepted=s.get(literature.Scene,scene['id']).accepted_revision_id
    with ThreadPoolExecutor(1) as pool:
        future=pool.submit(jobs.execute.run,run_id)
        try:
            assert sent.wait(10)
            with postgres() as s:
                if change=='revision':
                    literature.update_scene(project,scene['id'],literature.SceneUpdate(
                        text='Новая версия.',expected_revision_id=draft),s)
                elif change=='archive':
                    literature.archive_project(project,s)
                else:
                    fact=s.scalar(select(literature.Fact).where(literature.Fact.project_id==project))
                    assert fact is not None
                    fact.value='Изменённый факт'
                    s.commit()
        finally:
            release.set()
        future.result(timeout=10)
    with postgres() as s:
        run=s.get(jobs.Run,run_id)
        assert run.stage==expected_stage and run.status in {'paused_stale','paused_review','cancelled'}
        assert s.get(literature.Scene,scene['id']).accepted_revision_id==accepted
        rows=s.scalars(select(proof.SceneStageEvidence).where(
            proof.SceneStageEvidence.run_id==run_id,proof.SceneStageEvidence.fence==expected_stage)).all()
        assert {row.kind for row in rows}=={'start','plan','dispatch','receipt'}
        assert next(row for row in rows if row.kind=='receipt').data['response']['transport']=='test'
        if target=='extractor': assert not any(step.get('extraction') for step in run.steps)
        else: assert sum(bool(step.get('validation_id')) for step in run.steps)==(1 if target=='style_reviewer' else 0)
    assert calls==({'extractor':['model-a','model-a'],'continuity_reviewer':['model-a','model-a','model-b'],
                    'style_reviewer':['model-a','model-a','model-b','model-c']}[target])


def test_busy_project_after_response_never_waits_or_applies(postgres,monkeypatch):
    from bookfactory import capabilities, permits, providers
    project,run_id=seed(postgres,full_context=True)
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    monkeypatch.setattr(jobs,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda *_:nullcontext())
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(capabilities,'observe',lambda *_a,**_k:None)
    monkeypatch.setattr(jobs,'get_binding',lambda *_:(SimpleNamespace(id='synthetic',provider='ollama',generation=1),None,'test'))
    sent=Event(); release=Event()
    def fake_call(binding,connection,role,source,*args,**kwargs):
        sent.set()
        assert release.wait(5)
        return {'role':role,'status':'succeeded','provider':'ollama','model':'model-a',
                'actual_model':'model-a','transport':'test','output':{'facts':[]}}
    monkeypatch.setattr(jobs,'call',fake_call)
    jobs.execute.run(run_id)
    with ThreadPoolExecutor(1) as pool:
        future=pool.submit(jobs.execute.run,run_id)
        try:
            assert sent.wait(5)
            with postgres.begin() as holder:
                assert holder.scalar(select(literature.Project).where(literature.Project.id==project).with_for_update())
                release.set()
                future.result(timeout=5)
        finally:
            release.set()
    with postgres() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='running' and run.stage==1
        assert not any(step.get('role')=='extractor' for step in run.steps)


@pytest.mark.parametrize('role',['writer','regression_previous'])
@pytest.mark.parametrize('locked_kind',['scene','head'])
def test_busy_draft_rows_after_response_never_wait_or_apply(postgres,monkeypatch,role,locked_kind):
    from bookfactory import capabilities, lqe_edits, permits, providers
    project,run_id=seed(postgres,full_context=True,role=role,queued=True)
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    monkeypatch.setattr(jobs,'heartbeat',lambda *_:nullcontext())
    monkeypatch.setattr(permits,'permit',lambda *_:nullcontext())
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(capabilities,'observe',lambda *_a,**_k:None)
    monkeypatch.setattr(lqe_edits,'comparison_input',lambda *_:{})
    monkeypatch.setattr(jobs,'get_binding',lambda *_:(SimpleNamespace(id='synthetic',provider='ollama',generation=1),None,'test'))
    with postgres() as s: scene_id=s.get(jobs.Run,run_id).scene_id
    sent=Event(); release=Event()
    def fake_call(binding,connection,actual_role,source,*args,**kwargs):
        sent.set()
        assert release.wait(60), 'Тест не освободил синтетический ответ'
        return {'role':actual_role,'status':'succeeded','provider':'ollama','model':'model-a',
                'actual_model':'model-a','transport':'test','output':'Черновик' if actual_role=='writer' else {}}
    monkeypatch.setattr(jobs,'call',fake_call)
    with ThreadPoolExecutor(1) as pool:
        future=pool.submit(jobs.execute.run,run_id)
        try:
            assert sent.wait(30), 'Исполнитель не дошёл до синтетического ответа'
            with postgres.begin() as holder:
                model=literature.Scene if locked_kind=='scene' else BranchHead
                field=literature.Scene.id if locked_kind=='scene' else BranchHead.scene_id
                assert holder.scalar(select(model).where(field==scene_id).with_for_update())
                release.set()
                # The held row must be skipped; a blocked query still fails
                # via this fixture's two-second PostgreSQL lock_timeout.
                future.result(timeout=10)
        finally:
            release.set()
    with postgres() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='running' and run.stage==0 and run.steps==[]


@pytest.mark.parametrize('locked_kind',['scene','head'])
def test_busy_draft_rows_before_provisional_never_call_model(postgres,monkeypatch,locked_kind):
    from bookfactory import providers
    project,run_id=seed(postgres,full_context=True,role='regression_previous',queued=True)
    with postgres.begin() as s:
        run=s.get(jobs.Run,run_id); scene_id=run.scene_id
        run.routing={**run.routing,'provisional_base':run.source['scene_revision_id']}
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    monkeypatch.setattr(providers,'require_operation',lambda *_a,**_k:None)
    monkeypatch.setattr(jobs,'get_binding',lambda *_:(SimpleNamespace(id='synthetic',provider='ollama',generation=1),None,'test'))
    calls=[]; monkeypatch.setattr(jobs,'call',lambda *_a,**_k:calls.append('network'))
    with ThreadPoolExecutor(1) as pool:
        with postgres.begin() as holder:
            model=literature.Scene if locked_kind=='scene' else BranchHead
            field=literature.Scene.id if locked_kind=='scene' else BranchHead.scene_id
            assert holder.scalar(select(model).where(field==scene_id).with_for_update())
            pool.submit(jobs.execute.run,run_id).result(timeout=5)
    with postgres() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='queued' and run.stage==0 and run.steps==[]
    assert calls==[]


def test_receipt_serializes_with_archive_without_waiting_on_project_or_run(postgres,monkeypatch):
    project,run_id=seed(postgres,full_context=True,role='editor')
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    with postgres() as s: binding=s.get(jobs.Run,run_id).routing['bindings']['editor']
    proof.prepare(run_id,1,'editor',binding,'payload','prompt',None)
    proof.dispatch(run_id,1,'payload','prompt',None)
    hashes=proof._hashes('payload','prompt',None)
    raw={'role':'editor','provider':'ollama','model':'model-a','transport':'test',
         'actual_model':'model-a','response_id':'fixture','raw_response':'{}',
         'source_hash':hashes['request_hash'],'prompt_sha256':hashes['prompt_hash'],'schema_sha256':None}
    started=Event()
    def save():
        started.set()
        return proof.receipt(run_id,1,raw)
    with ThreadPoolExecutor(1) as pool:
        with postgres.begin() as holder:
            assert holder.scalar(select(literature.Project).where(literature.Project.id==project).with_for_update())
            assert holder.scalar(select(jobs.Run).where(jobs.Run.id==run_id).with_for_update())
            assert proof.archive_receipt_lock(holder,project,wait=False)
            future=pool.submit(save)
            assert started.wait(1)
            with postgres.begin() as contender:
                assert not proof.archive_receipt_lock(contender,project,wait=False)
        assert future.result(timeout=5) is True
    with postgres() as s:
        assert {r.kind for r in s.scalars(select(proof.SceneStageEvidence).where(
            proof.SceneStageEvidence.run_id==run_id))}=={'start','plan','dispatch','receipt'}


def test_receipt_is_written_while_project_and_run_are_locked(postgres,monkeypatch):
    project,run_id=seed(postgres,full_context=True,role='editor')
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    with postgres() as s: binding=s.get(jobs.Run,run_id).routing['bindings']['editor']
    proof.prepare(run_id,1,'editor',binding,'payload','prompt',None)
    proof.dispatch(run_id,1,'payload','prompt',None)
    hashes=proof._hashes('payload','prompt',None)
    raw={'role':'editor','provider':'ollama','model':'model-a','transport':'test',
         'actual_model':'model-a','response_id':'fixture','raw_response':'{}',
         'source_hash':hashes['request_hash'],'prompt_sha256':hashes['prompt_hash'],'schema_sha256':None}
    with ThreadPoolExecutor(1) as pool:
        with postgres.begin() as holder:
            assert holder.scalar(select(literature.Project).where(literature.Project.id==project).with_for_update())
            assert holder.scalar(select(jobs.Run).where(jobs.Run.id==run_id).with_for_update())
            assert pool.submit(proof.receipt,run_id,1,raw).result(timeout=5) is True


def test_wire_rechecks_busy_project_after_dispatch_without_sending(postgres,monkeypatch):
    project,run_id=seed(postgres,full_context=True,role='editor')
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    with postgres() as s: binding=s.get(jobs.Run,run_id).routing['bindings']['editor']
    proof.prepare(run_id,1,'editor',binding,'payload','prompt',None)
    proof.dispatch(run_id,1,'payload','prompt',None)
    def attempt():
        try: proof.wire(run_id,1,{})
        except ValueError as exc: return str(exc)
        return 'unexpected success'
    with ThreadPoolExecutor(1) as pool:
        with postgres.begin() as holder:
            assert holder.scalar(select(literature.Project).where(literature.Project.id==project).with_for_update())
            assert 'source changed before transport' in pool.submit(attempt).result(timeout=5)
    with postgres() as s:
        assert {r.kind for r in s.scalars(select(proof.SceneStageEvidence).where(
            proof.SceneStageEvidence.run_id==run_id))}=={'start','plan','dispatch'}


@pytest.mark.parametrize('locked_kind',['scene','head'])
def test_busy_provisional_rows_requeue_without_network(postgres,monkeypatch,locked_kind):
    project,run_id=seed(postgres)
    with postgres.begin() as s:
        run=s.get(jobs.Run,run_id)
        run.routing={**run.routing,'provisional_base':run.source['scene_revision_id']}
        scene_id=run.scene_id
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    calls=[]; monkeypatch.setattr(jobs,'adapter',lambda *_:calls.append('network'))
    with ThreadPoolExecutor(1) as pool:
        with postgres.begin() as holder:
            model=literature.Scene if locked_kind=='scene' else BranchHead
            field=literature.Scene.id if locked_kind=='scene' else BranchHead.scene_id
            assert holder.scalar(select(model).where(field==scene_id).with_for_update())
            pool.submit(jobs.execute.run,run_id).result(timeout=5)
    with postgres() as s:
        run=s.get(jobs.Run,run_id)
        assert run.status=='queued' and run.stage==0 and run.steps==[] and run.due>jobs.now()
    assert not calls


def test_postgres_migration_forbids_intent_mutation_and_nonempty_downgrade(postgres,monkeypatch):
    engine=postgres.kw['bind']
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0061_scene_pipeline_intent.py'
    spec=importlib.util.spec_from_file_location('pipeline_migration_test',path)
    migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    with engine.begin() as connection:
        scene_pipeline_intent.ScenePipelineIntent.__table__.drop(connection)
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(connection)))
        migration.upgrade()
    seed(postgres)
    for sql in ("UPDATE scene_pipeline_intents SET intent_hash='broken'",'DELETE FROM scene_pipeline_intents'):
        with pytest.raises(DBAPIError):
            with engine.begin() as connection: connection.execute(text(sql))
    with engine.begin() as connection:
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(connection)))
        with pytest.raises(RuntimeError,match='Cannot discard'):
            migration.downgrade()


def test_postgres_migration_forbids_evidence_mutation_and_nonempty_downgrade(postgres,monkeypatch):
    engine=postgres.kw['bind']
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0062_scene_stage_evidence.py'
    spec=importlib.util.spec_from_file_location('scene_stage_evidence_pg_migration_test',path)
    migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    with engine.begin() as connection:
        proof.SceneStageEvidence.__table__.drop(connection)
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(connection)))
        migration.upgrade()
    with postgres.begin() as s:
        proof._append(s,'project','run',1,'plan',{'example':'test'})
    for sql in ("UPDATE scene_stage_evidence SET data_hash='tampered'",'DELETE FROM scene_stage_evidence'):
        with pytest.raises(DBAPIError):
            with engine.begin() as connection: connection.execute(text(sql))
    with engine.begin() as connection:
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(connection)))
        with pytest.raises(RuntimeError,match='Cannot discard'):
            migration.downgrade()
