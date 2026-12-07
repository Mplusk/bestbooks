"""Structural checks only: no synthetic history is a provider receipt."""
import copy
from types import SimpleNamespace
import pytest
from bookfactory import inplace_resume, literature, portable_inplace_resume, scene_edit_resume
from bookfactory import portable_early_second_resume as early


def decision(stage):
    seq=scene_edit_resume.NEXT_SEQUENCE
    route=seq[:stage+1] if stage<18 else seq[:]
    source={'project_id':'p','scene_id':'s','branch_id':None,'scene_revision_id':'old' if stage<18 else 'new',
            'text':'old' if stage<18 else 'new'}
    routing={'sequence':route,'editor_next_cycle_method':'editor-next-cycle-prototype-v1',
             'provisional_base':'base','bindings':{r:{'provider':'ollama'} for r in route if r!='scene_local_preflight'}}
    steps=[{'role':role,'stage_index':index,'status':'succeeded','error':None}
           for index,role in enumerate(seq[:stage])]
    for index,name in ((0,'base'),(9,'old'),(18,'new')):
        if index<stage: steps[index]['revision_id']=name
    if stage>=19: steps[18]['source_snapshot']=copy.deepcopy(source)
    if stage>=18: steps[17]['result_revision_id']='new'
    run=SimpleNamespace(project_id='p',id='r',scene_id='s',stage=stage,fence=30,source=source,routing=routing,steps=steps)
    snap=inplace_resume.snapshot(run,'a'*64)
    return {'format':'inplace-resume-history-v1','id':'d','project_id':'p','run_id':'r','stage':stage,'fence':30,
            'key_hash':'a'*64,'snapshot':snap,'snapshot_hash':literature.manifest_hash(snap)}


def rehash(value):
    for key in ('source','routing','steps'):
        value['snapshot'][key+'_hash']=literature.manifest_hash(value['snapshot'][key])
    value['snapshot_hash']=literature.manifest_hash(value['snapshot'])


@pytest.mark.parametrize('stage',list(early.STAGES))
def test_shape_only_accepts_exact_early_route(stage):
    value=decision(stage)
    assert portable_inplace_resume.shape(value,'p')
    for fault in ('route','branch','marker','unknown'):
        bad=copy.deepcopy(value)
        if fault=='route': bad['snapshot']['routing']['sequence'][stage]='quality'
        if fault=='branch': bad['snapshot']['source']['branch_id']='child'
        if fault=='marker': bad['snapshot']['routing']['editor_next_cycle_method']='forged'
        if fault=='unknown': bad['snapshot']['steps'][0]['attempts']=[{'outcome':'unknown_remote_outcome'}]
        rehash(bad)
        with pytest.raises(ValueError): portable_inplace_resume.shape(bad,'p')


def synthetic_history(monkeypatch,stage):
    """Exercise linkage only; deep parsers are stubbed and never attest a model."""
    monkeypatch.setattr(early.portable_scene_preflight,'verify',lambda *_: True)
    monkeypatch.setattr(early.portable_scene_stage,'verify_quality_verifier_after_edit',lambda *_: True)
    monkeypatch.setattr(early.archive_next_cycle,'verify',lambda *_: True)
    monkeypatch.setattr(early.archive_next_cycle,'verify_after_second_edit',lambda *_: True)
    monkeypatch.setattr(early.specialist_source_guard,'verify_archive',lambda *_: None)
    monkeypatch.setattr(early.portable_second_review,'_report',lambda *_: None)
    value=decision(stage); snap=value['snapshot']; steps=snap['steps']; seq=scene_edit_resume.NEXT_SEQUENCE
    revisions={name:SimpleNamespace(id=name) for name in ('base','old','new')}
    initial={'scene_revision_id':'base'}
    intent={'run_id':'r','intent':{'initial_source':initial}}
    history=[SimpleNamespace(kind='scene_pipeline_intent',data={'archived_scene_pipeline_intent':intent})]
    for index in (0,9,18):
        if index<stage:
            history.append(SimpleNamespace(kind='scene_preflight',data={'archived_scene_preflight':
                {'run_id':'r','record':steps[index]}}))
    for index in (6,8,10,11,12,13,14,15,16,17,19):
        if index>=stage: continue
        role=seq[index]; record=copy.deepcopy(steps[index])
        start={'role':role,'stage_index':index,'predecessor_snapshot':copy.deepcopy(steps[:index]),
               'source':{'scene_revision_id':'old','text':'old','project_id':'p','scene_id':'s'}
                        if index==17 else copy.deepcopy(snap['source']),'accepted_revision_id':None}
        kind=('edit_candidate' if role=='editor' else 'regression' if role.startswith('regression') else
              'extract_result' if role=='extractor' else 'review_result' if role in {'style_reviewer','continuity_reviewer'} else 'quality_result')
        if index==17: record.pop('result_revision_id')
        entries=[{'kind':'start','data':start},{'kind':kind,'data':{'record':record}}]
        if index==17:
            entries.append({'kind':'transition','data':{'after_revision_id':'new','after_source':copy.deepcopy(snap['source'])}})
        bundle={'run_id':'r','project_id':'p','fence':index+1,'entries':entries,
                'source_fence_history':{'status':'completed','release':None}}
        history.append(SimpleNamespace(kind='scene_stage_evidence',data={'archived_scene_stage_evidence':bundle}))
    brief=[{key:step.get(key) for key in ('role','status','target_revision_id')} for step in steps]
    history.append(SimpleNamespace(kind='run',data={'origin_ref':'r','steps':brief}))
    return value,revisions,history


@pytest.mark.parametrize('stage',list(early.STAGES))
def test_prefix_linkage_rejects_tamper(monkeypatch,stage):
    value,revisions,history=synthetic_history(monkeypatch,stage)
    assert early.verify(value,'p',revisions,history,{})
    target=14 if stage==15 else 15 if stage==16 else 16 if stage==17 else 17 if stage in (18,19) else 19
    prior=next(h.data['archived_scene_stage_evidence'] for h in history if h.kind=='scene_stage_evidence'
               and h.data['archived_scene_stage_evidence']['entries'][0]['data']['stage_index']==target)
    prior['entries'][0]['data']['predecessor_snapshot']=[]
    with pytest.raises(ValueError): early.verify(value,'p',revisions,history,{})


def test_local_checkpoint_order_is_not_invented(monkeypatch):
    value,revisions,history=synthetic_history(monkeypatch,18)
    history.append(SimpleNamespace(kind='scene_preflight',data={'archived_scene_preflight':
        {'run_id':'r','record':{'stage_index':18}}}))
    with pytest.raises(ValueError,match='Не доказан порядок'):
        early.verify(value,'p',revisions,history,{})
