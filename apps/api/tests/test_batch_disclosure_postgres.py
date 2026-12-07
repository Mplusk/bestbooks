"""PostgreSQL migration test, no provider or model transport involved."""

import importlib.util
import os
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations


def test_batch_disclosure_intent_postgres_immutability_and_downgrade(monkeypatch):
    address = os.getenv('BOOKFACTORY_TEST_POSTGRES')
    if not address:
        pytest.skip('Требуется отдельная тестовая PostgreSQL')
    schema = 'bf_batch_disc_' + uuid4().hex
    admin = sa.create_engine(address)
    with admin.begin() as conn:
        conn.execute(sa.schema.CreateSchema(schema))
    engine = sa.create_engine(address, connect_args={'options':'-csearch_path='+schema+',public'})
    try:
        path = Path(__file__).parents[1]/'alembic'/'versions'/'0067_batch_disclosure_intents.py'
        spec = importlib.util.spec_from_file_location('batch_disclosure_pg_migration', path)
        migration = importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
        with engine.begin() as conn:
            conn.execute(sa.text('CREATE TABLE literature_projects (id VARCHAR(36) PRIMARY KEY)'))
            conn.execute(sa.text('CREATE TABLE editorial_runs (id VARCHAR(36) PRIMARY KEY)'))
            conn.execute(sa.text("INSERT INTO literature_projects VALUES ('project')"))
            conn.execute(sa.text("INSERT INTO editorial_runs VALUES ('run'), ('prior')"))
            monkeypatch.setattr(migration, 'op', Operations(MigrationContext.configure(conn)))
            migration.upgrade()
            conn.execute(sa.text("INSERT INTO batch_disclosure_intents VALUES "
                                 "('intent','project','run','prior','{}','hash')"))
            for statement in ("UPDATE batch_disclosure_intents SET snapshot_sha256='changed'",
                              'DELETE FROM batch_disclosure_intents'):
                with pytest.raises(sa.exc.DBAPIError, match='immutable'):
                    with conn.begin_nested(): conn.execute(sa.text(statement))
            with pytest.raises(RuntimeError, match='Cannot discard'):
                migration.downgrade()
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.execute(sa.schema.DropSchema(schema, cascade=True))
        admin.dispose()


def test_batch_disclosure_result_postgres_immutability_and_downgrade(monkeypatch):
    address = os.getenv('BOOKFACTORY_TEST_POSTGRES')
    if not address:
        pytest.skip('Требуется отдельная тестовая PostgreSQL')
    schema = 'bf_batch_result_' + uuid4().hex
    admin = sa.create_engine(address)
    with admin.begin() as conn: conn.execute(sa.schema.CreateSchema(schema))
    engine = sa.create_engine(address, connect_args={'options':'-csearch_path='+schema+',public'})
    try:
        path = Path(__file__).parents[1]/'alembic'/'versions'/'0069_batch_disclosure_results.py'
        spec = importlib.util.spec_from_file_location('batch_result_pg_migration', path)
        migration = importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
        with engine.begin() as conn:
            conn.execute(sa.text('CREATE TABLE literature_projects (id VARCHAR(36) PRIMARY KEY)'))
            conn.execute(sa.text('CREATE TABLE batch_disclosure_intents (id VARCHAR(36) PRIMARY KEY)'))
            conn.execute(sa.text("INSERT INTO literature_projects VALUES ('project')"))
            conn.execute(sa.text("INSERT INTO batch_disclosure_intents VALUES ('intent')"))
            monkeypatch.setattr(migration, 'op', Operations(MigrationContext.configure(conn)))
            migration.upgrade()
            conn.execute(sa.text("INSERT INTO batch_disclosure_results VALUES "
                                 "('result','project','intent',1,'{}','hash')"))
            for statement in ("UPDATE batch_disclosure_results SET result_sha256='changed'",
                              'DELETE FROM batch_disclosure_results'):
                with pytest.raises(sa.exc.DBAPIError, match='immutable'):
                    with conn.begin_nested(): conn.execute(sa.text(statement))
            with pytest.raises(RuntimeError, match='Cannot discard'):
                migration.downgrade()
    finally:
        engine.dispose()
        with admin.begin() as conn: conn.execute(sa.schema.DropSchema(schema, cascade=True))
        admin.dispose()


@pytest.mark.parametrize('ordering',['configuration_waits_for_claim','configuration_after_claim_commit'])
def test_batch_dispatch_concurrent_claim_and_late_receipt(postgres, monkeypatch, ordering):
    """Two DB sessions, synthetic transport, no model API call."""
    import json
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from sqlalchemy import select
    from bookfactory import batch_disclosure, jobs, literature, providers
    from fastapi import HTTPException
    from test_postgres_integration import postgres as _postgres  # noqa:F401
    from test_batch_source_guard_postgres import install_batch_guard
    import time

    # create_all() does not install migration triggers or their functions.
    # Exercise the actual guard rather than accepting a failed claim as a lock.
    install_batch_guard(postgres,monkeypatch)
    monkeypatch.setattr(batch_disclosure,'WORKER_AVAILABLE',True)
    monkeypatch.setattr(batch_disclosure,'assert_current',lambda db,*_: providers.lock_configuration_barrier(db))
    with postgres() as db:
        project = literature.create_project(literature.ProjectCreate(title='Тест'),db)['id']
        book = literature.create_book(project,literature.BookCreate(title='Книга'),db)['id']
        scene = literature.create_scene(project,book,literature.SceneCreate(title='Сцена',text=''),db)
    from test_batch_disclosure import sample
    snap,_ = sample()
    with postgres.begin() as db:
        db.add(providers.Connection(id='c1',provider='ollama',name='Synthetic',secret='synthetic',enabled=True,generation=1))
        db.flush()
        db.add(providers.Catalog(connection_id='c1',model='a',name='Synthetic',raw={},methods=[],
                                 input_limit=1000,output_limit=1000,probes={'resolved/chat':'old'}))
        old=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='write',
                     body_hash='a'*64,status='succeeded',source={},routing={},steps=[])
        run=jobs.Run(id=literature.uid(),project_id=project,scene_id=scene['id'],kind='write',
                     body_hash='b'*64,status='queued',stage=0,source={},routing={},steps=[])
        db.add_all([old,run]); db.flush()
        intent=batch_disclosure.BatchDisclosureIntent(id=literature.uid(),project_id=project,run_id=run.id,
            source_run_id=old.id,snapshot=snap,snapshot_sha256=literature.manifest_hash(snap))
        db.add(intent); db.flush()
        task=batch_disclosure.BatchDisclosureTask(id=literature.uid(),project_id=project,intent_id=intent.id,
            status='queued',ordinal=1,fence=0,lease=0)
        db.add(task); db.flush(); task_id=task.id
    locked,release,writer_started = Event(),Event(),Event()
    writer_pid=[]
    def first():
        with postgres.begin() as db:
            work=batch_disclosure.claim(db,task_id,100)
            assert work is not None and work['ordinal']==1
            locked.set(); assert release.wait(10)
            return work
    def second():
        assert locked.wait(10)
        with postgres.begin() as db:
            return batch_disclosure.claim(db,task_id,100)
    def configuration_writer():
        assert locked.wait(10)
        with postgres.begin() as db:
            writer_pid.append(db.scalar(sa.text('SELECT pg_backend_pid()')))
            writer_started.set()
            try: providers.disable('c1',db)
            except HTTPException as error: return error.status_code
            return 200
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            a=pool.submit(first); b=pool.submit(second)
            assert b.result(timeout=10) is None
            if ordering=='configuration_waits_for_claim':
                writer=pool.submit(configuration_writer)
                assert writer_started.wait(10)
                # The event only says the worker obtained a session; verify
                # PostgreSQL actually reports it blocked before release.
                deadline=time.monotonic()+10
                while True:
                    with postgres() as probe:
                        waiting=probe.scalar(sa.text('SELECT cardinality(pg_blocking_pids(:pid)) > 0'),{'pid':writer_pid[0]})
                    if waiting: break
                    assert time.monotonic() < deadline, 'Configuration writer did not wait for the claim lock'
                    time.sleep(.02)
                assert not writer.done()
                release.set(); work=a.result(timeout=10)
            else:
                release.set(); work=a.result(timeout=10)
                writer=pool.submit(configuration_writer)
            assert writer.result(timeout=10) == 409
    finally:
        release.set()
    assert work and work['ordinal']==1
    from bookfactory import capabilities, ollama_literary
    with postgres.begin() as db:
        with pytest.raises(HTTPException): providers.rotate('c1',providers.Rotate(api_key='synthetic-key-123'),db)
        with pytest.raises(HTTPException): ollama_literary.activate(
            ollama_literary.Activation(project_id=project,connection_id='c1'),db)
        assert capabilities.observe(db,'c1','a','chat','new') is False
        connection=db.get(providers.Connection,'c1'); catalog=db.get(providers.Catalog,('c1','a'))
        assert connection.enabled and connection.generation == 1 and connection.secret == 'synthetic'
        assert catalog.probes == {'resolved/chat':'old'}
    with postgres.begin() as db:
        task=db.get(batch_disclosure.BatchDisclosureTask,task_id)
        assert batch_disclosure.expire(task,1000); db.flush()
        result={'transport':'test','output':{'status':'PASS','sections':[]}}
        batch_disclosure.finish(db,task_id,work['fence'],result=result,raw_response=json.dumps(result['output']))
        assert task.status=='unknown_remote_outcome'
        assert len(db.scalars(select(batch_disclosure.BatchDisclosureWire).where(
            batch_disclosure.BatchDisclosureWire.task_id==task_id)).all()) == 2
        assert db.scalar(select(batch_disclosure.BatchDisclosureResult.id)) is None
        with pytest.raises(HTTPException): providers.lock_model_configuration(db)
        batch_disclosure.attest_stopped_worker(db,task_id,
            'Все старые исполнители остановлены, завершение проверено оператором.',True)
        providers.lock_model_configuration(db)
    with postgres() as db:
        assert providers.disable('c1',db)['enabled'] is False


def test_batch_disclosure_rechecks_postgres_configuration_after_rotation_and_lock(postgres, monkeypatch):
    """Use actual PostgreSQL rows and locks; no external model is contacted."""
    import copy
    from bookfactory import batch_disclosure, batch_draft_guard, jobs, literature, providers, scene_disclosure
    from test_batch_disclosure import sample
    with postgres() as db:
        project = literature.create_project(literature.ProjectCreate(title='Тест конфигурации'),db)['id']
        book = literature.create_book(project,literature.BookCreate(title='Книга'),db)['id']
        previous = literature.create_scene(project,book,literature.SceneCreate(title='Один',text='Письмо лежало у окна.'),db)
        target = literature.create_scene(project,book,literature.SceneCreate(title='Два',text=''),db)
        branch = 'synthetic-branch'
    snapshot,_ = sample()
    snapshot.update(project_id=project,branch_id=branch)
    old_source,new_source,pin,steps=(snapshot[k] for k in ('previous_source','target_source','previous_pin','previous_steps'))
    old_source.update(project_id=project,branch_id=branch,scene_id=previous['id'],scene_revision_id=previous['revision_id'])
    new_source.update(project_id=project,branch_id=branch,scene_id=target['id'],scene_revision_id=target['revision_id'])
    steps[0]['result_revision_id']=previous['revision_id']
    pin.update(project_id=project,branch_id=branch,scene_id=previous['id'],revision_id=previous['revision_id'],
               source_sha256=literature.manifest_hash(old_source),steps_sha256=literature.manifest_hash(steps),run_id='previous')
    with postgres.begin() as db:
        for binding in snapshot['bindings']:
            db.add(providers.Connection(id=binding['connection_id'],provider=binding['provider'],name='Synthetic',
                                        secret='',enabled=True,generation=1))
            db.flush()
            db.add(providers.Catalog(connection_id=binding['connection_id'],model=binding['model'],name='Synthetic',
                                     raw={},methods=[],input_limit=1000,output_limit=1000))
        db.add(jobs.Run(id='previous',project_id=project,scene_id=previous['id'],kind='write',body_hash='a'*64,
                        status='succeeded',source=copy.deepcopy(old_source),routing={},steps=copy.deepcopy(steps)))
        db.add(jobs.Run(id='target',project_id=project,scene_id=target['id'],kind='write',body_hash='b'*64,
                        status='queued',stage=0,source=copy.deepcopy(new_source),steps=[],routing={'batch_draft':{
                            'cursor':1,'campaign_id':'c','pins':[copy.deepcopy(pin)]}}))
        db.flush()
        db.add(batch_disclosure.BatchDisclosureIntent(id='intent',project_id=project,run_id='target',source_run_id='previous',
                     snapshot=copy.deepcopy(snapshot),snapshot_sha256=literature.manifest_hash(snapshot)))
    monkeypatch.setattr(batch_draft_guard,'validate_campaign_pins',lambda *_: None)
    monkeypatch.setattr(jobs,'current_run_source',lambda _db,run: run.source)
    monkeypatch.setattr(literature,'scene_step_identity',lambda _run,_role,step: step)
    # Route construction is isolated, while the actual PostgreSQL guard and
    # connection/catalog row locks and refreshed generations are exercised.
    monkeypatch.setattr(scene_disclosure,'freeze_routes',lambda db,*_: [
        {**binding,'credential_generation':db.get(providers.Connection,binding['connection_id']).generation}
        for binding in snapshot['bindings']])
    with postgres.begin() as db:
        assert batch_disclosure.assert_current(db,db.get(jobs.Run,'target'),db.get(batch_disclosure.BatchDisclosureIntent,'intent'))
    with postgres() as stale:
        cached=stale.get(providers.Connection,'c1')
        assert cached.generation == 1
        with postgres.begin() as rotating:
            rotating.get(providers.Connection,'c1').generation=2
        with pytest.raises(ValueError,match='Маршруты проверки изменились'):
            batch_disclosure.assert_current(stale,stale.get(jobs.Run,'target'),stale.get(batch_disclosure.BatchDisclosureIntent,'intent'))
        assert cached.generation == 2
    with postgres.begin() as holder:
        holder.execute(sa.text('SELECT pg_advisory_xact_lock(:key)'),{'key':18695673560544068})
        with postgres() as competing:
            with pytest.raises(ValueError,match='Настройки подключения заняты'):
                batch_disclosure.assert_current(competing,competing.get(jobs.Run,'target'),competing.get(batch_disclosure.BatchDisclosureIntent,'intent'))


def test_batch_dispatch_postgres_migration_is_immutable(monkeypatch):
    address=os.getenv('BOOKFACTORY_TEST_POSTGRES')
    if not address: pytest.skip('Требуется отдельная тестовая PostgreSQL')
    schema='bf_batch_wire_'+uuid4().hex; admin=sa.create_engine(address)
    with admin.begin() as conn: conn.execute(sa.schema.CreateSchema(schema))
    engine=sa.create_engine(address,connect_args={'options':'-csearch_path='+schema+',public'})
    try:
        path=Path(__file__).parents[1]/'alembic'/'versions'/'0070_batch_disclosure_dispatch.py'
        spec=importlib.util.spec_from_file_location('batch_wire_pg_migration',path)
        migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
        with engine.begin() as conn:
            conn.execute(sa.text('CREATE TABLE literature_projects (id VARCHAR(36) PRIMARY KEY)'))
            conn.execute(sa.text('CREATE TABLE batch_disclosure_intents (id VARCHAR(36) PRIMARY KEY)'))
            conn.execute(sa.text("INSERT INTO literature_projects VALUES ('project')"))
            conn.execute(sa.text("INSERT INTO batch_disclosure_intents VALUES ('intent')"))
            monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
            migration.upgrade()
            conn.execute(sa.text("INSERT INTO batch_disclosure_tasks VALUES ('task','project','intent','running',1,1,100,NULL)"))
            conn.execute(sa.text("INSERT INTO batch_disclosure_wires VALUES ('wire','project','task',1,1,'dispatch','{}','hash')"))
            for statement in ("UPDATE batch_disclosure_wires SET data_sha256='changed'",'DELETE FROM batch_disclosure_wires'):
                with pytest.raises(sa.exc.DBAPIError,match='immutable'):
                    with conn.begin_nested(): conn.execute(sa.text(statement))
            with pytest.raises(RuntimeError,match='Cannot discard'):
                migration.downgrade()
    finally:
        engine.dispose()
        with admin.begin() as conn: conn.execute(sa.schema.DropSchema(schema,cascade=True))
        admin.dispose()


def test_batch_release_postgres_migration_is_immutable(monkeypatch):
    address=os.getenv('BOOKFACTORY_TEST_POSTGRES')
    if not address: pytest.skip('Требуется отдельная тестовая PostgreSQL')
    schema='bf_batch_release_'+uuid4().hex; admin=sa.create_engine(address)
    with admin.begin() as conn: conn.execute(sa.schema.CreateSchema(schema))
    engine=sa.create_engine(address,connect_args={'options':'-csearch_path='+schema+',public'})
    try:
        path=Path(__file__).parents[1]/'alembic'/'versions'/'0071_batch_disclosure_releases.py'
        spec=importlib.util.spec_from_file_location('batch_release_pg_migration',path)
        migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
        with engine.begin() as conn:
            conn.execute(sa.text('CREATE TABLE literature_projects (id VARCHAR(36) PRIMARY KEY)'))
            conn.execute(sa.text('CREATE TABLE batch_disclosure_tasks (id VARCHAR(36) PRIMARY KEY)'))
            conn.execute(sa.text("INSERT INTO literature_projects VALUES ('project')"))
            conn.execute(sa.text("INSERT INTO batch_disclosure_tasks VALUES ('task')"))
            monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
            migration.upgrade()
            conn.execute(sa.text("INSERT INTO batch_disclosure_releases VALUES ('release','project','task',2,'attested',1)"))
            for statement in ("UPDATE batch_disclosure_releases SET attestation='changed'",'DELETE FROM batch_disclosure_releases'):
                with pytest.raises(sa.exc.DBAPIError,match='immutable'):
                    with conn.begin_nested(): conn.execute(sa.text(statement))
            with pytest.raises(RuntimeError,match='Cannot discard'):
                migration.downgrade()
    finally:
        engine.dispose()
        with admin.begin() as conn: conn.execute(sa.schema.DropSchema(schema,cascade=True))
        admin.dispose()


from test_postgres_integration import postgres  # noqa:F401,E402

@pytest.mark.parametrize('case',['pause_before_tick','pause_before_dispatch','pause_inflight','stale_inflight','unknown_inflight',
                                 'cancel_before_dispatch','cancel_inflight','cancel_unknown','cancel_after_checked'])
def test_batch_campaign_pause_preserves_disclosure(postgres,monkeypatch,case):
    """Campaign pause never repeats a fenced synthetic reviewer request."""
    import copy,json
    from sqlalchemy import select
    from bookfactory import batch_disclosure, batch_draft_guard, campaigns, jobs, literature, providers, scene_disclosure
    from bookfactory.branches import Branch
    from test_batch_source_guard_postgres import install_batch_guard
    from test_batch_disclosure import sample
    install_batch_guard(postgres,monkeypatch)
    monkeypatch.setattr(batch_disclosure,'WORKER_AVAILABLE',True)
    monkeypatch.setattr(campaigns,'_require_campaign_route',lambda *_:None)
    monkeypatch.setattr(campaigns,'_require_campaign_run_route',lambda *_:None)
    # The test isolates campaign/dispatch state; snapshot structure, connection
    # generation locks, result schema and actual DB source fences stay real.
    monkeypatch.setattr(batch_draft_guard,'validate_campaign_pins',lambda *_:None)
    source_changed={'value':False}
    monkeypatch.setattr(jobs,'current_run_source',lambda _db,run: {**run.source,'text':'changed'} if source_changed['value'] else run.source)
    monkeypatch.setattr(literature,'scene_step_identity',lambda _run,_role,step:step)
    # Explicit fixture-only verifier shim; saved receipts remain transport=test.
    verify_result=scene_disclosure.validate_result
    def synthetic_identity(snapshot,binding,result):
        assert result.get('transport')=='test'
        return verify_result(snapshot,binding,{**result,'transport':'provider'})
    monkeypatch.setattr(scene_disclosure,'validate_result',synthetic_identity)
    real_distinct=literature.distinct_scene_reviewers
    def synthetic_distinct(first,second):
        assert first.get('transport')=='test' and second.get('transport')=='test'
        assert not real_distinct(first,second)  # Test results never qualify as provider evidence.
        return first.get('actual_model')!=second.get('actual_model')
    monkeypatch.setattr(literature,'distinct_scene_reviewers',synthetic_distinct)
    with postgres() as db:
        project=literature.create_project(literature.ProjectCreate(title='Тест паузы'),db)['id']
        book=literature.create_book(project,literature.BookCreate(title='Книга'),db)['id']
        previous=literature.create_scene(project,book,literature.SceneCreate(title='Один',text='Письмо лежало у окна.'),db)
        target=literature.create_scene(project,book,literature.SceneCreate(title='Два',text=''),db)
    snapshot,results=sample()
    snapshot.update(project_id=project,branch_id='branch',campaign_id='campaign')
    old_source,new_source,pin,steps=(snapshot[k] for k in ('previous_source','target_source','previous_pin','previous_steps'))
    old_source.update(project_id=project,branch_id='branch',scene_id=previous['id'],scene_revision_id=previous['revision_id'])
    new_source.update(project_id=project,branch_id='branch',scene_id=target['id'],scene_revision_id=target['revision_id'])
    steps[0]['result_revision_id']=previous['revision_id']
    pin.update(project_id=project,branch_id='branch',scene_id=previous['id'],revision_id=previous['revision_id'],
               source_sha256=literature.manifest_hash(old_source),steps_sha256=literature.manifest_hash(steps),run_id='previous')
    for result in results: result['snapshot_hash']=literature.manifest_hash(snapshot)
    with postgres.begin() as db:
        db.add(Branch(id='branch',project_id=project,title='Ветка',is_main=False,parent_snapshot={}))
        db.add(campaigns.Chapter(id='chapter',project_id=project,book_id=book,title='Глава',order=0))
        for binding in snapshot['bindings']:
            db.add(providers.Connection(id=binding['connection_id'],provider=binding['provider'],name='Synthetic',secret='',enabled=True,generation=1))
            db.flush()
            db.add(providers.Catalog(connection_id=binding['connection_id'],model=binding['model'],name='Synthetic',raw={},methods=[],input_limit=1000,output_limit=1000))
        db.add(jobs.Run(id='previous',project_id=project,scene_id=previous['id'],kind='write',body_hash='a'*64,
                        status='succeeded',source=copy.deepcopy(old_source),routing={},steps=copy.deepcopy(steps)))
        db.add(jobs.Run(id='target',project_id=project,scene_id=target['id'],kind='write',body_hash='b'*64,
                        status='waiting_disclosure',stage=0,source=copy.deepcopy(new_source),steps=[],routing={'sequence':['writer'],
                        'batch_draft':{'cursor':1,'campaign_id':'campaign','pins':[copy.deepcopy(pin)]}}))
        db.flush()
        db.add(campaigns.Campaign(id='campaign',project_id=project,chapter_id='chapter',branch_id='branch',
            request_key='test',body_hash='c'*64,scene_ids=[previous['id'],target['id']],kind='write',instructions='',
            config_snapshot={'campaign_workflow_mode':'batch_draft'},cursor=1,job_id='target',status='running'))
        db.add(batch_disclosure.BatchDisclosureIntent(id='intent',project_id=project,run_id='target',source_run_id='previous',
                     snapshot=copy.deepcopy(snapshot),snapshot_sha256=literature.manifest_hash(snapshot)))
        db.flush()
        db.add(batch_disclosure.BatchDisclosureTask(id='task',project_id=project,intent_id='intent',status='queued',ordinal=1,fence=0,lease=0))
    monkeypatch.setattr(scene_disclosure,'freeze_routes',lambda db,*_: [
        {**binding,'credential_generation':db.get(providers.Connection,binding['connection_id']).generation} for binding in snapshot['bindings']])
    def pause(tick=True):
        with postgres() as db: campaigns.campaign_action('campaign','pause',db)
        if tick:
            with postgres() as db: campaigns.tick_campaigns(db)
    def resume():
        with postgres() as db: campaigns.campaign_action('campaign','resume',db)
    def claim():
        with postgres.begin() as db: return batch_disclosure.claim(db,'task',100)
    def finish(work,result):
        with postgres.begin() as db:
            batch_disclosure.finish(db,'task',work['fence'],result=result,
                raw_response=json.dumps(result['output'],ensure_ascii=False) if result else None,error=result is None)
    if case.startswith('cancel_'):
        from bookfactory import portable_batch_dispatch
        first=None
        if case!='cancel_before_dispatch':
            first=claim(); assert first and first['ordinal']==1
        if case=='cancel_after_checked':
            finish(first,results[0])
            second=claim(); assert second and second['ordinal']==2
            finish(second,results[1])
        with postgres() as db: campaigns.campaign_action('campaign','cancel',db)
        assert claim() is None
        with postgres() as db: campaigns.tick_campaigns(db)
        if case in {'cancel_inflight','cancel_unknown'}:
            with postgres() as db:
                assert db.get(campaigns.Campaign,'campaign').status=='cancel_requested'
                assert db.get(jobs.Run,'target').status=='waiting_disclosure'
            finish(first,None if case=='cancel_unknown' else results[0])
            with postgres() as db: campaigns.tick_campaigns(db)
        with postgres() as db:
            campaign=db.get(campaigns.Campaign,'campaign'); run=db.get(jobs.Run,'target')
            task=db.get(batch_disclosure.BatchDisclosureTask,'task')
            assert campaign.status=='cancelled'
            assert run.status==('waiting_disclosure' if case=='cancel_unknown' else 'cancelled')
            assert task.status==('unknown_remote_outcome' if case=='cancel_unknown' else
                                'checked' if case=='cancel_after_checked' else 'paused_review')
            wires=db.scalars(select(batch_disclosure.BatchDisclosureWire)
                             .order_by(batch_disclosure.BatchDisclosureWire.ordinal,batch_disclosure.BatchDisclosureWire.kind)).all()
            rows=db.scalars(select(batch_disclosure.BatchDisclosureResult).order_by(batch_disclosure.BatchDisclosureResult.ordinal)).all()
            assert len(wires)==(0 if case=='cancel_before_dispatch' else 1 if case=='cancel_unknown' else 4 if case=='cancel_after_checked' else 2)
            assert len(rows)==(2 if case=='cancel_after_checked' else 1 if case=='cancel_inflight' else 0)
            intent=db.get(batch_disclosure.BatchDisclosureIntent,'intent')
            portable=portable_batch_dispatch.capture(task,wires)
            data={'id':intent.id,'project_id':intent.project_id,'snapshot':intent.snapshot,'snapshot_sha256':intent.snapshot_sha256}
            assert not portable_batch_dispatch.verify(portable,data,[{'ordinal':r.ordinal,'result':r.result} for r in rows])['can_disclose']
            assert all(r.result['transport']=='test' for r in rows)
            if case=='cancel_unknown': assert 'неизвестен' in campaign.reason
            assert db.get(literature.Scene,target['id']).accepted_revision_id is None
        assert claim() is None
        if case=='cancel_after_checked':
            monkeypatch.setattr(batch_disclosure,'CONTEXT_TRANSFER_AVAILABLE',True)
            monkeypatch.setattr(batch_disclosure,'inspect_live_evidence',lambda *_: {'intent_id':'intent','snapshot_sha256':literature.manifest_hash(snapshot)})
            with postgres() as db:
                with pytest.raises(ValueError,match='приостановлена или отменена'):
                    batch_disclosure.prepare_limited_context(db,db.get(jobs.Run,'target'))
        return
    if case=='pause_before_tick':
        pause(False)
        assert claim() is None
        with postgres() as db: campaigns.tick_campaigns(db)
    elif case=='pause_before_dispatch':
        pause()
        assert claim() is None
    else:
        first=claim()
        assert first and first['ordinal']==1
        pause()
        with postgres() as db:
            assert db.get(jobs.Run,'target').status=='waiting_disclosure'
            assert db.get(campaigns.Campaign,'campaign').status=='pause_requested'
        if case=='stale_inflight': source_changed['value']=True
        finish(first,None if case=='unknown_inflight' else results[0])
        with postgres() as db: campaigns.tick_campaigns(db)
        with postgres() as db:
            task=db.get(batch_disclosure.BatchDisclosureTask,'task')
            if case in {'stale_inflight','unknown_inflight'}:
                assert task.status==('paused_stale' if case=='stale_inflight' else 'unknown_remote_outcome')
                assert db.get(campaigns.Campaign,'campaign').status==('paused_user' if case=='stale_inflight' else 'paused_provider')
                assert db.scalar(select(batch_disclosure.BatchDisclosureResult.id)) is None
                return
            assert db.get(jobs.Run,'target').status=='paused_user'
            assert task.status=='queued' and task.ordinal==2
            assert len(db.scalars(select(batch_disclosure.BatchDisclosureResult)).all())==1
        assert claim() is None
    with postgres() as db:
        task=db.get(batch_disclosure.BatchDisclosureTask,'task')
        assert task.status=='queued' and db.get(jobs.Run,'target').status=='paused_user'
    resume()
    if case in {'pause_before_tick','pause_before_dispatch'}:
        first=claim(); assert first and first['ordinal']==1
        finish(first,results[0])
    second=claim(); assert second and second['ordinal']==2
    finish(second,results[1])
    with postgres() as db:
        task=db.get(batch_disclosure.BatchDisclosureTask,'task')
        assert task.status=='checked' and db.get(jobs.Run,'target').stage==0
        assert [x.ordinal for x in db.scalars(select(batch_disclosure.BatchDisclosureResult).order_by(batch_disclosure.BatchDisclosureResult.ordinal))]==[1,2]
        assert len(db.scalars(select(batch_disclosure.BatchDisclosureWire)).all())==4
        assert db.get(literature.Scene,target['id']).accepted_revision_id is None
