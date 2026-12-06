"""Synthetic transport and isolated database; no external model calls."""
import time
import hashlib
import io
import json
import zipfile
import copy
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from bookfactory import literature, branches, campaigns, chapter_audits, chapter_audit_ledger as ledger
from bookfactory.adapters import GigaChatAdapter
from test_restore_original_ids import client_for, post_archive
from bookfactory.history import ArchiveHistory


def test_attempt_receipt_immutable_and_archive_refuses_loss(tmp_path, monkeypatch):
    assert ledger.transport_label(object())=='unknown'
    client,engine=client_for(tmp_path/'ledger.db')
    client.app.include_router(campaigns.router,prefix='/api/v1')
    client.app.include_router(branches.router,prefix='/api/v1')
    sessions=sessionmaker(engine,expire_on_commit=False)
    monkeypatch.setattr(ledger,'SessionLocal',sessions)
    monkeypatch.setattr(chapter_audits,'require_automatic_state',lambda *_:None)
    try:
        project=client.post('/api/v1/projects',json={'title':'Synthetic'}).json()['id']
        book=client.post(f'/api/v1/projects/{project}/books',json={'title':'B'}).json()['id']
        chapter=client.post(f'/api/v1/projects/{project}/books/{book}/chapters',json={'title':'C'}).json()['id']
        branch=client.post(f'/api/v1/projects/{project}/branches',json={'title':'D'}).json()['id']
        manifest={'project_id':project,'chapter_id':chapter,'branch_id':branch,'scenes':[]}
        binding={'model':'synthetic'}
        with sessions.begin() as db:
            audit=chapter_audits.ChapterAudit(id=literature.uid(),project_id=project,chapter_id=chapter,
                branch_id=branch,status='running',fence=1,lease=9999999999,audit_phase='primary',
                binding=binding,manifest=manifest,manifest_sha256=literature.manifest_hash(manifest))
            db.add(audit); db.flush(); audit_id=audit.id
        work={'id':audit_id,'fence':1,'manifest':manifest,'binding':binding,
              'automatic_campaign_id':'campaign'}
        api=GigaChatAdapter('synthetic')
        def fake_provider(request):
            if 'oauth' in request.url.path:
                return httpx.Response(200,json={'access_token':'synthetic',
                    'expires_at':int((time.time()+300)*1000)},request=request)
            return httpx.Response(200,json={'id':'test','model':'GigaChat','choices':[
                {'message':{'content':'{}'},'finish_reason':'stop'}]},request=request)
        api.client.close(); api.client=httpx.Client(transport=httpx.MockTransport(fake_provider))
        try:
            assert ledger.transport_label(api)=='test'
            plan=ledger.reserve(work,'synthetic instruction','synthetic payload',{},100,ledger.transport_label(api))
            result=api.generate('GigaChat','chatCompletions','synthetic instruction','synthetic payload',100)
            ledger.receipt(work,plan,result,'test')
        finally: api.close()
        with sessions() as db:
            rows=db.scalars(select(ledger.ChapterAuditEvidence).order_by(ledger.ChapterAuditEvidence.kind)).all()
            assert [r.kind for r in rows]==['plan','receipt']
            assert all(r.evidence['transport']=='test' for r in rows)
            assert all(r.evidence_sha256==literature.manifest_hash(r.evidence) for r in rows)
            rows[0].kind='changed'
            with pytest.raises(ValueError,match='immutable'): db.flush()
        # A reserved attempt with an unknown outcome is also preserved inertly.
        with sessions.begin() as db:
            db.get(chapter_audits.ChapterAudit,audit_id).fence=2
        ledger.reserve({**work,'fence':2},'synthetic instruction','synthetic payload',{},100,'test')
        response=client.get(f'/api/v1/projects/{project}/archive-export')
        assert response.status_code==409 and 'истории аудита главы' in response.text
        exported=client.get(f'/api/v1/projects/{project}/archive-export?include_evidence=true')
        assert exported.status_code==200,exported.text
        target,target_engine=client_for(tmp_path/'restored-ledger.db')
        try:
            from bookfactory import archive_full
            with zipfile.ZipFile(io.BytesIO(exported.content)) as source:
                parts={name:source.read(name) for name in source.namelist()}
            payload=json.loads(parts['project.json'])
            evidence=next(h['data']['archived_chapter_audit_evidence'] for h in payload['history']
                          if h['kind']=='chapter_audit_evidence' and h['data']['archived_chapter_audit_evidence']['receipt'])
            evidence['receipt']['data']['response_text']='forged'
            parts['project.json']=json.dumps(payload,ensure_ascii=False).encode()
            archive_manifest=json.loads(parts['manifest.json'])
            archive_manifest['sha256']=hashlib.sha256(parts['project.json']).hexdigest()
            archive_manifest['content_sha256']=archive_full.content_hash(archive_full.Archive.model_validate(payload))
            parts['manifest.json']=json.dumps(archive_manifest).encode()
            altered=io.BytesIO()
            with zipfile.ZipFile(altered,'w') as archive:
                for name,content in parts.items(): archive.writestr(name,content)
            assert post_archive(target,altered.getvalue()).status_code==422
            restored=post_archive(target,exported.content)
            assert restored.status_code==201,restored.text
            target_sessions=sessionmaker(target_engine)
            with target_sessions() as db:
                assert db.scalars(select(chapter_audits.ChapterAudit)).all()==[]
                assert db.scalars(select(ledger.ChapterAuditEvidence)).all()==[]
                histories=db.scalars(select(ArchiveHistory).where(ArchiveHistory.kind=='chapter_audit_evidence')).all()
                bundles=[h.data['archived_chapter_audit_evidence'] for h in histories]
                assert len(bundles)==2 and all(b['plan']['transport']=='test' for b in bundles)
                assert sum(b['receipt'] is None for b in bundles)==1
                assert next(b for b in bundles if b['receipt'])['receipt']['data']['transport']=='test'
            assert target.get(f'/api/v1/projects/{project}/archive-export?include_evidence=true').status_code==200
        finally:
            target.close(); target_engine.dispose()
        from bookfactory import dispatcher
        with sessions.begin() as db:
            db.get(chapter_audits.ChapterAudit,audit_id).status='unknown_remote_outcome'
        sent=[]
        monkeypatch.setattr(dispatcher,'SessionLocal',sessions)
        monkeypatch.setattr(chapter_audits.audit_chapter,'apply_async',lambda **kwargs:sent.append(kwargs))
        dispatcher.dispatch(); dispatcher.dispatch()
        with sessions() as db:
            assert db.get(chapter_audits.ChapterAudit,audit_id).status=='unknown_remote_outcome'
        assert sent==[]
    finally:
        client.close(); engine.dispose()


def test_sqlite_migration_enforces_append_only_and_preserves_nonempty_history(monkeypatch):
    import importlib.util
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy.exc import DBAPIError
    file=Path(__file__).parents[1]/'alembic'/'versions'/'0063_chapter_audit_evidence.py'
    spec=importlib.util.spec_from_file_location('audit_ledger_migration',file)
    migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    engine=create_engine('sqlite://')
    with engine.begin() as conn:
        conn.exec_driver_sql('CREATE TABLE literature_projects (id VARCHAR(36) PRIMARY KEY)')
        conn.exec_driver_sql('CREATE TABLE literature_chapter_audits (id VARCHAR(36) PRIMARY KEY)')
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
        migration.upgrade()
        conn.exec_driver_sql("INSERT INTO chapter_audit_evidence VALUES ('e','p','a',1,'plan','{}','hash')")
        with pytest.raises(DBAPIError):
            conn.exec_driver_sql("UPDATE chapter_audit_evidence SET kind='receipt' WHERE id='e'")
        with pytest.raises(DBAPIError):
            conn.exec_driver_sql("DELETE FROM chapter_audit_evidence WHERE id='e'")
        with pytest.raises(RuntimeError,match='Cannot discard'):
            migration.downgrade()
    engine.dispose()

    empty=create_engine('sqlite://')
    with empty.begin() as conn:
        conn.exec_driver_sql('CREATE TABLE literature_projects (id VARCHAR(36) PRIMARY KEY)')
        conn.exec_driver_sql('CREATE TABLE literature_chapter_audits (id VARCHAR(36) PRIMARY KEY)')
        monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
        migration.upgrade()
        migration.downgrade()
        assert conn.exec_driver_sql("SELECT name FROM sqlite_master WHERE name='chapter_audit_evidence'").first() is None
    empty.dispose()


@pytest.mark.parametrize('alter',['none','test_transport','stale_manifest','wrong_model','modified_report','missing_receipt'])
def test_live_guard_requires_exact_both_attempts(alter):
    # Pure in-memory records simulate trusted-server provenance; no model was called.
    def row(id, fence, kind, evidence):
        return SimpleNamespace(id=id, project_id='p', fence=fence,kind=kind,
            evidence=evidence,evidence_sha256=literature.manifest_hash(evidence))
    manifest={'project_id':'p','scenes':[]}
    bindings=[{'model':'a'},{'model':'b'}]
    body={'summary':'synthetic','findings':[],'intention_coverage':[],**{
        name:{'status':'PASS','reason':'synthetic'} for name in chapter_audits.DIMENSIONS}}
    rows=[]; reports=[]
    for fence,phase in [(1,'primary'),(2,'verification')]:
        plan=row('p'+str(fence),fence,'plan',{'version':1,'audit_id':'audit','project_id':'p',
            'fence':fence,'phase':phase,'manifest':manifest,'binding':bindings[fence-1],'transport':'provider'})
        receipt=row('r'+str(fence),fence,'receipt',{'version':1,'plan_id':plan.id,
            'plan_sha256':plan.evidence_sha256,'transport':'provider',
            'actual_model':bindings[fence-1]['model'],'response_id':'synthetic',
            'response_text':json.dumps(body)})
        rows.extend([plan,receipt]); reports.append({**copy.deepcopy(body),'ledger_fence':fence,
            'actual_model':bindings[fence-1]['model'],'response_id':'synthetic'})
    audit=SimpleNamespace(id='audit',project_id='p',manifest=manifest,binding=bindings[0],
        verification_binding=bindings[1],primary_report=reports[0],verification_report=reports[1])
    class DB:
        def scalars(self,_): return SimpleNamespace(all=lambda:rows)
    if alter=='test_transport':
        rows[1].evidence['transport']='test'
        rows[1].evidence_sha256=literature.manifest_hash(rows[1].evidence)
    if alter=='stale_manifest': audit.manifest={'project_id':'p','scenes':['changed']}
    if alter=='wrong_model': reports[1]['actual_model']='wrong'
    if alter=='modified_report': reports[0]['summary']='changed'
    if alter=='missing_receipt': rows.pop()
    if alter=='none': ledger.verify_live(DB(),audit)
    else:
        with pytest.raises(ValueError): ledger.verify_live(DB(),audit)
