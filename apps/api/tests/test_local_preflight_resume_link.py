import copy
from types import SimpleNamespace
import pytest
from bookfactory import inplace_resume, literature, portable_scene_preflight as portable, scene_pipeline_preflight as local


def fixture():
    source={'project_id':'p','scene_id':'s','scene_revision_id':'rev','text':'Some original text.'}
    record=local.build(source,'p','s',18)
    run=SimpleNamespace(project_id='p',id='r',scene_id='s',stage=18,
        routing={'scene_pipeline':'local-preflight-v1','sequence':['x']*18+[local.ROLE,'extractor']})
    snapshot={'stage':18,'fence':7,'run_id':'r','project_id':'p',
              'source':source,'source_hash':literature.manifest_hash(source)}
    decision=inplace_resume.InplaceResumeDecision(id='decision',project_id='p',run_id='r',stage=18,fence=7,
        snapshot=snapshot,snapshot_hash=literature.manifest_hash(snapshot),key_hash='b'*64)
    ref=local.resume_reference(decision,run,record)
    envelope={'method':local.RESUME_ENVELOPE,'record':copy.deepcopy(record),'resume_ref':ref}
    point=SimpleNamespace(project_id='p',run_id='r',stage_index=18,id='checkpoint',record=envelope,
                          record_hash=literature.manifest_hash(envelope))
    revision=SimpleNamespace(id='rev',scene_id='s',text=source['text'],sha256=literature.digest(source['text']))
    intent=SimpleNamespace(project_id='p',run_id='r',id='intent')
    return source,record,run,decision,point,revision,intent


def test_resumed_checkpoint_portable_and_core_is_unchanged():
    source,record,run,decision,point,revision,intent=fixture()
    bundle=portable.capture(run,record,revision,intent,point)
    assert bundle['record']==record and 'resume_ref' not in bundle['record']
    assert bundle['checkpoint']['resume_ref']==local.resume_reference(decision,run,record)
    assert portable.verify(bundle,'p',revision)
    # The legacy format is strict and remains byte-for-byte unchanged.
    legacy=copy.deepcopy(point);legacy.record=copy.deepcopy(record);legacy.record_hash=literature.manifest_hash(record)
    older=portable.capture(run,record,revision,intent,legacy)
    assert set(older['checkpoint'])=={'id','stage_index','record_hash'}
    assert portable.verify(older,'p',revision)


@pytest.mark.parametrize('fault',['fence','hash','id','extra','source'])
def test_resume_checkpoint_tamper_fails(fault):
    source,record,run,decision,point,revision,intent=fixture()
    if fault=='fence': point.record['resume_ref']['fence']=-1
    if fault=='hash': point.record['resume_ref']['snapshot_hash']='bad'
    if fault=='id': point.record['resume_ref']['id']=''
    if fault=='extra': point.record['unexpected']='x'
    if fault=='source': point.record['record']['source_snapshot']['text']='altered'
    point.record_hash=literature.manifest_hash(point.record)
    with pytest.raises(ValueError): portable.capture(run,record,revision,intent,point)


def test_read_only_checkpoint_input_unwraps_only_verified_envelope(monkeypatch):
    from bookfactory import stage_checkpoints
    source,record,run,decision,point,revision,intent=fixture()
    run.steps=[record]
    db=SimpleNamespace(get=lambda *_: revision)
    monkeypatch.setattr(local,'checkpoint_matches',lambda *_: True)
    assert stage_checkpoints._local_input(db,run,intent,point)==(local.ROLE,record['input_hash'])
    point.record['resume_ref']['fence']=-1
    with pytest.raises(ValueError): stage_checkpoints._local_input(db,run,intent,point)


def test_checkpoint_rejects_stale_resume_fence():
    source,record,run,decision,point,revision,intent=fixture()
    run.fence=decision.fence+1
    db=SimpleNamespace(get=lambda *_: decision)
    with pytest.raises(ValueError,match='not current'):
        local.checkpoint(db,run,record,resume_decision=decision)
