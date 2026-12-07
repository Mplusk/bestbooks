"""Synthetic scheduling tests: no model calls and no provider attestation."""
import importlib.util
import os
from pathlib import Path
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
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


def test_export_requires_evidence_instead_of_losing_attempt_history(site):
    from fastapi import HTTPException
    from bookfactory import archive_full
    _,_,factory=site
    ids=seed_candidate(factory)
    with factory.begin() as db:
        _,reserved=carry._next(db,None)
        assert reserved
    with factory() as db, pytest.raises(HTTPException) as error:
        archive_full.export_archive(ids['project'],db,include_evidence=False)
    assert error.value.status_code==409
    assert 'архив с доказательствами' in error.value.detail


def test_export_rejects_journal_pointing_into_another_project(site):
    from fastapi import HTTPException
    from bookfactory import archive_full
    _,_,factory=site
    first=seed_candidate(factory);second=seed_candidate(factory)
    with factory.begin() as db:
        _,reserved=carry._next(db,None)
        row=db.get(carry.SemanticAutoCarryAttempt,reserved['id'])
        other=second['project'] if row.project_id==first['project'] else first['project']
        foreign=db.scalar(select(pairs.SemanticPairTask).where(pairs.SemanticPairTask.project_id==other))
        local=row.project_id;row.task_id=foreign.id
    with factory() as db, pytest.raises(HTTPException) as error:
        archive_full.export_archive(local,db,include_evidence=True)
    assert error.value.status_code==409
    assert 'связь журнала' in error.value.detail


def test_history_http_is_private_and_never_grants_reuse(site):
    from test_private_workspace import login
    client,mailbox,factory=site
    ids=seed_candidate(factory)
    with factory.begin() as db:
        _,reserved=carry._next(db,None)
        row=db.get(carry.SemanticAutoCarryAttempt,reserved['id'])
        row.status='blocked';row.attempts=3;row.reason='route_changed';row.lease=0
    url=f"/api/v1/projects/{ids['project']}/semantic-auto-carry-attempts"
    assert client.get(url).status_code==401
    login(client,mailbox)
    response=client.get(url);assert response.status_code==200
    data=response.json()
    assert data['current_proof_checked'] is False and data['can_reuse_checks'] is False
    assert [(x['attempts'],x['status'],x['reason'],x['chapter_title'],x['scene_title']) for x in data['items']]==[
        (3,'blocked','route_changed','Neighbor','Synthetic scene')]


def test_restored_history_suspends_auto_carry_even_after_attestation(site):
    from bookfactory.history import ArchiveHistory
    _,_,factory=site
    ids=seed_candidate(factory)
    with factory.begin() as db:
        db.add(ArchiveHistory(project_id=ids['project'],kind='semantic_auto_carry',data={}))
        # Mimic the state after the owner has attested restored content.
        db.get(literature.Project,ids['project']).restored_unverified=False
    with factory.begin() as db:
        _,reserved=carry._next(db,None)
        assert reserved is None
        assert not db.scalars(select(carry.SemanticAutoCarryAttempt)).all()


def test_inert_journal_roundtrip_and_reexport(tmp_path):
    from sqlalchemy.orm import sessionmaker
    from bookfactory.history import ArchiveHistory
    from test_restore_original_ids import client_for,post_archive
    a,ea=client_for(tmp_path/'journal-source.db')
    b,eb=client_for(tmp_path/'journal-restored.db')
    try:
        project=a.post('/api/v1/projects',json={'title':'Synthetic journal'}).json()['id']
        identifier=str(uuid4())
        # A fabricated pessimistic marker, not a model result or verified audit.
        bundle={'method':'semantic-auto-carry-journal-v1','id':identifier,'project_id':project,
                'audit_id':str(uuid4()),'task_id':str(uuid4()),'canon_head_id':str(uuid4()),
                'carry_id':None,'attempts':3,'status':'blocked','reason':'proof_unconfirmed','lease':0}
        with sessionmaker(ea).begin() as db:
            db.add(ArchiveHistory(id=identifier,project_id=project,kind='semantic_auto_carry',
                                  data={'archived_semantic_auto_carry':bundle}))
        route=f'/api/v1/projects/{project}/archive-export?include_evidence=true'
        exported=a.get(route);assert exported.status_code==200,exported.text
        restored=post_archive(b,exported.content);assert restored.status_code==201,restored.text
        with sessionmaker(eb)() as db:
            row=db.scalar(select(ArchiveHistory).where(ArchiveHistory.kind=='semantic_auto_carry'))
            assert row and row.data['archived_semantic_auto_carry']==bundle
            assert not db.scalars(select(carry.SemanticAutoCarryAttempt)).all()
        status=b.get(f'/api/v1/projects/{project}/restoration');assert status.status_code==200,status.text
        attested=b.post(f'/api/v1/projects/{project}/restoration/attest',
                        json={'confirm':True,'content_sha256':status.json()['content_sha256']})
        assert attested.status_code==200,attested.text
        with sessionmaker(eb)() as db:
            assert db.scalar(select(ArchiveHistory).where(ArchiveHistory.kind=='semantic_auto_carry'))
        again=b.get(route);assert again.status_code==200,again.text
        # Add a new synthetic candidate to the *restored and attested* project.
        # This verifies the actual scheduler path sees the imported marker.
        from bookfactory.campaigns import Chapter
        from bookfactory.lqe_chapters import KIND
        factory=sessionmaker(eb,expire_on_commit=False)
        with factory.begin() as db:
            branch=db.scalar(select(Branch).where(Branch.project_id==project,Branch.is_main.is_(True)))
            book=literature.Book(id=str(uuid4()),project_id=project,title='book');db.add(book);db.flush()
            scene=literature.Scene(id=str(uuid4()),project_id=project,book_id=book.id,title='scene');db.add(scene);db.flush()
            before=literature.Revision(id=str(uuid4()),scene_id=scene.id,text='A'*100,sha256=literature.digest('A'*100))
            after=literature.Revision(id=str(uuid4()),scene_id=scene.id,parent_id=before.id,text='A'*99+'B',sha256=literature.digest('A'*99+'B'))
            db.add_all([before,after]);db.flush();scene.revision_id=scene.accepted_revision_id=after.id
            old_report=literature.Validation(id=str(uuid4()),project_id=project,scene_id=scene.id,revision_id=before.id,status='PASS',coverage={},issues=[])
            new_report=literature.Validation(id=str(uuid4()),project_id=project,scene_id=scene.id,revision_id=after.id,status='PASS',coverage={},issues=[])
            db.add_all([old_report,new_report]);db.flush()
            old=CanonCommit(id=str(uuid4()),project_id=project,branch_id=branch.id,scene_id=scene.id,revision_id=before.id,validation_id=old_report.id,snapshot={},fact_ids=[],literary_provenance_v=1)
            db.add(old);db.flush()
            head=CanonCommit(id=str(uuid4()),project_id=project,branch_id=branch.id,parent_id=old.id,scene_id=scene.id,revision_id=after.id,validation_id=new_report.id,snapshot={},fact_ids=[],literary_provenance_v=1)
            db.add(head);db.flush();branch.canon_head_id=head.id
            chapter=Chapter(id=str(uuid4()),project_id=project,book_id=book.id,title='neighbor');db.add(chapter);db.flush()
            db.add(ChapterAudit(id=str(uuid4()),project_id=project,chapter_id=chapter.id,branch_id=branch.id,status='PASS',binding={},manifest={'kind':KIND,'canon_head_id':old.id,'scenes':[{'scene_id':'other'}]},manifest_sha256='synthetic',report={}))
            db.add(pairs.SemanticPairTask(id=str(uuid4()),project_id=project,scene_id=scene.id,request_key=auto.KEY_PREFIX+'restored',body_hash='synthetic',snapshot={'project_id':project,'scene_id':scene.id,'after_revision_id':after.id},routes={},configuration={},attempts=[],result={},status='succeeded',created_at=1,due=0,lease=0,fence=1))
        with factory.begin() as db:
            assert carry._next(db,None)[1] is None
            assert not db.scalars(select(carry.SemanticAutoCarryAttempt)).all()
    finally:
        a.close();b.close();ea.dispose();eb.dispose()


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


@pytest.mark.skipif(not os.getenv('BOOKFACTORY_TEST_POSTGRES'),reason='Requires disposable PostgreSQL')
def test_pg_archive_lock_and_restored_marker_are_fail_closed(postgres,monkeypatch):
    from bookfactory.history import ArchiveHistory
    install(postgres,monkeypatch);ids=seed_candidate(postgres)
    with postgres() as owner:
        # Same project row locked by export; a competing reservation skips it.
        literature.project(owner,ids['project'],lock=True)
        with postgres.begin() as competing:
            assert carry.guard_installed(competing)
            assert carry._next(competing,None)[1] is None
        owner.rollback()
    marker=str(uuid4())
    with postgres.begin() as db:
        db.add(ArchiveHistory(id=marker,project_id=ids['project'],kind='semantic_auto_carry',data={}))
    with postgres.begin() as db:
        assert carry._next(db,None)[1] is None
    with pytest.raises(DBAPIError):
        with postgres.begin() as db:
            db.execute(text("DELETE FROM archive_history WHERE id=:id"),{'id':marker})
    with pytest.raises(DBAPIError):
        with postgres.begin() as db:
            db.execute(text("UPDATE archive_history SET kind='other' WHERE id=:id"),{'id':marker})
    with postgres() as db:
        assert db.get(ArchiveHistory,marker) is not None
        assert not db.scalars(select(carry.SemanticAutoCarryAttempt)).all()
