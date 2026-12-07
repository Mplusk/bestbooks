"""Synthetic persistence tests; no model call or reuse authorization."""
import copy
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from bookfactory import main, literature, literary_carry_record as records


def test_record_remains_inert_and_live_proof_is_rebuilt(monkeypatch):
    engine=sa.create_engine('sqlite://')
    # SQLite deliberately leaves foreign keys off here; a real FK and lock
    # test must run separately on isolated PostgreSQL.
    from bookfactory.db import Base
    Base.metadata.create_all(engine)
    source={'version':'live-neighbor-literary-proof-v1','project_id':'project','audit_id':'audit',
            'new_canon_head_id':'new','can_reuse_checks':False}
    with Session(engine) as db:
        with pytest.raises(ValueError,match='disabled'): records.prepare(db,'project','audit')
        monkeypatch.setattr(records,'ENABLED',True)
        monkeypatch.setattr(records.literary_carry_proof,'inspect_locked',lambda *_:copy.deepcopy(source))
        row=records.prepare(db,'project','audit'); db.commit()
        assert records.prepare(db,'project','audit').id==row.id
        assert records.verify_live(db,row)=={'verified':True,'can_reuse_checks':False}
        source['new_canon_head_id']='different'
        with pytest.raises(ValueError,match='stale'): records.verify_live(db,row)
        db.rollback()
        # A recorded proof is never an authorization while either gate is off.
        monkeypatch.setattr(records,'REUSE_ENABLED',False)
        assert records.reuse_for_audit(db,object()) is None
    engine.dispose()


def test_real_recording_requires_guarded_proof_by_default():
    from bookfactory import literary_carry_proof
    engine=sa.create_engine('sqlite://')
    try:
        with Session(engine) as db, pytest.raises(ValueError,match='PostgreSQL'):
            literary_carry_proof.inspect_locked(db,'project','audit')
    finally: engine.dispose()


def test_portable_record_rejects_reuse_claim_and_project_forgery():
    from types import SimpleNamespace
    from bookfactory import portable_literary_carry
    proof={'version':'live-neighbor-literary-proof-v1','project_id':'project','audit_id':'audit',
           'new_canon_head_id':'new','can_reuse_checks':False,
           'semantic_pair':{'task_id':'test','snapshot_hash':'test','result_hash':'test'}}
    row=SimpleNamespace(id='id',project_id='project',audit_id='audit',new_canon_head_id='new',
                        proof=proof,proof_hash=literature.manifest_hash(proof))
    bundle=portable_literary_carry.capture(row)
    assert portable_literary_carry.verify(bundle,'project')
    forged=copy.deepcopy(bundle); forged['proof']['can_reuse_checks']=True
    forged['proof_hash']=literature.manifest_hash(forged['proof'])
    with pytest.raises(ValueError): portable_literary_carry.verify(forged,'project')
    with pytest.raises(ValueError): portable_literary_carry.verify(bundle,'other-project')


def test_publication_manifest_pins_carried_observation(monkeypatch):
    from types import SimpleNamespace
    from bookfactory import campaigns, lqe_chapters
    audit=SimpleNamespace(id='audit',project_id='project',chapter_id='chapter',status='PASS',
        manifest_sha256='old-hash',report={'report':'primary'},verification_binding={'model':'two'},
        verification_report={'report':'second'})
    chapter=SimpleNamespace(id='chapter',title='Глава')
    class DB:
        def scalars(self,_query): return [chapter]
    monkeypatch.setattr(lqe_chapters,'history',lambda *_:[audit])
    monkeypatch.setattr(lqe_chapters,'ensure_current',lambda *_:True)
    monkeypatch.setattr(lqe_chapters,'current_manifest',lambda *_:{'canon_head_id':'new'})
    # Substitution is intentional: this checks manifest wiring only, not
    # reviewer identity or authorization of any real literary result.
    carry=SimpleNamespace(id='carry',proof_hash='proof-hash')
    monkeypatch.setattr(records,'reuse_for_audit',lambda *_:carry)
    evidence={}
    assert lqe_chapters.publication_blockers(DB(),'project','book',evidence)==[]
    assert evidence['chapter']['literary_carry_id']=='carry'
    assert evidence['chapter']['literary_carry_hash']=='proof-hash'
    assert evidence['chapter']['current_manifest_sha256']==literature.manifest_hash({'canon_head_id':'new'})
    monkeypatch.setattr(records,'reuse_for_audit',lambda *_:None)
    assert lqe_chapters.publication_blockers(DB(),'project','book',{})


def test_enabled_gate_rebuilds_proof_each_time_and_fails_closed(monkeypatch):
    from types import SimpleNamespace
    from bookfactory import branches
    engine=sa.create_engine('sqlite://')
    from bookfactory.db import Base
    Base.metadata.create_all(engine)
    proof={'version':'live-neighbor-literary-proof-v1','project_id':'project','audit_id':'audit',
           'new_canon_head_id':'new','can_reuse_checks':False}
    monkeypatch.setattr(records,'ENABLED',True); monkeypatch.setattr(records,'REUSE_ENABLED',True)
    monkeypatch.setattr(records,'_lock_record_table',lambda *_:True)
    monkeypatch.setattr(records,'record_guard_installed',lambda *_:True)
    monkeypatch.setattr(branches,'main_branch',lambda *_:SimpleNamespace(canon_head_id='new'))
    # This explicitly substitutes live proof and does not establish a model call.
    monkeypatch.setattr(records.literary_carry_proof,'inspect_locked',lambda *_:copy.deepcopy(proof))
    with Session(engine) as db:
        row=records.prepare(db,'project','audit'); db.commit()
        audit=SimpleNamespace(project_id='project',id='audit')
        assert records.reuse_for_audit(db,audit).id==row.id
        proof['new_canon_head_id']='changed'
        assert records.reuse_for_audit(db,audit) is None
        proof['new_canon_head_id']='new'
        monkeypatch.setattr(records,'record_guard_installed',lambda *_:False)
        assert records.reuse_for_audit(db,audit) is None
    engine.dispose()


def test_automatic_carry_skips_new_audit_only_after_guarded_proof(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from bookfactory import lqe_chapters
    previous=SimpleNamespace(id='audit',status='PASS',manifest_sha256='old')
    class DB:
        def begin_nested(self): return nullcontext()
    monkeypatch.setattr(lqe_chapters.literature,'project',lambda *_a,**_k:None)
    monkeypatch.setattr(lqe_chapters,'snapshot',lambda *_:{'canon_head_id':'new'})
    monkeypatch.setattr(lqe_chapters,'history',lambda *_:[previous])
    monkeypatch.setattr(records,'ENABLED',True); monkeypatch.setattr(records,'REUSE_ENABLED',True)
    called=[]
    monkeypatch.setattr(records,'prepare',lambda *_:called.append('prepared'))
    monkeypatch.setattr(records,'reuse_for_audit',lambda *_:called.append('verified') or object())
    # Both proof functions are replaced to test routing only. This does not
    # represent a real provider response or grant production authorization.
    assert lqe_chapters.enqueue(DB(),'project','chapter') is previous
    assert called==['prepared','verified']


def test_automatic_carry_falls_back_to_new_audit_if_guard_fails(monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from bookfactory import lqe_chapters, independent_audits
    previous=SimpleNamespace(id='audit',status='PASS',manifest_sha256='old')
    class DB:
        def begin_nested(self): return nullcontext()
        def add(self,value): self.added=value
        def flush(self): pass
    db=DB()
    monkeypatch.setattr(lqe_chapters.literature,'project',lambda *_a,**_k:None)
    monkeypatch.setattr(lqe_chapters,'snapshot',lambda *_:{'canon_head_id':'new','book_id':'book',
        'binding':{'model':'first'},'branch_id':'branch'})
    monkeypatch.setattr(lqe_chapters,'history',lambda *_:[previous])
    monkeypatch.setattr(records,'ENABLED',True); monkeypatch.setattr(records,'REUSE_ENABLED',True)
    monkeypatch.setattr(records,'prepare',lambda *_:None)
    monkeypatch.setattr(records,'reuse_for_audit',lambda *_:None)
    monkeypatch.setattr(independent_audits,'choose',lambda *_:{'model':'second'})
    monkeypatch.setattr(lqe_chapters,'chapter_reasoning_binding',lambda value:value)
    result=lqe_chapters.enqueue(db,'project','chapter')
    assert result is db.added and result is not previous and result.status=='queued'
