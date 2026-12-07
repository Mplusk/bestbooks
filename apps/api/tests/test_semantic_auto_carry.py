"""Synthetic scheduling tests: no model calls and no provider attestation."""
import importlib.util
import os
from pathlib import Path
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import select
from alembic.operations import Operations
from alembic.migration import MigrationContext
from bookfactory import jobs, literature, semantic_auto_carry as carry, semantic_auto_compare as auto
from bookfactory import semantic_pair_tasks as pairs, literary_carry_record
from bookfactory.branches import Branch, CanonCommit
from bookfactory.chapter_audits import ChapterAudit
from test_private_workspace import site  # noqa:F401
from test_postgres_integration import postgres  # noqa:F401
from test_semantic_auto_compare import seed


def migration():
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0082_semantic_auto_carry.py'
    spec=importlib.util.spec_from_file_location('carry_82',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def install(factory,monkeypatch):
    mod=migration()
    with factory.begin() as db:
        db.connection().exec_driver_sql('DROP TABLE semantic_auto_carry_attempts')
        monkeypatch.setattr(mod,'op',Operations(MigrationContext.configure(db.connection())))
        mod.upgrade()


def seed_candidate(factory):
    ids=seed(factory)
    with factory.begin() as db:
        scene=db.get(literature.Scene,ids['scene']);scene.accepted_revision_id=ids['after']
        branch=db.get(Branch,ids['branch']);old=branch.canon_head_id
        head=CanonCommit(id=str(uuid4()),project_id=ids['project'],branch_id=branch.id,scene_id=scene.id,
            revision_id=ids['after'],validation_id=ids['new_report'],snapshot={},fact_ids=[],parent_id=old,
            literary_provenance_v=1)
        db.add(head);db.flush();branch.canon_head_id=head.id
        task=pairs.SemanticPairTask(id=str(uuid4()),project_id=ids['project'],scene_id=scene.id,
            request_key=auto.KEY_PREFIX+'synthetic',body_hash='synthetic',
            snapshot={'project_id':ids['project'],'scene_id':scene.id,'after_revision_id':ids['after']},routes={},configuration={},attempts=[],
            result={},status='succeeded',created_at=1,due=0,lease=0,fence=1)
        db.add(task)
    return ids


def enable(monkeypatch):
    monkeypatch.setattr(auto,'ENABLED',True)
    monkeypatch.setattr(pairs,'SEMANTIC_FACT_REVIEW_ENABLED',True)
    monkeypatch.setattr(literary_carry_record,'ENABLED',True)
    monkeypatch.setattr(literary_carry_record,'REUSE_ENABLED',True)
    monkeypatch.setattr(jobs,'call',lambda *_a,**_k:pytest.fail('Unexpected provider call'))


def test_default_disabled_and_sqlite_fail_closed(site,monkeypatch):
    _,_,factory=site
    enable(monkeypatch)
    assert carry.tick(factory) is None
    with factory() as db: assert not db.scalars(select(carry.SemanticAutoCarryAttempt)).all()


def test_candidate_reservation_is_durable_and_bounded(site):
    _,_,factory=site
    seed_candidate(factory)
    for expected in range(1,4):
        with factory.begin() as db:
            _,reserved=carry._next(db,None)
            assert reserved and reserved['attempt']==expected
        with factory.begin() as db:
            row=db.get(carry.SemanticAutoCarryAttempt,reserved['id'])
            row.status='waiting';row.lease=0
    with factory.begin() as db:
        _,reserved=carry._next(db,None)
        assert reserved is None
    with factory() as db:
        row=db.scalar(select(carry.SemanticAutoCarryAttempt))
        assert row.attempts==3 and row.status=='blocked'


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='Requires disposable PostgreSQL')
def test_pg_three_durable_failed_checks_and_concurrent_claim(postgres,monkeypatch):
    install(postgres,monkeypatch);seed_candidate(postgres);enable(monkeypatch)
    # This fixture forces rejection; it does not fabricate a successful proof.
    calls=[]
    def reject(*_):
        calls.append(1)
        raise ValueError('synthetic proof rejection')
    monkeypatch.setattr(literary_carry_record,'prepare',reject)
    barrier=Barrier(2,timeout=10)
    def run(_):
        barrier.wait();return carry.tick(postgres)
    with ThreadPoolExecutor(max_workers=2) as pool:list(pool.map(run,range(2)))
    # A scheduler may enter after the first transaction; count durable attempts,
    # never assume that only one tick can run sequentially after lock release.
    with postgres() as db:
        rows=db.scalars(select(carry.SemanticAutoCarryAttempt)).all()
        assert len(rows)==1 and rows[0].attempts in (1,2)
    for _ in range(5): carry.tick(postgres)
    with postgres() as db:
        row=db.scalar(select(carry.SemanticAutoCarryAttempt))
        assert (row.attempts,row.status,row.reason,row.carry_id)==(3,'blocked','proof_unconfirmed',None)
        assert len(calls)==3
    for _ in range(3): carry.tick(postgres)
    assert len(calls)==3


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='Requires disposable PostgreSQL')
def test_pg_synthetic_pass_never_confirms_real_proof(postgres,monkeypatch):
    install(postgres,monkeypatch);seed_candidate(postgres);enable(monkeypatch)
    carry.tick(postgres)
    with postgres() as db:
        row=db.scalar(select(carry.SemanticAutoCarryAttempt))
        assert row and row.status=='waiting' and row.carry_id is None
        assert not db.scalars(select(literary_carry_record.LiteraryCarryRecord)).all()
