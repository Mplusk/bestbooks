"""Synthetic shape checks; no executable continuation or provider evidence."""
from types import SimpleNamespace

import pytest

from bookfactory import inplace_resume, literature, portable_inplace_resume, scene_edit_resume


def decision(stage):
    sequence=scene_edit_resume.NEXT_SEQUENCE
    routing={'sequence':sequence,'bindings':{role:{'provider':'openai'} for role in sequence if role!='scene_local_preflight'},
             'provisional_base':'base','editor_next_cycle_method':'editor-next-cycle-prototype-v1'}
    run=SimpleNamespace(project_id='project',id='run',scene_id='scene',stage=stage,fence=30,
                        source={'project_id':'project','scene_id':'scene','scene_revision_id':'revision','branch_id':None},
                        routing=routing,steps=[{'role':role,'stage_index':index,'status':'succeeded'}
                                               for index,role in enumerate(sequence[:stage])])
    key='a'*64; snapshot=inplace_resume.snapshot(run,key)
    return {'format':'inplace-resume-history-v1','id':'decision','project_id':'project','run_id':'run',
            'stage':stage,'fence':30,'key_hash':key,'snapshot':snapshot,'snapshot_hash':literature.manifest_hash(snapshot)}


@pytest.mark.parametrize('stage',[21,22,23])
def test_only_explicit_review_stages_have_a_valid_shape(stage):
    assert portable_inplace_resume.shape(decision(stage),'project')


@pytest.mark.parametrize('stage',[19,20,24])
def test_other_second_cycle_stages_remain_closed(stage):
    with pytest.raises(ValueError): portable_inplace_resume.shape(decision(stage),'project')


def test_branch_and_unknown_attempt_are_not_portable_resume_authority():
    value=decision(21); value['snapshot']['source']['branch_id']='branch'
    value['snapshot']['source_hash']=literature.manifest_hash(value['snapshot']['source'])
    value['snapshot_hash']=literature.manifest_hash(value['snapshot'])
    with pytest.raises(ValueError): portable_inplace_resume.shape(value,'project')
    value=decision(22); value['snapshot']['steps'][20]['attempts']=[{'outcome':'unknown_remote_outcome'}]
    value['snapshot']['steps_hash']=literature.manifest_hash(value['snapshot']['steps'])
    value['snapshot_hash']=literature.manifest_hash(value['snapshot'])
    with pytest.raises(ValueError,match='История доставки'): portable_inplace_resume.shape(value,'project')
