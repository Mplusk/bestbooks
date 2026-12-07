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
           'new_canon_head_id':'new','can_reuse_checks':False}
    row=SimpleNamespace(id='id',project_id='project',audit_id='audit',new_canon_head_id='new',
                        proof=proof,proof_hash=literature.manifest_hash(proof))
    bundle=portable_literary_carry.capture(row)
    assert portable_literary_carry.verify(bundle,'project')
    forged=copy.deepcopy(bundle); forged['proof']['can_reuse_checks']=True
    forged['proof_hash']=literature.manifest_hash(forged['proof'])
    with pytest.raises(ValueError): portable_literary_carry.verify(forged,'project')
    with pytest.raises(ValueError): portable_literary_carry.verify(bundle,'other-project')
