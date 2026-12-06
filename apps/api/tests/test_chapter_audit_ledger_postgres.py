"""Disposable PostgreSQL concurrency and migration tests; no network to models."""
import importlib.util
import time
from contextlib import contextmanager, nullcontext
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from pathlib import Path
from threading import Event, get_ident

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import event, select, text
from sqlalchemy.exc import DBAPIError

from bookfactory import literature, branches, campaigns, chapter_audits, chapter_audit_ledger as ledger, automatic_consensus
from bookfactory.adapters import ProviderError
from bookfactory.db import get_db
from test_postgres_integration import postgres  # noqa:F401


def build(postgres):
    app=FastAPI()
    for router in (literature.router,branches.router,campaigns.router): app.include_router(router,prefix='/api/v1')
    def override():
        with postgres() as db: yield db
    app.dependency_overrides[get_db]=override
    client=TestClient(app)
    project=client.post('/api/v1/projects',json={'title':'Synthetic'}).json()['id']
    book=client.post(f'/api/v1/projects/{project}/books',json={'title':'B'}).json()['id']
    chapter=client.post(f'/api/v1/projects/{project}/books/{book}/chapters',json={'title':'C'}).json()['id']
    branch=client.post(f'/api/v1/projects/{project}/branches',json={'title':'D'}).json()['id']
    manifest={'project_id':project,'chapter_id':chapter,'branch_id':branch,'scenes':[]}
    binding={'provider':'ollama','model':'synthetic','family':'chatCompletions'}; audit_id=literature.uid(); campaign_id=literature.uid()
    with postgres.begin() as db:
        db.add(chapter_audits.ChapterAudit(id=audit_id,project_id=project,chapter_id=chapter,
            branch_id=branch,status='running',fence=1,lease=int(time.time())+600,audit_phase='primary',
            binding=binding,manifest=manifest,manifest_sha256=literature.manifest_hash(manifest)))
        db.add(campaigns.Campaign(id=campaign_id,project_id=project,chapter_id=chapter,branch_id=branch,
            audit_id=audit_id,status='auditing',request_key='synthetic',body_hash='x'*64,scene_ids=[],kind='review',
            config_snapshot={'campaign_workflow_mode':'semi_auto','policies':{'values':{'mode':'autopilot'}}}))
    return client,project,{'id':audit_id,'fence':1,'manifest':manifest,'binding':binding,
                            'automatic_campaign_id':campaign_id}


def test_busy_project_stops_before_plan_insert(postgres,monkeypatch):
    engine=postgres.kw['bind']
    def timeouts(connection,*_):
        old=connection.autocommit
        try:
            connection.autocommit=True
            with connection.cursor() as cursor:
                cursor.execute("SET lock_timeout = '2s'")
                cursor.execute("SET statement_timeout = '4s'")
        finally: connection.autocommit=old
    event.listen(engine,'checkout',timeouts)
    client,project,work=build(postgres)
    monkeypatch.setattr(ledger,'SessionLocal',postgres)
    monkeypatch.setattr(automatic_consensus,'AUTO_CONSENSUS_PROMOTION_AVAILABLE',True)
    pool=ThreadPoolExecutor(1); holder=postgres()
    try:
        holder.scalar(select(literature.Project).where(literature.Project.id==project).with_for_update())
        future=pool.submit(ledger.reserve,work,'synthetic','synthetic',{},100,'test')
        try:
            with pytest.raises(ProviderError,match='остановлен'): future.result(timeout=5)
        except FutureTimeout as exc:
            raise AssertionError('Ledger waited for a locked project') from exc
    finally:
        holder.rollback(); holder.close(); pool.shutdown(wait=True); client.close()
        event.remove(engine,'checkout',timeouts)
    with postgres() as db: assert db.scalars(select(ledger.ChapterAuditEvidence)).all()==[]


def test_postgres_migration_immutable_and_downgrade_refuses_data(postgres,monkeypatch):
    client,project,work=build(postgres); engine=postgres.kw['bind']
    try:
        path=Path(__file__).parents[1]/'alembic'/'versions'/'0063_chapter_audit_evidence.py'
        spec=importlib.util.spec_from_file_location('audit_ledger_pg_migration',path)
        migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
        with engine.begin() as conn:
            schema=conn.exec_driver_sql('SELECT current_schema()').scalar_one()
            quoted=conn.dialect.identifier_preparer.quote_schema(schema)
            conn.execute(text(f'DROP TABLE {quoted}.chapter_audit_evidence'))
            monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
            migration.upgrade()
            conn.execute(text(f"INSERT INTO {quoted}.chapter_audit_evidence "
                "(id,project_id,audit_id,fence,kind,evidence,evidence_sha256) "
                "VALUES (:id,:project,:audit,1,'plan','{}','hash')"),
                {'id':'e','project':project,'audit':work['id']})
        for action in ('UPDATE chapter_audit_evidence SET kind=\'receipt\' WHERE id=\'e\'',
                       "DELETE FROM chapter_audit_evidence WHERE id='e'"):
            with pytest.raises(DBAPIError):
                with engine.begin() as conn: conn.execute(text(action))
        with pytest.raises(RuntimeError,match='Cannot discard'):
            with engine.begin() as conn:
                monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
                migration.downgrade()
    finally: client.close()


@pytest.mark.parametrize('operation',['claim','complete','manual_complete','heartbeat','dispatcher_expired','dispatcher_queued','local_capacity'])
def test_finding_start_holding_project_does_not_deadlock_audit_worker(postgres,monkeypatch,operation):
    from bookfactory import chapter_finding_adjudication as finding, dispatcher, jobs, permits, independent_audits
    client,project,work=build(postgres); engine=postgres.kw['bind']
    expected_status='queued' if operation in {'claim','dispatcher_queued'} else 'running'
    with postgres.begin() as db:
        audit=db.get(chapter_audits.ChapterAudit,work['id'])
        audit.status=expected_status
        if operation=='dispatcher_expired': audit.lease=0
    monkeypatch.setattr(jobs,'SessionLocal',postgres)
    monkeypatch.setattr(dispatcher,'SessionLocal',postgres)
    scheduled=[]
    monkeypatch.setattr(chapter_audits.audit_chapter,'apply_async',lambda **kwargs:scheduled.append(kwargs))
    if operation=='manual_complete':
        monkeypatch.setattr(chapter_audits.lqe_chapters,'current_manifest',lambda *_:work['manifest'])
        monkeypatch.setattr(chapter_audits,'checked_intentions',lambda *_:True)
        monkeypatch.setattr(independent_audits,'finish_phase',lambda *_:None)
    if operation=='local_capacity':
        @contextmanager
        def denied():
            raise ProviderError('local_capacity')
            yield
        monkeypatch.setattr(chapter_audits,'SessionLocal',postgres)
        monkeypatch.setattr(chapter_audits,'claim',lambda *_:work)
        monkeypatch.setattr(chapter_audits,'get_binding',lambda *_:(object(),object(),None))
        monkeypatch.setattr(chapter_audits,'heartbeat',lambda *_:nullcontext())
        monkeypatch.setattr(permits,'permit',denied)
    before_audit=Event(); release=Event(); owner={'thread':None}
    def observe(_conn,_cursor,statement,_params,_context,_many):
        if (get_ident()==owner['thread'] and 'literature_chapter_audits' in statement
            and 'FOR UPDATE' in statement.upper()):
            before_audit.set()
            if not release.wait(8): raise AssertionError('finding review not released')
    monkeypatch.setattr(finding,'create',lambda *_:object())
    monkeypatch.setattr(finding,'public',lambda _:{'status':'synthetic'})
    event.listen(engine,'before_cursor_execute',observe)
    pool=ThreadPoolExecutor(2)
    try:
        def start_finding():
            owner['thread']=get_ident()
            with postgres() as db: return finding.start_review(project,work['id'],'primary',db)
        def claim():
            if operation=='heartbeat': return jobs._heartbeat_once(work['id'],work['fence'],chapter_audits.ChapterAudit)
            if operation.startswith('dispatcher'): return dispatcher.dispatch()
            if operation=='local_capacity': return chapter_audits.audit_chapter.run(work['id'])
            with postgres.begin() as db:
                if operation=='claim': return chapter_audits.claim(db,work['id'])
                if operation=='manual_complete':
                    report={'summary':'synthetic preserved','findings':[],**{
                        name:{'status':'PASS','reason':'synthetic'} for name in chapter_audits.DIMENSIONS}}
                    return chapter_audits.complete(db,work['id'],work['fence'],report,None)
                return chapter_audits.complete(db,work['id'],work['fence'],{},None,automatic_work=work)
        finding_future=pool.submit(start_finding)
        assert before_audit.wait(5), 'finding review never reached audit lock'
        claim_future=pool.submit(claim)
        if operation in {'manual_complete','local_capacity'}:
            with pytest.raises(FutureTimeout): claim_future.result(timeout=0.5)
            release.set()
            assert finding_future.result(timeout=5)=={'status':'synthetic'}
            result=claim_future.result(timeout=5)
            if operation=='manual_complete': assert result['report']['summary']=='synthetic preserved'
        else:
            try:
                assert claim_future.result(timeout=5) is None
            except FutureTimeout as exc:
                raise AssertionError('worker waited on the project held by finding review') from exc
            release.set()
            assert finding_future.result(timeout=5)=={'status':'synthetic'}
        with postgres() as db:
            audit=db.get(chapter_audits.ChapterAudit,work['id'])
            if operation=='manual_complete':
                assert audit.status=='PASS' and audit.report['summary']=='synthetic preserved'
            elif operation=='local_capacity': assert audit.status=='queued'
            else: assert audit.status==expected_status
        assert scheduled==[]
    finally:
        release.set(); pool.shutdown(wait=True); event.remove(engine,'before_cursor_execute',observe); client.close()
