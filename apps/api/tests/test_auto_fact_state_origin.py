"""Synthetic journal scope checks: no calls to providers and no canon edits."""
from types import SimpleNamespace
import pytest
from bookfactory import auto_fact_state_origin as origin, literature


def objects():
    fact=SimpleNamespace(id='f',project_id='p',source_revision_id='r')
    commit=SimpleNamespace(id='c',project_id='p',fact_ids=['f'],auto_state_fact_ids=['f'],
                           validation_id='v',scene_id='s',revision_id='r')
    report=SimpleNamespace(id='v',project_id='p',scene_id='s',revision_id='r',status='PASS',issues=[],
        coverage={'fact_states':[{'fact_id':'f'}],'source_manifest_hash':'source'})
    manifest={'project_id':'p','scenes':[{'scene_id':'s','revision_id':'r','source_hash':'source'}]}
    audit=SimpleNamespace(id='a',project_id='p',status='PASS',manifest=manifest,primary_report={},verification_report={},
                          audit_phase='complete',primary_status='PASS',verification_status='PASS',
                          binding={},verification_binding={},
                          manifest_sha256=literature.manifest_hash(manifest))
    return fact,commit,report,audit


class Session:
    def __init__(self): self.rows=[]
    def add(self,value): self.rows.append(value)


def test_origin_binds_commit_fact_report_and_audit():
    db=Session(); fact,commit,report,audit=objects()
    row=origin.create(db,'p',fact,commit,report,audit)
    assert db.rows == [row]
    assert row.snapshot_sha256 == literature.manifest_hash(row.snapshot)
    assert (row.commit_id,row.fact_id,row.validation_id,row.audit_id)==('c','f','v','a')


@pytest.mark.parametrize('bad',['project','commit','marker','audit_revision','audit_hash'])
def test_origin_rejects_mismatched_scope(bad):
    db=Session(); fact,commit,report,audit=objects()
    if bad=='project': fact.project_id='other'
    if bad=='commit': commit.fact_ids=[]
    if bad=='marker': report.coverage['fact_states']=[]
    if bad=='audit_revision':
        audit.manifest['scenes'][0]['revision_id']='other'
        audit.manifest_sha256=literature.manifest_hash(audit.manifest)
    if bad=='audit_hash': audit.manifest_sha256='wrong'
    with pytest.raises(ValueError): origin.create(db,'p',fact,commit,report,audit)
    assert not db.rows


def test_missing_origin_blocks_archive_without_changing_canon(tmp_path):
    from sqlalchemy.orm import Session
    from bookfactory import branches
    from test_restore_original_ids import client_for
    client,engine=client_for(tmp_path/'origin.db')
    try:
        project=client.post('/api/v1/projects',json={'title':'Synthetic'}).json()['id']
        book=client.post(f'/api/v1/projects/{project}/books',json={'title':'B'}).json()['id']
        scene=client.post(f'/api/v1/projects/{project}/books/{book}/scenes',json={'title':'S','text':'Synthetic'}).json()
        with Session(engine) as db:
            branch=branches.main_branch(db,project)
            report=literature.Validation(id=literature.uid(),project_id=project,scene_id=scene['id'],
                revision_id=scene['revision_id'],status='PASS',coverage={},issues=[])
            db.add(report); db.flush()
            commit=branches.CanonCommit(id=literature.uid(),project_id=project,branch_id=branch.id,
                scene_id=scene['id'],revision_id=scene['revision_id'],validation_id=report.id,
                snapshot={},fact_ids=['synthetic'],auto_state_fact_ids=['synthetic'])
            db.add(commit); db.commit(); commit_id=commit.id
        response=client.get(f'/api/v1/projects/{project}/archive-export?include_evidence=true')
        assert response.status_code==409
        with Session(engine) as db:
            commit=db.get(branches.CanonCommit,commit_id)
            assert commit.auto_state_fact_ids==['synthetic']
            commit.auto_state_fact_ids=[]
            with pytest.raises(ValueError,match='immutable'): db.flush()
    finally:
        client.close(); engine.dispose()


def test_sqlite_migration_protects_marker_and_origin(monkeypatch):
    import importlib.util
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine
    from sqlalchemy.exc import DBAPIError
    path=Path(__file__).parents[1]/'alembic'/'versions'/'0066_auto_fact_state_origins.py'
    spec=importlib.util.spec_from_file_location('state_origin_migration',path)
    migration=importlib.util.module_from_spec(spec); spec.loader.exec_module(migration)
    engine=create_engine('sqlite://')
    try:
        with engine.begin() as conn:
            for name in ('literature_projects','literature_facts','literature_validations','literature_chapter_audits'):
                conn.exec_driver_sql(f'CREATE TABLE {name} (id varchar(36) primary key)')
            conn.exec_driver_sql('CREATE TABLE literature_canon_commits (id varchar(36) primary key)')
            monkeypatch.setattr(migration,'op',Operations(MigrationContext.configure(conn)))
            migration.upgrade()
            conn.exec_driver_sql("INSERT INTO literature_canon_commits (id,auto_state_fact_ids) VALUES ('c','[\"f\"]')")
            conn.exec_driver_sql("INSERT INTO auto_fact_state_origins (id,project_id,fact_id,commit_id,validation_id,audit_id,snapshot,snapshot_sha256) VALUES ('o','p','f','c','v','a','{}','hash')")
            with pytest.raises(DBAPIError): conn.exec_driver_sql("UPDATE literature_canon_commits SET auto_state_fact_ids='[]' WHERE id='c'")
            with pytest.raises(DBAPIError): conn.exec_driver_sql("DELETE FROM auto_fact_state_origins WHERE id='o'")
            with pytest.raises(RuntimeError,match='Cannot discard'): migration.downgrade()
    finally:
        engine.dispose()


def test_archived_origin_replays_test_transport_and_rejects_lost_receipt(monkeypatch):
    import json
    from bookfactory import chapter_audits, chapter_audit_ledger, independent_audits
    # This is explicitly test transport; only the transport policy is replaced.
    monkeypatch.setattr(chapter_audit_ledger,'provider_transport',lambda value:value=='test')
    fact,commit,report,audit=objects(); fact.status='accepted'
    audit.manifest['scenes'][0]['text']='Synthetic text'
    audit.manifest_sha256=literature.manifest_hash(audit.manifest)
    binding_a={'provider':'ollama','model':'a'}
    binding_b={'provider':'deepseek','model':'b',
               'independent_review_method':independent_audits.BLIND_AUDIT_METHOD}
    audit.binding=binding_a; audit.verification_binding=binding_b
    body={'summary':'Synthetic','findings':[],'intention_coverage':[],**{
        name:{'status':'PASS','reason':'synthetic'} for name in chapter_audits.DIMENSIONS}}
    raw=chapter_audits.ChapterReport.model_validate(body).model_dump()
    bundles=[]; reviews=[]
    for fence,phase,binding in ((1,'primary',binding_a),(2,'verification',binding_b)):
        plan={'version':1,'audit_id':'a','project_id':'p','fence':fence,'phase':phase,
              'manifest':audit.manifest,'binding':binding,'instruction':'synthetic',
              'payload':'synthetic','schema':{},'output_limit':10,'transport':'test'}
        plan_id='plan'+str(fence); plan_hash=literature.manifest_hash(plan)
        receipt={'version':1,'plan_id':plan_id,'plan_sha256':plan_hash,'transport':'test',
                 'actual_model':binding['model'],'response_id':'response'+str(fence),
                 'response_text':json.dumps(body)}
        bundles.append({'version':1,'project_id':'p','audit_id':'a','fence':fence,
            'plan_id':plan_id,'plan':plan,'plan_sha256':plan_hash,
            'receipt':{'id':'receipt'+str(fence),'project_id':'p','audit_id':'a','fence':fence,
                       'data':receipt,'sha256':literature.manifest_hash(receipt)}})
        review={**raw,'ledger_fence':fence,'provider':binding['provider'],'actual_provider':binding['provider'],
            'model':binding['model'],'requested_model':binding['model'],'actual_model':binding['model'],
            'response_id':receipt['response_id'],'transport':'test','binding_sha256':literature.manifest_hash(binding),
            'source_manifest_sha256':audit.manifest_sha256,'manifest_sha256':audit.manifest_sha256,'problems':[]}
        if phase=='verification': review['independent_review_method']=independent_audits.BLIND_AUDIT_METHOD
        reviews.append(review)
    audit.primary_report,audit.verification_report=reviews
    row=origin.create(Session(),'p',fact,commit,report,audit)
    record=origin.archive_record(row)
    assert origin.verify_archived(record,'p',fact,commit,report,bundles)
    bundles[1]['receipt']=None
    with pytest.raises(ValueError): origin.verify_archived(record,'p',fact,commit,report,bundles)
