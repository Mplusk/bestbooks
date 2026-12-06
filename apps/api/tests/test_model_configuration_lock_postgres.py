"""Serialisation of automatic acceptance and model configuration on PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from threading import Event

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from bookfactory import campaigns, capabilities, literature, providers, settings, qualification, automatic_consensus, branches, jobs
from test_postgres_integration import postgres  # noqa:F401


def test_opt_in_is_enabled_only_on_real_postgres_when_explicit(postgres,monkeypatch):
    with postgres() as db:
        monkeypatch.setattr(automatic_consensus,'AUTO_CONSENSUS_PROMOTION_AVAILABLE',False)
        assert not automatic_consensus.enabled(db)
        monkeypatch.setattr(automatic_consensus,'AUTO_CONSENSUS_PROMOTION_AVAILABLE',True)
        assert automatic_consensus.enabled(db)


@pytest.mark.parametrize('operation',['workspace_route','rotate','disable','capability',
    'policies','limits','prompts','qualification_enqueue','qualification_evaluate','qualification_candidate'])
def test_model_change_waits_until_automatic_configuration_transaction_ends(postgres,monkeypatch,operation):
    connection_id=literature.uid()
    with postgres.begin() as db:
        db.add(providers.Connection(id=connection_id,provider='deepseek',name='synthetic',secret='synthetic',generation=1))
        db.flush()
        db.add(providers.Catalog(connection_id=connection_id,model='synthetic',name='synthetic',raw={},
            methods=[],input_limit=10000,output_limit=1000,state='available',probes={}))
    monkeypatch.setattr(providers,'encrypt',lambda *_:'synthetic-encrypted')
    monkeypatch.setattr(qualification,'SessionLocal',postgres)
    started=Event(); pool=ThreadPoolExecutor(1); holder=postgres()
    try:
        providers.lock_model_configuration(holder)
        def mutate():
            with postgres() as db:
                started.set()
                if operation=='workspace_route':
                    return providers.set_routing(providers.RoutingInput(preset='custom',bindings={}),db)
                if operation=='rotate':
                    return providers.rotate(connection_id,providers.Rotate(api_key='synthetic-key'),db)
                if operation=='disable':
                    return providers.disable(connection_id,db)
                if operation=='capability':
                    return capabilities.set_capability(connection_id,capabilities.CapabilityInput(
                        model='synthetic',family='chatCompletions',input_limit=2048,note='synthetic'),db)
                if operation=='policies': return settings.set_policies(settings.Policy(),db)
                if operation=='limits': return settings.set_limits(settings.Limits(),db)
                if operation=='prompts': return settings.set_prompt(settings.PromptBody(role='writer',instruction='synthetic'),db)
                if operation=='qualification_enqueue':
                    try: return qualification.enqueue(qualification.Scope(),db)
                    except HTTPException as exc:
                        assert exc.status_code==409
                        return 'expected-unconfigured'
                if operation=='qualification_evaluate': return qualification.evaluate_one('missing')
                return qualification.candidate(db)
        future=pool.submit(mutate)
        assert started.wait(3)
        with pytest.raises(FutureTimeout): future.result(timeout=0.5)
        with postgres() as db:
            assert db.get(providers.Connection,connection_id).generation==1
            assert db.scalars(select(providers.Profile)).all()==[]
        holder.commit()
        result=future.result(timeout=8)
        if operation not in {'qualification_evaluate','qualification_candidate'}: assert result is not None
        with postgres() as db:
            if operation in {'rotate','disable'}: assert db.get(providers.Connection,connection_id).generation==2
            if operation=='workspace_route': assert len(db.scalars(select(providers.Profile)).all())==1
            if operation in {'policies','limits','prompts'}:
                assert len(db.scalars(select(settings.ConfigRevision)).all())==1
    finally:
        holder.rollback(); holder.close(); pool.shutdown(wait=True)


def test_actual_automatic_acceptance_acquires_same_lock_before_project_read(postgres):
    pool=ThreadPoolExecutor(1); holder=postgres(); started=Event()
    try:
        providers.lock_model_configuration(holder)
        def accept():
            with postgres() as db:
                started.set()
                return campaigns.accept_chapter_atomic('missing','missing',None,db,automatic_consensus=True)
        future=pool.submit(accept)
        assert started.wait(3)
        with pytest.raises(FutureTimeout): future.result(timeout=0.5)
        holder.commit()
        with pytest.raises(HTTPException) as exc: future.result(timeout=8)
        assert exc.value.status_code==404
    finally:
        holder.rollback(); holder.close(); pool.shutdown(wait=True)


def test_preloaded_connection_and_qualification_are_refreshed_under_guard(postgres,monkeypatch):
    connection_id=literature.uid(); config={'synthetic':'configuration'}; key=literature.manifest_hash(config)
    with postgres.begin() as db:
        db.add(providers.Connection(id=connection_id,provider='deepseek',name='synthetic',secret='synthetic',generation=1))
        db.flush()
        db.add(providers.Catalog(connection_id=connection_id,model='synthetic',name='synthetic',raw={},
            methods=[],input_limit=10000,output_limit=1000,state='available',probes={}))
        db.add(qualification.Qualification(id='q',key=key,source=config,status='qualified',results=[],metrics={},at=1))
    monkeypatch.setattr(qualification,'configuration',lambda *_:config)
    stale=postgres()
    try:
        cached_connection=stale.get(providers.Connection,connection_id)
        cached_qualification=stale.get(qualification.Qualification,'q')
        stale.commit()  # expire_on_commit=False keeps stale objects in identity map.
        with postgres.begin() as other:
            providers.lock_model_configuration(other)
            other.get(providers.Connection,connection_id).generation=2
            other.get(qualification.Qualification,'q').status='experimental'
        providers.lock_model_configuration(stale)
        providers.lock_model_catalogs(stale,[{'connection_id':connection_id,'model':'synthetic'}])
        assert cached_connection.generation==2
        assert qualification.current(stale)['status']=='experimental'
        assert cached_qualification.status=='experimental'
    finally: stale.rollback(); stale.close()


def test_automatic_acceptance_fails_closed_when_catalog_observation_is_locked(postgres):
    from test_chapter_audit_ledger_postgres import build
    client,project,work=build(postgres); chapter_id=work['manifest']['chapter_id']
    connection_id=literature.uid()
    with postgres.begin() as db:
        db.add(providers.Connection(id=connection_id,provider='deepseek',name='synthetic',secret='synthetic',generation=1))
        db.flush()
        db.add(providers.Catalog(connection_id=connection_id,model='synthetic',name='synthetic',raw={},
            methods=[],input_limit=10000,output_limit=1000,state='available',probes={}))
        db.add(providers.Profile(scope='workspace',preset='custom',bindings={
            'series_auditor':{'connection_id':connection_id,'model':'synthetic'}}))
    pool=ThreadPoolExecutor(1); holder=postgres()
    try:
        holder.scalar(select(providers.Catalog).where(providers.Catalog.connection_id==connection_id).with_for_update())
        def accept():
            with postgres() as db:
                return campaigns.accept_chapter_atomic(project,chapter_id,None,db,automatic_consensus=True)
        future=pool.submit(accept)
        try:
            with pytest.raises(HTTPException) as exc: future.result(timeout=5)
            assert exc.value.status_code==409
        except FutureTimeout as exc:
            raise AssertionError('Acceptance waited for the catalog lock') from exc
    finally:
        holder.rollback(); holder.close(); pool.shutdown(wait=True); client.close()


def test_automatic_acceptance_refreshes_cached_sources_without_losing_pending_work(postgres):
    from test_chapter_audit_ledger_postgres import build
    client,project,work=build(postgres); chapter_id=work['manifest']['chapter_id']; branch_id=work['manifest']['branch_id']
    run_id=literature.uid()
    with postgres.begin() as db:
        db.add(jobs.Run(id=run_id,project_id=project,scene_id=None,kind='concept',body_hash='synthetic',
                        status='succeeded',source={},routing={},instructions='',steps=[]))
    stale=postgres()
    try:
        old_project=stale.get(literature.Project,project)
        old_branch=stale.get(branches.Branch,branch_id)
        old_run=stale.get(jobs.Run,run_id)
        stale.commit()
        with postgres.begin() as other:
            other.get(literature.Project,project).title='changed project'
            other.get(branches.Branch,branch_id).title='changed branch'
            other.get(jobs.Run,run_id).status='failed'
        pending=settings.ConfigRevision(name='synthetic_pending',payload={'value':'retained'})
        stale.add(pending)
        body=campaigns.ChapterAcceptInput(branch_id=branch_id,expected_canon_head_id=None,
            expected_revisions={},audit_id=work['id'],validation_ids={})
        with pytest.raises(HTTPException) as exc:
            campaigns.accept_chapter_atomic(project,chapter_id,body,stale,automatic_consensus=True)
        assert exc.value.status_code==409
        assert old_project.title=='changed project' and old_branch.title=='changed branch'
        assert old_run.status=='failed' and pending.id is not None
        assert stale.get(settings.ConfigRevision,pending.id).payload=={'value':'retained'}
        stale.commit()
        with postgres() as verify:
            assert verify.get(settings.ConfigRevision,pending.id).payload=={'value':'retained'}
    finally: stale.rollback(); stale.close(); client.close()


def test_automatic_acceptance_skips_busy_source_run_before_reading_evidence(postgres):
    from test_chapter_audit_ledger_postgres import build
    client,project,work=build(postgres); chapter_id=work['manifest']['chapter_id']
    with postgres() as db: book_id=db.get(campaigns.Chapter,chapter_id).book_id
    base='/api/v1/projects/'+project
    scene=client.post(f'{base}/books/{book_id}/scenes',json={'title':'S','text':'Synthetic'}).json()
    assert client.post(f'{base}/chapters/{chapter_id}/scenes',json={'scene_id':scene['id'],'order':0}).status_code==201
    branch=client.post(base+'/branches',json={'title':'Fresh'}).json()['id']; run_id=literature.uid()
    with postgres.begin() as db:
        db.add(jobs.Run(id=run_id,project_id=project,scene_id=scene['id'],kind='review',body_hash='synthetic',
                        status='succeeded',source={},routing={},instructions='',steps=[]))
    body=campaigns.ChapterAcceptInput(branch_id=branch,expected_canon_head_id=None,
        expected_revisions={scene['id']:scene['revision_id']},audit_id=work['id'],validation_ids={})
    pool=ThreadPoolExecutor(1); holder=postgres()
    try:
        holder.scalar(select(jobs.Run).where(jobs.Run.id==run_id).with_for_update())
        def accept():
            with postgres() as db:
                return campaigns.accept_chapter_atomic(project,chapter_id,body,db,automatic_consensus=True)
        future=pool.submit(accept)
        try:
            with pytest.raises(HTTPException) as exc: future.result(timeout=5)
            assert exc.value.status_code==409 and 'изменяется' in exc.value.detail
        except FutureTimeout as exc:
            raise AssertionError('Acceptance waited for the source run') from exc
    finally:
        holder.rollback(); holder.close(); pool.shutdown(wait=True); client.close()
