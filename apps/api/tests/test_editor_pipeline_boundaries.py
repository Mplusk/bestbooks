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
