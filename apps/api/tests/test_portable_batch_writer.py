"""Synthetic inert writer history; it never confirms a real provider call."""
import copy
from types import SimpleNamespace
import pytest
from bookfactory import literature, portable_batch_writer


def test_unknown_writer_needs_explicit_release_and_stays_inert():
    run=SimpleNamespace(id='run',project_id='project',status='unknown_remote_outcome',fence=3)
    fence=SimpleNamespace(id='fence',project_id='project',run_id='run',fence=2,status='unknown_remote_outcome')
    release=SimpleNamespace(id='release',fence_id='fence',attestation='Operator verified the external worker is permanently stopped.')
    with pytest.raises(ValueError): portable_batch_writer.capture(run,[fence],[])
    bundle=portable_batch_writer.capture(run,[fence],[release])
    result=portable_batch_writer.verify(bundle,'project','run','unknown_remote_outcome')
    assert result=={'status':'historical_unverified','can_disclose':False}
    for field,value in (('project_id','other'),('run_id','other'),('fence',99)):
        altered=copy.deepcopy(bundle)
        altered['value']['fences'][0][field]=value
        altered['sha256']=literature.manifest_hash(altered['value'])
        with pytest.raises(ValueError):
            portable_batch_writer.verify(altered,'project','run','unknown_remote_outcome')
    altered=copy.deepcopy(bundle)
    altered['value']['releases'][0]['fence_id']='other'
    altered['sha256']=literature.manifest_hash(altered['value'])
    with pytest.raises(ValueError):
        portable_batch_writer.verify(altered,'project','run','unknown_remote_outcome')
