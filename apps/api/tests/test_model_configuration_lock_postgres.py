"""Serialisation of automatic acceptance and model configuration on PostgreSQL."""
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from threading import Event

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from bookfactory import campaigns, capabilities, literature, providers
from test_postgres_integration import postgres  # noqa:F401


@pytest.mark.parametrize('operation',['workspace_route','rotate','disable','capability'])
def test_model_change_waits_until_automatic_configuration_transaction_ends(postgres,monkeypatch,operation):
    connection_id=literature.uid()
    with postgres.begin() as db:
        db.add(providers.Connection(id=connection_id,provider='deepseek',name='synthetic',secret='synthetic',generation=1))
        db.flush()
        db.add(providers.Catalog(connection_id=connection_id,model='synthetic',name='synthetic',raw={},
            methods=[],input_limit=10000,output_limit=1000,state='available',probes={}))
    monkeypatch.setattr(providers,'encrypt',lambda *_:'synthetic-encrypted')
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
                return capabilities.set_capability(connection_id,capabilities.CapabilityInput(
                    model='synthetic',family='chatCompletions',input_limit=2048,note='synthetic'),db)
        future=pool.submit(mutate)
        assert started.wait(3)
        with pytest.raises(FutureTimeout): future.result(timeout=0.5)
        with postgres() as db:
            assert db.get(providers.Connection,connection_id).generation==1
            assert db.scalars(select(providers.Profile)).all()==[]
        holder.commit()
        assert future.result(timeout=8) is not None
        with postgres() as db:
            if operation in {'rotate','disable'}: assert db.get(providers.Connection,connection_id).generation==2
            if operation=='workspace_route': assert len(db.scalars(select(providers.Profile)).all())==1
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
