"""Boundary choices are local; no provider transport or real manuscript."""
from types import SimpleNamespace
import os
import subprocess
import sys

from bookfactory import scene_editor_resume


def run_at(sequence,stage,marker=scene_editor_resume.GUARD_METHOD):
    return SimpleNamespace(routing={'editor_regression_guard_method':marker,'sequence':sequence},stage=stage)


def test_unproven_original_comparison_and_second_edit_stop():
    initial=['scene_local_preflight','extractor','continuity_reviewer','style_reviewer','quality','quality_verifier']
    first=[*initial,'editor','regression_previous']
    assert not scene_editor_resume.unsupported_cursor(run_at(first,6))
    assert not scene_editor_resume.unsupported_cursor(run_at(first,7))
    assert scene_editor_resume.unsupported_cursor(run_at([*first,'regression_original'],8))
    repeat=[*first,*initial,'editor']
    assert scene_editor_resume.unsupported_cursor(run_at(repeat,len(repeat)-1))
    assert not scene_editor_resume.unsupported_cursor(run_at(repeat,len(repeat)-1,marker='legacy'))


def test_editor_components_use_one_disabled_by_default_runtime_switch():
    code=('from bookfactory import scene_editor_resume,scene_edit_provenance; '
          'print(int(scene_editor_resume.ENABLED),int(scene_edit_provenance.ENABLED))')
    for value,expected in ((None,'0 0'),('false','0 0'),('true','1 1')):
        env=dict(os.environ,DATABASE_URL='sqlite://',BOOKFACTORY_BLOCK_GOOGLE_API='true')
        env.pop('BOOKFACTORY_EDITOR_PIPELINE_ENABLED',None)
        if value is not None: env['BOOKFACTORY_EDITOR_PIPELINE_ENABLED']=value
        result=subprocess.run([sys.executable,'-c',code],env=env,check=True,capture_output=True,text=True)
        assert result.stdout.strip()==expected


def test_original_comparison_has_separate_disabled_by_default_switch():
    code=('from bookfactory import scene_editor_resume; '
          'print(int(scene_editor_resume.ORIGINAL_AVAILABLE))')
    for value,expected in ((None,'0'),('false','0'),('true','1')):
        env=dict(os.environ,DATABASE_URL='sqlite://',BOOKFACTORY_BLOCK_GOOGLE_API='true')
        env.pop('BOOKFACTORY_ORIGINAL_REGRESSION_ENABLED',None)
        if value is not None: env['BOOKFACTORY_ORIGINAL_REGRESSION_ENABLED']=value
        result=subprocess.run([sys.executable,'-c',code],env=env,check=True,capture_output=True,text=True)
        assert result.stdout.strip()==expected


def test_next_cycle_flag_and_project_scope_are_explicit(monkeypatch):
    from bookfactory import scene_initial_provenance
    project='11111111-1111-4111-8111-111111111111'
    other='22222222-2222-4222-8222-222222222222'
    monkeypatch.setattr(scene_editor_resume,'ENABLED',True)
    monkeypatch.setattr(scene_editor_resume,'ORIGINAL_AVAILABLE',True)
    monkeypatch.setattr(scene_editor_resume,'NEXT_AVAILABLE',True)
    run=SimpleNamespace(kind='write',project_id=project,source={'branch_id':None,'text':'Текст','scene_revision_id':'head'},
        routing={'sequence':list(scene_initial_provenance.SEQUENCE)})
    ancestry={'head_id':'head','baseline_id':'original'}
    monkeypatch.setattr(scene_editor_resume,'NEXT_PROJECT_ID',project)
    assert scene_editor_resume.next_cycle_eligible(run,ancestry)
    monkeypatch.setattr(scene_editor_resume,'NEXT_PROJECT_ID',other)
    assert not scene_editor_resume.next_cycle_eligible(run,ancestry)
    monkeypatch.setattr(scene_editor_resume,'NEXT_PROJECT_ID','not-a-uuid')
    assert not scene_editor_resume.next_cycle_eligible(run,ancestry)
    monkeypatch.setattr(scene_editor_resume,'NEXT_PROJECT_ID','')
    assert scene_editor_resume.next_cycle_eligible(run,ancestry)
    assert not scene_editor_resume.next_cycle_eligible(run,{'head_id':'head','baseline_id':'head'})
    run.source={**run.source,'branch_id':'branch'}
    assert not scene_editor_resume.next_cycle_eligible(run,ancestry)
    run.source={**run.source,'branch_id':None}
    run.routing={**run.routing,'specialists':{'terminal':'quality'}}
    assert not scene_editor_resume.next_cycle_eligible(run,ancestry)
    run.routing={'sequence':[*scene_initial_provenance.SEQUENCE,'extra']}
    assert not scene_editor_resume.next_cycle_eligible(run,ancestry)
    run.routing={'sequence':list(scene_initial_provenance.SEQUENCE),'batch_draft':{'campaign_id':'c'}}
    assert not scene_editor_resume.next_cycle_eligible(run,ancestry)
    run.routing={'sequence':list(scene_initial_provenance.SEQUENCE)}
    monkeypatch.setattr(scene_editor_resume,'ORIGINAL_AVAILABLE',False)
    assert not scene_editor_resume.next_cycle_eligible(run,ancestry)
    monkeypatch.setattr(scene_editor_resume,'ORIGINAL_AVAILABLE',True)
    monkeypatch.setattr(scene_editor_resume,'NEXT_AVAILABLE',False)
    assert not scene_editor_resume.next_cycle_eligible(run,ancestry)


def test_next_cycle_environment_is_off_by_default():
    code=('from bookfactory import scene_editor_resume; '
          'print(int(scene_editor_resume.NEXT_AVAILABLE),int(scene_editor_resume.next_scope_configured()))')
    for value,scope,expected in ((None,None,'0 1'),('false',None,'0 1'),('true',None,'1 1'),
                                 ('true','invalid','1 0'),('true','11111111-1111-4111-8111-111111111111','1 1')):
        env=dict(os.environ,DATABASE_URL='sqlite://',BOOKFACTORY_BLOCK_GOOGLE_API='true')
        env.pop('BOOKFACTORY_EDITOR_NEXT_CYCLE_ENABLED',None)
        env.pop('BOOKFACTORY_EDITOR_NEXT_CYCLE_PROJECT_ID',None)
        if value is not None: env['BOOKFACTORY_EDITOR_NEXT_CYCLE_ENABLED']=value
        if scope is not None: env['BOOKFACTORY_EDITOR_NEXT_CYCLE_PROJECT_ID']=scope
        result=subprocess.run([sys.executable,'-c',code],env=env,check=True,capture_output=True,text=True)
        assert result.stdout.strip()==expected
